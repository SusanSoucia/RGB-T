# 自适应模态选择改进（2026-12-22）

## 改进前

`selector.py` 只看**第一帧 RGB** 的亮度/对比度/清晰度：

```text
亮度 < 40 → IR
对比度 < 25 或 清晰度 < 100 → fusion
否则 → RGB
```

问题：

1. 首帧黑屏/转场/瞬间模糊会误判；
2. RGB 很暗时直接切 IR，但不检查 IR 是否也可用（IR 糊/低对比也切）；
3. 选择证据只有 reason，没有把原始统计落库；
4. 只统计第一帧，无法体现视频整体质量。

## 改进后

### 1. 多帧中位统计

- `SELECTOR_SAMPLE_FRAMES=5`（默认）：视频先取前 5 帧，分别算 RGB / IR 的 brightness/contrast/sharpness，按指标取中位数；
- 图片任务固定 1 帧；
- 这 5 帧照常进入后续检测，不丢帧；
- 证据里记录 `sample_count` 和 RGB/IR 两组统计。

### 2. IR 质量门控

新增：

```dotenv
SELECTOR_IR_MIN_CONTRAST=8
SELECTOR_IR_MIN_SHARPNESS=4
```

当 RGB 很暗、本来想切 IR 时：

- IR 达到阈值：`IR`；
- IR 不足：降级到 `fusion`，不再盲目只跑 IR；
- IR 无统计（旧行为兼容）：仍走 `IR`。

其余决策保持：

```text
RGB 正常 → RGB
RGB 对比度/清晰度差 → fusion
只有 RGB → RGB
只有 IR → IR
```

### 3. 选择证据持久化

新增 `detect_tasks.decision_evidence`（Text，JSON 字符串）：

```json
{
  "sample_count": 5,
  "has_rgb": true,
  "has_ir": true,
  "stats_rgb": {"brightness": 124.0, "contrast": 27.9, "sharpness": 9.5},
  "stats_ir":  {"brightness": 98.8, "contrast": 43.1, "sharpness": 18.7},
  "thresholds": {"dark": 40, "contrast": 25, "sharpness": 100,
                 "ir_min_contrast": 8, "ir_min_sharpness": 4},
  "ir_quality": {"contrast_ok": true, "sharpness_ok": true, "usable": true}
}
```

- 手动模式也记录 `manual=true` 和统计；
- `TaskOut.decision_evidence` 返回；
- 任务页新增“查看选择依据（采样帧统计 / 阈值）”折叠区。

### 4. 迁移

```text
backend/alembic/versions/b2c3d4e5f6a7_add_decision_evidence.py
down_revision: a1f2c3d4e5f6
```

执行：

```bash
cd backend
alembic upgrade head
```

## 验证

- 单元测试新增 `backend/tests/test_selector.py`（14 个）：
  - 单模态、双模态可用性；
  - 低照度 + 好 IR → IR；
  - 低照度 + 坏 IR → fusion；
  - RGB 质量差 → fusion；
  - AVID 典型统计 → fusion；
  - 多帧 median、手动模式校验。
- 全部 backend unittest：26 个通过（原 12 + 新 14）。
- 真实任务 191（media 130，277 帧）：
  - `actual_mode=fusion`；
  - `decision_evidence.sample_count=5`；
  - RGB sharpness 9.5、IR contrast 43.1/sharpness 18.7；
  - `frames_processed=277`，没有因为预采样丢帧；
  - elapsed 8176ms / inference 7252ms。
- `node --check task.js` 通过；`task.html` 引用 `v=20261222a`。

## 文件

- `backend/app/core/config.py`
- `backend/app/services/imaging.py`（`ImageStats.median`）
- `backend/app/services/selector.py`
- `backend/app/services/pipeline.py`
- `backend/app/models/detect.py`
- `backend/app/schemas/task.py`
- `backend/alembic/versions/b2c3d4e5f6a7_add_decision_evidence.py`
- `frontend/app/pages/task.js` / `task.html`
- `backend/tests/test_selector.py`
- `.env` / `.env.example` / `docker-compose.yml`

## 仍未做

- 选择器仍是规则式，不是学习式；
- 不会根据检测结果反馈重新选模态；
- 不会逐帧/分段切换；
- 阈值仍是经验值，尚未用独立数据标定。
