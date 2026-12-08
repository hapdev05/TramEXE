"""T010: Trạm kiểm Claude — heartbeat (role + profileApi), lệnh claude_usage (check giả, tuần tự), lệnh lạ → unsupported,
cấu hình thiếu/sai → lỗi rõ, key không lộ ra log/console, một bản chạy, 4401 → thôi nối lại. Không mở trình duyệt,
không gọi TaoThaoCloud / Fleet thật (Fleet giả = server websockets local)."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

STATION_PY = Path(__file__).resolve().parents[1] / "station.py"
EMAIL = "user@example.com"
KEY = "K" * 28 + "abcd1234"          # 36 ký tự, đuôi để kiểm che key


def _load():
    spec = importlib.util.spec_from_file_location("claude_station_station", STATION_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["claude_station_station"] = mod
    spec.loader.exec_module(mod)
    return mod


station = _load()
cu = station.claude_usage


def _result(name: str, pct: float = 40.0) -> dict[str, Any]:
    reset = "2026-12-13T03:00:00+00:00"
    return {"profileName": name, "profileId": "p-1", "email": EMAIL, "plan": "Max 20x", "state": "ok",
            "fiveHour": None, "sevenDay": {"percent": pct, "resetsAt": reset},
            "limits": [{"kind": "weekly_all", "label": "Tuần — mọi model", "percent": pct, "resetsAt": reset,
                        "active": True}],
            "breakdown": [{"label": "Fable", "percent": 10.0, "percentOfLimit": 25.0}], "extraUsage": False,
            "checkedAt": "2026-12-08T03:00:00+00:00", "closeError": None}


def make(check=None, api=None, out: list[str] | None = None, url: str = "http://127.0.0.1:9") -> Any:
    async def ok_check(name: str) -> dict[str, Any]:
        return _result(name)
    return station.Station(station.Config(url, KEY), check=check or ok_check,
                           api_status=api or (lambda: {"ok": True, "error": None}),
                           say=(out.append if out is not None else (lambda _t: None)), host="PC-TEST")


@pytest.fixture(autouse=True)
def _appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))


# ── module dùng chung ─────────────────────────────────────────────────────────────────────────────────────────────
def test_claude_usage_loaded_standalone_without_app(tmp_path):
    assert not cu.__package__ and cu._app_setting_url() is None
    assert "app.settings" not in {n for n in sys.modules if sys.modules[n] is cu}
    cfg = tmp_path / "appdata" / "taothao-app-browser" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"localApiPort": 50001}), encoding="utf-8")
    assert cu.api_base_url() == "http://127.0.0.1:50001"
    assert make().api_line({"ok": True, "error": None}) == "TaoThaoCloud cổng 50001 ✓"


# ── heartbeat / lệnh ──────────────────────────────────────────────────────────────────────────────────────────────
def test_heartbeat_has_role_and_profile_api():
    s = make(api=lambda: {"ok": False, "error": "Máy này chưa cài / chưa mở TaoThaoCloud"})
    hb = asyncio.run(s.heartbeat())
    assert hb["type"] == "heartbeat" and isinstance(hb["ts"], int)
    st = hb["status"]
    assert st["role"] == "claude_station"
    assert st["profileApi"] == {"ok": False, "error": "Máy này chưa cài / chưa mở TaoThaoCloud"}
    assert st["activeJobs"] == {"count": 0, "items": []} and st["threads"] == {} and st["lastError"] is None
    assert st["diskFreeGb"] and all(isinstance(v, float) for v in st["diskFreeGb"].values())
    assert s.hello()["appVersion"] == f"ClaudeStation {station.VERSION}"


def test_claude_usage_calls_check_and_returns_contract():
    calls: list[str] = []
    progress: list[str] = []

    async def check(name: str) -> dict[str, Any]:
        calls.append(name)
        return _result(name)

    async def prog(t: str) -> None:
        progress.append(t)

    out: list[str] = []
    s = make(check=check, out=out)
    rep = asyncio.run(s.handle({"type": "command", "commandId": "c1", "name": "claude_usage",
                                "args": {"profileName": f"  {EMAIL} "}}, prog))
    assert calls == [EMAIL]
    assert rep == {"type": "result", "commandId": "c1", "ok": True, "result": _result(EMAIL)}
    assert set(rep["result"]) == {"profileName", "profileId", "email", "plan", "state", "fiveHour", "sevenDay",
                                  "limits", "breakdown", "extraUsage", "checkedAt", "closeError"}
    assert progress == [f"Đang kiểm usage Claude của hồ sơ {EMAIL}"]
    assert any(f"✓ {EMAIL}: ok · tuần 40% · 5 giờ —" in o for o in out)


def test_claude_usage_runs_one_at_a_time():
    active = 0
    peak = 0

    async def check(name: str) -> dict[str, Any]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return _result(name)

    s = make(check=check)

    async def both():
        return await asyncio.gather(*(s.handle({"commandId": f"c{i}", "name": "claude_usage",
                                                "args": {"profileName": f"p{i}"}}) for i in range(3)))

    reps = asyncio.run(both())
    assert peak == 1 and all(r["ok"] for r in reps)


def test_claude_usage_error_is_reported():
    async def check(name: str) -> dict[str, Any]:
        raise cu.ClaudeUsageError(f"Không thấy hồ sơ tên {name!r} trong TaoThaoCloud")

    s = make(check=check)
    rep = asyncio.run(s.handle({"commandId": "c2", "name": "claude_usage", "args": {"profileName": "x"}}))
    assert rep["ok"] is False and rep["error"]["code"] == "claude_usage_failed"
    assert rep["error"]["message"] == "Không thấy hồ sơ tên 'x' trong TaoThaoCloud"
    assert "Không thấy hồ sơ" in asyncio.run(s.heartbeat())["status"]["lastError"]

    async def boom(name: str) -> dict[str, Any]:
        raise RuntimeError("hỏng bất ngờ")
    rep = asyncio.run(make(check=boom).handle({"commandId": "c3", "name": "claude_usage",
                                               "args": {"profileName": "x"}}))
    assert rep["error"] == {"code": "internal_error", "message": "RuntimeError: hỏng bất ngờ"}


def test_unknown_command_unsupported_and_bad_args():
    s = make()
    rep = asyncio.run(s.handle({"commandId": "c4", "name": "run_series_autorun", "args": {"seriesId": "s"}}))
    assert rep["ok"] is False and rep["error"]["code"] == "unsupported"
    assert rep["error"]["message"].startswith("Trạm kiểm Claude chỉ kiểm usage Claude")
    for args in ({}, {"profileName": "  "}, {"profileName": 5}):
        rep = asyncio.run(s.handle({"commandId": "c5", "name": "claude_usage", "args": args}))
        assert rep["error"]["code"] == "bad_command"
    rep = asyncio.run(s.handle({"commandId": "c6", "name": "status", "args": {}}))
    assert rep["ok"] and rep["result"]["hello"]["type"] == "hello"
    assert rep["result"]["heartbeat"]["status"]["role"] == "claude_station"


# ── cấu hình ──────────────────────────────────────────────────────────────────────────────────────────────────────
def test_config_missing_or_invalid(tmp_path):
    p = tmp_path / "c.json"
    with pytest.raises(station.ConfigError, match="Thiếu cấu hình"):
        station.load_config(p)
    p.write_text("{hỏng", encoding="utf-8")
    with pytest.raises(station.ConfigError, match="không phải JSON"):
        station.load_config(p)
    for url, key, msg in [("ftp://x", KEY, "URL Fleet không hợp lệ"), ("fleet.vn", KEY, "URL Fleet không hợp lệ"),
                          ("", KEY, "Thiếu URL Fleet"), ("https://f.vn", "ngan", "quá ngắn"),
                          ("https://f.vn", "a b" * 20, "khoảng trắng"), ("https://f.vn", None, "Thiếu key")]:
        p.write_text(json.dumps({"fleetUrl": url, "machineKey": key}), encoding="utf-8")
        with pytest.raises(station.ConfigError, match=msg):
            station.load_config(p)
    station.save_config(p, station.Config("https://f.vn", KEY))
    assert station.load_config(p) == station.Config("https://f.vn", KEY)
    assert station.validate_fleet_url(" https://f.vn/ ") == "https://f.vn"
    assert station.ws_url("https://f.vn") == "wss://f.vn/ws/machine"
    assert station.ws_url("http://127.0.0.1:8080") == "ws://127.0.0.1:8080/ws/machine"


def test_setup_interactive_reasks_and_hides_key(tmp_path):
    answers = iter(["không-phải-url", "https://fleet.example.com/"])
    keys = iter(["ngắn", KEY])
    out: list[str] = []
    p = tmp_path / "ClaudeStation" / "config.json"
    cfg = station.setup_interactive(p, ask=lambda _q: next(answers), ask_secret=lambda _q: next(keys),
                                    say=out.append)
    assert cfg == station.Config("https://fleet.example.com", KEY)
    assert station.load_config(p) == cfg
    assert any("URL Fleet không hợp lệ" in o for o in out) and any("quá ngắn" in o for o in out)
    assert not any(KEY in o for o in out) and any("***1234" in o for o in out)

    def eof(_q: str) -> str:
        raise EOFError
    with pytest.raises(station.ConfigError, match="huỷ"):
        station.setup_interactive(p, ask=eof, say=out.append)


def test_main_version_and_selftest_without_config(capsys):
    assert station.main(["--version"]) == 0
    assert f"ClaudeStation {station.VERSION}" in capsys.readouterr().out
    assert station.main(["--selftest"]) == 1
    assert "Thiếu cấu hình" in capsys.readouterr().out


# ── key không lộ ──────────────────────────────────────────────────────────────────────────────────────────────────
def test_key_never_in_log_or_console(tmp_path):
    out: list[str] = []
    logp = tmp_path / "station.log"
    h = station.setup_logging(logp, KEY)
    try:
        s = make(out=out)
        s.say(f"thử in key {KEY}")
        logging.getLogger("claude_station").warning("lỗi kèm key %s", KEY)
        try:
            raise RuntimeError(f"Bearer {KEY}")
        except RuntimeError:
            logging.getLogger("websockets").error("nối hỏng", exc_info=True)
        h.flush()
    finally:
        logging.getLogger().removeHandler(h)
        h.close()
    text = logp.read_text(encoding="utf-8")
    assert KEY not in text and "***1234" in text and "lỗi kèm key" in text
    assert not any(KEY in o for o in out) and any("***1234" in o for o in out)


# ── một bản chạy ──────────────────────────────────────────────────────────────────────────────────────────────────
def test_single_instance(tmp_path):
    a = station.SingleInstance(tmp_path / "x.lock")
    b = station.SingleInstance(tmp_path / "x.lock")
    a.acquire()
    try:
        with pytest.raises(station.AlreadyRunning, match="đang chạy"):
            b.acquire()
    finally:
        a.release()
    b.acquire()
    b.release()


# ── nối Fleet (server websockets giả, local) ─────────────────────────────────────────────────────────────────────
def _serve(handler):
    from websockets.asyncio.server import serve
    return serve(handler, "127.0.0.1", 0)


def test_session_handshake_heartbeat_and_command():
    got: list[dict] = []

    async def fleet(ws):
        assert ws.request.headers["Authorization"] == f"Bearer {KEY}"
        got.append(json.loads(await ws.recv()))                      # hello
        await ws.send(json.dumps({"type": "welcome", "machineId": "1", "name": "Trạm", "heartbeatSec": 0.05}))
        got.append(json.loads(await ws.recv()))                      # heartbeat đầu
        await ws.send(json.dumps({"type": "assigned_projects", "items": []}))
        await ws.send(json.dumps({"type": "command", "commandId": "c1", "name": "claude_usage",
                                  "args": {"profileName": EMAIL}}))
        while True:
            m = json.loads(await ws.recv())
            got.append(m)
            if m["type"] == "result":
                break
        await ws.close()

    async def run():
        async with _serve(fleet) as srv:
            port = srv.sockets[0].getsockname()[1]
            s = make(url=f"http://127.0.0.1:{port}")
            await asyncio.wait_for(s.run_session(), 10)
            return s

    s = asyncio.run(run())
    assert got[0]["type"] == "hello" and got[0]["appVersion"] == f"ClaudeStation {station.VERSION}"
    assert got[1]["type"] == "heartbeat" and got[1]["status"]["role"] == "claude_station"
    res = [m for m in got if m["type"] == "result"]
    assert res == [{"type": "result", "commandId": "c1", "ok": True, "result": _result(EMAIL)}]
    assert any(m["type"] == "progress" for m in got)
    assert s.machine_name == "Trạm" and s.connected is False


def test_key_rejected_stops_reconnect():
    async def fleet(ws):
        await ws.close(code=4401, reason="token đã thu hồi")

    async def run():
        async with _serve(fleet) as srv:
            port = srv.sockets[0].getsockname()[1]
            await asyncio.wait_for(make(url=f"http://127.0.0.1:{port}").run_forever(), 10)

    with pytest.raises(station.KeyRejected, match="token đã thu hồi"):
        asyncio.run(run())


def test_selftest_reports_each_part():
    async def fleet(ws):
        await ws.recv()
        await ws.send(json.dumps({"type": "welcome", "machineId": "1", "name": "Trạm"}))
        await ws.recv()
        await ws.close()

    async def run(api):
        async with _serve(fleet) as srv:
            port = srv.sockets[0].getsockname()[1]
            out: list[str] = []
            ok = await make(url=f"http://127.0.0.1:{port}", api=api, out=out).selftest()
            return ok, out

    ok, out = asyncio.run(run(lambda: {"ok": True, "error": None}))
    assert ok and any("Fleet nối được" in o for o in out) and any("Key máy đúng ***1234" in o for o in out)
    ok, out = asyncio.run(run(lambda: {"ok": False, "error": "Máy này chưa cài / chưa mở TaoThaoCloud"}))
    assert not ok and any("✗ TaoThaoCloud" in o for o in out)
    assert not any(KEY in o for o in out)
