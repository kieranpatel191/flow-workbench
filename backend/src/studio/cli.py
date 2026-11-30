"""studio 命令行。

  studio serve [--port 8780]   启动工作台后端（会拉起 gflow serve）
  studio watch                  在终端里实时看所有入口的任务（只读 gflow 数据库，不需要后端在跑）
  studio mcp                    给 AI Agent 用的 MCP 服务（stdio），生成照样经过工作台的预算、批准与节奏
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime

STAGE_ZH = {"queued": "排队", "preparing": "准备", "submitted": "已提交", "generating": "生成中",
            "done": "完成", "failed": "失败", "cancelled": "已取消", "unknown": "结果不明"}
SRC_ZH = {"app": "工作台", "mcp": "MCP", "term": "终端"}


def _serve(port: int) -> None:
    import uvicorn

    from studio.api import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")


async def _watch(interval: float) -> None:
    from studio.api import gflow_db_path
    from studio.watch import GflowDbReader, Watcher

    reader = GflowDbReader(gflow_db_path())
    w = Watcher(reader, interval_s=interval)
    print(f"正在看 {gflow_db_path()}（Ctrl-C 退出）", flush=True)
    try:
        async for ev in w.events():
            t = next((x for x in w.latest() if x.id == ev.task_id), None)
            src = SRC_ZH.get(t.source, "?") if t else "?"
            label = f"{t.kind} {(t.prompt_preview or '')[:24]}" if t else ""
            if ev.type == "task.stage":
                msg = f"{STAGE_ZH.get(ev.data.get('from'), ev.data.get('from'))} → {STAGE_ZH.get(ev.data.get('to'), ev.data.get('to'))}"
            elif ev.type == "task.created":
                msg = f"新任务 · {STAGE_ZH.get(t.stage, t.stage) if t else ''}"
            else:
                msg = ev.type
            hhmmss = datetime.fromisoformat(ev.at.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
            print(f"{hhmmss}  {src:<4} {ev.task_id or '':<14.14} {label:<32.32} {msg}", flush=True)
    finally:
        reader.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="studio", description="Flow 工作台后端")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="启动工作台后端")
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8780)))
    w = sub.add_parser("watch", help="实时看所有入口的任务")
    w.add_argument("--interval", type=float, default=0.5)
    sub.add_parser("mcp", help="给 AI Agent 用的 MCP 服务（stdio）")
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        _serve(a.port)
    elif a.cmd == "mcp":
        from studio.agent_mcp import run

        run()
    elif a.cmd == "watch":
        try:
            asyncio.run(_watch(a.interval))
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
