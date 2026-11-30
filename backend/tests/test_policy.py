"""节奏、预算、批准规则的边界测试。时钟和时区都注入，不 sleep。"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest

from studio.policy import (
    MAX_PER_10MIN_CEILING,
    BudgetSettings,
    PaceSettings,
    PaceTier,
    Policy,
)
from studio.policy_store import PolicyStore

TZ = timezone(timedelta(hours=8))  # 固定时区，避免跟随运行机器


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def tick(self, s: float) -> None:
        self.t += s


def at(y: int, mo: int, d: int, h: int = 12, mi: int = 0, s: float = 0) -> float:
    return datetime(y, mo, d, h, mi, tzinfo=TZ).timestamp() + s


@pytest.fixture
def clk() -> Clock:
    return Clock(at(2026, 11, 30, 12))


@pytest.fixture
def pol(clk: Clock) -> Policy:
    return Policy(PolicyStore(":memory:"), clock=clk, tz=TZ)


def submit(pol: Policy, clk: Clock, n: int, gap: float) -> None:
    for i in range(n):
        pol.record_submission("app", f"t{i}")
        clk.tick(gap)


# ---------------- 节奏 ----------------
def test_first_submission_ok(pol: Policy) -> None:
    d = pol.check_pace("app")
    assert d.ok and d.wait_s == 0 and not d.cooling


def test_min_gap_boundary(pol: Policy, clk: Clock) -> None:
    pol.record_submission("app", "a")
    clk.tick(19)
    d = pol.check_pace("app")
    assert not d.ok and d.wait_s == 1 and "20 秒" in d.reason
    clk.tick(0.5)
    assert pol.check_pace("app").wait_s == 1  # 向上取整
    clk.tick(0.5)  # 正好 20 秒
    assert pol.check_pace("app").ok


def test_window_cap_and_sliding(pol: Policy, clk: Clock) -> None:
    submit(pol, clk, 10, 30)          # std：10 次，间隔 30 秒（大于 20 秒）
    # 第 1 次在 t0，现在是 t0+300；窗口内 10 次 → 要等第 1 次过期：t0+600
    d = pol.check_pace("app")
    assert not d.ok and d.wait_s == 300 and "10 次" in d.reason
    clk.tick(299)
    assert not pol.check_pace("app").ok
    clk.tick(1)                        # 正好 600 秒：第 1 次滑出窗口（窗口是 (now-600, now]）
    assert pol.check_pace("app").ok
    assert pol.heat() == 9


def test_term_never_blocked_but_warns_near_cap(pol: Policy, clk: Clock) -> None:
    submit(pol, clk, 10, 1)
    d = pol.check_pace("term")
    assert d.ok and d.wait_s == 0 and "快到上限" in d.reason


def test_tier_validation_ceiling(pol: Policy) -> None:
    s = PaceSettings()
    s.tiers["fast"] = PaceTier("快", 8, MAX_PER_10MIN_CEILING + 1)
    with pytest.raises(ValueError, match="14"):
        pol.set_pace(s)
    s.tiers["fast"] = PaceTier("快", 8, MAX_PER_10MIN_CEILING)
    pol.set_pace(s)
    s.tiers["fast"] = PaceTier("快", 4, 12)
    with pytest.raises(ValueError):
        pol.set_pace(s)


def test_rejection_cooldown_queue_mode(pol: Policy, clk: Clock) -> None:
    pol.record_rejection()
    d = pol.check_pace("app")
    assert not d.ok and d.cooling and d.wait_s == 30 * 60
    clk.tick(30 * 60 - 1)
    assert pol.check_pace("app").cooling
    clk.tick(1)
    assert pol.check_pace("app").ok


def test_second_rejection_same_day_doubles(pol: Policy, clk: Clock) -> None:
    pol.record_rejection()
    clk.tick(31 * 60)
    pol.record_rejection()
    assert pol.check_pace("app").wait_s == 60 * 60


def test_rejection_next_day_does_not_double(pol: Policy, clk: Clock) -> None:
    clk.t = at(2026, 11, 30, 23, 50)
    pol.record_rejection()
    clk.t = at(2026, 12, 1, 0, 30)    # 本地已是第二天
    pol.record_rejection()
    assert pol.check_pace("app").wait_s == 30 * 60


def test_no_doubling_when_disabled(pol: Policy, clk: Clock) -> None:
    pol.set_pace(dataclasses.replace(pol.pace(), double_on_repeat=False))
    pol.record_rejection()
    clk.tick(40 * 60)
    pol.record_rejection()
    assert pol.check_pace("app").wait_s == 30 * 60


def test_downgrade_mode_switches_to_safe_without_cooldown(pol: Policy) -> None:
    pol.set_pace(dataclasses.replace(pol.pace(), cooldown_mode="downgrade"))
    pol.record_rejection()
    assert pol.pace().tier == "safe"
    assert pol.check_pace("app").ok and pol.cooldown_left() == 0


def test_end_cooldown(pol: Policy) -> None:
    pol.record_rejection()
    pol.end_cooldown()
    assert pol.check_pace("app").ok


def test_wait_takes_max_of_reasons(pol: Policy, clk: Clock) -> None:
    pol.record_submission("app", "a")
    pol.record_rejection()
    d = pol.check_pace("app")
    assert d.wait_s == 30 * 60 and d.cooling


# ---------------- 预算 ----------------
def test_zero_credits_always_allowed(pol: Policy) -> None:
    pol.set_budget(BudgetSettings(agent_spend_allowed=False, daily_cap=0))
    assert pol.check_spend("mcp", 0).action == "allow"


def test_unknown_credits(pol: Policy) -> None:
    assert pol.check_spend("mcp", None).action == "approve"
    assert pol.check_spend("app", None).action == "approve"
    assert pol.check_spend("term", None).action == "warn"


def test_agent_gate_blocks_mcp_only(pol: Policy) -> None:
    pol.set_budget(BudgetSettings(agent_spend_allowed=False))
    assert pol.check_spend("mcp", 5).action == "block"
    assert pol.check_spend("app", 5).action == "allow"


def test_daily_cap_boundary(pol: Policy) -> None:
    pol.set_budget(BudgetSettings(daily_cap=100))
    pol.record_spend("app", "x", 90)
    assert pol.check_spend("app", 10).action == "allow"     # 正好 100
    d = pol.check_spend("app", 11)
    assert d.action == "approve" and "每日上限 100" in d.reasons[0]
    pol.set_budget(BudgetSettings(daily_cap=100, over_daily="block"))
    assert pol.check_spend("app", 11).action == "block"
    assert pol.check_spend("term", 11).action == "warn"


def test_approve_threshold_by_source(pol: Policy) -> None:
    assert pol.check_spend("mcp", 30).action == "allow"     # 正好等于门槛
    assert pol.check_spend("mcp", 31).action == "approve"
    assert pol.check_spend("app", 31).action == "allow"     # 默认不约束自己
    pol.set_budget(BudgetSettings(apply_to_app=True))
    assert pol.check_spend("app", 31).action == "approve"
    assert pol.check_spend("term", 31).action == "warn"


def test_terminal_warning_can_be_disabled(pol: Policy) -> None:
    pol.set_budget(BudgetSettings(warn_terminal=False))
    assert pol.check_spend("term", 999).action == "allow"


def test_block_wins_and_reasons_collected(pol: Policy) -> None:
    pol.set_budget(BudgetSettings(agent_spend_allowed=False, daily_cap=10))
    d = pol.check_spend("mcp", 50)
    assert d.action == "block" and len(d.reasons) >= 3


def test_today_resets_at_local_midnight(pol: Policy, clk: Clock) -> None:
    clk.t = at(2026, 11, 30, 23, 59)
    pol.record_spend("app", "a", 100)
    assert pol.today_spent() == 100
    clk.t = at(2026, 12, 1, 0, 0)
    assert pol.today_spent() == 0
    assert pol.month_spent() == 0                            # 也跨了月
    clk.t = at(2026, 11, 30, 23, 59, 59)
    assert pol.month_spent() == 100


def test_month_warning_and_cap(pol: Policy) -> None:
    pol.set_budget(BudgetSettings(monthly_cap=1000, daily_cap=10000))
    pol.record_spend("app", "a", 790)
    d = pol.check_spend("app", 10)
    assert d.action == "allow" and any("80%" in r for r in d.reasons)
    d = pol.check_spend("app", 211)
    assert d.action == "approve" and any("每月预算" in r for r in d.reasons)


def test_set_plan_updates_caps(pol: Policy) -> None:
    pol.set_plan("pro")
    b = pol.budget()
    assert (b.monthly_cap, b.daily_cap) == (1000, 30)
    pol.set_plan("ultra20")
    assert pol.budget().daily_cap == 830
    with pytest.raises(ValueError):
        pol.set_plan("free")  # type: ignore[arg-type]


def test_negative_spend_rejected(pol: Policy) -> None:
    with pytest.raises(ValueError):
        pol.record_spend("app", "a", -1)


def test_store_persists_across_reopen(tmp_path, clk: Clock) -> None:
    path = tmp_path / "studio.db"
    p1 = Policy(PolicyStore(path), clock=clk, tz=TZ)
    p1.set_budget(BudgetSettings(daily_cap=77))
    p1.record_spend("app", "a", 5)
    p1.record_submission("app", "a")
    p1.record_rejection()
    p1.store.close()
    p2 = Policy(PolicyStore(path), clock=clk, tz=TZ)
    assert p2.budget().daily_cap == 77
    assert p2.today_spent() == 5 and p2.heat() == 1 and p2.check_pace("app").cooling


def test_suggestion(pol: Policy) -> None:
    assert pol.suggestion()["tier"] == "std"
    pol.record_rejection()
    s = pol.suggestion()
    assert s["tier"] == "safe" and s["cooldown_min"] == 60
