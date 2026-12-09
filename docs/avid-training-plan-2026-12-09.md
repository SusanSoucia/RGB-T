# AVID 检测模型：现状诊断与下一步训练计划

> 日期：2026-12-09 ｜ 对应问题：UAV-CB 训出的 yolo11s 在 AVID 演示视频上效果极差；UAV-CB 无负样本导致误识别。
> 结论先行：**不要继续在 UAV-CB 模型上为 AVID 调阈值/调 imgsz**，这是跨域失效；正确做法是训练 AVID 域模型，同时先把演示输入和自适应选择器的两个工程坑修掉。

---

## 0. 一分钟版

1. **当前模型在 AVID 上不是“差一点”，是跨域失效**：RGB AP50 = 0.006、recall@0.25 = 0；IR AP50 = 0.073、bird 帧误报率 83%。调阈值救不回来。
2. **AVID 本身是可学的**：现成的 yolo11n@320、只训 12 轮，AVID val mAP50 ≈ 0.76–0.83，drone AP50 ≈ 0.81；在留出的 `DRONE_096206` 上 recall = 98%。说明差的不是 AVID，是“模型没在 AVID 上训过”。
3. **演示链路本身有两个大坑**：
   - `avid_DRONE_057167_full.mp4` 是 **RGB | IR 左右拼接**（640×256），不是单路 RGB。把它当 RGB 喂检测器，模型看到一半红外画面。
   - 自适应选择器会把 320×256 的 AVID 帧判成“清晰度低 → fusion”：13 条 AVID val 序列里 **12 条首帧被判 fusion**（sharpness 35–107，阈值 100；UAV-CB 的 1920×1080 帧是 1000–3000 量级）。
4. **下一步顺序**：先换 AVID 模型 + 单模态视频 + 强制 RGB（今天能演示）→ 再正式训 yolo11s@320（本周）→ 有余力再做 640/联合训练/场景隔离实验（报告用）。
5. **两套权重，不要一套**：AVID 权重负责演示；UAV-CB 权重保留作为同域 benchmark（当前 test：RGB 0.939 / IR 0.923，标准 AP 口径）。不要在报告里拿 UAV-CB 的数字去说 AVID。

---

## 1. 实测现状（所有数字来自本机复核）

### 1.1 UAV-CB 同域测试（不是跨域）

| 模型 | 数据 | P | R | mAP50 | mAP50-95 |
|---|---|---|---|---|---|
| yolo11s RGB @960 | UAV-CB test 689 张 | 0.955 | 0.887 | **0.939** | 0.624 |
| yolo11s IR @640 | UAV-CB test 689 张 | 0.963 | 0.864 | **0.923** | 0.592 |

> 上表用 `conf=0.001, iou=0.7`（Ultralytics 标准 AP 口径）；用 `conf=0.25` 截断会得到偏低的 0.891/0.882，报告里不要混用。

> 6/2/2 的 train/val/test 是同一批 10 条序列内按文件名连续切块，test 与 train 同场景/同机位。它是 **in-domain** 数字，不是“跨场景泛化”。
> 我抽查了编号相邻的 `building_visible_1_000580/000581`，时间戳差 104 秒、构图也不同——这批图**不是连续视频帧**，所以不要把“相邻帧泄漏”当成主因。真正的问题是：模型只在 UAV-CB 的传感器/尺度/背景上学过。

### 1.2 UAV-CB → AVID 跨域（现有生产权重）

样本：AVID val 中 100 张 drone 帧 + 100 张 bird 帧；conf=0.25 时统计。

| 模型 | drone AP50 | drone AP50-95 | Recall@0.25 | bird 帧误报率 |
|---|---|---|---|---|
| UAV-CB RGB @960 | **0.006** | 0.001 | **0.000** | 0.000 |
| UAV-CB IR @640 | **0.073** | 0.009 | 0.150 | **0.830** |

> RGB 基本全漏；IR 有一点召回但鸟帧 83% 会出框。这就是“没有负样本 + 跨域”的典型表现。

### 1.2b 反向跨域（AVID → UAV-CB），同样是 0

样本：UAV-CB test 前 100 张；AVID 权重取 `avid_work/runs/{rgb320,ir320}`；只统计 AVID 的 drone 类（class 1），与 UAV-CB 的 drone GT 匹配，IoU≥0.5 算命中。

| 模型 | imgsz | 有 drone 类预测的帧 | 预测框数 | Recall | 最大 IoU |
|---|---|---|---|---|---|
| AVID RGB | 320 | 0/100 | 0 | **0.000** | — |
| AVID RGB | 640 | 77/100 | 139 | **0.000** | <0.5 |
| AVID RGB | 960 | 17/100 | 27 | **0.000** | 0.130 |
| AVID IR | 320 | 9/100 | 12 | **0.000** | <0.5 |
| AVID IR | 960 | 23/100 | 58 | **0.000** | 0.000 |

> 结论：**域差是双向的**。AVID 模型在 UAV-CB 上不是“完全不输出”，而是输出的框定位完全不对（640 时 77% 的帧有框，但没有一个 IoU≥0.5）。所以“两个模型各自很强”不等于“任意一个能泛化到对方域”。

### 1.3 AVID 同域基线（现成的快速实验）

数据：AVID 官方视频级划分（train 102 视频 / 28,790 帧；val 13 视频 / 3,250 帧），2 类 `bird/drone`，yolo11n@320，12 轮。

| 模型 | val mAP50 | drone AP50 | bird AP50 | 备注 |
|---|---|---|---|---|
| yolo11n RGB @320 | 0.763（自定义 AP 口径）/ 0.826（训练日志） | **0.809** | 0.717 | 12 轮、早停 |
| yolo11n IR @320 | 0.577 | 0.556 | 0.597 | 明显弱于 RGB |
| 结果级融合 WBF | 0.613 | 0.675 | 0.552 | 不如 RGB 单模态 |
| RGB+IR 补漏 | **0.773** | 0.808 | 0.738 | 只比 RGB 高一点 |

**分序列抽测**（同一模型，imgsz=320，conf=0.25，IoU=0.5）：

| 序列 | drone recall | 说明 |
|---|---|---|
| `DRONE_096206`（val） | **0.980**（199/203） | 推荐做演示 |
| `DRONE_083193`（val） | 0.996（247/248） | 也很好 |
| `DRONE_089199`（val） | 0.949（188/198） | 很好 |
| `DRONE_087197`（val） | 0.391（104/266） | 弱，长训后应改善 |

**尺度必须匹配**：同一个 320 训出的模型，在 `DRONE_089199` 上用 640 推理，recall 从 0.949 掉到 **0.439**。所以“训练 320、推理 960”这种混搭不可取。

### 1.4 AVID 演示素材的问题

- `avid_DRONE_057167_full.mp4`：640×256，左 RGB、右 IR 的拼接视频；来自 AVID **train** 的 `DRONE_057167`。
- `avid_DRONE_057167_zoom.mp4`：480×240，左右各 240×240，是 4 倍最近邻放大的裁剪。
- 这两个文件都**不能作为单路检测输入**。系统的上传接口是 `file` + 可选 `ir_file`（成对），不是“一个文件里塞两路”。
- 如果只上传拼接视频到 RGB 槽位：检测器看到的是 640×256，其中右半是红外；目标还在左半被 2× 放大。域差被进一步放大。
- 如果拆成两个文件成对上传：`selector` 又会因为 320×256 的 sharpness < 100 判成 fusion，把 UAV-CB 的弱 IR 模型拉进来。

### 1.5 数据事实

| 项 | UAV-CB | AVID |
|---|---|---|
| 分辨率 | 1920×1080 | 320×256 |
| 目标几何边长（中位） | 55.5 px（p10 31.2 / p90 107.3） | 13.3 px（p10 11.5 / p90 17.4） |
| 目标面积占比（中位） | 0.15% | 约 0.17% |
| 类别 | 只有 drone（单类） | bird + drone |
| 空帧/负样本 | **0 张**（3393 张全部恰好 1 个 drone） | 没有“纯背景”空帧；但有 4 个 bird val 视频、36 个 bird train 视频可当 hard negative |
| 视频级划分 | 无（同 10 条序列切块） | 官方 102/13 视频级，无泄漏 |

> 目标**相对面积**其实接近，但**绝对像素**差 4 倍、传感器/背景/形态完全不同；UAV-CB 的 drone 有可见旋翼形状，AVID 的 drone 多数只是一个亮点。模型学到的“形状线索”在 AVID 上不存在。

---

## 2. 根因

1. **域差（主因）**：传感器、镜头、高度、分辨率、目标绝对尺寸、背景、标注习惯都不同。UAV-CB 模型在 AVID 上 AP50≈0 是正常的跨域结果，不是训练 bug。
2. **没有负样本概念**：UAV-CB 单类、3393 张全部有 drone，模型从没见过“画面里没有无人机”。IR 模型把鸟的热点当 drone（83% 鸟帧误报）。
3. **演示输入不对**：左右拼接 + 2×/4× 最近邻放大 + 320 训练却 960 推理；任何一个都会显著掉点。
4. **选择器标定不对**：sharpness 阈值 100 是按 1920×1080 调的；320×256 的 AVID 帧天然低（35–107），12/13 序列被判 fusion。fusion 又会引入弱 IR 模型和鸟误报。
5. **评价口径缺失**：UAV-CB test 0.939 是同域；AVID 没有单独的 FPR/逐序列 recall 口径，导致“看起来还行”和“演示翻车”同时存在。

### 2.1 泛化不是二元：先分清是哪一层

| 层级 | 含义 | 现在的情况 |
|---|---|---|
| L1 同视频相邻帧 | 同一段视频内插值式泛化 | AVID 官方视频级划分，不做帧级随机划分；这一层不适用 |
| L2 同域新视频 | 同一传感器/场景类型，未见过的视频 | **AVID 模型：已证明**（13 条 val 视频 mAP50 0.76–0.83，部分序列 recall 98%） |
| L3 新场景/新机位 | 同一数据集，换背景/机位 | UAV-CB 的 test 是同 10 条序列切块，**未证明**；需要 leave-one-scene-out |
| L4 跨传感器/分辨率/数据集 | UAV-CB ↔ AVID 这种 | **两个方向都≈0**，见 1.2 / 1.2b |
| L5 跨模态 | RGB ↔ IR | 两个单模态各有权重；结果级融合 0.773，不等于跨域泛化 |

所以准确的说法不是“这两个模型没有泛化能力”，而是：

> **它们有 L2 的域内泛化，没有 L4 的跨域泛化。**
> 两个模型方案把“跨域泛化”问题转化成了“运行时该选哪个模型”的路由问题，而不是真的让某一个模型变强了。

如果验收/论文要求“一个模型跨域”，必须做联合训练或域适应；如果只要求演示稳定，两套专用权重 + 明确的路由/配置是合理工程方案，但不能在报告里把它写成“泛化能力”。

---

## 3. 下一步：按优先级执行

### P0（今天，2–4 小时）：让演示先跑起来

**目标**：在 AVID 的留出序列上跑通“无人机进入区域 → 告警”，不改模型训练。

1. **换成 AVID 权重**
   - 把 `avid_work/runs/rgb320/weights/best.pt` 复制为 `uav-alert-system/ml/weights/avid_rgb_y11n_320.pt`（IR 同理）。
   - 环境变量改为：
     ```yaml
     RGB_WEIGHTS: /app/ml/weights/avid_rgb_y11n_320.pt
     IR_WEIGHTS:  /app/ml/weights/avid_ir_y11n_320.pt
     RGB_IMGSZ: 320
     IR_IMGSZ:  320
     ```
   - **训练/推理 imgsz 必须一致**，不要沿用 960/640。

2. **加类别过滤（必须）**
   AVID 权重是 2 类 `bird/drone`，后端目前会把 bird 也当检测框。在 `ml/infer.py` 的 `detect()` 里按 `class_name` 过滤：
   ```python
   KEEP = {"drone", "uav"}
   ...
   name = str(names.get(int(b.cls[0]), "uav"))
   if name not in KEEP:
       continue
   ```
   这样 UAV-CB 权重（drone/uav）和 AVID 权重（bird/drone）都能用，不用改数据库或接口。

3. **做单模态演示视频**
   - 推荐用 AVID **val** 的 `DRONE_096206`（203 帧，320×256，25fps，约 8 秒），不要再用 train 的 `DRONE_057167`。
   - 分别导出 `avid_096206_rgb.mp4` 和 `avid_096206_ir.mp4`（同一帧序、同一 fps），**不要左右拼接**。
   - 目标轨迹：从 (0.51, 0.96) 到 (0.10, 0.61)；建议区域画成 **x 15%–55%、y 50%–85%**，目标在第 22 帧左右从下方进入，之后 121 帧都在区域内。现成模型在该序列 recall 0.980。
   - 如果只想演示 RGB：只上传 RGB 文件，`has_ir=False`，selector 会强制走 rgb，绕开 fusion 坑。
   - 如果要展示 RGB/IR 双路：成对上传，但在页面上**手动选 rgb 模式**（白天场景），不要让 auto 选 fusion。
   - 展示用的放大视频可以用 Lanczos/双三次放大 2–4 倍，但检测输入仍按 320 处理；不要用最近邻放大的拼接图。

4. **验收**
   - 上传 `DRONE_096206` RGB → 区域 → 检测，看第 22 帧左右出现进入告警，且后续帧框连续。
   - 同一模型跑 13 条 val 序列，记录每条 recall（至少不低于 0.90；087197 可接受偏差但要知道）。
   - 鸟视频 `BIRD_03897` 跑一遍，drone 类不应出框（当前快速模型为 0/289）。

5. **选择器临时处理**
   - 演示阶段：手动 `requested_mode=rgb`，或只上传 RGB。
   - 正式修复（P1）：把 `ImageStats.sharpness` 改为在**固定尺寸**（如长边 640）上计算，再重新标定阈值；否则 320×256 输入永远被判“糊”。
   - 这不是模型问题，不要用“换更大的模型”掩盖它。

### P1（本周，1–3 天）：正式训练 AVID 域模型

**目标**：yolo11s 在 AVID val 上 drone AP50 ≥ 0.85，最差序列 recall ≥ 0.90，鸟帧 FPR ≤ 2%，纯背景 FPR ≤ 5%。

#### 数据

- 用 AVID 官方视频级划分：train 102 视频 / 28,790 帧，val 13 视频 / 3,250 帧；**不要**把 val 帧拆进 train。
- 保留 2 类 `bird/drone`。bird 既是负样本也是可报告类别；部署时用 `KEEP={"drone"}` 过滤。
- 加纯背景负样本：SkyFinder 空天空 / 自录空机位 / 无无人机楼顶，目标 3,000–5,000 张，空 label。
  - 第一轮先直接加；第二轮用当前模型在背景池上跑 `conf=0.05`，把得分 >0.25 的帧挑出来做 hard negative，再训一次。
- 如果不想改后端，也可以做 **1 类版本**：把 bird 框删掉、图保留为空 label，得到单类 `drone` 权重；但会失去 bird AP 这个诊断指标，不推荐作为主模型。
- 不要用 UAV-CB 的 3393 张做 AVID 训练主数据；它们的尺度和背景会把模型拉回去。可以作为“联合训练/域适应”的消融项。

#### 先做低成本 screening（不要直接上 100 轮）

| 实验 | 目的 | 成本 |
|---|---|---|
| A：yolo11s @320，25–30 轮 | 基线，确认 s 比 n 强 | ~2 h |
| B：yolo11s @640，25–30 轮 | 看放大是否真的提升小目标 | ~6–8 h（可隔夜） |
| C：UAV-CB 权重初始化 → AVID 微调 @320，25 轮 | 看负迁移/正迁移 | ~1.5 h |

选择标准：**drone AP50、最差序列 recall、bird FPR、单帧耗时**四项一起看。若 640 没有明显提升，就用 320（原生分辨率，最快，演示最稳）。

#### 正式训练（以 320 为例）

```bash
cd /mnt/c/Users/susan/Documents/deepseek-harness/default-workspace/uav-alert-system

~/miniconda3/envs/uav/bin/python ml/train.py \
  --data /home/susan/MySpace/codeSpace/avid_work/rgb.yaml \
  --model /home/susan/MySpace/codeSpace/uav/yolo11s.pt \
  --imgsz 320 --batch 16 --epochs 100 --patience 20 \
  --name avid_rgb_y11s_320 \
  --project /home/susan/MySpace/codeSpace/avid_work/runs
```

- 6GB 显存：320 用 batch 16–32；640 用 batch 8；OOM 先降 batch，不要降 imgsz。
- 先跑 50 轮看曲线；若 drone AP50 和最差序列 recall 已达标，可以早停，不必硬跑 100 轮。
- `ml/train.py` 已经默认 `amp=True`、`cos_lr=True`、`close_mosaic=10`、`deterministic=True`；这些保持。
- 建议加：`scale=0.3`（默认 0.5 会把 13px 目标缩到 6px 以下）、`erasing=0.1`（默认 0.4 可能擦掉小目标）、IR 的 `hsv_h=0, hsv_s=0`。
- 先训 RGB；IR 同流程，`ir.yaml` + `--name avid_ir_y11s_320`。IR 若明显弱，先保证 RGB 演示，IR 只做报告。

#### 期望

- yolo11n@320 已经 drone AP50 0.81；yolo11s + 100 轮 + 负样本，合理目标 **0.85–0.90**。
- 最差序列 `DRONE_087197` 从 0.39 提到 0.9 以上，比总 mAP 更能说明模型真的可用了。
- 如果 320 稳定但 087197 仍差，再跑 640 版本；不要用 320 权重直接上 640 推理。

### P2（与 P1 并行/之后，报告用）

1. **UAV-CB 保留为同域 benchmark**：当前 test 0.939（RGB）/0.923（IR）。报告里注明“同场景 in-domain”，不要拿它当跨场景泛化。
2. **补一个场景隔离实验**（可选但建议）：UAV-CB 只有 5 类场景 × 2 条序列，做 leave-one-scene-out（5 折，每折训 8 条/测 2 条），给出 mean±std。若时间不够，至少用“留一条序列”做一次，证明不是完全靠背景记忆。
3. **跨域对照表**（这是报告里最有说服力的一张）：
   - UAV-CB-only → AVID：RGB 0.006 / IR 0.073，鸟帧 FPR 0.83
   - AVID-only：yolo11n 0.81 → yolo11s 目标 0.85+
   - UAV-CB 初始化 + AVID 微调：看是否比 COCO 初始化更好
   - 结果级 RGB+IR 融合：0.773（已测）
4. **负样本/FPR 表**：bird 4 条 val 视频 + 背景池，报 frame-level FPR、每帧误报数、在 FPR≤2% 时的 recall。
5. **自适应选择器**：用固定尺寸重算 sharpness 后重新标定阈值；报告“修正前 12/13 判 fusion，修正后 X/13 判 rgb”。这本身就是一个可写进报告的工程发现。
6. **如果老师要求“一个模型跨域”，做这组对照，不要只训两套就交**：

| 组 | 训练方式 | 期望 |
|---|---|---|
| A | UAV-CB-only | UAV-CB 强，AVID≈0 |
| B | AVID-only | AVID 强，UAV-CB≈0 |
| C | AVID + UAV-CB 联合，按域均衡采样 | 两边都下降一点，但跨域不崩 |
| D | UAV-CB 预训练 → AVID 微调（低 lr） | AVID 强，UAV-CB 可能遗忘 |
| E | AVID 预训练 → UAV-CB 微调（低 lr） | UAV-CB 强，AVID 可能遗忘 |

评价必须同时在 **UAV-CB test** 和 **AVID val** 上跑，报告“域内/跨域”两列；只看一边会得出错误结论。联合训练不是银弹：AVID 28.8k vs UAV-CB 3.4k，直接混合会被 AVID 淹没，需要按域重采样/加权，或者用两阶段微调。

---

## 4. 代码/配置落点

| 位置 | 改动 | 说明 |
|---|---|---|
| `ml/infer.py` | `detect()` 加 `KEEP={"drone","uav"}` 类名过滤 | AVID 2 类权重只输出 drone；UAV-CB 不受影响 |
| `backend/app/services/selector.py` / `imaging.py` | sharpness 改为固定尺寸计算，重新标定 100 | 否则 320×256 永远 fusion |
| `.env` / `docker-compose.yml` | AVID profile：`RGB_WEIGHTS`/`IR_WEIGHTS`/`RGB_IMGSZ=320`/`IR_IMGSZ=320` | 建议用 `.env.avid` + `docker compose --env-file .env.avid up -d`，保留原 `.env` 给 UAV-CB |
| `ml/weights/` | 新增 `avid_rgb_y11s_320.pt`、`avid_ir_y11s_320.pt` | 旧权重改名为 `uavcb_*`，避免覆盖 |
| 演示素材 | 新生成单模态 `avid_096206_rgb.mp4` / `_ir.mp4` | 不要用左右拼接视频作为检测输入 |

**最小过滤补丁**（`ml/infer.py`，约 118 行循环内）：

```python
KEEP_CLASSES = {"drone", "uav"}

for b in r.boxes:
    name = str(names.get(int(b.cls[0]), "uav"))
    if name not in KEEP_CLASSES:
        continue
    ...
```

如果不想改 `ml/infer.py`，退路是训 1 类 AVID 权重（bird 变空 label）；但这样报告里就没有 bird AP/FPR 的细粒度指标。

---

## 5. 验收清单

- [ ] AVID val：drone AP50、AP50-95、Recall@工作阈值、bird 帧 FPR、背景 FPR、逐序列 recall
- [ ] 最差序列 recall ≥ 0.90；最长连续漏检帧数记录
- [ ] 演示：`DRONE_096206` RGB 单模态，区域 x 15–55% / y 50–85%，第 22 帧左右进入告警
- [ ] 鸟视频 `BIRD_03897` 不产生 drone 告警
- [ ] UAV-CB test 数字保留，并在报告注明“同域”
- [ ] 训练可复现：`args.yaml`、数据 YAML、划分清单、seed、imgsz、conf、IoU 全部记录
- [ ] 选择器修正前后对比（12/13 fusion → ?）

---

## 6. 需要拍板的两件事

1. **一套权重还是两套？** 建议两套：AVID 权重用于演示；UAV-CB 权重用于 benchmark。若必须一套，下一步做 AVID+UAV-CB 联合训练，但会牺牲一方，且不要让它阻塞本周演示。
2. **有没有纯背景素材？** 没有的话先用 AVID 的 bird 视频 + 自录空场景；纯背景 FPR 只能部分说明。SkyFinder 是最低成本的补充。

---

## 7. 时间建议（距 1/10 交付）

| 日期 | 做什么 |
|---|---|
| 12/09–12/10 | P0：AVID 权重 + 单模态视频 + 类过滤 + 强制 RGB，演示跑通 |
| 12/10–12/11 | AVID yolo11s@320 训练 + val 评估；选工作阈值 |
| 12/12–12/14 | 640/初始化 screening；负样本/hard negative；最差序列补强 |
| 12/15–12/19 | 集成到系统、全链路验收、录制备份视频；UAV-CB 场景隔离实验（若时间） |
| 12/20–12/31 | 冻结模型、报告图表、文档；不再改训练集 |
| 01/01–01/10 | 缓冲、答辩材料、演示彩排 |

---

## 8. 关键证据文件

- UAV-CB 训练/权重：`/home/susan/MySpace/codeSpace/uav/runs/detect/{rgb_yolo11s_960,ir_yolo11s_640}`
- AVID 快速实验：`/home/susan/MySpace/codeSpace/avid_work/runs/{rgb320,ir320}`
- 跨域评估日志：`avid_work/cross3.log`、`eval.log`
- AVID 数据：`/home/susan/MySpace/codeSpace/AVID`（官方视频级 split）
- 现有演示素材：`avid_DRONE_057167_full.mp4`（拼接，train 序列）
- 选择器：`backend/app/services/selector.py`、`imaging.py`
- 推理入口：`ml/infer.py`、`backend/app/services/detector.py`

---

## 9. 服务器训练环境配置（2026-12-09 补充）

> 服务器上最容易翻车的不是模型，是 **torch 装成 CPU 版**、**DataLoader 共享内存不够**、**YAML 里还写着本机 WSL 路径**。先按下面顺序验收，再跑长训练。

### 9.1 先确认三件事

```bash
nvidia-smi                 # 显卡型号、显存、Driver Version、CUDA Version
docker --version           # 有 Docker 就走 A；没有就走 B
nvidia-smi -L              # 多卡时记下编号
```

把这三行输出发我，我可以按显存给你定 batch/imgsz。

### 9.2 路线 A：Docker（推荐，复现最稳）

服务器需要 **NVIDIA Container Toolkit**。先验证 GPU 直通：

```bash
docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi
```

能出显卡后再构建训练镜像（首次约 7GB）：

```bash
cd /opt/uav-alert-system
docker build -f docker/ml.Dockerfile -t uav-alert-ml:dev .
docker run --rm --gpus all uav-alert-ml:dev \
  python -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

启动训练容器：

```bash
docker run -it --rm --gpus all --shm-size=8g \
  -v /data/AVID:/data/AVID:ro \
  -v /data/avid_work:/data/avid_work \
  -v /data/runs:/workspace/runs \
  -v /opt/uav-alert-system/ml:/workspace/ml \
  uav-alert-ml:dev bash
```

> 版本口径（2026-12 已对齐）：`ml/requirements.txt` 已把 `ultralytics` 锁到 **8.4.216**，与推理镜像 `uav-alert-api:dev` 一致；训练镜像的 torch 仍由基础镜像提供（2.5.1 + cu124），推理镜像是 2.14.1 + cu126。**ultralytics 必须一致，torch 允许不同但要在报告里写明**。
>
> ⚠️ 改完 `ml/requirements.txt` 后必须重建训练镜像，旧镜像里还是 8.3.40：
> `docker compose --profile ml build ml`。重建后跑任何 AVID 基线，结果才能和本机/推理镜像比较。

### 9.3 路线 B：主机 conda/venv（迭代快）

```bash
conda create -n uav-train python=3.11 -y
conda activate uav-train

# 完整版本口径（驱动→CUDA index 对照、profile A/B）见 docs/server-conda-env.md
# 一行脚本（--dry-run 可先看命令）：
bash scripts/setup_conda_env.sh --profile training --cuda-index cu124

# 等价的手工命令：
pip install torch==2.5.1 torchvision==0.20.1 \
  --index-url https://download.pytorch.org/whl/cu124
pip install -r ml/requirements.txt      # 不含 torch，已锁 ultralytics 8.4.216

# 验收（版本不一致会返回非 0）
PYTHONPATH=. python -m ml.check_env --profile training
```

无显示器时加 `export MPLBACKEND=Agg`，避免 matplotlib 报错。

### 9.4 数据和路径（必须改成本机以外的路径）

- 本地 AVID 约 **1.7GB**（images 516MB + labels 127MB，其余是 metadata/git）；UAV-CB 约 **5.8GB**。
- 只训 AVID 就只传 AVID，别把 `runs/` 和 `.git` 一起传。

```bash
# 从本机 WSL 推到服务器（示例）
rsync -avP --exclude='.git' /home/susan/MySpace/codeSpace/AVID user@server:/data/AVID
rsync -avP /home/susan/MySpace/codeSpace/uav/yolo11s.pt user@server:/data/weights/
```

服务器上重建 `avid_work`（不要直接复用本机 YAML 里的 `/home/susan/...`）：

```bash
AVID=/data/AVID
WORK=/data/avid_work
mkdir -p "$WORK"/yolo_rgb/{images,labels} "$WORK"/yolo_ir/{images,labels}
cp -al "$AVID/images/rgb/train" "$WORK/yolo_rgb/images/train"
cp -al "$AVID/images/rgb/val"   "$WORK/yolo_rgb/images/val"
cp -al "$AVID/labels/train"     "$WORK/yolo_rgb/labels/train"
cp -al "$AVID/labels/val"       "$WORK/yolo_rgb/labels/val"
# IR 同理
cat > "$WORK/rgb.yaml" <<EOF
path: $WORK/yolo_rgb
train: images/train
val: images/val
names:
  0: bird
  1: drone
EOF
```

> `cp -al` 是硬链接；AVID 和 `avid_work` 必须在同一文件系统，否则会退化成复制（也能跑，只是占双份空间）。

### 9.5 冒烟测试（先 2 轮，不要直接 100 轮）

```bash
cd /opt/uav-alert-system
python ml/train.py \
  --data /data/avid_work/rgb.yaml \
  --model /data/weights/yolo11s.pt \
  --imgsz 320 --batch 8 --epochs 2 \
  --name smoke_rgb --project /data/runs --workers 4
```

验收点：

- 日志里 `CUDA 可用: True`、GPU 名称正确；
- `nvidia-smi` 显存占用合理（没有一上来就 OOM）；
- 2 轮能正常结束，`runs/smoke_rgb/weights/last.pt` 存在；
- 没有 `DataLoader worker ... Bus error`（有就加 `--shm-size` 或降 `--workers`）。

### 9.6 正式训练参数（按显存起步，再往上加）

| 显存 | `imgsz=320` 建议 batch | `imgsz=640` 建议 batch |
|---|---|---|
| 8GB | 16–32 | 8 |
| 12–16GB | 32–64 | 8–16 |
| 24GB | 64–128 | 16–32 |
| 40GB+ | 128+ | 32–64 |

先用表里下限跑 1–2 轮，看 `nvidia-smi` 显存占用再往上加；**OOM 先降 batch，不要降 imgsz**。

```bash
# RGB 正式训练（后台跑，别被 SSH 断开）
tmux new -s uav
cd /opt/uav-alert-system
python ml/train.py \
  --data /data/avid_work/rgb.yaml \
  --model /data/weights/yolo11s.pt \
  --imgsz 320 --batch 32 --epochs 100 --patience 20 \
  --name avid_rgb_y11s_320 --project /data/runs --workers 8 \
  2>&1 | tee /data/runs/avid_rgb_y11s_320.train.log
```

IR 把 `rgb.yaml` 换 `ir.yaml`、`--name` 换 `avid_ir_y11s_320` 即可。

### 9.7 监控/恢复

```bash
watch -n 2 nvidia-smi
tail -f /data/runs/avid_rgb_y11s_320/results.csv
```

断点续训要用 `last.pt`，不是重新拿 `yolo11s.pt`：

```bash
python ml/train.py --data /data/avid_work/rgb.yaml \
  --model /data/runs/avid_rgb_y11s_320/weights/last.pt \
  --resume --project /data/runs --name avid_rgb_y11s_320
```

### 9.8 服务器常见坑

| 现象 | 原因 | 处理 |
|---|---|---|
| `torch.cuda.is_available() == False` | 装成了 CPU 版 torch | 用 `--index-url .../cu124` 重装；不要先装 requirements 再装 torch |
| `ImportError: libGL.so.1` | 非 headless opencv 缺系统库 | `apt install libgl1`，或只用 `opencv-python-headless` |
| `DataLoader worker ... Bus error` | `/dev/shm` 太小 | Docker `--shm-size=8g`；或降 `--workers` |
| `CUDA out of memory` | batch/imgsz 太大 | 降 batch；320 下先保 imgsz，不要为了省显存降到 160 |
| 训练很慢、GPU 利用率低 | I/O/worker 不足 | 增 `--workers`（8–16），数据放本地盘而不是网络盘 |
| 下载 `yolo11s.pt` 失败 | 服务器无 GitHub 外网 | 本机传 `yolo11s.pt`（19MB）到 `/data/weights/`，`--model` 指它 |
| 关了 SSH 训练就停 | 没用 tmux/nohup | 用 `tmux`；或 `nohup ... &` |

### 9.9 跑完先交这三个数

1. `runs/<name>/args.yaml`（完整超参）
2. `results.csv` 最后一行 + 最佳 epoch
3. AVID val 的 drone AP50、最差序列 recall、bird FPR

