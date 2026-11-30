"""Colab 放大：开机 → 上传 → 在 GPU 上跑 Real-ESRGAN → 下载 → 关机（无论成败都关机）。

只调官方 google-colab-cli（`colab` 命令）。不碰 Flow，不花 Flow 积分；花的是 Colab 算力（compute units）。
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

REMOTE_SCRIPT = Path(__file__).with_name("colab_remote.py")
RunFn = Callable[..., Awaitable[tuple[int, str, str]]]
StageFn = Callable[[str, dict], None]


class ColabError(RuntimeError):
    pass


class ColabAuthError(ColabError):
    pass


def colab_bin() -> str | None:
    return shutil.which("colab")


async def _run(*args: str, timeout: float = 600) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise ColabError(f"{' '.join(args[:3])} 超时") from None
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


_CU_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(?:compute units|CU)", re.IGNORECASE)


@dataclass
class UpscaleResult:
    path: Path
    width: int
    height: int
    duration: float
    model: str
    seconds: float
    cu_before: float | None
    cu_after: float | None

    @property
    def cu_used(self) -> float | None:
        if self.cu_before is None or self.cu_after is None:
            return None
        return round(max(0.0, self.cu_before - self.cu_after), 2)


class ColabUpscaler:
    def __init__(self, run: RunFn = _run, binary: str | None = None, retry_waits: tuple[float, ...] = (20, 40)) -> None:
        self._run = run
        self._bin = binary or colab_bin() or "colab"
        self.retry_waits = retry_waits

    async def _colab(self, *args: str, timeout: float = 600) -> str:
        code, out, err = await self._run(self._bin, *args, timeout=timeout)
        text = out + err
        if "To authorize colab-cli" in text or "authorization code" in text.lower():
            raise ColabAuthError("Colab 还没授权：在终端运行 colab usage，按提示在浏览器里同意")
        if code:
            raise ColabError(f"colab {args[0]} 失败：{text.strip()[-300:]}")
        return out

    async def balance(self) -> float | None:
        """当前算力余额（读不出返回 None）。"""
        out = await self._colab("usage", timeout=60)
        m = _CU_RE.search(out)
        return float(m.group(1)) if m else None

    async def upscale(self, src: Path, dst: Path, *, height: int = 1080, gpu: str = "L4",
                      model: str = "realesr-general-x4v3", fake: bool = False,
                      on_stage: StageFn = lambda s, d: None) -> UpscaleResult:
        if not src.is_file():
            raise ColabError("找不到原视频")
        name = "fs-" + uuid.uuid4().hex[:8]
        cu_before = await self._safe_balance()
        on_stage("preparing", {"step": f"开一台 {gpu} 机器"})
        # Colab 申请显卡偶尔临时失败（实测第一次 Service Unavailable，紧接着再申请就成功）：等一会儿再试，最多三次
        for attempt, wait in enumerate(self.retry_waits + (None,)):
            try:
                await self._colab("new", "-s", name, "--gpu", gpu, timeout=600)
                break
            except ColabAuthError:
                raise
            except ColabError as e:
                if wait is None or not _transient(str(e)):
                    raise
                on_stage("preparing", {"step": f"Colab 暂时没分到 {gpu}，{wait} 秒后再试（第 {attempt + 2} 次）"})
                await asyncio.sleep(wait)
        try:
            on_stage("preparing", {"step": "上传原片和脚本"})
            await self._colab("upload", "-s", name, str(src), "/content/in" + src.suffix, timeout=600)
            await self._colab("upload", "-s", name, str(REMOTE_SCRIPT), "/content/colab_remote.py", timeout=120)
            on_stage("generating", {"step": f"Real-ESRGAN 放大到 {height}p"})
            args = ["/content/colab_remote.py", "/content/in" + src.suffix, "/content/out.mp4", "--height", str(height), "--model", model]
            if fake:
                args.append("--fake")
            code = ("import subprocess, sys\n"
                    f"r = subprocess.run([sys.executable, *{args!r}], capture_output=True, text=True)\n"
                    # 报错也打到标准输出：colab exec 只把标准输出交回来，出错时工作台才看得到原因
                    "print(r.stdout)\nprint('REMOTE_STDERR', r.stderr[-1500:])\n"
                    "if r.returncode: raise SystemExit(r.returncode)\n")
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
                f.write(code)
                runner = f.name
            out = await self._colab("exec", "-s", name, "-f", runner, timeout=3600)
            Path(runner).unlink(missing_ok=True)
            result = _last_json(out)
            if not result.get("ok"):
                raise ColabError("Colab 上的放大没有成功：" + out.strip()[-300:])
            on_stage("generating", {"step": "下载成片"})
            dst.parent.mkdir(parents=True, exist_ok=True)
            await self._colab("download", "-s", name, "/content/out.mp4", str(dst), timeout=900)
        finally:
            on_stage("finishing", {"step": "关机，停止计费"})
            try:
                await self._colab("stop", "-s", name, timeout=180)
            except ColabError:
                pass  # 关机失败要在界面上提示，由调用方根据日志处理；这里不覆盖原始错误
        if not dst.is_file():
            raise ColabError("下载后找不到成片")
        cu_after = await self._safe_balance()
        return UpscaleResult(dst, int(result["width"]), int(result["height"]), float(result["duration"]),
                             str(result["model"]), float(result["seconds"]), cu_before, cu_after)

    async def _safe_balance(self) -> float | None:
        try:
            return await self.balance()
        except ColabAuthError:
            raise
        except ColabError:
            return None


def _transient(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in ("service unavailable", "servic", "503", "502", "timed out", "temporarily", "failed to issue request"))


def _last_json(text: str) -> dict:
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {}
