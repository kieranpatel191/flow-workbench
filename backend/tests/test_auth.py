"""Google 登录：状态解析、一键登录的子进程流程、接口与事件。全程用假的 gflow，不碰真实账号。"""

from __future__ import annotations

import asyncio
import sys
import textwrap

import pytest
from fastapi.testclient import TestClient

from studio import auth as auth_mod
from studio.auth import Auth, parse_status

FAKE_GFLOW = textwrap.dedent('''
    import os, sys, pathlib
    state = pathlib.Path(os.environ["FAKE_STATE"])
    args = sys.argv[1:]
    if args[:2] == ["auth", "status"]:
        import time; time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
        s = state.read_text() if state.exists() else "none"
        if s == "ok":
            print("  exists: True"); print("Flow session verified as someone@example.com."); sys.exit(0)
        if s == "expired":
            print("Session rejected by Flow. Run gflow auth login --profile default to refresh the session."); sys.exit(1)
        if s == "offline":
            print("Probe failed. Check network connectivity and retry; re-login is only needed if the session is actually dead."); sys.exit(1)
        print("No profiles found. Run gflow auth login."); sys.exit(2)
    if args[:2] == ["auth", "login"]:
        assert args[2:] == ["--browser", "auto"], args
        if os.environ.get("FAKE_LOGIN") == "fail":
            print("Login window closed before sign-in finished."); sys.exit(1)
        state.write_text("ok"); print("Logged in."); sys.exit(0)
    sys.exit(3)
''')


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "fake_gflow.py"
    script.write_text(FAKE_GFLOW, encoding="utf-8")
    st = tmp_path / "state"
    monkeypatch.setenv("FAKE_STATE", str(st))
    monkeypatch.setattr(auth_mod, "chrome_installed", lambda: True)
    return [sys.executable, str(script)], st


def test_parse_status_cases():
    assert parse_status(0, "Flow session verified as a@b.com.\n") == {"state": "ok", "email": "a@b.com", "detail": ""}
    assert parse_status(0, "Flow session verified.\n")["email"] is None
    assert parse_status(2, "No profiles")["state"] == "none"
    assert parse_status(1, "Profile 'x' has no session. Run …")["state"] == "none"
    assert parse_status(1, "boom. Check network connectivity and retry")["state"] == "unknown"
    r = parse_status(1, "\x1b[33mSession expired.\x1b[0m Run gflow auth login\n")
    assert r["state"] == "expired" and "\x1b" not in r["detail"]


@pytest.mark.parametrize("st,want", [("ok", "ok"), ("expired", "expired"), ("offline", "unknown"), (None, "none")])
async def test_check_states(fake, st, want):
    cmd, f = fake
    if st:
        f.write_text(st)
    a = Auth(cmd=cmd)
    got = await a.check()
    assert got["state"] == want
    if want == "ok":
        assert got["email"] == "someone@example.com"


async def test_status_is_cached_only_when_ok(fake):
    cmd, f = fake
    f.write_text("ok")
    a = Auth(cmd=cmd)
    assert (await a.status())["state"] == "ok"
    f.write_text("expired")
    assert (await a.status())["state"] == "ok"            # 有效的登录缓存 10 分钟
    assert (await a.status(refresh=True))["state"] == "expired"
    f.write_text("ok")
    assert (await a.status())["state"] == "ok"            # 失效的不缓存，下次就重查


async def test_login_flow_notifies(fake):
    cmd, f = fake
    seen: list[dict] = []
    a = Auth(cmd=cmd, on_change=seen.append)
    await a.check()
    assert seen[-1]["state"] == "none"
    snap = await a.login()
    assert snap["login_running"] is True
    await asyncio.wait_for(a._login_task, 20)
    assert seen[-1]["state"] == "ok" and seen[-1]["login_running"] is False and seen[-1]["login_error"] == ""


def test_parse_login_error_cases():
    from studio.auth import NO_CHROME, parse_login_error

    playwright = ("Launching internal Chromium...\n{\"event\": \"chrome_missing\"}\n"
                  "Unexpected error during login: BrowserType.launch_persistent_context: Executable doesn't exist at C:\\x\\chrome.exe\n"
                  "\u2554\u2550\u2550\u2557\n\u2551 playwright install \u2551\n\u255a\u2550\u2550\u255d\n")
    assert parse_login_error(1, playwright) == NO_CHROME
    assert "\u2550" not in parse_login_error(1, "Unexpected error: boom\n\u255a\u2550\u2550\u255d\n")
    assert parse_login_error(1, "Unexpected error: boom\n\u255a\u2550\u2550\u255d\n") == "Unexpected error: boom"
    assert parse_login_error(3, "") == "登录没有完成（退出码 3）"


async def test_login_without_chrome_does_not_spawn(fake, monkeypatch):
    cmd, f = fake
    monkeypatch.setattr(auth_mod, "chrome_installed", lambda: False)
    seen: list[dict] = []
    a = Auth(cmd=cmd, on_change=seen.append)
    snap = await a.login()
    assert snap["login_running"] is False and "Google Chrome" in snap["login_error"] and snap["chrome"] is False
    assert a._login is None and not f.exists()       # 没有启动 gflow，也没有产生登录
    assert seen and "Google Chrome" in seen[-1]["login_error"]


async def test_login_failure_keeps_reason(fake, monkeypatch):
    cmd, _ = fake
    monkeypatch.setenv("FAKE_LOGIN", "fail")
    a = Auth(cmd=cmd)
    await a.login()
    await asyncio.wait_for(a._login_task, 20)
    s = a.snapshot()
    assert s["state"] == "none" and s["login_error"] == "登录窗口在完成前被关掉了"


def test_routes_and_state(fake, monkeypatch):
    from studio.api import Studio, create_app
    from studio.policy import Policy
    from studio.policy_store import PolicyStore
    from tests.test_api import FakeEngine, FakeReader

    cmd, f = fake
    s = Studio(engine=FakeEngine(), policy=Policy(PolicyStore(":memory:")), reader=FakeReader(),  # type: ignore[arg-type]
               auth=Auth(cmd=cmd), start_engine=False)
    events: list[str] = []
    orig = s.emit
    monkeypatch.setattr(s, "emit", lambda t, *a, **k: (events.append(t), orig(t, *a, **k)))
    with TestClient(create_app(s)) as c:
        assert c.get("/api/auth").json()["state"] == "none"
        assert c.get("/api/state").json()["auth"]["state"] == "none"
        r = c.post("/api/auth/login")
        assert r.status_code == 200
        for _ in range(100):
            if c.get("/api/state").json()["auth"]["state"] == "ok":
                break
            import time; time.sleep(0.1)
        assert c.get("/api/state").json()["auth"]["state"] == "ok"
        assert "auth.status" in events
        # 跨站页面不能替你发起登录
        assert c.post("/api/auth/login", headers={"Origin": "https://evil.example"}).status_code == 403


def test_ui_scripts_revalidate(tmp_path, monkeypatch):
    """升级后界面脚本不能被 WebView 缓存住：/app/ 下的文件都要求每次核对。"""
    from studio.api import Studio, create_app
    from studio.policy import Policy
    from studio.policy_store import PolicyStore
    from tests.test_api import FakeEngine, FakeReader

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<p>hi</p>", encoding="utf-8")
    (ui / "live.js").write_text("1", encoding="utf-8")
    monkeypatch.setenv("FLOW_STUDIO_APP_DIR", str(ui))
    s = Studio(engine=FakeEngine(), policy=Policy(PolicyStore(":memory:")), reader=FakeReader(), start_engine=False)  # type: ignore[arg-type]
    with TestClient(create_app(s)) as c:
        r = c.get("/app/live.js")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and r.headers.get("etag")
        assert c.get("/").headers["cache-control"] == "no-store"


class CountingQuoter:
    def __init__(self) -> None:
        self.calls = 0

    async def balance(self, refresh: bool = False) -> dict:
        self.calls += 1
        return {"credits": 123, "at": "t", "source": "gflow"}


def _studio(cmd, quoter):
    from studio.api import Studio
    from studio.policy import Policy
    from studio.policy_store import PolicyStore
    from tests.test_api import FakeEngine, FakeReader

    return Studio(engine=FakeEngine(), policy=Policy(PolicyStore(":memory:")), reader=FakeReader(),  # type: ignore[arg-type]
                  quoter=quoter, auth=Auth(cmd=cmd), start_engine=False)  # type: ignore[arg-type]


@pytest.mark.parametrize("st", [None, "expired"])
async def test_credits_skip_gflow_when_not_logged_in(fake, st):
    """没登录时读余额不调用 gflow（否则 gflow 会白白去启动浏览器），直接返回 auth-required。"""
    cmd, f = fake
    if st:
        f.write_text(st)
    q = CountingQuoter()
    s = _studio(cmd, q)
    await s.auth.check()
    r = await s.credits(refresh=True)
    assert r["credits"] is None and r["error"]["type"] == "auth-required" and q.calls == 0


async def test_credits_read_when_logged_in(fake):
    cmd, f = fake
    f.write_text("ok")
    q = CountingQuoter()
    s = _studio(cmd, q)
    await s.auth.check()
    assert (await s.credits())["credits"] == 123 and q.calls == 1


async def test_credits_wait_for_running_check(fake, monkeypatch):
    """启动时登录检查还没出结果：读余额要等它，而不是抢先去调 gflow。"""
    cmd, _ = fake
    monkeypatch.setenv("FAKE_DELAY", "0.6")
    q = CountingQuoter()
    s = _studio(cmd, q)
    check = asyncio.create_task(s.auth.check())
    await asyncio.sleep(0.15)
    assert s.auth.state == "checking"
    r = await s.credits()
    await check
    assert r["error"]["type"] == "auth-required" and q.calls == 0


@pytest.mark.parametrize("st,warmed", [("ok", 1), (None, 0), ("expired", 0)])
async def test_startup_warms_balance_only_when_logged_in(fake, st, warmed):
    cmd, f = fake
    if st:
        f.write_text(st)
    q = CountingQuoter()
    s = _studio(cmd, q)
    await s._check_then_warm()
    assert q.calls == warmed


def test_credits_route_when_not_logged_in(fake):
    cmd, _ = fake
    q = CountingQuoter()
    s = _studio(cmd, q)
    with TestClient(create_app_for(s)) as c:
        c.get("/api/auth?refresh=true")
        r = c.get("/api/credits?refresh=true").json()
        assert r["error"]["type"] == "auth-required" and q.calls == 0


def create_app_for(s):
    from studio.api import create_app

    return create_app(s)


async def test_status_check_runs_headless(tmp_path):
    """查登录状态时，gflow 带无窗口模式，不在屏幕上弹出浏览器。"""
    script = tmp_path / "env_gflow.py"
    script.write_text("import os; print('Flow session verified as a@b.com.' if os.environ.get('GFLOW_CLI_BROWSER_VISIBILITY') == 'headless' else 'visible')", encoding="utf-8")
    a = Auth(cmd=[sys.executable, str(script)])
    assert (await a.check())["state"] == "ok"
