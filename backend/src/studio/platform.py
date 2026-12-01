"""跨平台的小差异：配置目录、可执行文件名、SQLite 只读 URI。"""

from __future__ import annotations

import os
import shutil
import sys
from functools import cache
from pathlib import Path
from urllib.parse import quote

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def default_home() -> Path:
    """工作台自己的数据目录（设置、账本、缩略图、对话记录）。"""
    if IS_WIN:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "flow-studio"
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / "flow-studio"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "flow-studio"


def venv_exe(name: str) -> Path:
    """和当前 Python 同一个环境里的命令（Windows 在 Scripts\\name.exe）。"""
    return Path(sys.executable).with_name(name + (".exe" if IS_WIN else ""))


def sqlite_ro_uri(path: Path) -> str:
    """只读打开 SQLite 的 URI。Windows 的盘符路径要写成 file:/C:/…，否则会被当成相对路径。"""
    p = Path(path).resolve().as_posix()
    if not p.startswith("/"):
        p = "/" + p
    return f"file:{quote(p, safe='/:')}?mode=ro"


@cache
def ffmpeg_exe() -> str | None:
    """本机装的 ffmpeg 优先；没有就用 imageio-ffmpeg 自带的那一份（Windows 用户一般没装 ffmpeg）。"""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # 没装这个包或包里没有本平台的二进制
        return None
