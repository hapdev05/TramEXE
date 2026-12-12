# BẢN CHÉP từ repo chính tool-veo-story: backend/app/services/claude_usage.py — ĐỪNG sửa ở đây: sửa ở repo chính rồi chạy lại claude_station/export_repo.py.
"""Kiểm usage tài khoản Claude (claude.ai) qua hồ sơ trình duyệt antidetect TaoThaoCloud (08/12, PLAN §Phần 2).

Luồng `check(profile_name)`:
1. API hồ sơ local — chỉ nghe 127.0.0.1 nên Fleet không gọi thẳng, máy làm theo lệnh Fleet `claude_usage`. Địa chỉ:
   cài đặt `CLAUDE_PROFILE_API_URL` nếu đặt; không thì `http://127.0.0.1:<localApiPort>` đọc từ
   `%APPDATA%/taothao-app-browser/config.json` (app TaoThaoCloud tự chọn cổng); không có file/khoá → lỗi rõ, KHÔNG đoán
   cổng. Tìm hồ sơ khớp tên CHÍNH XÁC (không phân biệt hoa thường; 0 hay >1 khớp → lỗi).
2. Hồ sơ đang chạy → dùng cổng của nó, KHÔNG đóng. Chưa chạy → `launch`, và LUÔN `close` trong finally (đồng bộ +
   nhả khoá hồ sơ) kể cả khi đọc trang hỏng.
3. CDP trực tiếp (T007b: bản app đóng gói không kèm thư viện điều khiển trình duyệt nào — build_sidecar.spec;
   dùng `websockets` đã gói sẵn): `GET /json/list` → tab claude.ai sẵn có hoặc `PUT /json/new?<usage url>` → nối
   `webSocketDebuggerUrl` → `Runtime.evaluate` chờ body có chữ → fetch cùng origin `/api/account`,
   `/api/organizations`, `/api/organizations/{uuid}/usage`.
4. `summarize()` (hàm thuần) → kết quả theo hợp đồng PLAN.

Mọi lỗi → `ClaudeUsageError` (thông điệp tiếng Việt), không nuốt, không trả số giả.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

KEY_API_URL = "CLAUDE_PROFILE_API_URL"
NOT_INSTALLED = "Máy này chưa cài / chưa mở TaoThaoCloud"
USAGE_URL = "https://claude.ai/settings/usage"
API_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
LAUNCH_TIMEOUT = httpx.Timeout(90.0, connect=5.0)    # mở hồ sơ = tải + giải nén profile, có thể lâu
CDP_HTTP_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
CDP_OPEN_TIMEOUT_S = 15.0
CDP_CONNECT_TRIES = 5          # 08/12: nối tab hỏng (tab vừa bị thay khi khôi phục) → thử lại
CDP_RETRY_WAIT_S = 1.5
PAGE_READY_TIMEOUT_S = 60.0      # chờ tab claude.ai có chữ (tab vừa mở / vừa khôi phục: document.body còn null)
PAGE_READY_POLL_S = 0.5
FETCH_TIMEOUT_S = 60.0           # đoạn JS fetch account / organizations / usage

STATE_OK = "ok"
STATE_EXHAUSTED = "exhausted"
STATE_NOT_LOGGED_IN = "not_logged_in"

# Đọc trang: debug_url (CDP) → {"account": dict | None, "orgs": list[dict], "usage": {orgUuid: dict}}
PageReader = Callable[[str], Awaitable[dict[str, Any]]]


class ClaudeUsageError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# ── tóm tắt (thuần) ────────────────────────────────────────────────────────────────────────────────────────────────
def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _pct(d: dict[str, Any], precise: str, plain: str) -> float | None:
    p = _num(d.get(precise))
    return p if p is not None else _num(d.get(plain))


def _window(w: Any) -> dict[str, Any] | None:
    if not isinstance(w, dict):
        return None
    return {"percent": _pct(w, "utilization_precise", "utilization"), "resetsAt": w.get("resets_at")}


def _limit_label(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or "")
    if kind == "weekly_all":
        return "Tuần — mọi model"
    if kind == "five_hour":
        return "Phiên 5 giờ"
    if kind == "weekly_scoped":
        scope = item.get("scope") if isinstance(item.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        name = model.get("display_name")
        return f"Tuần — {name}" if name else "Tuần — theo model"
    return kind or "Giới hạn khác"


def _pick_org(orgs: list[dict[str, Any]]) -> dict[str, Any]:
    chat = [o for o in orgs if isinstance(o, dict) and "chat" in (o.get("capabilities") or [])]
    if not chat:
        raise ClaudeUsageError("Tài khoản Claude không có tổ chức nào dùng được chat")
    for cap in ("claude_max", "claude_pro"):
        for o in chat:
            if cap in (o.get("capabilities") or []):
                return o
    return chat[0]


def _plan(org: dict[str, Any]) -> str:
    caps = org.get("capabilities") or []
    tier = str(org.get("rate_limit_tier") or "")
    if "claude_max" in caps:
        m = re.search(r"max_(\d+x)", tier)
        return f"Max {m.group(1)}" if m else "Max"
    if "claude_pro" in caps:
        return "Pro"
    return tier or "Free"


def summarize(account: dict[str, Any] | None, orgs: list[dict[str, Any]],
              usage_by_org: dict[str, Any]) -> dict[str, Any]:
    """account None = chưa đăng nhập (401/403). Trả kết quả theo hợp đồng PLAN (chưa có profileName/Id/checkedAt)."""
    if account is None:
        return {"email": None, "plan": None, "state": STATE_NOT_LOGGED_IN, "fiveHour": None, "sevenDay": None,
                "limits": [], "breakdown": [], "extraUsage": False}
    if not isinstance(account, dict):
        raise ClaudeUsageError("claude.ai /api/account trả dữ liệu lạ")
    org = _pick_org(orgs)
    uuid = org.get("uuid")
    usage = usage_by_org.get(uuid) if isinstance(uuid, str) else None
    if not isinstance(usage, dict):
        raise ClaudeUsageError(f"Không đọc được usage của tổ chức {org.get('name') or uuid}")

    five = _window(usage.get("five_hour"))
    seven = _window(usage.get("seven_day"))
    limits = []
    for it in usage.get("limits") or []:
        if not isinstance(it, dict):
            continue
        limits.append({"kind": it.get("kind"), "label": _limit_label(it),
                       "percent": _pct(it, "percent_precise", "percent"),
                       "resetsAt": it.get("resets_at"), "active": bool(it.get("is_active"))})
    bd = usage.get("seven_day_breakdown")
    rows = bd.get("rows") if isinstance(bd, dict) else None
    breakdown = [{"label": r.get("display_name") or r.get("key"), "percent": _num(r.get("percent")),
                  "percentOfLimit": _num(r.get("percent_of_limit"))}
                 for r in (rows or []) if isinstance(r, dict)]
    extra = usage.get("extra_usage")

    locked = any(isinstance(usage.get(k), dict) and usage[k].get("locked_reason") for k in ("five_hour", "seven_day"))
    full = any(lm["active"] and lm["percent"] is not None and lm["percent"] >= 100 for lm in limits)
    full = full or any(w is not None and w["percent"] is not None and w["percent"] >= 100 for w in (five, seven))
    return {"email": account.get("email_address"), "plan": _plan(org),
            "state": STATE_EXHAUSTED if (locked or full) else STATE_OK,
            "fiveHour": five, "sevenDay": seven, "limits": limits, "breakdown": breakdown,
            "extraUsage": bool(extra.get("is_enabled")) if isinstance(extra, dict) else False}


# ── API hồ sơ TaoThaoCloud ─────────────────────────────────────────────────────────────────────────────────────────
async def _api(client: httpx.AsyncClient, method: str, path: str, *, timeout: httpx.Timeout = API_TIMEOUT,
               **kw: Any) -> Any:
    try:
        r = await client.request(method, path, timeout=timeout, **kw)
    except httpx.TimeoutException as e:
        raise ClaudeUsageError(f"API hồ sơ quá thời gian ({method} {path}): {e}") from e
    except httpx.HTTPError as e:
        raise ClaudeUsageError(f"Không kết nối được API hồ sơ TaoThaoCloud tại {client.base_url} — "
                               f"app TaoThaoCloud đã bật chưa? ({type(e).__name__}: {e})") from e
    try:
        body = r.json()
    except ValueError as e:
        raise ClaudeUsageError(f"API hồ sơ trả dữ liệu không phải JSON ({method} {path}, HTTP {r.status_code})") from e
    if r.status_code >= 400 or (isinstance(body, dict) and body.get("success") is False):
        err = body.get("error") if isinstance(body, dict) else None
        code = body.get("code") if isinstance(body, dict) else None
        raise ClaudeUsageError(f"API hồ sơ báo lỗi ({method} {path}, HTTP {r.status_code}): "
                               f"{err or 'không rõ'}{f' [{code}]' if code else ''}")
    if not isinstance(body, dict):
        raise ClaudeUsageError(f"API hồ sơ trả dữ liệu lạ ({method} {path})")
    return body.get("data")


async def _find_profile(client: httpx.AsyncClient, name: str) -> dict[str, Any]:
    data = await _api(client, "GET", "/api/profiles", params={"search": name, "limit": 50})
    if not isinstance(data, list):
        raise ClaudeUsageError("API hồ sơ trả danh sách hồ sơ không hợp lệ")
    want = name.strip().casefold()
    hits = [p for p in data if isinstance(p, dict) and str(p.get("name") or "").strip().casefold() == want]
    if not hits:
        raise ClaudeUsageError(f"Không thấy hồ sơ tên {name!r} trong TaoThaoCloud")
    if len(hits) > 1:
        raise ClaudeUsageError(f"Có {len(hits)} hồ sơ trùng tên {name!r} — đổi tên cho khác nhau rồi kiểm lại")
    if not hits[0].get("id"):
        raise ClaudeUsageError(f"Hồ sơ {name!r} không có id")
    return hits[0]


def _cdp_url(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    url = data.get("debugUrl")
    if isinstance(url, str) and url.strip():
        return url.strip().replace("://localhost", "://127.0.0.1")
    port = data.get("port")
    if isinstance(port, int) and not isinstance(port, bool) and port > 0:
        return f"http://127.0.0.1:{port}"
    return None


def _lock_note(profile: dict[str, Any]) -> str:
    lock = profile.get("lock") if isinstance(profile.get("lock"), dict) else {}
    if not lock.get("isLocked"):
        return ""
    return f" (hồ sơ đang bị khoá bởi {lock.get('lockedByDevice') or 'thiết bị khác'}" \
           f"{', tới ' + str(lock['lockExpiresAt']) if lock.get('lockExpiresAt') else ''})"


# ── đọc trang claude.ai qua CDP ────────────────────────────────────────────────────────────────────────────────────
_FETCH_JS = """
async () => {
  const get = async (p) => {
    const r = await fetch(p, {credentials: 'include', headers: {accept: 'application/json'}});
    let body = null;
    try { body = await r.json(); } catch (e) { body = null; }
    return {status: r.status, body};
  };
  const acc = await get('/api/account');
  if (acc.status === 401 || acc.status === 403) return {accountStatus: acc.status, account: null, orgs: [], usage: {}};
  if (acc.status !== 200) return {error: '/api/account', status: acc.status};
  const orgs = await get('/api/organizations');
  if (orgs.status !== 200 || !Array.isArray(orgs.body)) return {error: '/api/organizations', status: orgs.status};
  const usage = {};
  for (const o of orgs.body) {
    if (!o || !o.uuid || !(o.capabilities || []).includes('chat')) continue;
    const u = await get('/api/organizations/' + o.uuid + '/usage');
    usage[o.uuid] = {status: u.status, body: u.body};
  }
  return {account: acc.body, orgs: orgs.body, usage};
}
"""


_READY_JS = "!!(document.body && document.body.innerText.length > 200)"


def _on_claude(url: Any) -> bool:
    return isinstance(url, str) and (url == "https://claude.ai" or url.startswith("https://claude.ai/"))


def _ws_connect(url: str) -> Any:
    """Nối WebSocket CDP (async context manager). Tách hàm để test thay bằng WebSocket giả."""
    from websockets.asyncio.client import connect
    return connect(url, open_timeout=CDP_OPEN_TIMEOUT_S, ping_interval=None, max_size=32 * 2**20)


class _Cdp:
    """Một phiên CDP trên WebSocket của MỘT tab: gửi lệnh, đợi đúng `id` trả lời (bỏ qua sự kiện)."""

    def __init__(self, ws: Any):
        self.ws = ws
        self._id = 0

    async def call(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._id += 1
        mid = self._id
        try:
            async with asyncio.timeout(timeout):
                await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
                while True:
                    msg = json.loads(await self.ws.recv())
                    if isinstance(msg, dict) and msg.get("id") == mid:
                        break
        except TimeoutError as e:
            raise ClaudeUsageError(f"Trình duyệt không trả lời lệnh CDP {method} trong {timeout:g} s") from e
        except ValueError as e:
            raise ClaudeUsageError(f"CDP {method} hỏng: {type(e).__name__}: {e}") from e
        except Exception as e:  # OSError / websockets ConnectionClosed… — socket tab chết: gói lại kèm lý do, không nuốt
            if isinstance(e, ClaudeUsageError):
                raise
            # 11/12: socket tab rớt giữa chừng (TaoThaoCloud khôi phục/thay tab) → read_claude_page mở tab MỚI thử lại
            raise _TabConnectError(f"Mất kết nối CDP tới tab claude.ai ({method}): {type(e).__name__}: {e}") from e
        if msg.get("error"):
            err = msg["error"]
            raise ClaudeUsageError(f"CDP {method} báo lỗi: "
                                   f"{err.get('message') if isinstance(err, dict) else err}")
        res = msg.get("result")
        return res if isinstance(res, dict) else {}

    async def evaluate(self, expression: str, timeout: float) -> Any:
        res = await self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                   "returnByValue": True}, timeout)
        exc = res.get("exceptionDetails")
        if exc:
            detail = exc.get("exception") if isinstance(exc, dict) else None
            text = (detail.get("description") if isinstance(detail, dict) else None) \
                or (exc.get("text") if isinstance(exc, dict) else None) or str(exc)
            raise ClaudeUsageError(f"Lỗi JavaScript trên trang claude.ai: {str(text)[:300]}")
        val = res.get("result")
        return val.get("value") if isinstance(val, dict) else None


async def _cdp_json(client: httpx.AsyncClient, method: str, path: str) -> Any:
    try:
        r = await client.request(method, path, timeout=CDP_HTTP_TIMEOUT)
    except httpx.HTTPError as e:
        raise ClaudeUsageError(f"Không nối được cổng debug trình duyệt của hồ sơ tại {client.base_url} "
                               f"({method} {path}: {type(e).__name__}: {e})") from e
    if r.status_code >= 400:
        raise ClaudeUsageError(f"Cổng debug trình duyệt trả HTTP {r.status_code} ({method} {path}): {r.text[:200]}")
    try:
        return r.json()
    except ValueError as e:
        raise ClaudeUsageError(f"Cổng debug trình duyệt trả dữ liệu không phải JSON ({method} {path})") from e


async def _wait_ready(cdp: _Cdp) -> None:
    deadline = time.monotonic() + PAGE_READY_TIMEOUT_S
    last_err: str | None = None
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ClaudeUsageError(f"Trang claude.ai chưa tải xong sau {PAGE_READY_TIMEOUT_S:g} s"
                                   f"{f' (lỗi gần nhất: {last_err})' if last_err else ''}")
        try:
            if await cdp.evaluate(_READY_JS, timeout=min(left, 15.0)) is True:
                return
            last_err = None
        except _TabConnectError:
            raise   # socket chết thì chờ tiếp trên nó vô ích (đã phí 60 s) — để vòng ngoài thử tab mới
        except ClaudeUsageError as e:
            # trang đang chuyển hướng / ngữ cảnh JS bị huỷ giữa chừng → thử lại tới hết giờ; lý do giữ lại cho lỗi
            last_err = e.message
        await asyncio.sleep(min(PAGE_READY_POLL_S, max(0.0, deadline - time.monotonic())))


async def read_claude_page(debug_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """Nối CDP vào trình duyệt của hồ sơ, đọc account / organizations / usage bằng fetch cùng origin claude.ai."""
    # 08/12 (trạm thật: "server rejected WebSocket connection: HTTP 500"): ngay sau khi mở hồ sơ, TaoThaoCloud khôi
    # phục tab cũ nên mã tab vừa lấy từ /json/list có thể đã bị thay → nối hỏng. Thử lại với danh sách tab MỚI; từ
    # lần thứ 3 tự mở tab claude.ai mới. Chỉ lỗi NỐI tab mới thử lại — lỗi sau khi đã nối (trang, fetch) báo ngay.
    async with httpx.AsyncClient(base_url=debug_url.rstrip("/"), transport=transport) as client:
        fails: list[str] = []
        for attempt in range(CDP_CONNECT_TRIES):
            targets = await _cdp_json(client, "GET", "/json/list")
            if not isinstance(targets, list):
                raise ClaudeUsageError("Cổng debug trình duyệt trả danh sách tab lạ (/json/list)")
            tab = None if attempt >= 2 else next((t for t in targets if isinstance(t, dict) and t.get("type") == "page"
                                                  and _on_claude(t.get("url"))), None)
            created = tab is None
            if tab is None:
                tab = await _cdp_json(client, "PUT", f"/json/new?{USAGE_URL}")   # Chrome mới đòi PUT
                if not isinstance(tab, dict):
                    raise ClaudeUsageError("Mở tab claude.ai mới qua CDP trả dữ liệu lạ (/json/new)")
            ws_url = tab.get("webSocketDebuggerUrl")
            try:
                if not isinstance(ws_url, str) or not ws_url:
                    raise ClaudeUsageError("Tab claude.ai không có webSocketDebuggerUrl (đang có công cụ khác gắn vào tab?)")
                ws_url = ws_url.replace("://localhost", "://127.0.0.1")
                raw = await _read_tab(ws_url)
                break
            except _TabConnectError as e:
                fails.append(e.message)
                log.warning("[claude_usage] lần %d/%d: %s", attempt + 1, CDP_CONNECT_TRIES, e.message)
            finally:
                if created and tab.get("id"):
                    try:
                        await _cdp_json(client, "GET", f"/json/close/{tab['id']}")
                    except ClaudeUsageError as e:   # đã có kết quả / lỗi chính; tab thừa không hại — chỉ log
                        log.warning("[claude_usage] không đóng được tab đã mở: %s", e)
            await asyncio.sleep(CDP_RETRY_WAIT_S * (attempt + 1))
        else:
            raise ClaudeUsageError(f"Không nối được tab claude.ai qua CDP sau {CDP_CONNECT_TRIES} lần — lần cuối: {fails[-1]}")
    if not isinstance(raw, dict):
        raise ClaudeUsageError("Đọc trang claude.ai trả dữ liệu lạ")
    if raw.get("error"):
        raise ClaudeUsageError(f"claude.ai {raw['error']} trả HTTP {raw.get('status')}")
    usage: dict[str, Any] = {}
    for uuid, u in (raw.get("usage") or {}).items():
        if isinstance(u, dict) and u.get("status") == 200 and isinstance(u.get("body"), dict):
            usage[uuid] = u["body"]
        else:
            log.warning("[claude_usage] usage tổ chức %s trả HTTP %s", uuid, (u or {}).get("status"))
    return {"account": raw.get("account"), "orgs": raw.get("orgs") or [], "usage": usage}


class _TabConnectError(ClaudeUsageError):
    """Không mở được WebSocket tới tab (mã tab cũ / trình duyệt chưa sẵn) — read_claude_page thử lại."""


async def _read_tab(ws_url: str) -> Any:
    async with contextlib.AsyncExitStack() as stack:
        try:
            ws = await stack.enter_async_context(_ws_connect(ws_url))
        except Exception as e:  # OSError / TimeoutError / InvalidStatus… — gói lại kèm lý do (read_claude_page thử lại)
            raise _TabConnectError(f"Không nối được tab claude.ai qua CDP ({ws_url}): {type(e).__name__}: {e}") from e
        cdp = _Cdp(ws)
        await _wait_ready(cdp)
        href = await cdp.evaluate("location.href", timeout=15.0)
        if not _on_claude(href):
            raise ClaudeUsageError(f"Trang không ở claude.ai (đang ở {href})")
        return await cdp.evaluate(f"({_FETCH_JS.strip()})()", timeout=FETCH_TIMEOUT_S)


# ── kiểm ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def _config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise ClaudeUsageError(f"{NOT_INSTALLED} (biến môi trường APPDATA trống)")
    return Path(appdata) / "taothao-app-browser" / "config.json"


def _config_api_url() -> str:
    """`http://127.0.0.1:<localApiPort>` từ config.json của app TaoThaoCloud. Không có file / khoá → lỗi rõ."""
    path = _config_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise ClaudeUsageError(f"{NOT_INSTALLED} (không thấy {path})") from e
    except OSError as e:
        raise ClaudeUsageError(f"Không đọc được {path}: {e}") from e
    try:
        cfg = json.loads(text)
    except ValueError as e:
        raise ClaudeUsageError(f"File cấu hình TaoThaoCloud {path} hỏng (không phải JSON): {e}") from e
    port = cfg.get("localApiPort") if isinstance(cfg, dict) else None
    if port is None:
        raise ClaudeUsageError(f"{NOT_INSTALLED} ({path} không có localApiPort)")
    if isinstance(port, str) and port.strip().isdigit():
        port = int(port.strip())
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise ClaudeUsageError(f"localApiPort trong {path} không hợp lệ: {port!r}")
    return f"http://127.0.0.1:{port}"


def _app_setting_url() -> str | None:
    """Cài đặt app `CLAUDE_PROFILE_API_URL` (chuỗi rỗng = chưa đặt → None). Chỉ khi module nằm trong gói app Tool Story
    (`app.services`): Trạm kiểm Claude (claude_station, T010) nạp file này đứng riêng, không có app → không có cài đặt
    app, trạm dùng cổng trong config.json của TaoThaoCloud. Import lười để module không kéo cả app theo."""
    if not __package__:
        return None
    from .. import settings as st
    return (st.get(KEY_API_URL) or "").strip() or None


def _base_url(base_url: str | None) -> str:
    """Cài đặt `CLAUDE_PROFILE_API_URL` thắng; không đặt → cổng trong config.json của TaoThaoCloud."""
    if base_url is None:
        base_url = _app_setting_url() or _config_api_url()
    return base_url.strip().rstrip("/")


def api_base_url() -> str:
    """Địa chỉ API hồ sơ đang dùng (cài đặt app hoặc config TaoThaoCloud). Không xác định được → ClaudeUsageError."""
    return _base_url(None)


# ── API hồ sơ có đang bật không (heartbeat `status.profileApi`, T006b) ─────────────────────────────────────────────
HEALTH_TIMEOUT_S = 2.0
HEALTH_CACHE_S = 60.0
_health_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_health_lock = threading.Lock()


def _probe_health(base_url: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """GET <base_url>/health (timeout 2 s) → {"ok": bool, "error": str | None}. Lỗi = ok False + lý do ngắn."""
    try:
        with httpx.Client(base_url=base_url, transport=transport, timeout=HEALTH_TIMEOUT_S) as client:
            r = client.get("/health")
    except httpx.InvalidURL as e:
        return {"ok": False, "error": f"URL API hồ sơ ({KEY_API_URL}) sai: {e}"}
    except httpx.TimeoutException:
        return {"ok": False, "error": f"API hồ sơ không trả lời trong {HEALTH_TIMEOUT_S:g} s"}
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"API hồ sơ tắt / không kết nối được ({type(e).__name__})"}
    if r.status_code >= 400:
        return {"ok": False, "error": f"API hồ sơ /health trả HTTP {r.status_code}"}
    return {"ok": True, "error": None}


def profile_api_status(base_url: str | None = None, *, transport: httpx.BaseTransport | None = None,
                       now: float | None = None) -> dict[str, Any]:
    """Trạng thái API hồ sơ cho heartbeat; cache 60 s theo URL (heartbeat 10 s một lần, chạy trong to_thread nên lời
    gọi chặn ≤ 2 s không chặn vòng sự kiện). Chưa đặt cài đặt và không có config.json của TaoThaoCloud →
    {"ok": False, "error": NOT_INSTALLED} (không đoán cổng)."""
    try:
        url = _base_url(base_url)
    except ClaudeUsageError as e:
        log.info("[claude_usage] không xác định được địa chỉ API hồ sơ: %s", e.message)
        return {"ok": False, "error": NOT_INSTALLED if e.message.startswith(NOT_INSTALLED) else e.message[:300]}
    t = time.monotonic() if now is None else now
    with _health_lock:
        hit = _health_cache.get(url)
        if hit is not None and t - hit[0] < HEALTH_CACHE_S:
            return dict(hit[1])
    val = _probe_health(url, transport)
    if val["error"]:
        val = {**val, "error": val["error"][:300]}   # Fleet nhận tối đa 500 ký tự
    if not val["ok"]:
        log.info("[claude_usage] API hồ sơ %s chưa dùng được: %s", url, val["error"])
    with _health_lock:
        _health_cache[url] = (t, val)
    return dict(val)


async def check(profile_name: str, base_url: str | None = None, *,
                read_page: PageReader | None = None,
                transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    name = (profile_name or "").strip()
    if not name:
        raise ClaudeUsageError("Thiếu tên hồ sơ")
    reader = read_page or read_claude_page
    async with httpx.AsyncClient(base_url=_base_url(base_url), transport=transport) as client:
        prof = await _find_profile(client, name)
        pid = str(prof["id"])
        status = await _api(client, "GET", f"/api/profiles/{pid}/status")
        debug_url = _cdp_url(status) if isinstance(status, dict) and status.get("isRunning") else None
        opened = debug_url is None
        if opened:
            try:
                launched = await _api(client, "POST", f"/api/profiles/{pid}/launch", json={}, timeout=LAUNCH_TIMEOUT)
            except ClaudeUsageError as e:
                raise ClaudeUsageError(f"Mở hồ sơ {name!r} hỏng: {e.message}{_lock_note(prof)}") from e
            debug_url = _cdp_url(launched)
            if debug_url is None:
                ce = await _close(client, pid, name)
                raise ClaudeUsageError(f"Mở hồ sơ {name!r} nhưng API không trả cổng debug"
                                       f"{'; ' + ce if ce else ''}")
        try:
            page = await reader(debug_url)
        except ClaudeUsageError as e:
            ce = await _close(client, pid, name) if opened else None
            if ce:
                raise ClaudeUsageError(f"{e.message}; {ce}") from e
            raise
        except BaseException:
            if opened:
                await _close(client, pid, name)
            raise
        close_error = await _close(client, pid, name) if opened else None
    res = summarize(page.get("account"), page.get("orgs") or [], page.get("usage") or {})
    return {"profileName": prof.get("name") or name, "profileId": pid, **res,
            "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "closeError": close_error}


async def _close(client: httpx.AsyncClient, pid: str, name: str) -> str | None:
    """Đóng hồ sơ đã tự mở. Hỏng → log.error + trả lý do (tiếng Việt) để kết quả mang `closeError`; ổn → None."""
    try:
        await _api(client, "POST", f"/api/profiles/{pid}/close", json={}, timeout=LAUNCH_TIMEOUT)
    except ClaudeUsageError as e:
        # hồ sơ có thể vẫn khoá ở máy này — lộ ra ở kết quả (closeError) + log
        log.error("[claude_usage] đóng hồ sơ %r (%s) hỏng: %s", name, pid, e)
        return f"không đóng được hồ sơ: {e.message}"
    return None
