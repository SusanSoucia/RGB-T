# 交接：main → 当前版本改动说明

日期：2026-12-21  
基线：`main` / `origin/main` = `59b694f`（docs: AVID 训练计划）  
当前分支：`feature/predictive-roi-tracking`  
安全约束：**没有改 main、没有推送 main；改动只放 feature 分支。**

## 0. 交付状态

- 改动已**本地提交**到 `feature/predictive-roi-tracking`（具体 commit 看 `git log`）；
- 原 GitHub remote 推送因本机 HTTPS token 无效而失败，**当前没有上传到 GitHub**；
- `main` / `origin/main` 仍是 `59b694f`，没有改动；
- 离线交接文件在工作区根目录：
  - `handoff-2026-12-21-main-to-current.patch`
  - `handoff-2026-12-21-main-to-current.bundle`

## 1. 先看这里

如果你是前端组员，重点关注：

1. `frontend/app/pages/task.js` 是本次前端改动最大的文件，和你基于 main 的改动很可能冲突，**不要直接覆盖**；
2. 前端使用了新增的后端字段：
   - `Detection.track_id`
   - `Detection.track_state`（`tentative` / `confirmed` / `static`）
   - `Detection.alert_allowed`
3. 前端调用了新增接口：
   - `POST /api/detect-tasks/{task_id}/cancel`
4. 新增任务终态：
   - `cancelled`（已有 `timeout`）
5. 前端所有 HTML 的脚本版本已 bump 到 `v=20261221a`，用于避免旧 JS 缓存；
6. 视频默认**不再逐帧落 JPEG**，只有告警帧才保存快照；`GET /frames` 的 `has_image` 对视频非告警帧会是 false。视频播放本身使用 `<video>`，不依赖它；如果前端有依赖帧图片的兜底逻辑，需要一起检查。

## 2. main 到当前版本的改动总览

基线 `main` 只有异步任务、WS、任务管理、原版融合（`merge_boxes`），没有：

- 弱对齐双模态融合；
- 轨迹门控；
- 单任务取消/超时；
- 前端轨迹状态/重影合并/播放平滑/live 合并；
- 本次的逐帧性能与快照优化。

当前分支相对 main 是**一次完整提交**（`feat: AVID dual-modal fusion, tracking gate, task controls and live playback fixes`），交接时以 `feature/predictive-roi-tracking` 为准；`main` 保持原样。

改动分为 6 块：

| 块 | 内容 |
|---|---|
| A. 双模态融合 | 新 `fusion.py`，候选 0.01 → 匹配 → RGB 几何 + OR 证据 → 0.25 输出 |
| B. 轨迹门控 | 新 `tracker.py`，tentative/static/confirmed，只有 confirmed 允许告警 |
| C. 检测管线 | 融合/轨迹接入、track 字段持久化、告警门控、帧快照优化 |
| D. 任务保护 | 取消、墙钟超时、`cancelled` 终态、前端取消按钮 |
| E. 前端体验 | track 状态样式、重影合并、rAF 播放重绘、live 轮询合并、缓存版本 |
| F. 文档/脚本/测试 | 实验记录、评估脚本、迁移、backfill、单测 |

## 3. 后端改动明细

### A. 双模态融合

新增 `backend/app/services/fusion.py`：

- 候选低阈值 0.01 出框；
- RGB/IR 一对一贪心匹配：
  - IoU ≥ 0.1 **或** 中心距离 ≤ 0.6 × 框对角线；
  - 尺寸比 ≤ 2.5；
- 匹配对：
  - 几何坐标取 RGB；
  - 置信度使用独立证据 OR：`1 - (1-rgb)(1-ir)`；
- 未匹配框保留；
- 融合后 IoU 0.5 NMS；
- 输出按 `default_confidence=0.25` 过滤。

配置（`backend/app/core/config.py`）：

```dotenv
FUSION_CANDIDATE_CONFIDENCE=0.01
FUSION_MIN_IOU=0.10
FUSION_MAX_DIST=0.60
FUSION_MAX_SIZE_RATIO=2.5
FUSION_DIST_WEIGHT=0.5
FUSION_SCORE_MODE=or
FUSION_GEOMETRY=rgb
FUSION_POST_NMS=0.50
FUSION_BOOST=0.10
```

`backend/app/services/detector.py`：

- 检测器 `conf` 改为 `min(default_confidence, fusion_candidate_confidence)`；
- `Box` 增加 `source_modality` / `track_id` / `track_state` / `track_score` / `alert_allowed`；
- 单模态路径仍按 0.25 输出过滤。

已知结论（不要重复踩）：

- WBF 坐标平均/Avg 分数在 AVID 弱对齐下更差，已放弃；
- 图像相位相关/ECC 配准、center dedup、分数校准、简单 track 去重均试过，**未采用**；
- 当前 fusion 指标（13 val 视频）：旧 fusion mAP50 0.7186 → 新 0.7404；mAP95 0.2369 → 0.2579；recall 0.8448 → 0.8616；bird FPR 0。全量 AP50 0.7811 / AP95 0.2745。

### B. 轨迹门控

新增 `backend/app/services/tracker.py`：

- `SimpleTracker`，状态 `tentative` / `confirmed` / `static` / `lost`；
- 当前参数：
  ```dotenv
  TRACKING_ENABLED=true
  TRACK_CONFIRM_HITS=3
  TRACK_MAX_MISSES=3
  TRACK_GATE_MIN=0.02
  TRACK_MIN_MOTION=0.08
  TRACK_HIGH_SCORE_CONFIRM=0.65
  TRACK_TENTATIVE_SCORE_SCALE=0.5
  TRACK_STATIC_SCORE_SCALE=0.3
  ```
- 只有 `alert_allowed` 的 confirmed 轨迹进入区域告警；
- 检测行写入 `track_id/track_state/alert_allowed`。

数据库：

- 新增迁移 `backend/alembic/versions/a1f2c3d4e5f6_add_track_fields.py`；
- 旧任务回填脚本 `backend/app/scripts/backfill_track_fields.py`。

### C. 管线/前端 API 契约

`backend/app/services/pipeline.py`：

- 使用 `fuse_boxes`（不再使用旧 `merge_boxes`）；
- tracker 在融合后；
- 告警只针对 `alert_allowed`；
- 取消/超时协作式每帧检查；
- 视频默认只保存告警帧快照（`SAVE_ALL_FRAMES=false` 时），图片任务仍保存；
- 逐帧处理：新上传视频 `frame_stride=1`，`MAX_PROCESS_FRAMES=0` 不截断。

`backend/app/schemas/task.py`：

```text
DetectionOut 新增 track_id / track_state / alert_allowed
```

`backend/app/api/media.py`：

- 新上传视频默认 `frame_stride=1`（旧为 5）；
- 已有媒体已通过 DB 设置为 1。

`backend/app/services/frames.py`：

- 帧目录缓存（只创建一次）；
- 快照 JPEG quality 85。

### D. 任务取消/超时

新增：

- `TaskStatus.cancelled`；
- `POST /api/detect-tasks/{task_id}/cancel`；
- `runner.cancel()` 协作式取消事件；
- `TASK_TIMEOUT_S`（0=不限制），每帧检查；
- 取消/超时保留已处理结果；
- 取消后可以重试/删除；
- 前端任务详情页 pending/running 时显示“取消任务”。

相关文件：

- `backend/app/services/runner.py`
- `backend/app/services/pipeline.py`
- `backend/app/api/tasks.py`
- `backend/app/models/enums.py`
- `frontend/app/pages/task.js`
- `frontend/app/common.js`

### E. 非推理性能优化（最近一轮）

实测热态 277 帧任务：

- 优化前：11.69s / 23.7 FPS（非推理 4.97s）；
- 优化后：7.00s / 39.6 FPS（非推理 0.71s）；
- 最新任务 189：7.63s / 36.4 FPS；277/277 帧有框（309 个框）。

原因：`cv2.imwrite` 每帧 JPEG 约 2.98s + 每帧 `mkdir/stat` 约 1.1s。

已做：

1. 视频默认只保存告警帧快照；图片任务仍保存；
2. 帧目录只创建一次；
3. 快照 JPEG quality 85；
4. 新增配置：
   ```dotenv
   SAVE_ALL_FRAMES=false   # true 恢复逐帧保存
   ```

**契约变化**：视频非告警帧 `has_image=false`、`snapshot_path=null`；告警帧仍保存快照；图片任务不受影响。

## 4. 前端改动明细（给组员）

### `frontend/app/pages/task.js`

1. **轨迹状态显示**
   - `confirmed`：实线；
   - `tentative`：橙色虚线，标签“暂定”；
   - `static`：灰色虚线，标签“静态”；
   - 图例/角标；
   - tentative/static 不算侵入告警。

2. **取消任务**
   - 任务 pending/running 时显示“取消任务”按钮；
   - `POST /detect-tasks/{id}/cancel`。

3. **重影合并（演示用）**
   - 新开关：`合并重叠框（演示）`，默认开；
   - 只在画面上合并：中心距离 ≤ 0.30 × 较大框对角线、尺寸比 ≤ 3.0；
   - 优先保留 `alert_allowed`，再按 score；
   - 不改数据库/告警；关闭开关可看全部框。

4. **播放时框不再迟滞**
   - 以前只在 `timeupdate`（约 4Hz）重绘，25fps 下会落后 5–6 帧；
   - 现在 rAF `guardTick` 里调用 `updateOverlay()` + `updateProgress()`；
   - 单帧/拖动仍正常。

5. **live 缺框修复**
   - 以前 `pollFallback` 每 2s 用 DB 快照清空 `frames` / `boxesByFrame`；
   - DB 每 50 帧 commit，会清掉 WS 已推送但未 commit 的新帧，造成间歇性缺框；
   - 现在轮询只做**合并**：
     - `frames` 按 frame_index 合并；
     - 已有 WS boxes 的帧保留 WS 版本；
     - 只补缺失帧；
     - 不再清空。

6. **其他**
   - `cancelled` 纳入 live 结束状态；
   - WS fallback 明确 `LIVE.wsOk=false`。

### `frontend/app/common.js`

- `statusTag` 增加：`cancelled → 已取消`。

### HTML

以下所有页面脚本版本从旧的 `v=20261207*` 或裸引用统一 bump 到 `v=20261221a`：

```text
task.html
tasks.html
upload.html
alerts.html
login.html
register.html
```

原因：此前 `task.js` 改完但版本参数没变，浏览器可能继续使用旧 JS。

## 5. 配置/环境

`.env.example`、`docker-compose.yml` 已补；**`.env` 本身不进 git**，交接时需要按当前运行值同步：

```dotenv
# 当前 AVID 权重
RGB_WEIGHTS=/app/ml/weights/avid_rgb_single_y11s_320.pt
IR_WEIGHTS=/app/ml/weights/avid_ir_single_y11s_320.pt
RGB_IMGSZ=320
IR_IMGSZ=320

DETECTOR_BACKEND=ultralytics
DETECT_DEVICE=0
DETECT_HALF=true
MAX_PROCESS_FRAMES=0
TASK_TIMEOUT_S=0
SAVE_ALL_FRAMES=false

TRACKING_ENABLED=true
TRACK_CONFIRM_HITS=3
TRACK_MAX_MISSES=3
TRACK_MIN_MOTION=0.08
TRACK_HIGH_SCORE_CONFIRM=0.65

FUSION_CANDIDATE_CONFIDENCE=0.01
```

注意：

- 旧 UAV-CB 权重（`rgb_yolo11s_960` / `ir_yolo11s_640`）仍保留，但当前 AVID 演示用 AVID 权重；
- AVID 权重在 UAV-CB 上几乎失效（mAP50 0.006/0.008），不要混用两套权重；
- 老媒体需要确认 `media.frame_stride=1`（当前 DB 已设置）；
- 迁移需要执行：
  ```bash
  cd backend
  alembic upgrade head
  ```
  旧任务可选回填：
  ```bash
  python -m app.scripts.backfill_track_fields
  ```

## 6. 验证/测试

后端：

```text
backend/tests/test_tracker.py  7 个
backend/tests/test_fusion.py   5 个
共 12 个 unittest 通过
```

`backend/tests/test_frames.py` 是 pytest 风格，unittest discover 不会跑；可手动断言。

前端：

```text
node --check frontend/app/pages/task.js  通过
node --check frontend/app/common.js      通过
```

端到端：

- 任务 189（media 128，277 帧）：7.63s / 36.4 FPS，277/277 帧有框，309 detections；
- 任务 188：7.00s / 39.6 FPS；
- API healthy；
- `task.html` 已引用 `task.js?v=20261221a`。

## 7. 如何交接/合并

当前改动在 `feature/predictive-roi-tracking`（基于 main `59b694f`），**不要直接改 main**。

建议组员：

```bash
git fetch origin
git diff main..origin/feature/predictive-roi-tracking --stat
```

如果组员只需要前端：

```bash
git checkout origin/feature/predictive-roi-tracking -- \
  frontend/app/pages/task.js \
  frontend/app/common.js \
  frontend/app/task.html \
  frontend/app/tasks.html \
  frontend/app/upload.html \
  frontend/app/alerts.html \
  frontend/app/login.html \
  frontend/app/register.html
```

但注意：

- 只拿前端时，轨迹字段/取消接口需要后端一起合并，否则前端字段为空/取消接口 404；
- 组员对 main 的本地前端改动建议先 commit，再合并/手动 cherry-pick；
- `task.js` 是冲突高发文件，**以组员前端改动为主，把本分支的 rAF 播放、轮询合并、轨迹样式、重影合并、取消按钮逐段合入**；
- 不要为了省事用本分支整文件覆盖组员 `task.js`。

如果全量合并：

```bash
git fetch origin feature/predictive-roi-tracking
git merge origin/feature/predictive-roi-tracking
```

然后处理 `task.js` 冲突并跑上述验证。

## 8. 已知未做/注意事项

- 图像级 RGB-IR 配准：试过相位相关/ECC/检测反推平移，收益可忽略，未采用；
- 分数校准、中心去重、track-level confirmed 去重、双流 track-level：均试过，检测 AP 不占优，未采用；
- 重复轨迹/重影：目前是**前端显示层合并**，真正 track-level 合并还未做；
- 告警区域 37 当前没有覆盖目标（目标中心 y≈0.525–0.613，区域 y≈0.67–0.76），所以任务 176/189 没告警；演示前需调整区域（见 `docs/demo-improvement-plan.md`）；
- 视频 `has_image` 语义有变化，前端若依赖帧图片回退需验证；
- 任务取消/超时只在单 worker 进程内协作式检查，不是强制杀线程；
- 演示计划文档：`docs/demo-improvement-plan.md`（仅计划，未实现演示模式/轨迹线/一键预设）。
