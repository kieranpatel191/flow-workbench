"""本机 ACP / CLI 智能体清单与探测。

移植自作者本人的 sdown（crates/captae-core/src/acp_gateway.rs，2026-11-30 第一期）：
同一份智能体清单、同样的二进制搜索目录（从访达打开的应用拿不到终端的 PATH，要自己补全）、
同样的「是否已登录」快速判断。这里改写成 Python，并补上 Windows 的 .exe / .cmd 查找。
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

IS_WIN = sys.platform == "win32"


@dataclass
class AgentSpec:
    id: str
    label: str
    bin: str
    protocol: str            # acp-stdio / claude-print / codex-exec / dsh-headless / gemini-print / opencode-run / print
    vision: bool
    note: str
    website: str
    models: list[str] = field(default_factory=lambda: ["default"])


SPECS: list[AgentSpec] = [
    AgentSpec("agy", "Antigravity", "agy", "acp-stdio", True,
              "Antigravity 原生 ACP 协议：流式输出、看图，会话里能带上工作台的工具", "https://antigravity.google"),
    AgentSpec("claude", "Claude Code", "claude", "claude-print", True,
              "Anthropic Claude Code 非交互管道：逐字流式、看图、可接工作台工具",
              "https://docs.anthropic.com/en/docs/claude-code", ["default", "opus", "sonnet", "haiku"]),
    AgentSpec("codex", "Codex", "codex", "codex-exec", True,
              "OpenAI Codex CLI：原生 --image 看图，回答整段返回", "https://github.com/openai/codex"),
    AgentSpec("dsh", "DeepSeek Harness", "dsh", "dsh-headless", False,
              "本机 DeepSeek Harness 无头管道，免配置直接推理", "https://www.deepseek.com"),
    AgentSpec("gemini", "Gemini CLI", "gemini", "gemini-print", True,
              "Google Gemini CLI 非交互管道", "https://github.com/google-gemini/gemini-cli"),
    AgentSpec("kimi", "Kimi Code", "kimi", "acp-stdio", True,
              "Moonshot Kimi CLI 标准 ACP（kimi acp）", "https://kimi.com/code", ["default", "kimi-k2.5"]),
    AgentSpec("qwen", "Qwen Code", "qwen", "print", True,
              "Qwen Code CLI 非交互管道", "https://github.com/QwenLM/qwen-code"),
    AgentSpec("opencode", "OpenCode", "opencode", "opencode-run", True,
              "OpenCode 终端多模型 Agent", "https://opencode.ai"),
    AgentSpec("cursor-agent", "Cursor Agent", "cursor-agent", "print", True,
              "Cursor Agent CLI 非交互管道", "https://cursor.com/cli"),
    AgentSpec("traecli", "Trae CLI", "traecli", "acp-stdio", True,
              "Trae CLI 标准 ACP 服务（traecli acp serve）", "https://www.trae.ai"),
]
SPEC_BY_ID = {s.id: s for s in SPECS}


def home() -> Path:
    return Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or Path.home())


def _sorted_subdirs(parent: Path, prefix: str | None, suffix: str) -> list[Path]:
    try:
        names = sorted((p.name for p in parent.iterdir() if p.is_dir() and (prefix is None or p.name.startswith(prefix))),
                       reverse=True)   # 新版本的 Node 目录优先（node-v22 > node-v20）
    except OSError:
        return []
    return [parent / n / suffix for n in names if (parent / n / suffix).is_dir()]


def extra_bin_dirs(h: Path | None = None) -> list[Path]:
    """终端外启动时补全的搜索目录：Homebrew、~/.local/node-*/bin、nvm、fnm、volta、cargo、bun；Windows 的 npm 全局目录等。"""
    h = h or home()
    out: list[Path] = []
    add = lambda p: out.append(p) if p not in out else None  # noqa: E731
    if not IS_WIN:
        add(Path("/opt/homebrew/bin"))
    for d in _sorted_subdirs(h / ".local", "node-", "bin"):
        add(d)
    for d in _sorted_subdirs(h / ".nvm/versions/node", None, "bin"):
        add(d)
    for d in _sorted_subdirs(h / ".fnm/node-versions", None, "installation/bin"):
        add(d)
    for rel in (".local/bin", ".cargo/bin", ".bun/bin", ".npm-global/bin", ".volta/bin"):
        add(h / rel)
    if IS_WIN:
        appdata, local = os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")
        if appdata:
            add(Path(appdata) / "npm")
        if local:
            add(Path(local) / "Programs")
            add(Path(local) / "Microsoft" / "WinGet" / "Links")
        add(h / "scoop" / "shims")
    else:
        add(Path("/usr/local/bin"))
    return out


def candidate_dirs() -> list[Path]:
    out: list[Path] = []
    for p in os.environ.get("PATH", "").split(os.pathsep) + [str(d) for d in extra_bin_dirs()]:
        if p and Path(p) not in out:
            out.append(Path(p))
    return out


def resolve_bin(name: str, dirs: list[Path] | None = None) -> Path | None:
    name = name.strip()
    if not name:
        return None
    # Windows：npm 还会放一个没扩展名的 sh 脚本（给 Git Bash 用），Windows 起不来，只认 .exe / .cmd / .bat
    has_ext = Path(name).suffix.lower() in (".exe", ".cmd", ".bat")
    exts = ([""] if has_ext else [".exe", ".cmd", ".bat"]) if IS_WIN else [""]
    direct = Path(name)
    if direct.is_absolute() or "/" in name or "\\" in name:
        for e in exts:
            p = Path(str(direct) + e)
            if p.is_file() and (IS_WIN or os.access(p, os.X_OK)):
                return p
        return None
    for d in dirs if dirs is not None else candidate_dirs():
        for e in exts:
            p = d / (name + e)
            if p.is_file() and (IS_WIN or os.access(p, os.X_OK)):
                return p
    return None


def child_env(bin_path: Path | None = None) -> dict[str, str]:
    """子进程环境：把智能体所在目录与 Node 目录放到 PATH 最前，保证 `#!/usr/bin/env node` 命中对的 Node。"""
    env = dict(os.environ)
    front = [str(bin_path.parent)] if bin_path else []
    parts = front + [str(d) for d in extra_bin_dirs()] + env.get("PATH", "").split(os.pathsep)
    seen: list[str] = []
    for p in parts:
        if p and p not in seen:
            seen.append(p)
    env["PATH"] = os.pathsep.join(seen)
    env.setdefault("NO_COLOR", "1")
    # Windows 上 Python 写管道默认用系统代码页（cp1252 / gbk），一碰到中文就报错或乱码；统一成 UTF-8
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


NPM_SHIM = re.compile(r'"%(?:dp0|~dp0)%\\?([^"%]+?\.(?:js|cjs|mjs))"', re.I)


def npm_shim_target(cmd_file: Path) -> tuple[str, Path] | None:
    """npm 生成的 .cmd 外壳里写着真正的脚本（"%dp0%/node_modules/…/cli.js"，路径用反斜杠）。
    直接用 node 跑它，就不用经过 cmd.exe——cmd 会把参数里的换行截断、把 | < > & 当成命令符号。"""
    try:
        text = cmd_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = NPM_SHIM.search(text)
    if not m:
        return None
    script = (cmd_file.parent / m.group(1).replace("\\", "/")).resolve()
    if not script.is_file():
        return None
    local_node = cmd_file.parent / "node.exe"
    node = str(local_node) if local_node.is_file() else (shutil.which("node") or "node")
    return node, script


def command_for(bin_path: Path, args: list[str]) -> list[str]:
    """Windows 上 npm 装的命令是 .cmd 外壳：能认出就直接 node 脚本，认不出才经 cmd /c；其余直接执行。"""
    if bin_path.suffix.lower() in (".cmd", ".bat"):
        t = npm_shim_target(bin_path)
        if t:
            return [t[0], str(t[1]), *args]
        return ["cmd", "/c", str(bin_path), *args]
    return [str(bin_path), *args]


def auth_hint(agent_id: str, installed: bool, h: Path | None = None) -> str:
    """不跑命令、只看凭据文件的快速判断：ready（看起来已登录）/ unknown（要点「测试」才知道）。"""
    if not installed:
        return "missing"
    h = h or home()
    checks = {
        "dsh": lambda: True,
        "codex": lambda: (h / ".codex/auth.json").is_file(),
        "claude": lambda: (h / ".claude.json").is_file() or (h / ".claude/.credentials.json").is_file(),
        "agy": lambda: (h / ".gemini/antigravity").is_dir(),
        "gemini": lambda: (h / ".gemini/oauth_creds.json").is_file() or bool(os.environ.get("GEMINI_API_KEY")),
        "qwen": lambda: (h / ".qwen/settings.json").is_file() or (h / ".qwen/oauth_creds.json").is_file(),
        "kimi": lambda: (h / ".kimi").is_dir(),
    }
    f = checks.get(agent_id)
    return "ready" if f and f() else "unknown"


def list_agents(tested: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    tested = tested or {}
    dirs = candidate_dirs()
    out = []
    for s in SPECS:
        p = resolve_bin(s.bin, dirs)
        item = asdict(s)
        item.update(installed=p is not None, bin_path=str(p) if p else None, auth=auth_hint(s.id, p is not None))
        t = tested.get(s.id)
        if t and p is not None:
            item.update(auth="verified" if t.get("ok") else "failed", last_test=t)
            if t.get("models"):
                item["models"] = t["models"]
        out.append(item)
    return out


def studio_mcp_command() -> list[str] | None:
    """工作台自己的 MCP（studio mcp）的启动命令，交给智能体当工具用。"""
    scripts = Path(sys.executable).parent
    for name in ("studio.exe", "studio") if IS_WIN else ("studio",):
        p = scripts / name
        if p.is_file():
            return [str(p), "mcp"]
    w = shutil.which("studio")
    return [w, "mcp"] if w else None
