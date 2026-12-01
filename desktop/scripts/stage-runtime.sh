#!/usr/bin/env bash
# 把后端源码、界面和 uv 放进 src-tauri/runtime/，打包时作为资源带进安装包。
# 装好的应用第一次打开时用这份 uv 在用户目录里装好 Python 和依赖（见 main.rs 的 prepare_runtime）。
# 用法：bash desktop/scripts/stage-runtime.sh   （可用 UV_BIN 指定要带上的 uv）
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
out="$root/desktop/src-tauri/runtime"
rm -rf "$out"
mkdir -p "$out/backend" "$out/bin"

cp "$root/backend/pyproject.toml" "$root/backend/uv.lock" "$out/backend/"
(cd "$root/backend" && tar cf - --exclude='__pycache__' --exclude='*.pyc' src) | (cd "$out/backend" && tar xf -)
(cd "$root" && tar cf - --exclude='.DS_Store' app) | (cd "$out" && tar xf -)

uvbin=${UV_BIN:-$(command -v uv)}
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) name=uv.exe; [[ -f "$uvbin.exe" ]] && uvbin="$uvbin.exe" ;;
  *) name=uv ;;
esac
cp "$uvbin" "$out/bin/$name"
chmod +x "$out/bin/$name"
"$out/bin/$name" --version
du -sh "$out"
