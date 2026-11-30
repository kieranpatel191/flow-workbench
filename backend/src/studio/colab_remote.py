#!/usr/bin/env python3
"""在 Colab 的 GPU 机器上运行：用 Real-ESRGAN 把视频逐帧放大到目标高度，再合回原音轨。

由工作台上传到 Colab 执行，不在本机导入。用法：
  python3 colab_remote.py IN.mp4 OUT.mp4 --height 1080 [--model realesr-general-x4v3] [--fake]
--fake：不用 Real-ESRGAN，只用 ffmpeg 的 lanczos 缩放（本机走通流程、不占 GPU 时用）。
最后一行输出 JSON 结果，前面以 PROGRESS 开头的行是进度。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

WEIGHTS = {
    # 通用模型，适合实拍感和油画风；体积小、速度快（SRVGGNetCompact，32 层）
    "realesr-general-x4v3": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth",
    # 动画风格更锐利
    "realesr-animevideov3": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-animevideov3.pth",
}


def sh(*args: str) -> None:
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def probe(path: str) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                         check=True, capture_output=True, text=True).stdout
    d = json.loads(out)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    num, den = (v.get("r_frame_rate") or "24/1").split("/")
    return {"width": int(v["width"]), "height": int(v["height"]), "fps": float(num) / float(den or 1),
            "has_audio": any(s["codec_type"] == "audio" for s in d["streams"]),
            "duration": float(d["format"].get("duration", 0))}


def ensure_realesrgan(model: str) -> str:
    try:
        import realesrgan  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "realesrgan"], check=True)
    # basicsr 旧代码引用了新版 torchvision 已删除的 functional_tensor，就地改成 functional
    import importlib.util
    spec = importlib.util.find_spec("basicsr")
    if spec and spec.origin:
        deg = os.path.join(os.path.dirname(spec.origin), "data", "degradations.py")
        if os.path.exists(deg):
            src = open(deg, encoding="utf-8").read()
            if "functional_tensor" in src:
                open(deg, "w", encoding="utf-8").write(src.replace("torchvision.transforms.functional_tensor", "torchvision.transforms.functional"))
    path = f"/content/{model}.pth" if os.path.isdir("/content") else os.path.abspath(f"{model}.pth")
    if not os.path.exists(path):
        urllib.request.urlretrieve(WEIGHTS[model], path)
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--model", default="realesr-general-x4v3", choices=sorted(WEIGHTS))
    ap.add_argument("--fake", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    info = probe(a.src)
    work = os.path.join(os.path.dirname(os.path.abspath(a.dst)) or ".", "fs_work")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(os.path.join(work, "in")); os.makedirs(os.path.join(work, "out"))
    target_h = a.height
    target_w = int(round(info["width"] * target_h / info["height"] / 2)) * 2

    if a.fake:
        print("PROGRESS 0/1", flush=True)
        vf = f"scale={target_w}:{target_h}:flags=lanczos"
        sh("ffmpeg", "-v", "error", "-y", "-i", a.src, "-vf", vf, "-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p",
           *(["-c:a", "copy"] if info["has_audio"] else ["-an"]), a.dst)
        print("PROGRESS 1/1", flush=True)
    else:
        import cv2
        import torch
        from basicsr.archs.srvgg_arch import SRVGGNetCompact
        from realesrgan import RealESRGANer

        weights = ensure_realesrgan(a.model)
        num_conv = 32 if a.model == "realesr-general-x4v3" else 16
        net = SRVGGNetCompact(num_in_ch=3, num_out_ch=3, num_feat=64, num_conv=num_conv, upscale=4, act_type="prelu")
        up = RealESRGANer(scale=4, model_path=weights, model=net, tile=0, pre_pad=0, half=torch.cuda.is_available())
        sh("ffmpeg", "-v", "error", "-y", "-i", a.src, "-fps_mode", "passthrough", os.path.join(work, "in", "%06d.png"))
        frames = sorted(glob.glob(os.path.join(work, "in", "*.png")))
        scale = target_h / info["height"]
        for i, f in enumerate(frames, 1):
            img = cv2.imread(f, cv2.IMREAD_COLOR)
            out, _ = up.enhance(img, outscale=scale)
            cv2.imwrite(os.path.join(work, "out", os.path.basename(f)), out)
            if i % 12 == 0 or i == len(frames):
                print(f"PROGRESS {i}/{len(frames)}", flush=True)
        sh("ffmpeg", "-v", "error", "-y", "-framerate", f"{info['fps']}", "-i", os.path.join(work, "out", "%06d.png"),
           "-i", a.src, "-map", "0:v", *(["-map", "1:a", "-c:a", "copy"] if info["has_audio"] else []),
           "-vf", f"scale={target_w}:{target_h}:flags=lanczos", "-c:v", "libx264", "-crf", "17", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-shortest", a.dst)
    shutil.rmtree(work, ignore_errors=True)
    out = probe(a.dst)
    print(json.dumps({"ok": True, "width": out["width"], "height": out["height"], "duration": out["duration"],
                      "has_audio": out["has_audio"], "seconds": round(time.time() - t0, 1),
                      "model": "fake-lanczos" if a.fake else a.model}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
