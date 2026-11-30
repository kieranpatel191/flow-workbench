# 任务单：节奏、预算、批准的逻辑与持久化（涉及积分，要严谨）

## 目标
在 `backend/src/studio/` 下新建两个文件，实现工作台「提交前两道闸」：节奏控制、预算/批准。纯逻辑，不联网、不调 gflow。

## 只改这些文件
- 新建 `backend/src/studio/policy.py`
- 新建 `backend/src/studio/policy_store.py`
- 新建 `backend/tests/test_policy.py`
不要改 `models.py`、`pyproject.toml`，不要动 `vendor/`、`design/`。不装依赖（只用标准库 + 已有的 pytest）。

## 背景数据（来自上游 gflow-cli 的实测，写进代码注释）
- 约 10 分钟内 14 次提交 → 被 Flow 拦截（403）。冷却约 30 分钟后，每次间隔 45–120 秒提交全部通过。
- 被拒后绝不自动连续重试。

## 接口（照这个写，名字和字段不要改）
```python
# policy.py
from dataclasses import dataclass, field
from typing import Literal, Callable

Tier = Literal["safe", "std", "fast"]
Plan = Literal["pro", "ultra", "ultra20"]
Source = Literal["app", "mcp", "term"]   # 与 studio.models.Source 一致

MAX_PER_10MIN_CEILING = 13          # 实测 14 次被拦，任何档位都不能超过 13
WINDOW_S = 600
MONTHLY_CREDITS = {"pro": 1000, "ultra": 10000, "ultra20": 25000}

@dataclass
class PaceTier:
    name: str
    min_gap_s: int          # 两次提交最少间隔，5–180
    max_per_10min: int      # 1–13，超出范围在 set_* 时抛 ValueError

DEFAULT_TIERS = {"safe": PaceTier("稳妥", 45, 6), "std": PaceTier("标准", 20, 10), "fast": PaceTier("快", 8, 12)}

@dataclass
class PaceSettings:
    tier: Tier = "std"
    tiers: dict[str, PaceTier] = (默认复制 DEFAULT_TIERS)
    cooldown_min: int = 30                  # 10–120
    cooldown_mode: Literal["queue", "downgrade"] = "queue"   # queue：冷却期内只排队不提交；downgrade：自动切到 safe 继续
    double_on_repeat: bool = True           # 同一自然日（本地时区）第二次及以后被拒，冷却时长翻倍

@dataclass
class BudgetSettings:
    plan: Plan = "ultra"
    daily_cap: int = 330                    # 默认 = round(月额度/30, 到 10)
    over_daily: Literal["approve", "block"] = "approve"
    approve_over: int = 30                  # 单次超过多少点要批准
    apply_to_app: bool = False              # 工作台自己的操作是否也受 approve_over 约束
    warn_terminal: bool = True
    monthly_cap: int = 10000
    agent_spend_allowed: bool = True

@dataclass(frozen=True)
class PaceDecision:
    ok: bool
    wait_s: int              # ok 为 True 时是 0；否则是最早可提交还要等多少秒（向上取整）
    reason: str              # 中文，一句话，给界面直接显示
    cooling: bool            # 是否处于冷却

@dataclass(frozen=True)
class SpendDecision:
    action: Literal["allow", "approve", "block", "warn"]   # warn 只用于 term
    reasons: tuple[str, ...]  # 中文，可能多条（例如同时超单次门槛和每日上限）

class Policy:
    def __init__(self, store: "PolicyStore", clock: Callable[[], float] = time.time, tz: datetime.tzinfo | None = None): ...
    # 设置
    def pace(self) -> PaceSettings; def set_pace(self, s: PaceSettings) -> None
    def budget(self) -> BudgetSettings; def set_budget(self, s: BudgetSettings) -> None
    def set_plan(self, plan: Plan) -> None   # 同时把 monthly_cap 设为月额度、daily_cap 设为 round(月额度/30/10)*10
    # 节奏
    def check_pace(self, source: Source) -> PaceDecision
    def record_submission(self, source: Source, task_id: str) -> None
    def record_rejection(self) -> None       # Flow 拒绝提交时调用
    def end_cooldown(self) -> None           # 用户手动结束冷却
    def heat(self) -> int                    # 最近 600 秒内的提交次数（所有入口）
    # 预算
    def check_spend(self, source: Source, credits: int | None) -> SpendDecision
    def record_spend(self, source: Source, task_id: str, credits: int) -> None
    def today_spent(self) -> int; def month_spent(self) -> int
    def suggestion(self) -> dict             # {"tier":…, "cooldown_min":…, "reason": 中文}
```
```python
# policy_store.py
class PolicyStore:
    def __init__(self, path: pathlib.Path): ...   # SQLite，WAL；不存在就建表；可传 ":memory:"
    # 表：settings(key TEXT PRIMARY KEY, json TEXT)
    #     submissions(id INTEGER PK, source, task_id, at REAL)
    #     rejections(id INTEGER PK, at REAL)
    #     cooldown(id=1, until REAL)       # 单行
    #     ledger(id INTEGER PK, source, task_id, credits INTEGER, at REAL)
    # 方法自己设计，Policy 只通过它读写；所有写操作在事务里
```

## 规则（逐条写测试）
节奏 `check_pace(source)`：
1. `source == "term"`：永远 ok（终端拦不住），wait_s=0，但 reason 里在热度 ≥ 当前档 max 时提示「快到上限」。
2. 冷却中（now < cooldown.until）且 cooldown_mode == "queue"：不 ok，wait_s = 剩余秒数，cooling=True。
3. 距最后一次提交 < min_gap_s：不 ok，wait_s = 差值向上取整。
4. 最近 600 秒内提交次数 ≥ max_per_10min：不 ok，wait_s = 窗口内第 (n - max + 1) 早的那次提交 + 600 - now。
5. 2、3、4 同时成立取最大的 wait_s；reason 说明主要原因。
`record_rejection()`：记录一次被拒。queue 模式：设冷却到 now + cooldown_min*60，若 double_on_repeat 且本地同一天之前已有被拒记录，则时长翻倍；downgrade 模式：不设冷却，把 tier 改为 "safe" 并保存。
预算 `check_spend(source, credits)`：
1. credits 为 None（报价未知）：mcp → approve；app → approve；term → warn。
2. credits == 0：allow（生图不扣积分）。
3. source == "mcp" 且 not agent_spend_allowed：block。
4. today_spent + credits > daily_cap：over_daily == "block" → block；否则 approve。term → warn。
5. credits > approve_over：mcp → approve；app 且 apply_to_app → approve；term → warn。
6. month_spent + credits > monthly_cap：approve（term → warn）；达到 monthly_cap 的 80% 时在 reasons 里加一条提醒但不改变 action。
7. 多条同时成立：block > approve > warn > allow；reasons 收齐所有命中的规则。
时间：日、月边界按构造时传入的 tz（默认本地时区）的 0 点与每月 1 日 0 点。测试里注入 clock 和 tz，不要 sleep。

## 完成标准
- `cd backend && uv run pytest tests/test_policy.py -q` 全绿，用例至少覆盖：每条规则的边界（等于、差 1 秒、差 1 点）、600 秒窗口滑动、13 次上限校验、同日第二次被拒翻倍 / 跨日不翻倍、downgrade 模式、本地午夜和月初切换、PolicyStore 重新打开后数据仍在（用临时文件）。
- 代码里不出现 print；中文 reason 简短直白。
- 交回时列出：实现了哪些规则、哪些地方你做了取舍。
