#!/usr/bin/env bash
# GitHub 的 Apple 芯片云电脑排不上队时的后备：在本机（Apple 芯片的 Mac）打 dmg，传到指定版本的 Releases。
# 用法：bash desktop/scripts/release-mac-local.sh v0.2.2
# 要求：工作区干净，且当前提交就是这个标签指向的提交（保证传上去的包和标签的源码一致）。
set -euo pipefail
tag=${1:?用法：release-mac-local.sh <标签，例如 v0.2.2>}
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
[[ "$(uname -s)-$(uname -m)" == "Darwin-arm64" ]] || { echo "只能在 Apple 芯片的 Mac 上运行" >&2; exit 1; }
[[ -z "$(git status --porcelain)" ]] || { echo "工作区有未提交的改动，先提交或暂存" >&2; exit 1; }
[[ "$(git rev-parse HEAD)" == "$(git rev-parse "$tag^{commit}")" ]] || { echo "当前提交不是 $tag 指向的提交，先 git checkout $tag" >&2; exit 1; }
ver=$(grep -m1 '"version"' desktop/src-tauri/tauri.conf.json | sed -E 's/.*"([0-9][^"]*)".*/\1/')
[[ "v$ver" == "$tag" ]] || { echo "tauri.conf.json 里的版本 $ver 和标签 $tag 对不上" >&2; exit 1; }

bash desktop/scripts/stage-runtime.sh
(cd desktop && npx -y @tauri-apps/cli@2.9.4 build --bundles app,dmg)
out="$root/desktop/src-tauri/target/release/bundle/dmg/FlowStudio-$ver-macos-arm64.dmg"
cp desktop/src-tauri/target/release/bundle/dmg/*_"$ver"_aarch64.dmg "$out"
shasum -a 256 "$out"
gh release upload "$tag" "$out" --clobber
echo "已上传：$(basename "$out") → $tag"
