"""提交前的两道闸：节奏控制、预算与批准。纯逻辑，不联网、不调 gflow。

依据（上游 gflow-cli 的 docs/ACCOUNT_SAFETY.md 实测）：
- 约 10 分钟内 14 次提交 → 被 Flow 拦截（403）；
- 冷却约 30 分钟后，每次间隔 45–120 秒提交，全部通过；
- 被拒后绝不自动连续重试：越重试，账号越危险。
所以：任何档位 10 分钟最多 13 次；被拒一次就冷却。
"""

from __future__ import annotations

import dataclasses
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from typing import Any, Callable, Literal

from studio.policy_store import PolicyStore

Tier = Literal["safe", "std", "fast"]
Plan = Literal["pro", "ultra", "ultra20"]
Source = Literal["app", "mcp", "term"]

MAX_PER_10MIN_CEILING = 13
WINDOW_S = 600
MONTHLY_CREDITS: dict[str, int] = {"pro": 1000, "ultra": 10000, "ultra20": 25000}
MONTH_WARN_RATIO = 0.8


@dataclass
class PaceTier:
    name: str
    min_gap_s: int
    max_per_10min: int


DEFAULT_TIERS: dict[str, PaceTier] = {
    "safe": PaceTier("稳妥", 45, 6),
    "std": PaceTier("标准", 20, 10),
    "fast": PaceTier("快", 8, 12),
}


def _default_tiers() -> dict[str, PaceTier]:
    return {k: dataclasses.replace(v) for k, v in DEFAULT_TIERS.items()}


@dataclass
class PaceSettings:
    tier: Tier = "std"
    tiers: dict[str, PaceTier] = field(default_factory=_default_tiers)
    cooldown_min: int = 30
    cooldown_mode: Literal["queue", "downgrade"] = "queue"
    double_on_repeat: bool = True


def daily_default(plan: str) -> int:
    return int(round(MONTHLY_CREDITS[plan] / 30 / 10)) * 10


@dataclass
class BudgetSettings:
    plan: Plan = "ultra"
    daily_cap: int = 330
    over_daily: Literal["approve", "block"] = "approve"
    approve_over: int = 30
    apply_to_app: bool = False
    warn_terminal: bool = True
    monthly_cap: int = 10000
    agent_spend_allowed: bool = True


@dataclass(frozen=True)
class PaceDecision:
    ok: bool
    wait_s: int
    reason: str
    cooling: bool


@dataclass(frozen=True)
class SpendDecision:
    action: Literal["allow", "approve", "block", "warn"]
    reasons: tuple[str, ...]


_RANK = {"allow": 0, "warn": 1, "approve": 2, "block": 3}


def _validate_tier(t: PaceTier) -> None:
    if not 5 <= t.min_gap_s <= 180:
        raise ValueError(f"「{t.name}」的最少间隔要在 5 到 180 秒之间")
    if not 1 <= t.max_per_10min <= MAX_PER_10MIN_CEILING:
        raise ValueError(f"「{t.name}」10 分钟最多 1 到 {MAX_PER_10MIN_CEILING} 次（实测约 14 次会被拦）")


class Policy:
    def __init__(self, store: PolicyStore, clock: Callable[[], float] = time.time, tz: tzinfo | None = None) -> None:
        self.store = store
        self.clock = clock
        self.tz = tz

    # ---------- 时间 ----------
    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.tz) if self.tz else datetime.fromtimestamp(ts).astimezone()

    def _day_bounds(self, ts: float) -> tuple[float, float]:
        d = self._local(ts).replace(hour=0, minute=0, second=0, microsecond=0)
        nxt = (d + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return d.timestamp(), nxt.timestamp()

    def _month_bounds(self, ts: float) -> tuple[float, float]:
        d = self._local(ts).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        nxt = (d.replace(year=d.year + 1, month=1) if d.month == 12 else d.replace(month=d.month + 1))
        return d.timestamp(), nxt.timestamp()

    # ---------- 设置 ----------
    def pace(self) -> PaceSettings:
        raw = self.store.get_setting("pace")
        if not raw:
            return PaceSettings()
        tiers = {k: PaceTier(**v) for k, v in raw.get("tiers", {}).items()} or _default_tiers()
        return PaceSettings(**{**raw, "tiers": tiers})

    def set_pace(self, s: PaceSettings) -> None:
        if s.tier not in s.tiers:
            raise ValueError(f"没有「{s.tier}」这一档")
        for t in s.tiers.values():
            _validate_tier(t)
        if not 10 <= s.cooldown_min <= 120:
            raise ValueError("冷却时长要在 10 到 120 分钟之间")
        self.store.set_setting("pace", dataclasses.asdict(s))

    def budget(self) -> BudgetSettings:
        raw = self.store.get_setting("budget")
        return BudgetSettings(**raw) if raw else BudgetSettings()

    def set_budget(self, s: BudgetSettings) -> None:
        if s.plan not in MONTHLY_CREDITS:
            raise ValueError(f"未知的会员档位：{s.plan}")
        for name, v in (("每日上限", s.daily_cap), ("批准门槛", s.approve_over), ("每月预算", s.monthly_cap)):
            if v < 0:
                raise ValueError(f"{name}不能是负数")
        self.store.set_setting("budget", dataclasses.asdict(s))

    def set_plan(self, plan: Plan) -> None:
        if plan not in MONTHLY_CREDITS:
            raise ValueError(f"未知的会员档位：{plan}")
        b = self.budget()
        self.set_budget(dataclasses.replace(b, plan=plan, monthly_cap=MONTHLY_CREDITS[plan], daily_cap=daily_default(plan)))

    # ---------- 节奏 ----------
    def _recent(self, now: float) -> list[float]:
        return self.store.submission_times(now - WINDOW_S, now)

    def heat(self) -> int:
        return len(self._recent(self.clock()))

    def check_pace(self, source: Source) -> PaceDecision:
        now = self.clock()
        s = self.pace()
        tier = s.tiers[s.tier]
        recent = self._recent(now)
        if source == "term":
            near = len(recent) >= tier.max_per_10min
            return PaceDecision(True, 0, f"近 10 分钟已提交 {len(recent)} 次，快到上限了" if near else "", False)

        waits: list[tuple[float, str]] = []
        cooling = False
        until = self.store.get_cooldown()
        if until > now and s.cooldown_mode == "queue":
            cooling = True
            waits.append((until - now, "冷却中：Flow 刚拒绝过一次提交"))
        if recent:
            gap_left = recent[-1] + tier.min_gap_s - now
            if gap_left > 0:
                waits.append((gap_left, f"距上一次提交不到 {tier.min_gap_s} 秒"))
        if len(recent) >= tier.max_per_10min:
            oldest_that_must_expire = recent[len(recent) - tier.max_per_10min]
            waits.append((oldest_that_must_expire + WINDOW_S - now, f"10 分钟内已提交 {len(recent)} 次，上限 {tier.max_per_10min} 次"))
        if not waits:
            return PaceDecision(True, 0, "", False)
        secs, reason = max(waits, key=lambda w: w[0])
        wait_s = max(1, math.ceil(secs - 1e-9))
        return PaceDecision(False, wait_s, f"{reason}，还要等 {wait_s} 秒", cooling)

    def record_submission(self, source: Source, task_id: str) -> None:
        self.store.add_submission(source, task_id, self.clock())

    def record_rejection(self) -> None:
        now = self.clock()
        s = self.pace()
        day_start, _ = self._day_bounds(now)
        earlier_today = self.store.rejection_times(since=day_start, until=now)
        self.store.add_rejection(now)
        if s.cooldown_mode == "downgrade":
            if s.tier != "safe":
                self.set_pace(dataclasses.replace(s, tier="safe"))
            return
        minutes = s.cooldown_min * (2 if s.double_on_repeat and earlier_today else 1)
        self.store.set_cooldown(max(self.store.get_cooldown(), now + minutes * 60))

    def end_cooldown(self) -> None:
        self.store.set_cooldown(0.0)

    def cooldown_left(self) -> int:
        return max(0, math.ceil(self.store.get_cooldown() - self.clock()))

    # ---------- 预算 ----------
    def today_spent(self) -> int:
        a, b = self._day_bounds(self.clock())
        return self.store.ledger_sum(a, b)

    def month_spent(self) -> int:
        a, b = self._month_bounds(self.clock())
        return self.store.ledger_sum(a, b)

    def record_spend(self, source: Source, task_id: str, credits: int) -> None:
        if credits < 0:
            raise ValueError("花费不能是负数")
        self.store.add_ledger(source, task_id, credits, self.clock())

    def check_spend(self, source: Source, credits: int | None, committed: int = 0) -> SpendDecision:
        """committed：已批准或已提交、但还没记账的点数（在途），算进每日与每月额度。"""
        b = self.budget()
        hits: list[tuple[str, str]] = []
        # 终端拦不住：命中任何规则都只提醒；关闭终端提醒时直接放行
        soft = "warn" if (source != "term" or b.warn_terminal) else "allow"

        def need(action: str, reason: str) -> None:
            hits.append((soft if source == "term" else action, reason))

        if credits is None:
            need("approve", "这次的花费还不知道（没有报价）")
            return _decide(hits)
        if credits == 0:
            return SpendDecision("allow", ())
        if source == "mcp" and not b.agent_spend_allowed:
            hits.append(("block", "已关闭「允许 Agent 花积分」"))
        today = self.today_spent() + committed
        if today + credits > b.daily_cap:
            held = f"（含进行中的 {committed} 点）" if committed else ""
            need(b.over_daily, f"今天已花 {today} 点{held}，这次 {credits} 点会超过每日上限 {b.daily_cap} 点")
        if credits > b.approve_over and (source == "mcp" or (source == "app" and b.apply_to_app) or source == "term"):
            need("approve", f"单次 {credits} 点，超过批准门槛 {b.approve_over} 点")
        month = self.month_spent() + committed
        if month + credits > b.monthly_cap:
            need("approve", f"本月已花 {month} 点，这次会超过每月预算 {b.monthly_cap} 点")
        elif month + credits >= MONTH_WARN_RATIO * b.monthly_cap:
            hits.append(("allow", f"本月预算已用到 {int((month + credits) * 100 / b.monthly_cap)}%"))
        return _decide(hits)

    def suggestion(self) -> dict[str, Any]:
        now = self.clock()
        day_start, _ = self._day_bounds(now)
        rej_today = len(self.store.rejection_times(since=day_start, until=now + 1))
        if rej_today:
            return {"tier": "safe", "cooldown_min": 60,
                    "reason": f"今天 Flow 已经拒绝过 {rej_today} 次。建议切到「稳妥」，冷却 60 分钟"}
        heat = len(self._recent(now))
        if heat >= DEFAULT_TIERS["std"].max_per_10min:
            return {"tier": "safe", "cooldown_min": 30, "reason": f"近 10 分钟已提交 {heat} 次，建议先切到「稳妥」"}
        return {"tier": "std", "cooldown_min": 30, "reason": "没有被拒记录，保持「标准」即可；批量出片前切到「稳妥」"}


def _decide(hits: list[tuple[str, str]]) -> SpendDecision:
    if not hits:
        return SpendDecision("allow", ())
    action = max((a for a, _ in hits), key=lambda a: _RANK[a])
    return SpendDecision(action, tuple(r for _, r in hits))  # type: ignore[arg-type]
