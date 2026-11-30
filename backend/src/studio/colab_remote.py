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


def fetch_weights(model: str) -> str:
    path = f"/content/{model}.pth" if os.path.isdir("/content") else os.path.abspath(f"{model}.pth")
    if not os.path.exists(path):
        urllib.request.urlretrieve(WEIGHTS[model], path)
    return path


def build_model(model: str, device):
    """Real-ESRGAN 的 SRVGGNetCompact，直接用 PyTorch 写出来，不依赖 realesrgan / basicsr（它们在新版 Python 上装不上）。"""
    import torch
    from torch import nn
    from torch.nn import functional as F

    class SRVGGNetCompact(nn.Module):
        def __init__(self, num_conv: int, num_feat: int = 64, upscale: int = 4) -> None:
            super().__init__()
            self.upscale = upscale
            layers = [nn.Conv2d(3, num_feat, 3, 1, 1), nn.PReLU(num_parameters=num_feat)]
            for _ in range(num_conv):
                layers += [nn.Conv2d(num_feat, num_feat, 3, 1, 1), nn.PReLU(num_parameters=num_feat)]
            layers.append(nn.Conv2d(num_feat, 3 * upscale * upscale, 3, 1, 1))
            self.body = nn.ModuleList(layers)
            self.upsampler = nn.PixelShuffle(upscale)

        def forward(self, x):
            out = x
            for layer in self.body:
                out = layer(out)
            return self.upsampler(out) + F.interpolate(x, scale_factor=self.upscale, mode="nearest")

    net = SRVGGNetCompact(num_conv=32 if model == "realesr-general-x4v3" else 16)
    sd = torch.load(fetch_weights(model), map_location="cpu")
    sd = sd.get("params_ema") or sd.get("params") or sd
    net.load_state_dict(sd, strict=True)
    net.eval().to(device)
    if device.type == "cuda":
        net.half()
    return net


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
        import numpy as np
        import torch

        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        net = build_model(a.model, device)
        dtype = torch.float16 if device.type == "cuda" else torch.float32
        sh("ffmpeg", "-v", "error", "-y", "-i", a.src, "-fps_mode", "passthrough", os.path.join(work, "in", "%06d.png"))
        frames = sorted(glob.glob(os.path.join(work, "in", "*.png")))
        with torch.inference_mode():
            for i, f in enumerate(frames, 1):
                bgr = cv2.imread(f, cv2.IMREAD_COLOR)
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
                x = torch.from_numpy(rgb).permute(2, 0, 1).unsqueeze(0).to(device=device, dtype=dtype)
                y = net(x).clamp_(0, 1).squeeze(0).permute(1, 2, 0).float().cpu().numpy()
                y = (y * 255.0).round().astype(np.uint8)
                # 模型固定放大 4 倍，再用 INTER_AREA 缩到目标尺寸（缩小时最不糊）
                y = cv2.resize(y, (target_w, target_h), interpolation=cv2.INTER_AREA)
                cv2.imwrite(os.path.join(work, "out", os.path.basename(f)), cv2.cvtColor(y, cv2.COLOR_RGB2BGR))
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
