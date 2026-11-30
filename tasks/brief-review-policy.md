# 只读审查：节奏、预算、批准（涉及积分）

请审 `backend/src/studio/policy.py`、`backend/src/studio/policy_store.py`，以及它们在 `backend/src/studio/api.py` 里的用法（`Studio._run_job`、`Studio._on_stage`）。规则说明见 `tasks/brief-policy.md`。

只找两类问题，每条写清「怎么发生的」（具体输入或时序 → 错误结果）：
1. 必须修：会多花积分、绕过每日上限或批准、Agent 在关闭开关后仍能花积分、冷却被绕过、记账算错（重复记账、漏记、跨日跨月算错）。
2. 建议：其他。
不要泛泛而谈，没有就写「没有」。最多 10 条。不要改文件。
