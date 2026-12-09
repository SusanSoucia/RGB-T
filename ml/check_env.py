"""校验 conda 环境是否与 Docker 镜像的版本口径一致。

用法：
    python -m ml.check_env --profile inference   # 对标 uav-alert-api:dev
    python -m ml.check_env --profile training    # 对标 uav-alert-ml:dev

两个 profile 的 torch 版本不同（训练镜像基础镜像自带 2.5.1，推理镜像 pin 2.14.1），
这是刻意的：**ultralytics 必须一致（8.4.216），torch 允许不同**。
"""

from __future__ import annotations

import argparse
import sys

PROFILES = {
    "inference": {
        "python": "3.11",
        "torch": "2.14.1",
        "torchvision": "0.29.1",
        "ultralytics": "8.4.216",
        "cuda_index": "cu126",
    },
    "training": {
        "python": "3.11",
        "torch": "2.5.1",
        "torchvision": "0.20.1",
        "ultralytics": "8.4.216",
        "cuda_index": "cu124",
    },
}


def _base(version: str) -> str:
    """去掉本地标识：2.14.1+cu126 -> 2.14.1"""
    return version.split("+")[0].strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", choices=sorted(PROFILES), required=True)
    args = ap.parse_args()
    expect = PROFILES[args.profile]

    import torch
    import torchvision
    import ultralytics

    py = f"{sys.version_info.major}.{sys.version_info.minor}"
    actual = {
        "python": py,
        "torch": _base(torch.__version__),
        "torchvision": _base(torchvision.__version__),
        "ultralytics": ultralytics.__version__,
    }

    print(f"profile = {args.profile}（对标 Docker 的 {expect['cuda_index']} 组合）")
    print(f"{'组件':<14}{'期望':<12}{'实际':<16}{'结果'}")
    ok = True
    for key in ("python", "torch", "torchvision", "ultralytics"):
        good = actual[key] == expect[key]
        ok = ok and good
        print(f"{key:<14}{expect[key]:<12}{actual[key]:<16}{'OK' if good else 'MISMATCH'}")

    print()
    print(f"torch.version.cuda = {torch.version.cuda}")
    print(f"torch.cuda.is_available() = {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"GPU = {torch.cuda.get_device_name(0)}")
    else:
        print("⚠️ GPU 不可用：检查是否装成了 CPU 版 torch（torch.version.cuda 应为非 None）")
        ok = False

    print()
    if ok:
        print("环境口径一致 ✅")
        return 0
    print("环境口径不一致 ❌ 按 docs/server-conda-env.md 里的命令重装")
    return 1


if __name__ == "__main__":
    sys.exit(main())
