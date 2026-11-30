"""引擎冒烟测试：不登录、不扣点。

用法：GFLOW_CLI_HOME=$(mktemp -d) uv run python scripts/smoke_engine.py
"""

import asyncio

from studio.engine import Engine


async def main() -> None:
    e = Engine()
    print("版本", await e.version())
    caps = await e.capabilities()
    print("能力字段", list(caps)[:10] if isinstance(caps, dict) else type(caps).__name__)
    ms = await e.models()
    print("模型", str(ms)[:400])
    await e.start()
    try:
        tools = await e.list_tools()
        print("MCP 工具", len(tools), tools[:6])
        for name in ("gflow_list_models", "gflow_auth_status"):
            r = await e.call(name)
            print(name, "ok" if r.ok else "error", str(r.data if r.data is not None else r.text)[:240])
    finally:
        await e.stop()


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 120))
