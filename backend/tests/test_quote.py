"""零扣点核价与余额查询测试：全部注入假子进程与假时钟，不联网、不扣点。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import structlog

from studio.quote import Quoter


class Clock:
    def __init__(self, t: float = 1_764_500_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def tick(self, s: float) -> None:
        self.t += s


def _cap_exceeded_json(quoted: int | None, charged: Any = "no") -> str:
    err: dict[str, Any] = {
        "type": "https://gflow-cli.dev/errors/credit-cap-exceeded",
        "title": "Credit cap exceeded",
        "detail": f"Flow quoted {quoted} credits, exceeding the maximum of 0.",
        "quoted": quoted,
        "max_credits": 0,
    }
    if charged is not None:
        err["charged"] = charged
    return json.dumps({"status": "fail", "error": err})


def _assert_zero_credit_cap(cmd: tuple[str, ...]) -> None:
    """硬性不变量：核价命令里 --max-credits 永远唯一且为 0，且绝不含 --no-max-credits。"""
    assert cmd.count("--max-credits") == 1
    idx = cmd.index("--max-credits")
    assert cmd[idx + 1] == "0"
    assert "--no-max-credits" not in cmd
    assert "--json" in cmd


async def test_image_quote_returns_free_without_subprocess() -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 0, "{}", ""

    q = Quoter(run=fake_run)
    res = await q.quote("image", {"prompt": "a red apple", "model": "narwhal"})
    assert res == {"credits": 0, "source": "free"}
    assert calls == []


async def test_t2v_mapping_and_quoted_parsing() -> None:
    calls: list[tuple[str, ...]] = []
    clk = Clock()

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 45, _cap_exceeded_json(quoted=4, charged="no"), ""

    q = Quoter(run=fake_run, clock=clk)
    res = await q.quote(
        "video",
        {
            "mode": "t2v",
            "prompt": "sunset over sea",
            "model": "omni-1.2-flash",
            "duration": 4,
            "resolution": "360p",
            "aspect": "16:9",
            "count": 2,
        },
    )

    assert res["credits"] == 4
    assert res["source"] == "flow"
    assert res["at"].endswith("Z")
    assert len(calls) == 1
    cmd = calls[0]
    _assert_zero_credit_cap(cmd)
    assert cmd[1:4] == ("video", "t2v", "sunset over sea")
    assert cmd[4:] == (
        "--model", "omni-1.2-flash",
        "--duration", "4",
        "--resolution", "360p",
        "--aspect", "16:9",
        "--count", "2",
        "--max-credits", "0",
        "--json",
    )


async def test_i2v_mapping_and_mcp_model_alias_normalization() -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 45, _cap_exceeded_json(quoted=10, charged="no"), ""

    q = Quoter(run=fake_run)
    res = await q.quote(
        "video",
        {
            "mode": "i2v",
            "prompt": "slow pan",
            "model": "veo_3_1_lite",
            "initial_frame": "/tmp/start.png",
            "end_frame": "/tmp/end.png",
            "aspect": "9:16",
        },
    )

    assert res["credits"] == 10 and res["source"] == "flow"
    cmd = calls[0]
    _assert_zero_credit_cap(cmd)
    assert cmd[1:4] == ("video", "i2v", "slow pan")
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == "veo-lite"
    assert "--initial-frame" in cmd and cmd[cmd.index("--initial-frame") + 1] == "/tmp/start.png"
    assert "--end-frame" in cmd and cmd[cmd.index("--end-frame") + 1] == "/tmp/end.png"
    assert "--aspect" in cmd and cmd[cmd.index("--aspect") + 1] == "9:16"


async def test_r2v_mapping_with_multiple_refs() -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 45, _cap_exceeded_json(quoted=16, charged="no"), ""

    q = Quoter(run=fake_run)
    res = await q.quote(
        "video",
        {
            "mode": "r2v",
            "prompt": "knight walks forward",
            "model": "omni_1_2_flash",
            "reference_images": ["/tmp/r1.png", "/tmp/r2.png", "/tmp/r3.png"],
        },
    )

    assert res["credits"] == 16 and res["source"] == "flow"
    cmd = calls[0]
    _assert_zero_credit_cap(cmd)
    assert cmd[1:4] == ("video", "r2v", "knight walks forward")
    assert cmd[cmd.index("--model") + 1] == "omni-1.2-flash"
    refs = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--ref"]
    assert refs == ["/tmp/r1.png", "/tmp/r2.png", "/tmp/r3.png"]


async def test_max_credits_is_always_zero_even_if_caller_passes_nonzero() -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 45, _cap_exceeded_json(quoted=6, charged="no"), ""

    q = Quoter(run=fake_run)
    with structlog.testing.capture_logs() as logs:
        res = await q.quote(
            "video",
            {
                "prompt": "a cat",
                "model": "omni-1.2-flash",
                "max_credits": 999,
                "no_max_credits": True,
                "extra_unused": "ignored",
            },
        )

    assert res["credits"] == 6
    cmd = calls[0]
    _assert_zero_credit_cap(cmd)
    assert "999" not in cmd
    assert any(
        ev.get("event") == "quote.unknown_args"
        and set(ev.get("keys", [])) == {"extra_unused", "max_credits", "no_max_credits"}
        for ev in logs
    )


async def test_dash_prefixed_prompt_is_separated_with_double_dash() -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 45, _cap_exceeded_json(quoted=4, charged="no"), ""

    q = Quoter(run=fake_run)
    res = await q.quote("video", {"prompt": "--camera dolly zoom", "model": "omni-1.2-flash"})
    assert res["credits"] == 4
    cmd = calls[0]
    _assert_zero_credit_cap(cmd)
    assert cmd[-2:] == ("--", "--camera dolly zoom")


async def test_quote_cache_hit_and_expiry_with_injected_clock() -> None:
    clk = Clock()
    quotes = iter([8, 12])
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 45, _cap_exceeded_json(quoted=next(quotes), charged="no"), ""

    q = Quoter(run=fake_run, ttl_s=600, clock=clk)
    first = await q.quote("video", {"prompt": "river", "model": "omni-1.2-flash", "duration": 4})
    assert first["credits"] == 8 and first["source"] == "flow"
    assert len(calls) == 1

    # 同参数（键顺序不同）、未过期 → 命中缓存
    clk.tick(599)
    second = await q.quote("video", {"duration": 4, "model": "omni-1.2-flash", "prompt": "river"})
    assert second == {"credits": 8, "source": "cache", "at": first["at"]}
    assert len(calls) == 1

    # 刚好过期 → 重新核价
    clk.tick(1)
    third = await q.quote("video", {"prompt": "river", "model": "omni-1.2-flash", "duration": 4})
    assert third["credits"] == 12 and third["source"] == "flow"
    assert len(calls) == 2


async def test_exit_code_zero_reports_error_logs_and_does_not_cache() -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 0, json.dumps({"status": "ok", "media_id": "m-accidental"}), ""

    q = Quoter(run=fake_run)
    with structlog.testing.capture_logs() as logs:
        res = await q.quote("video", {"prompt": "danger", "model": "omni-1.2-flash"})

    assert res["credits"] is None
    assert res["source"] == "error"
    assert "charged" in res and res["charged"] is None
    assert any(ev.get("log_level") == "error" and ev.get("event") == "quote.unexpected_submit" for ev in logs)
    # 绝不缓存错误结果
    await q.quote("video", {"prompt": "danger", "model": "omni-1.2-flash"})
    assert len(calls) == 2


@pytest.mark.parametrize("charged_val", ["yes", "maybe", None])
async def test_charged_not_no_reports_error_with_original_charged(charged_val: Any) -> None:
    async def fake_run(*args: str) -> tuple[int, str, str]:
        return 45, _cap_exceeded_json(quoted=4, charged=charged_val), ""

    q = Quoter(run=fake_run)
    with structlog.testing.capture_logs() as logs:
        res = await q.quote("video", {"prompt": "check", "model": "omni-1.2-flash"})

    assert res["credits"] is None
    assert res["source"] == "error"
    assert res["charged"] == charged_val
    assert any(ev.get("log_level") == "error" for ev in logs)


async def test_non_45_exit_and_missing_quoted_return_error() -> None:
    async def run_bad_res(*args: str) -> tuple[int, str, str]:
        return 11, json.dumps({
            "status": "fail",
            "error": {
                "type": "https://gflow-cli.dev/errors/unsupported-option",
                "detail": "resolution not offered",
                "charged": "no",
            },
        }), ""

    q1 = Quoter(run=run_bad_res)
    res1 = await q1.quote("video", {"prompt": "x", "resolution": "720p"})
    assert res1["credits"] is None and res1["source"] == "error"
    assert res1["error"]["type"].endswith("unsupported-option")
    assert "resolution" in res1["error"]["detail"]

    async def run_missing_quoted(*args: str) -> tuple[int, str, str]:
        return 45, _cap_exceeded_json(quoted=None, charged="no"), ""

    q2 = Quoter(run=run_missing_quoted)
    res2 = await q2.quote("video", {"prompt": "x"})
    assert res2["credits"] is None and res2["source"] == "error"

    # 非法 mode 不调子进程
    called = False

    async def should_not_run(*args: str) -> tuple[int, str, str]:
        nonlocal called
        called = True
        return 45, "", ""

    q3 = Quoter(run=should_not_run)
    res3 = await q3.quote("video", {"mode": "extend", "prompt": "x"})
    assert res3["credits"] is None and res3["source"] == "error" and not called


async def test_balance_cache_refresh_expiry_and_error() -> None:
    clk = Clock()
    balances = iter([25050, 25040, 25030])
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        return 0, json.dumps({"status": "ok", "credits": next(balances)}), ""

    q = Quoter(run=fake_run, clock=clk)
    r1 = await q.balance()
    assert r1["credits"] == 25050 and r1["source"] == "flow" and r1["at"].endswith("Z")
    assert calls[0][1:] == ("credits", "user", "--json")

    clk.tick(599)
    r2 = await q.balance()
    assert r2 == {"credits": 25050, "source": "cache", "at": r1["at"]}
    assert len(calls) == 1

    # refresh=True 跳过缓存
    r3 = await q.balance(refresh=True)
    assert r3["credits"] == 25040 and r3["source"] == "flow"
    assert len(calls) == 2

    # 10 分钟后过期
    clk.tick(600)
    r4 = await q.balance()
    assert r4["credits"] == 25030 and r4["source"] == "flow"
    assert len(calls) == 3

    async def fail_run(*args: str) -> tuple[int, str, str]:
        return 10, json.dumps({"status": "fail", "error": {"type": "auth-expired", "detail": "expired"}}), ""

    q_err = Quoter(run=fail_run, clock=clk)
    r_err = await q_err.balance()
    assert r_err["credits"] is None and r_err["source"] == "error" and r_err["at"].endswith("Z")


async def test_balance_concurrent_reads_share_one_call() -> None:
    """几个页面同时要余额：只调用一次 gflow（同时调用会抢同一个浏览器档案，报 ProfileLockedError）。"""
    calls: list[tuple[str, ...]] = []
    gate = asyncio.Event()

    async def slow_run(*args: str) -> tuple[int, str, str]:
        calls.append(args)
        await gate.wait()
        return 0, json.dumps({"status": "ok", "credits": 100}), ""

    q = Quoter(run=slow_run)
    tasks = [asyncio.create_task(q.balance(refresh=i == 0)) for i in range(4)]
    await asyncio.sleep(0.05)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert len(calls) == 1 and all(r["credits"] == 100 for r in results)
    # 读完以后再要：走缓存，不再调用
    assert (await q.balance())["source"] == "cache" and len(calls) == 1


async def test_balance_uses_headless_browser_by_default(monkeypatch) -> None:
    """默认读余额时，gflow 子进程带 GFLOW_CLI_BROWSER_VISIBILITY=headless（不在屏幕上弹出 Flow 页面）。"""
    import studio.quote as quote_mod

    seen: dict[str, str] = {}

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return json.dumps({"status": "ok", "credits": 7}).encode(), b""

    async def fake_exec(*args, env=None, **kw):
        seen.update(env or {})
        return FakeProc()

    monkeypatch.setattr(quote_mod.asyncio, "create_subprocess_exec", fake_exec)
    r = await Quoter().balance()
    assert r["credits"] == 7 and seen.get("GFLOW_CLI_BROWSER_VISIBILITY") == "headless"
