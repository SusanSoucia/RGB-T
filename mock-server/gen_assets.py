"""生成 mock 演示素材：海报图、逐帧 JPEG、（可选）演示视频。

用法：
    python gen_assets.py

产物写入 ./assets/ ：
    poster_14.jpg          视频媒体的海报（640x360）
    frames_14/00000.jpg …  视频媒体逐帧图（用于告警缩略图/取帧）
    poster_38.jpg          图片媒体的海报（640x512）
    frame_38_0.jpg         图片媒体的单帧
    video_14.mp4           演示视频（若 ffmpeg 可用；否则不生成）

ffmpeg 来源优先级：imageio_ffmpeg（已装到 pylibs）> 系统 ffmpeg。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
PYLIBS = HERE / "pylibs"

W, H = 640, 360
FPS = 25
N_FRAMES = 60  # 2.4 秒


def find_ffmpeg() -> str | None:
    # 1) imageio_ffmpeg（本地 pylibs）
    if PYLIBS.exists():
        sys.path.insert(0, str(PYLIBS))
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    # 2) 系统 ffmpeg
    p = shutil.which("ffmpeg")
    return p


def draw_scene(cx: float, cy: float, size: float, *, hue: str = "day", w: int = W, h: int = H) -> Image.Image:
    """画一张带无人机目标的合成场景图。cx/cy/size 为归一化 [0,1]。"""
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)

    # 天空渐变
    top = (90, 150, 210) if hue == "day" else (40, 60, 100)
    bot = (200, 220, 235) if hue == "day" else (90, 100, 130)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))

    # 云
    for (ox, oy, r) in [(120, 60, 26), (300, 40, 20), (520, 80, 30)]:
        d.ellipse([ox - r, oy - r * 0.5, ox + r, oy + r * 0.5], fill=(245, 248, 252))

    # 地面
    gy = int(h * 0.82)
    d.rectangle([0, gy, w, h], fill=(70, 90, 80))
    d.rectangle([0, gy, w, gy + 4], fill=(40, 55, 50))

    # 无人机：一个深色四旋翼（主体 + 旋臂 + 光点）
    px, py = cx * w, cy * h
    s = size * w
    body = s * 0.28
    # 旋臂
    for a, b in [((-s / 2, 0), (s / 2, 0)), ((0, -s / 2), (0, s / 2))]:
        d.line([(px + a[0], py + a[1]), (px + b[0], py + b[1])], fill=(30, 30, 34), width=max(1, int(s * 0.08)))
    # 主体
    d.ellipse([px - body, py - body, px + body, py + body], fill=(20, 22, 28))
    d.ellipse([px - body * 0.5, py - body * 0.5, px + body * 0.5, py + body * 0.5], fill=(240, 120, 60))
    # 光晕（便于看清）
    d.ellipse([px - s, py - s, px + s, py + s], outline=(255, 255, 255, 60), width=2)
    return img


def cx_at(i: int) -> float:
    """无人机从左向右匀速飞行（归一化 x）。"""
    return 0.10 + 0.0135 * i


def region_x() -> tuple[float, float]:
    """演示警戒区域的 x 范围（与 mock 数据一致）。"""
    return (0.42, 0.70)


def main() -> int:
    ASSETS.mkdir(exist_ok=True)
    frames_dir = ASSETS / "frames_14"
    frames_dir.mkdir(exist_ok=True)

    # 逐帧 JPEG（同时用于告警缩略图与视频编码源）
    png_dir = ASSETS / "png_14"
    png_dir.mkdir(exist_ok=True)
    for i in range(N_FRAMES):
        cx = cx_at(i)
        cy = 0.62
        img = draw_scene(cx, cy, 0.055, hue="day")
        img.save(frames_dir / f"{i:05d}.jpg", "JPEG", quality=85)
        img.save(png_dir / f"{i:05d}.png", "PNG")

    # 海报 = 首帧
    Image.open(frames_dir / "00000.jpg").save(ASSETS / "poster_14.jpg", "JPEG", quality=90)

    # 图片媒体（media 38）：另一张场景
    img38 = draw_scene(0.55, 0.45, 0.09, hue="night", w=640, h=512)
    img38.save(ASSETS / "frame_38_0.jpg", "JPEG", quality=90)
    img38.save(ASSETS / "poster_38.jpg", "JPEG", quality=90)

    # 视频
    ffmpeg = find_ffmpeg()
    video = ASSETS / "video_14.mp4"
    if not ffmpeg:
        print(f"[skip] 未找到 ffmpeg，跳过视频生成（仅生成图片）")
        return 0

    cmd = [
        ffmpeg, "-y",
        "-framerate", str(FPS),
        "-i", str(png_dir / "%05d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-crf", "23", "-movflags", "+faststart",
        str(video),
    ]
    log = open(ASSETS / "ffmpeg.log", "w", encoding="utf-8", errors="replace")
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=log)
    finally:
        log.close()

    if video.exists() and video.stat().st_size > 1000:
        print(f"[ok] 视频已生成：{video.name} ({video.stat().st_size} bytes)")
    else:
        print("[fail] 视频生成失败，见 assets/ffmpeg.log")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
