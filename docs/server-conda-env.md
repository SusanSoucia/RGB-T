# 服务器 conda 环境（不依赖 Docker）

> 适用：服务器上没有 Docker 权限，只能用 conda/venv。
> 目标：**版本口径与 Docker 镜像一致**，保证同一份权重在服务器和本机得到可比的结果。

对应镜像与文档：

| 用途 | Docker 镜像 | 本文档 profile |
|---|---|---|
| 起 API / 跑推理 | `uav-alert-api:dev` | `inference` |
| 训练 / 微调 | `uav-alert-ml:dev` | `training` |

---

## 1. 版本矩阵（必须与镜像一致）

| 组件 | inference（对标 api 镜像） | training（对标 ml 镜像） |
|---|---|---|
| Python | 3.11 | 3.11 |
| torch | **2.14.1**（+cu126） | **2.5.1**（+cu124） |
| torchvision | **0.29.1** | **0.20.1** |
| ultralytics | **8.4.216** | **8.4.216** |
| numpy | 1.26.4（backend requirements） | 1.26.4 |
| opencv | `opencv-python-headless==4.10.0.84` | `opencv-python` + `headless==4.10.0.84` |
| CUDA wheel | cu126（`docker/backend.Dockerfile` 的 `TORCH_INDEX`） | cu124（基础镜像 `pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime`） |

> 两套 torch 版本不同是**刻意**的：训练镜像的 torch 来自基础镜像，换版本等于换镜像。
> **唯一硬约束是 `ultralytics` 必须两边都是 8.4.216**，否则 AP/FPS 不可比。

---

## 2. 先看驱动版本，决定 CUDA index

```bash
nvidia-smi --query-gpu=name,driver_version --format=csv
```

| 驱动版本 | 能用的 torch wheel | 选择 |
|---|---|---|
| ≥ 560.28.03 | cu126 | 与 api 镜像完全一致（推荐） |
| 550.54.14 ~ 560 | cu124 | 与 ml 镜像一致（训练环境默认） |
| 530.30.02 ~ 550 | cu121 | 训练可用 `torch 2.5.1+cu121`；推理需降级并记录偏差 |

**驱动低于 wheel 要求时的表现**：`torch.cuda.is_available()` 为 False，或运行时报
`CUDA driver version is insufficient for CUDA runtime version`。这时不要硬装，换低一档的 index。

---

## 3. Profile A：推理 / API 环境（对标 api 镜像）

```bash
conda create -n uav-api python=3.11 -y
conda activate uav-api

python -m pip install --upgrade pip
python -m pip install -r backend/requirements.txt

# torch/torchvision 必须从 PyTorch 官方索引装，默认 PyPI 是 CPU 版！
python -m pip install torch==2.14.1 torchvision==0.29.1 \
  --index-url https://download.pytorch.org/whl/cu126

# ultralytics 走默认 PyPI（与 Dockerfile 一致）
python -m pip install ultralytics==8.4.216
```

如果服务器驱动只到 550，把上面两条改成：

```bash
python -m pip install torch==2.5.1 torchvision==0.20.1 \
  --index-url https://download.pytorch.org/whl/cu124
python -m pip install ultralytics==8.4.216
```

（此时 torch 与 api 镜像不同，**记录在实验报告里**；ultralytics 仍然一致。）

---

## 4. Profile B：训练环境（对标 ml 镜像）

```bash
conda create -n uav-train python=3.11 -y
conda activate uav-train

python -m pip install --upgrade pip

# 1) 先装 torch（cu124，对应 pytorch/pytorch:2.5.1 基础镜像）
python -m pip install torch==2.5.1 torchvision==0.20.1 \
  --index-url https://download.pytorch.org/whl/cu124

# 2) 再装算法依赖（requirements 不含 torch，已锁 ultralytics 8.4.216）
python -m pip install -r ml/requirements.txt
```

> `ml/requirements.txt` 里没有 torch 是**故意的**：如果在里面写 `torch==...`，
> 之后 pip 会从默认 PyPI 拉一个 CPU 版覆盖 CUDA 版，然后你就得到
> `torch.cuda.is_available() == False` 这种玄学问题。

---

## 5. 验收：一条命令比对版本

仓库里带了自检脚本：

```bash
cd /path/to/uav-alert-system
export PYTHONPATH=$PWD

# 推理环境
python -m ml.check_env --profile inference

# 训练环境
python -m ml.check_env --profile training
```

预期输出（示例）：

```text
profile = training（对标 Docker 的 cu124 组合）
组件            期望        实际            结果
python          3.11        3.11            OK
torch           2.5.1       2.5.1           OK
torchvision     0.20.1      0.20.1          OK
ultralytics     8.4.216     8.4.216         OK

torch.version.cuda = 12.4
torch.cuda.is_available() = True
GPU = NVIDIA GeForce RTX 4050 Laptop GPU

环境口径一致 ✅
```

任何一项 MISMATCH 都会返回非 0，可直接写进部署脚本。

---

## 6. 常见坑（按出现频率排序）

| 现象 | 原因 | 处理 |
|---|---|---|
| `torch.cuda.is_available() == False` | 装成了 CPU 版 torch（默认 PyPI） | 用 `--index-url .../cuXXX` 重装；`torch.version.cuda` 必须是 `12.x` |
| `CUDA driver version is insufficient` | 驱动太旧 | 降一档 index（cu126 → cu124 → cu121） |
| `ImportError: libGL.so.1` | `opencv-python`（GUI 版）缺系统库 | 让管理员装 `libgl1 libglib2.0-0`；没有 root 时改用 headless（见下） |
| `cv2` 某些函数莫名报错 | 同时装了 `opencv-python` 和 `headless` 且版本不一致 | 两个锁成同一版本 `4.10.0.84` |
| 训练报 `DataLoader worker ... Bus error` | `/dev/shm` 太小 | 容器里加 `--shm-size=8g`；conda 环境下调 `--workers` |
| 装完 requirements 后 ultralytics 被降版本 | 旧 requirements 还写着 8.3.40 | 已在 2026-12 对齐到 8.4.216；若看到 8.3.40 说明拉了旧代码 |
| 每次推理都打 `'half' is deprecated` | 代码还在传 `half=` | 已改为 `quantize=16`（`ml/infer.py`）；旧代码会刷警告 |

**没有 root、又必须用 GUI 版 opencv 时的兜底**（不推荐，但能跑）：

```bash
python -m pip uninstall -y opencv-python opencv-python-headless
python -m pip install opencv-python-headless==4.10.0.84
# ultralytics 的元数据要求是 opencv-python>=4.6，但 import cv2 用的是同一份文件，
# headless 版可以满足运行；后续 pip 若提示依赖缺失，忽略即可
```

---

## 7. 与 Docker 保持同步的规则

升级任何版本时，**三处一起改**，并更新本文档的版本矩阵：

1. `docker/backend.Dockerfile`（`TORCH_VERSION` / `TORCHVISION_VERSION` / `ultralytics`）
2. `ml/requirements.txt`（`ultralytics`）
3. `docs/server-conda-env.md`（本文档表格）

改完后：

```bash
docker compose build api --build-arg TORCH_INDEX=cu126
docker compose --profile ml build ml
```

服务器 conda 环境按第 3、4 节重装对应包，再跑 `ml.check_env` 验证。

---

## 8. 服务器没有外网时

torch/torchvision 的 wheel 约 2.6 GB，建议在能联网的机器上下载后拷过去：

```bash
# 联网机器（与服务器同 CUDA 版本）
pip download torch==2.5.1 torchvision==0.20.1 \
  --index-url https://download.pytorch.org/whl/cu124 -d /tmp/wheels

# 拷到服务器后离线安装
pip install --no-index --find-links=/tmp/wheels torch==2.5.1 torchvision==0.20.1
```

其余包（ultralytics、numpy 等）体积小，可配国内镜像源；**但 torch 别用清华源**——
实测它对 `download.pytorch.org` 的包会返回空索引，必须直连或离线装。
