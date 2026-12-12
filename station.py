"""Trạm kiểm Claude (ClaudeStation) — chương trình nhỏ chạy trên máy có TaoThaoCloud (08/12, PLAN §Phần 2, T010).

Tự nối RA Fleet như một máy (URL Fleet + key máy tạo trên dashboard, giao thức fleet/PROTOCOL.md) nên không cần tunnel;
chỉ làm lệnh `claude_usage` (kiểm usage tài khoản Claude qua hồ sơ trình duyệt TaoThaoCloud) và `status`. Lệnh khác →
lỗi `unsupported`. Heartbeat 10 s mang `role: "claude_station"` (Fleet không giao việc sản xuất / không tính luồng render)
và `profileApi` (API hồ sơ TaoThaoCloud có bật không — Fleet chọn máy kiểm theo đó).

Phần kiểm dùng CHUNG module backend/app/services/claude_usage.py (không nhân bản): chạy từ mã nguồn thì nạp thẳng file
đó; bản đóng gói (PyInstaller, T011) gói nó thành module `claude_usage`.

Chạy từ mã nguồn (gốc repo, venv backend có httpx + websockets):
    backend/.venv/Scripts/python.exe claude_station/station.py            # lần đầu hỏi URL Fleet + key máy
    backend/.venv/Scripts/python.exe claude_station/station.py --setup    # nhập lại cấu hình
    backend/.venv/Scripts/python.exe claude_station/station.py --selftest # kiểm Fleet / key / TaoThaoCloud rồi thoát
Cấu hình `%APPDATA%/ClaudeStation/config.json` {fleetUrl, machineKey}; log `%APPDATA%/ClaudeStation/station.log`
(xoay vòng 1 MB × 3). Key máy KHÔNG bao giờ in ra / ghi log (chỉ "***abcd").
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import logging
import logging.handlers
import os
import platform
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO
from urllib.parse import urlsplit

VERSION = "1.0.3"
APP_NAME = "ClaudeStation"
ROLE = "claude_station"
MIN_KEY_LEN = 32
BACKOFF = (1, 2, 5, 10, 30)          # giây, như PROTOCOL.md
HEARTBEAT_SEC = 10.0
WELCOME_TIMEOUT_S = 15.0
OPEN_TIMEOUT_S = 15.0
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 3
UNSUPPORTED = "Trạm kiểm Claude chỉ kiểm usage Claude"
CLOSE_KEY_REJECTED = 4401

log = logging.getLogger("claude_station")


# ── module kiểm dùng chung ─────────────────────────────────────────────────────────────────────────────────────────
def _load_claude_usage() -> ModuleType:
    """Thứ tự: (1) bản đóng gói — module `claude_usage` PyInstaller gói sẵn; (2) `claude_usage.py` nằm CẠNH station.py
    (repo riêng TramEXE do export_repo.py chép ra); (3) repo chính: backend/app/services/claude_usage.py nạp theo đường
    dẫn (đứng riêng, không kéo app Tool Story — cài đặt app chỉ import lười khi module nằm trong gói app)."""
    if getattr(sys, "frozen", False):
        import claude_usage  # type: ignore[import-not-found]  # gói bởi PyInstaller (claude_station.spec)
        return claude_usage
    here = Path(__file__).resolve().parent
    beside = here / "claude_usage.py"
    repo = here.parent / "backend" / "app" / "services" / "claude_usage.py"
    path = beside if beside.is_file() else repo
    if not path.is_file():
        raise RuntimeError(f"Không thấy module kiểm usage Claude (claude_usage.py) tại {beside} hay {repo}")
    spec = importlib.util.spec_from_file_location("claude_usage", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Không nạp được {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["claude_usage"] = mod
    spec.loader.exec_module(mod)
    return mod


claude_usage = _load_claude_usage()


# ── cấu hình ───────────────────────────────────────────────────────────────────────────────────────────────────────
class ConfigError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class AlreadyRunning(Exception):
    pass


class KeyRejected(Exception):
    """Fleet đóng kết nối 4401: key sai / đã thu hồi / máy đã xoá / key đã đổi — thôi nối lại."""


@dataclass(frozen=True)
class Config:
    fleet_url: str
    machine_key: str


def app_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise ConfigError("Biến môi trường APPDATA trống — không biết lưu cấu hình Trạm kiểm Claude ở đâu")
    return Path(appdata) / APP_NAME


def config_path() -> Path:
    return app_dir() / "config.json"


def log_path() -> Path:
    return app_dir() / "station.log"


def lock_path() -> Path:
    return app_dir() / "station.lock"


def mask_key(key: str) -> str:
    return "***" + key[-4:] if len(key) >= 8 else "***"


def validate_fleet_url(url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ConfigError("Thiếu URL Fleet (vd https://fleet.congty.vn)")
    u = url.strip().rstrip("/")
    parts = urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(f"URL Fleet không hợp lệ: {u!r} — cần dạng http(s)://tên-miền[:cổng]")
    if parts.query or parts.fragment:
        raise ConfigError(f"URL Fleet không được có ?… hay #…: {u!r}")
    return u


def validate_key(key: Any) -> str:
    if not isinstance(key, str):
        raise ConfigError("Thiếu key máy (tạo ở dashboard Fleet: trang Máy → Thêm máy)")
    # 08/12: dán trong console Windows hay kéo theo ký tự điều khiển (^V) hoặc nháy bao quanh → bỏ đi trước khi kiểm
    k = "".join(c for c in key if c.isprintable()).strip().strip("\"'").strip()
    if not k:
        raise ConfigError("Thiếu key máy (tạo ở dashboard Fleet: trang Máy → Thêm máy)")
    if any(c.isspace() for c in k):
        raise ConfigError("Key máy không được có khoảng trắng — dán lại đúng key dashboard hiện")
    if len(k) < MIN_KEY_LEN:
        raise ConfigError(f"Key máy quá ngắn ({len(k)} ký tự, cần ≥ {MIN_KEY_LEN}) — dán lại đủ key dashboard hiện")
    return k


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise ConfigError(f"Thiếu cấu hình ({path}) — chạy ClaudeStation --setup để nhập URL Fleet + key máy") from e
    except OSError as e:
        raise ConfigError(f"Không đọc được cấu hình {path}: {e}") from e
    try:
        raw = json.loads(text)
    except ValueError as e:
        raise ConfigError(f"Cấu hình {path} hỏng (không phải JSON) — chạy ClaudeStation --setup") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"Cấu hình {path} sai khuôn — chạy ClaudeStation --setup")
    return Config(validate_fleet_url(raw.get("fleetUrl")), validate_key(raw.get("machineKey")))


def save_config(path: Path, cfg: Config) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fleetUrl": cfg.fleet_url, "machineKey": cfg.machine_key}, ensure_ascii=False,
                              indent=2), encoding="utf-8")
    os.replace(tmp, path)


def setup_interactive(path: Path, *, ask: Callable[[str], str] = input,
                      ask_secret: Callable[[str], str] = input,
                      say: Callable[[str], None] = print) -> Config:
    """Hỏi URL Fleet + key máy trong console (hỏi lại tới khi hợp lệ), lưu vào `path`. Ctrl+Z/EOF → ConfigError."""
    say("── Cài đặt Trạm kiểm Claude ──")
    say("Tạo máy trên dashboard Fleet (trang Máy → Thêm máy) rồi dán URL Fleet và key máy vào đây.")
    try:
        while True:
            try:
                url = validate_fleet_url(ask("URL Fleet (vd https://fleet.congty.vn): "))
                break
            except ConfigError as e:
                say(f"✗ {e.message}")
        while True:
            try:
                # 08/12: ô ẩn (getpass) không nhận Ctrl+V trong console Windows → key "sai" dù dán đúng; hiện chữ
                key = validate_key(ask_secret("Key máy (dán bằng chuột phải hoặc Ctrl+V, rồi Enter): "))
                break
            except ConfigError as e:
                say(f"✗ {e.message}")
    except (EOFError, KeyboardInterrupt) as e:
        raise ConfigError("Đã huỷ nhập cấu hình") from e
    cfg = Config(url, key)
    save_config(path, cfg)
    say(f"Đã lưu cấu hình: {path} (key {mask_key(key)})")
    return cfg


# ── log (không lộ key) ─────────────────────────────────────────────────────────────────────────────────────────────
class RedactFilter(logging.Filter):
    """Thay mọi chuỗi bí mật (key máy) trong dòng log bằng ***abcd — kể cả khi thư viện in nó trong lỗi."""

    def __init__(self) -> None:
        super().__init__()
        self.secrets: set[str] = set()

    def redact(self, text: str) -> str:
        for s in self.secrets:
            if s:
                text = text.replace(s, mask_key(s))
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            msg = record.getMessage()
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            red = self.redact(msg)
            if red != msg:
                record.msg, record.args = red, None
            if record.exc_text:
                record.exc_text = self.redact(record.exc_text)
        return True


REDACT = RedactFilter()


def setup_logging(path: Path, secret: str | None = None) -> logging.Handler:
    """Log file xoay vòng 1 MB × 3, gắn bộ lọc che key. Trả handler (test gỡ ra được)."""
    if secret:
        REDACT.secrets.add(secret)
    path.parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    h.addFilter(REDACT)
    root = logging.getLogger()
    root.addHandler(h)
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return h


# ── một bản chạy duy nhất ──────────────────────────────────────────────────────────────────────────────────────────
class SingleInstance:
    """Khoá file (Windows: msvcrt, nơi khác: fcntl). Bản thứ hai → AlreadyRunning kèm câu dễ hiểu."""

    def __init__(self, path: Path):
        self.path = path
        self._fh: TextIO | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            fh.close()
            raise AlreadyRunning(f"Trạm kiểm Claude đang chạy ở một cửa sổ khác (khoá {self.path}) — "
                                 "dùng cửa sổ đó hoặc tắt nó trước") from e
        self._fh = fh

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            fh.close()


# ── trạm ───────────────────────────────────────────────────────────────────────────────────────────────────────────
CheckFn = Callable[[str], Awaitable[dict[str, Any]]]
StatusFn = Callable[[], dict[str, Any]]


def ws_url(fleet_url: str) -> str:
    u = fleet_url.rstrip("/")
    if u.startswith("https://"):
        return "wss://" + u[len("https://"):] + "/ws/machine"
    if u.startswith("http://"):
        return "ws://" + u[len("http://"):] + "/ws/machine"
    raise ConfigError(f"URL Fleet không hợp lệ: {fleet_url!r}")


def _pct(w: Any) -> str:
    p = w.get("percent") if isinstance(w, dict) else None
    return f"{p:g}%" if isinstance(p, (int, float)) else "—"


def _close_code(e: BaseException) -> tuple[int | None, str]:
    rcvd = getattr(e, "rcvd", None)
    return (getattr(rcvd, "code", None), getattr(rcvd, "reason", "") or "") if rcvd is not None else (None, "")


class Station:
    def __init__(self, cfg: Config, *, check: CheckFn | None = None, api_status: StatusFn | None = None,
                 say: Callable[[str], None] = print, host: str | None = None):
        self.cfg = cfg
        self._check = check or claude_usage.check
        self._api_status = api_status or claude_usage.profile_api_status
        self._print = say
        self.host = host or platform.node() or "PC"
        self.lock = asyncio.Lock()            # mỗi trạm kiểm tuần tự (một API hồ sơ / một trình duyệt)
        self.last_error: str | None = None
        self.connected = False
        self.machine_name: str | None = None
        REDACT.secrets.add(cfg.machine_key)

    # ---------- console ----------
    def say(self, text: str) -> None:
        text = REDACT.redact(text)
        self._print(f"[{time.strftime('%H:%M:%S')}] {text}")
        log.info(text)

    # ---------- message ----------
    def hello(self) -> dict[str, Any]:
        return {"type": "hello", "v": 1, "appVersion": f"{APP_NAME} {VERSION}", "host": self.host,
                "os": f"{platform.system()} {platform.release()}", "machineUid": f"claude-station-{self.host}"}

    async def profile_api(self) -> dict[str, Any]:
        """API hồ sơ TaoThaoCloud (lời gọi chặn ≤ 2 s, cache 60 s trong claude_usage) — chạy trong thread."""
        return await asyncio.to_thread(self._api_status)

    @staticmethod
    def disk_free_gb() -> dict[str, float]:
        anchor = Path.home().anchor or "/"
        label = anchor.rstrip(":\\/") or "/"
        return {label: round(shutil.disk_usage(anchor).free / 2**30, 1)}

    async def heartbeat(self) -> dict[str, Any]:
        return {"type": "heartbeat", "ts": int(time.time()), "status": {
            "activeJobs": {"count": 0, "items": []}, "diskFreeGb": self.disk_free_gb(), "threads": {},
            "lastError": self.last_error, "profileApi": await self.profile_api(), "role": ROLE}}

    def api_line(self, pa: dict[str, Any]) -> str:
        if pa.get("ok"):
            try:
                port = urlsplit(claude_usage.api_base_url()).port
            except claude_usage.ClaudeUsageError:
                port = None
            return f"TaoThaoCloud cổng {port} ✓" if port else "TaoThaoCloud ✓"
        return f"TaoThaoCloud ✗ ({pa.get('error') or 'API hồ sơ tắt'})"

    # ---------- lệnh ----------
    async def handle(self, msg: dict[str, Any],
                     progress: Callable[[str], Awaitable[None]] | None = None) -> dict[str, Any]:
        """Message `command` → message `result`. Lỗi luôn thành ok:false kèm code + câu tiếng Việt (không nuốt)."""
        cid = msg.get("commandId")
        name = msg.get("name")
        args = msg.get("args") if isinstance(msg.get("args"), dict) else {}

        def fail(code: str, message: str) -> dict[str, Any]:
            return {"type": "result", "commandId": cid, "ok": False, "error": {"code": code, "message": message}}

        if name == "status":
            return {"type": "result", "commandId": cid, "ok": True,
                    "result": {"hello": self.hello(), "heartbeat": await self.heartbeat()}}
        if name != "claude_usage":
            self.say(f"Bỏ lệnh {name!r} — {UNSUPPORTED}")
            return fail("unsupported", f"{UNSUPPORTED} — không làm lệnh {name!r}")
        prof = args.get("profileName")
        if not isinstance(prof, str) or not prof.strip():
            return fail("bad_command", "claude_usage: thiếu profileName")
        prof = prof.strip()
        if self.lock.locked() and progress is not None:
            await progress(f"Chờ lượt kiểm Claude trước xong rồi mới kiểm {prof}")
        async with self.lock:
            if progress is not None:
                await progress(f"Đang kiểm usage Claude của hồ sơ {prof}")
            self.say(f"Kiểm hồ sơ {prof}…")
            try:
                res = await self._check(prof)
            except claude_usage.ClaudeUsageError as e:
                self.last_error = f"claude_usage {prof}: {e.message}"[:4000]
                self.say(f"✗ {prof}: {e.message}")
                return fail("claude_usage_failed", e.message)
            except Exception as e:  # lỗi không lường trước: log kèm traceback, báo Fleet nguyên lý do
                log.exception("[station] kiểm %s hỏng", prof)
                self.last_error = f"claude_usage {prof}: {type(e).__name__}: {e}"[:4000]
                self.say(f"✗ {prof}: lỗi không lường trước {type(e).__name__}: {e}")
                return fail("internal_error", f"{type(e).__name__}: {e}")
        self.last_error = None
        note = f" · {res['closeError']}" if res.get("closeError") else ""
        self.say(f"✓ {prof}: {res.get('state')} · tuần {_pct(res.get('sevenDay'))} · "
                 f"5 giờ {_pct(res.get('fiveHour'))}{note}")
        return {"type": "result", "commandId": cid, "ok": True, "result": res}

    # ---------- kết nối ----------
    def _connect(self) -> Any:
        from websockets.asyncio.client import connect
        return connect(ws_url(self.cfg.fleet_url),
                       additional_headers={"Authorization": f"Bearer {self.cfg.machine_key}"},
                       open_timeout=OPEN_TIMEOUT_S, max_size=16 * 2**20)

    async def _handshake(self, ws: Any) -> dict[str, Any]:
        """hello → welcome. Fleet đóng 4401 → KeyRejected."""
        from websockets.exceptions import ConnectionClosed
        try:
            await ws.send(json.dumps(self.hello()))
            raw = await asyncio.wait_for(ws.recv(), WELCOME_TIMEOUT_S)
        except ConnectionClosed as e:
            code, reason = _close_code(e)
            if code == CLOSE_KEY_REJECTED:
                raise KeyRejected(reason or "key không hợp lệ") from e
            raise
        except TimeoutError as e:
            raise ConnectionError(f"Fleet không gửi welcome trong {WELCOME_TIMEOUT_S:g} s") from e
        welcome = json.loads(raw)
        if not isinstance(welcome, dict) or welcome.get("type") != "welcome":
            raise ConnectionError(f"Fleet trả message đầu không phải welcome: {str(raw)[:200]}")
        return welcome

    async def run_session(self) -> None:
        """Một phiên: nối, bắt tay, heartbeat + trả lệnh tới khi mất kết nối. 4401 → KeyRejected."""
        from websockets.exceptions import ConnectionClosed
        async with self._connect() as ws:
            welcome = await self._handshake(ws)
            self.connected = True
            self.machine_name = str(welcome.get("name") or "")
            hb_sec = float(welcome.get("heartbeatSec") or HEARTBEAT_SEC)
            first = await self.heartbeat()
            await ws.send(json.dumps(first))
            self.say(f"Đã nối Fleet ✓ (máy {self.machine_name!r}) · {self.api_line(first['status']['profileApi'])}")
            cmds: set[asyncio.Task[None]] = set()

            async def beat() -> None:
                while True:
                    await asyncio.sleep(hb_sec)
                    await ws.send(json.dumps(await self.heartbeat()))

            async def run_cmd(msg: dict[str, Any]) -> None:
                async def progress(text: str) -> None:
                    await ws.send(json.dumps({"type": "progress", "commandId": msg.get("commandId"),
                                              "message": text}))
                reply = await self.handle(msg, progress)
                try:
                    await ws.send(json.dumps(reply))
                except ConnectionClosed as e:   # Fleet tự hết deadline lệnh — ghi lại để biết
                    log.warning("[station] không gửi được kết quả lệnh %s: %s", msg.get("commandId"), e)

            async def read() -> None:
                async for raw in ws:
                    msg = json.loads(raw)
                    t = msg.get("type") if isinstance(msg, dict) else None
                    if t == "command":
                        task = asyncio.create_task(run_cmd(msg))
                        cmds.add(task)
                        task.add_done_callback(cmds.discard)
                    elif t == "error":
                        log.warning("[station] Fleet báo lỗi message: %s", msg.get("message"))
                    elif t == "machine_info":
                        self.machine_name = str(msg.get("name") or self.machine_name or "")
                    # assigned_projects / asset_review… là việc của app Tool Story — trạm bỏ qua

            tasks = {asyncio.create_task(beat()), asyncio.create_task(read())}
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    exc = t.exception()
                    if exc is not None:
                        code, reason = _close_code(exc)
                        if code == CLOSE_KEY_REJECTED:
                            raise KeyRejected(reason or "key không hợp lệ") from exc
                        raise exc
                if ws.close_code == CLOSE_KEY_REJECTED:
                    raise KeyRejected(ws.close_reason or "key không hợp lệ")
            finally:
                self.connected = False
                for t in tasks | cmds:
                    t.cancel()
                for t in tasks | cmds:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await t

    async def run_forever(self, stop: asyncio.Event | None = None) -> None:
        """Nối lại với backoff 1→2→5→10→30 s. Key bị Fleet từ chối (4401) → KeyRejected (thôi nối lại)."""
        i = 0
        while stop is None or not stop.is_set():
            started = time.monotonic()
            try:
                await self.run_session()
                reason = "Fleet đóng kết nối"
            except KeyRejected:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as e:  # mất mạng / Fleet tắt / khởi động lại: báo rõ rồi thử lại
                reason = f"{type(e).__name__}: {e}"
            if stop is not None and stop.is_set():
                return
            if time.monotonic() - started > 60:
                i = 0
            wait = BACKOFF[min(i, len(BACKOFF) - 1)]
            self.say(f"Mất kết nối Fleet ({reason}) — nối lại sau {wait} s")
            log.warning("[station] mất kết nối Fleet: %s", reason)
            await asyncio.sleep(wait)
            i += 1

    async def selftest(self) -> bool:
        """Fleet nối được? key đúng? TaoThaoCloud thấy cổng? In từng dòng; True = tất cả ổn."""
        ok = True
        try:
            async with self._connect() as ws:
                self._print(f"✓ Fleet nối được ({self.cfg.fleet_url})")
                try:
                    welcome = await self._handshake(ws)
                    await ws.send(json.dumps(await self.heartbeat()))
                    self._print(f"✓ Key máy đúng {mask_key(self.cfg.machine_key)} (máy {welcome.get('name')!r})")
                except KeyRejected as e:
                    ok = False
                    self._print(f"✗ Key máy bị Fleet từ chối: {e} — tạo/lấy lại key trên dashboard rồi chạy --setup")
        except KeyRejected as e:
            ok = False
            self._print(f"✗ Key máy bị Fleet từ chối: {e} — tạo/lấy lại key trên dashboard rồi chạy --setup")
        except Exception as e:
            ok = False
            self._print(REDACT.redact(f"✗ Không nối được Fleet {self.cfg.fleet_url}: {type(e).__name__}: {e}"))
            self._print("? Key máy: chưa kiểm được (chưa nối được Fleet)")
        pa = await self.profile_api()
        self._print(("✓ " if pa.get("ok") else "✗ ") + self.api_line(pa))
        return ok and bool(pa.get("ok"))


# ── chương trình ───────────────────────────────────────────────────────────────────────────────────────────────────
def _utf8_console() -> None:
    for s in (sys.stdout, sys.stderr):
        reconf = getattr(s, "reconfigure", None)
        if reconf is not None:
            with contextlib.suppress(ValueError, OSError):   # stream không đổi được (đã đóng / bị thay) — giữ nguyên
                reconf(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    ap = argparse.ArgumentParser(prog=APP_NAME, description="Trạm kiểm Claude: nối Fleet, kiểm usage tài khoản "
                                                            "Claude qua hồ sơ TaoThaoCloud của máy này.")
    ap.add_argument("--setup", action="store_true", help="nhập lại URL Fleet + key máy")
    ap.add_argument("--selftest", action="store_true", help="kiểm Fleet / key / TaoThaoCloud rồi thoát (mã 0/1)")
    ap.add_argument("--version", action="store_true", help="in phiên bản rồi thoát")
    a = ap.parse_args(argv)
    if a.version:
        print(f"{APP_NAME} {VERSION}")
        return 0
    try:
        path = config_path()
    except ConfigError as e:
        print(f"✗ {e.message}")
        return 1
    if a.selftest:
        try:
            cfg = load_config(path)
        except ConfigError as e:
            print(f"✗ {e.message}")
            return 1
        return 0 if asyncio.run(Station(cfg).selftest()) else 1

    lock = SingleInstance(lock_path())
    try:
        lock.acquire()
    except AlreadyRunning as e:
        print(f"✗ {e}")
        return 1
    handler: logging.Handler | None = None
    try:
        handler = setup_logging(log_path())
        try:
            cfg = setup_interactive(path) if a.setup or not path.exists() else load_config(path)
        except ConfigError as e:
            log.error("[station] cấu hình: %s", e.message)
            print(f"✗ {e.message}")
            return 1
        REDACT.secrets.add(cfg.machine_key)
        st = Station(cfg)
        st.say(f"{APP_NAME} {VERSION} — nối {cfg.fleet_url} (key {mask_key(cfg.machine_key)}); "
               f"log: {log_path()}; Ctrl+C để dừng")
        try:
            asyncio.run(st.run_forever())
        except KeyRejected as e:
            st.say(f"✗ Fleet từ chối key máy: {e} — tạo/lấy lại key trên dashboard rồi chạy ClaudeStation --setup")
            log.error("[station] key bị từ chối: %s", e)
            return 1
        except KeyboardInterrupt:
            st.say("Đã dừng Trạm kiểm Claude")
        return 0
    finally:
        lock.release()
        if handler is not None:
            handler.close()


if __name__ == "__main__":
    sys.exit(main())
