"""工作台后端的共享类型。各模块只通过这些类型交流。

改这个文件要先和总管确认：policy、watch、engine、api 都依赖它。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

# 任务来自哪个入口
Source = Literal["app", "mcp", "term"]

# 统一的任务阶段（映射规则见 docs/spec-phase1.md）
Stage = Literal[
    "queued",      # 已排队，未开始
    "preparing",   # 已开始，尚未提交给 Flow（占用账号、启动浏览器、核价都在这里）
    "submitted",   # 已经提交（可能已扣点，无法取消）
    "generating",  # Flow 已接单，正在生成
    "done",        # 完成
    "failed",      # 失败（提交前失败不扣点；是否扣点看 may_have_spent）
    "cancelled",   # 提交前取消，未扣点
    "unknown",     # 结果不明，可能已扣点（indeterminate / abandoned）
]

TERMINAL_STAGES: frozenset[str] = frozenset({"done", "failed", "cancelled", "unknown"})


@dataclass(frozen=True)
class TaskView:
    """一个任务在某一刻的样子。由 watch 从 gflow.db 读出来。"""

    id: str                         # 队列任务用 task_id；终端任务用 "op:" + operations.id
    source: Source
    kind: str                       # t2v / i2v / r2v / t2i / i2i / extend / upscale / …
    stage: Stage
    raw_status: str                 # gflow 原始状态（queue.status 或 operations.status）
    created_at: str                 # ISO 8601
    updated_at: str
    profile: str = "default"
    model: str | None = None
    prompt_preview: str | None = None   # 最多 80 字；gflow 可能已脱敏，可能为空
    may_have_spent: bool | None = None  # 来自检查点；None 表示不知道
    media_ids: tuple[str, ...] = ()
    error: dict[str, Any] | None = None  # 只放类型与说明，不放凭据


EventType = Literal[
    "task.created",
    "task.stage",       # 阶段变化
    "task.updated",     # 阶段没变但其他字段变了（如 media_ids）
    "task.removed",     # 从数据库里消失（极少见）
    "pace.wait",        # 节奏控制让任务等待
    "pace.cooldown",    # 进入或结束冷却
    "spend.approval",   # 需要批准
    "spend.blocked",    # 被预算拦下
    "engine.status",    # gflow serve 启停、版本
    # 工作台自己发起的请求（交给 gflow 之前的阶段）
    "job.scheduled",    # 已排定，撤回窗口内
    "job.undone",       # 撤回，未提交
    "job.waiting",      # 等节奏或等批准
    "job.dispatched",   # 已交给 gflow，data 带 task_id
    "job.rejected",     # 被预算拦下或批准被拒
    "job.error",        # 交给 gflow 时出错
]


@dataclass(frozen=True)
class Event:
    type: EventType
    at: str                          # ISO 8601
    task_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
