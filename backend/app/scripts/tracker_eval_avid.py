"""AVID val 上的轨迹 A/B：raw 检测 vs confirmed 轨迹。

只做离线评估，不写 DB。对每个视频逐帧跑 YOLO，再用 SimpleTracker 更新，
比较：
  - raw：所有检测框
  - confirmed：track_state=confirmed 且 alert_allowed 的框
指标：
  - drone recall（有 GT 的视频，按帧）
  - bird FPR（无 GT 的视频，按帧有框即算误报）
  - 轨迹数量

运行（在 uav-alert-system 根目录）：
    PYTHONPATH=backend:ml ~/miniconda3/envs/uav/bin/python \
      backend/app/scripts/tracker_eval_avid.py --modality rgb
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.services.detector import Box as AppBox
from app.services.tracker import SimpleTracker
from ml.infer import UAVDetector

AVID = Path("/home/susan/MySpace/codeSpace/AVID")
FPS = 25.0
IOU_THR = 0.5


def load_gt(labels_dir: Path, stem: str) -> np.ndarray:
    p = labels_dir / f"{stem}.txt"
    if not p.is_file():
        return np.zeros((0, 4), np.float32)
    rows = []
    for line in p.read_text().splitlines():
        q = line.split()
        # AVID 原始标签：0=bird, 1=drone（单类导出数据集里才是 0=drone）
        if len(q) < 5 or int(float(q[0])) != 1:
            continue
        cx, cy, w, h = map(float, q[1:5])
        rows.append([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2])
    return np.array(rows, np.float32) if rows else np.zeros((0, 4), np.float32)


def iou(a: np.ndarray, b: np.ndarray) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, x2 - x1), max(0.0, y2 - y1)
    inter = iw * ih
    union = ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)
    return inter / union if union > 0 else 0.0


def hit(boxes, gt) -> bool:
    for b in boxes:
        for g in gt:
            if iou(np.array([b.x1, b.y1, b.x2, b.y2], np.float32), g) >= IOU_THR:
                return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modality", choices=["rgb", "ir"], required=True)
    ap.add_argument("--imgsz", type=int, default=320)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    root = AVID / ("images/rgb/val" if args.modality == "rgb" else "images/ir/val")
    labels = AVID / "labels/val"
    weights = str(
        PROJECT_ROOT
        / "ml/weights"
        / ("avid_rgb_single_y11s_320.pt" if args.modality == "rgb" else "avid_ir_single_y11s_320.pt")
    )
    det = UAVDetector(weights, imgsz=args.imgsz, conf=args.conf, iou=0.45, device="0", half=True)

    result = {"modality": args.modality, "videos": []}
    for v in sorted(os.listdir(root)):
        vdir = root / v
        if not vdir.is_dir():
            continue
        frames = sorted(vdir.glob("*.jpg"))
        if not frames:
            continue
        vlabels = labels / v
        tr = SimpleTracker()
        drone_frames = raw_hit = conf_hit = raw_fp = conf_fp = 0
        for fp in frames:
            stem = fp.stem
            img = cv2.imread(str(fp))
            frame_id = int(stem)
            ts = round(frame_id / FPS * 1000)
            raw_boxes = det.detect(img)
            boxes = [
                AppBox(
                    x1=b.x1, y1=b.y1, x2=b.x2, y2=b.y2,
                    score=b.score, class_name=b.class_name,
                    source_modality=args.modality,
                )
                for b in raw_boxes
            ]
            out = tr.update(boxes, ts, frame_id)
            gt = load_gt(vlabels, stem)
            if len(gt):
                drone_frames += 1
                raw_hit += hit(boxes, gt)
                conf_hit += hit([b for b in out if b.alert_allowed], gt)
            else:
                raw_fp += bool(boxes)
                conf_fp += any(b.alert_allowed for b in out)
        n = len(frames)
        result["videos"].append({
            "video": v,
            "frames": n,
            "drone_frames": drone_frames,
            "raw_recall": round(raw_hit / drone_frames, 4) if drone_frames else None,
            "confirmed_recall": round(conf_hit / drone_frames, 4) if drone_frames else None,
            "raw_fp_frames": round(raw_fp / n, 4) if not drone_frames else None,
            "confirmed_fp_frames": round(conf_fp / n, 4) if not drone_frames else None,
            "tracks": len(tr.tracks),
        })
        print(result["videos"][-1], flush=True)

    rows = result["videos"]
    total = len(rows)
    result["summary"] = {
        "videos": total,
        "raw_recall_mean": round(
            sum(x["raw_recall"] for x in rows if x["drone_frames"])
            / max(1, sum(1 for x in rows if x["drone_frames"])),
            4,
        ),
        "confirmed_recall_mean": round(
            sum(x["confirmed_recall"] for x in rows if x["drone_frames"])
            / max(1, sum(1 for x in rows if x["drone_frames"])),
            4,
        ),
        "bird_frames": sum(x["frames"] for x in rows if not x["drone_frames"]),
        "raw_fp_frames": round(sum((x["raw_fp_frames"] or 0) * x["frames"] for x in rows), 0),
        "confirmed_fp_frames": round(sum((x["confirmed_fp_frames"] or 0) * x["frames"] for x in rows), 0),
    }
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
