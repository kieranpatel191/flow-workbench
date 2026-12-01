"""本地抓帧：从作品里抓一帧存成 PNG，给图生视频当首帧或尾帧。不碰 Flow、不花积分。

末帧往前退 0.25 秒：AI 生成的视频常在最后一帧淡出成黑场（上游 gflow media.extract_last_frame 的同一做法）。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from studio.platform import ffmpeg_exe

LAST_FRAME_OFFSET_S = 0.25
_NAME_OK = re.compile(r"^[A-Za-z0-9_.-]{1,160}\.png$")


class FrameError(RuntimeError):
    pass


class Frames:
    def __init__(self, out_dir: Path) -> None:
        self.dir = out_dir
        self.dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, name: str) -> Path | None:
        """只认本目录里、名字合规的文件，防路径穿越。"""
        if not _NAME_OK.match(name):
            return None
        p = (self.dir / name).resolve()
        return p if p.parent == self.dir.resolve() and p.is_file() else None

    async def grab(self, src: Path, key: str, at: str = "last") -> Path:
        ffmpeg = ffmpeg_exe()
        if not ffmpeg:
            raise FrameError("没找到 ffmpeg，抓不了帧")
        if not src.is_file():
            raise FrameError("找不到原视频文件")
        safe_key = re.sub(r"[^A-Za-z0-9_-]", "", key)[:80] or "frame"
        if at == "last":
            tag, seek = "last", ["-sseof", f"-{LAST_FRAME_OFFSET_S}"]
        else:
            try:
                t = max(0.0, float(at))
            except ValueError:
                raise FrameError("时间点要是秒数或 last") from None
            tag, seek = f"t{t:.2f}".replace(".", "_"), ["-ss", f"{t:.3f}"]
        out = self.dir / f"{safe_key}_{tag}.png"
        if out.is_file():
            return out
        proc = await asyncio.create_subprocess_exec(
            ffmpeg, "-v", "error", "-y", *seek, "-i", str(src), "-frames:v", "1", str(out),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await asyncio.wait_for(proc.communicate(), 30)
        if proc.returncode or not out.is_file():
            raise FrameError("抓帧失败：" + err.decode(errors="replace").strip()[-200:])
        return out
