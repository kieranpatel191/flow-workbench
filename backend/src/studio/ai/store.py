"""助手的配置、密钥与会话，都存在工作台自己的目录里。

- ai.json：用哪个智能体 / 哪个模型、API 的地址和模型、是否允许动手、各智能体的测试结果
- ai-secrets.json：API 密钥，权限 0600（只有你本人可读），接口只回显打码后的样子（同 sdown）
- assistant/sessions/<id>.json：对话记录
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

CLOUD_PRESETS: list[dict[str, Any]] = [
    {"id": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "vision": False,
     "key_url": "https://platform.deepseek.com/api_keys", "desc": "便宜、中文好，适合写提示词和分镜"},
    {"id": "gemini", "label": "Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-2.5-flash",
     "vision": True, "key_url": "https://aistudio.google.com/apikey", "desc": "能看图，适合看片点评"},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "vision": True,
     "key_url": "https://platform.openai.com/api-keys", "desc": "能看图"},
    {"id": "siliconflow", "label": "硅基流动", "base_url": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-VL-72B-Instruct",
     "vision": True, "key_url": "https://cloud.siliconflow.cn/account/ak", "desc": "国内直连，预置视觉模型"},
    {"id": "qwen", "label": "通义千问", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-vl-max",
     "vision": True, "key_url": "https://bailian.console.aliyun.com/?apiKey=1", "desc": "阿里云百炼直连，能看图"},
    {"id": "ollama", "label": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:14b", "vision": False,
     "key_url": "https://ollama.com", "desc": "完全本地、免费，不需要密钥"},
]

DEFAULT_CONFIG: dict[str, Any] = {
    "route": {"kind": "agent", "agent": "agy", "model": "default", "effort": ""},
    "api": {"provider": "deepseek", "base_url": CLOUD_PRESETS[0]["base_url"], "model": CLOUD_PRESETS[0]["model"], "vision": False},
    "tools": False,
    "tested": {},
}


def mask(key: str) -> str:
    k = key.strip()
    if not k:
        return ""
    return k[:3] + "…" + k[-4:] if len(k) > 10 else "…" + k[-2:]


class AiStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions_dir = root / "assistant" / "sessions"
        self.cfg_path = root / "ai.json"
        self.secret_path = root / "ai-secrets.json"

    # ---------- 配置 ----------
    def config(self) -> dict[str, Any]:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            for k in ("route", "api"):
                if isinstance(raw.get(k), dict):
                    cfg[k].update(raw[k])
            cfg["tools"] = bool(raw.get("tools", False))
            if isinstance(raw.get("tested"), dict):
                cfg["tested"] = raw["tested"]
        return cfg

    def save_config(self, cfg: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.cfg_path)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config()
        for k in ("route", "api"):
            if isinstance(patch.get(k), dict):
                cfg[k].update({kk: vv for kk, vv in patch[k].items() if kk in DEFAULT_CONFIG[k]})
        if "tools" in patch:
            cfg["tools"] = bool(patch["tools"])
        self.save_config(cfg)
        return cfg

    def record_test(self, agent: str, result: dict[str, Any]) -> None:
        cfg = self.config()
        cfg["tested"][agent] = result
        self.save_config(cfg)

    # ---------- 密钥 ----------
    def api_key(self) -> str:
        with contextlib.suppress(OSError, ValueError):
            return str(json.loads(self.secret_path.read_text(encoding="utf-8")).get("api_key", ""))
        return ""

    def set_api_key(self, key: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = json.dumps({"api_key": key.strip()})
        fd = os.open(self.secret_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        with contextlib.suppress(OSError):
            os.chmod(self.secret_path, 0o600)

    # ---------- 会话 ----------
    def _path(self, sid: str) -> Path:
        if not sid or any(c not in "0123456789abcdef" for c in sid):
            raise KeyError(sid)
        return self.sessions_dir / f"{sid}.json"

    def new_session(self) -> dict[str, Any]:
        now = time.time()
        return {"id": uuid.uuid4().hex[:16], "title": "新对话", "created": now, "updated": now, "messages": []}

    def get(self, sid: str) -> dict[str, Any]:
        try:
            return json.loads(self._path(sid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise KeyError(sid) from None

    def save(self, sess: dict[str, Any]) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        sess["updated"] = time.time()
        p = self._path(sess["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(sess, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)

    def delete(self, sid: str) -> None:
        self._path(sid).unlink(missing_ok=True)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        out = []
        for p in self.sessions_dir.glob("*.json") if self.sessions_dir.is_dir() else []:
            with contextlib.suppress(OSError, ValueError):
                s = json.loads(p.read_text(encoding="utf-8"))
                last = next((m for m in reversed(s.get("messages", [])) if m.get("role") == "assistant"), None)
                out.append({"id": s["id"], "title": s.get("title", "对话"), "updated": s.get("updated", 0),
                            "count": len(s.get("messages", [])), "preview": (last or {}).get("content", "")[:60]})
        out.sort(key=lambda x: x["updated"], reverse=True)
        return out[:limit]
