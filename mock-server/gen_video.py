"""用 pyqt 环境里的 OpenCV 把合成帧编码成浏览器可播的 WebM(VP8) 演示视频。

用法（必须用带 cv2 的 python）：
    C:\\Users\\29473\\anaconda3\\envs\\pyqt\\python.exe gen_video.py
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
PNG = HERE / "assets" / "png_14"
OUT = HERE / "assets" / "video_14.webm"

frames = sorted(PNG.glob("*.png"))
if not frames:
    raise SystemExit("没有 png 帧，先跑 gen_assets.py")

w, h = 640, 360
vw = cv2.VideoWriter(str(OUT), cv2.VideoWriter_fourcc(*"VP80"), 25, (w, h))
if not vw.isOpened():
    raise SystemExit("VP8 WebM VideoWriter 打不开")

for p in frames:
    img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape[:2] != (h, w):
        continue
    vw.write(img)
vw.release()

print(f"[ok] {OUT.name}  {OUT.stat().st_size} bytes  {len(frames)} 帧")
