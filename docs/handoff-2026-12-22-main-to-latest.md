# 交接：main → 2026-12-22 最新版（累计）

日期：2026-12-22  
基线：`main` / `origin/main` = `59b694f`  
最新提交：包含本文档的 feature/predictive-roi-tracking HEAD（见 `git log -1`；代码最新 `aab62ec`）  
远端最新：同 feature HEAD（已推送到 origin/feature/predictive-roi-tracking）  
安全约束：**没有改 main，也没有推送 main。改动只在 feature 分支。**

> 本文是 **累计交接**，覆盖从 main 到最新版的全部改动，**不是只列今天新增的两个提交**。  
> 如果同事还没有把昨天那一版整合进去，请直接从 main 取全量；不要只 cherry-pick 今天的 `ccac218` / `aab62ec`，否则会缺依赖。

## 0. 同事还没整合昨天版本的注意事项

昨天的交接点是 `64bfe66`；之后今天又推送/提交了：

```text
8bf62ef  selector: multi-frame stats + IR quality gate + evidence
45ad3f4  state: per-frame image quality / detection confidence / tracker / intrusion
7190220  selector: confidence feedback + sampled image-quality stats
ccac218  selector: segment-level confidence feedback + hysteresis + tracker reset
aab62ec  image: single-image alert gate + image page polling
```

因此：

- **同事若只在 main 上**：用 `main..feature/predictive-roi-tracking` 的**全量 diff**，或整分支 merge/PR；
- **同事若只有昨天的 64bfe66**：仍需补 8bf62ef、45ad3f4、7190220、ccac218、aab62ec；
- **不要只拿今天 `ccac218`/`aab62ec`**：`ccac218` 依赖前面的 `evaluate_segment` / `state` / `selector` 改动；
- `main` 仍是 `59b694f`，没有被覆盖。

推荐命令：

```bash
git fetch origin
git checkout -b feature/avid-latest origin/feature/predictive-roi-tracking
# 或在同事自己的分支 merge：
git merge origin/feature/predictive-roi-tracking
```

如果 GitHub 暂时不可用，可用离线 patch/bundle（见文末）。

## 1. main → 最新版提交历史

```text
59b694f main
da14a50 feat: AVID dual-modal fusion, tracking gate, task controls and live playback fixes
64bfe66 docs: handoff delivery status
8bf62ef feat(selector): multi-frame stats, IR quality gate, persisted evidence
45ad3f4 feat(state): per-frame state persistence
7190220 feat(selector): confidence feedback + sampled image stats
ccac218 feat(selector): segmented confidence feedback + hysteresis + tracker reset
aab62ec fix(image): single-image alert gate + image page polling
```

累计 diff（main..aab62ec）：**54 个文件，+4570 / -116**。  
今天相对 `7190220`：**11 个文件，+603 / -37**。

## 2. 核心功能现状（累计）

### A. 双模态融合（da14a50）

- 新 `backend/app/services/fusion.py`：
  - 候选阈值 0.01；
  - 弱对齐匹配：IoU/中心距离/尺寸比；
  - 匹配对：RGB 几何 + OR 置信度；
  - 未匹配保留；融合后 IoU 0.5 NMS；输出 0.25。
- 旧 `merge_boxes` 保留但不用。
- AVID 13 val：
  - RGB-only：mAP50 0.7755 / 0.2698；
  - IR-only：0.4985 / 0.1205；
  - 新 fusion：0.7811 / 0.2745；
  - 操作点新 fusion：0.7404 / 0.2579，旧 0.7186 / 0.2369；
  - bird FPR 0。
- 未采用：WBF 平均、图像配准、分数校准、center dedup、track-level dedup/简单双流。

### B. 轨迹门控（da14a50）

- `backend/app/services/tracker.py`；
- 状态 `tentative / confirmed / static / lost`；
- `confirm_hits=3`、`max_misses=3`、`min_motion=0.08`、`high_score_confirm=0.65`；
- 仅 `alert_allowed`（confirmed）允许告警；
- `Detection` 新增 `track_id/track_state/alert_allowed`，迁移 `a1f2c3d4e5f6`；
- 旧任务可回填：`python -m app.scripts.backfill_track_fields`。

### C. 自适应选择（今天累计新增）

初始模式（前 5 帧中位 stats）：

```text
只有 RGB → rgb
只有 IR → ir
RGB 亮度 < 40
  ├── IR 对比度≥8 且清晰度≥4 → ir
  └── IR 质量不足 → fusion
RGB 亮度 ≥ 40
  ├── RGB 对比度<25 或清晰度<100 → fusion
  └── 否则 → rgb
```

分段反馈（每 25 帧）：

```text
段末聚合本段 state：
  RGB/IR 图像质量中位数
  mean_max_score / max_score / box_frames
→ 图像规则给 base 候选
→ 当前单模态低置信(<0.35) + 双模态可用 + IR 可用 → 候选 fusion
→ 当前 fusion 只有在高置信(>=0.60) + 图像支持单模态时才允许降级 rgb/ir
→ 连续 2 段确认 + 切换后至少保持 50 帧，才真正切换
```

配置：

```dotenv
SELECTOR_SAMPLE_FRAMES=5
SELECTOR_SEGMENT_FRAMES=25
SELECTOR_MIN_DWELL_FRAMES=50
SELECTOR_CONF_THRESHOLD=0.35
SELECTOR_CONF_HIGH=0.60
SELECTOR_CONF_PATIENCE=2
SELECTOR_IR_MIN_CONTRAST=8
SELECTOR_IR_MIN_SHARPNESS=4
FRAME_STATE_ENABLED=true
FRAME_STATE_IMAGE_EVERY=5
```

- 视频：初始 + 分段反馈；图片：仅初始模式选择；
- 手动 `requested_mode` 不参与自动切换；
- 切换时更新 `task.actual_mode` / `decision_reason` / `ref_modality`，**重置 tracker**；
- 证据：`decision_evidence.segments`（每段 current/base/candidate/mean/conf/pending/switched/stats）；
- 每帧 state 有 `segment_index`；
- 手动模式、模型权重：仍由 `requested_mode` / `.env` profile 决定，不自动在 AVID/UAV-CB 权重间切换。

### D. 逐帧 state（45ad3f4）

新增 `frame_results.state` JSON 列（迁移 `c3d4e5f6a7b8`）：

```json
{
  "version": 1,
  "frame_index": 272,
  "segment_index": 10,
  "image_source_frame": 270,
  "image_reused": true,
  "mode": "fusion",
  "image": {"rgb": {"brightness": ..., "contrast": ..., "sharpness": ...},
            "ir": {"brightness": ..., "contrast": ..., "sharpness": ...}},
  "detection": {
    "output": {"count": 1, "max": 0.7344, "top3_mean": 0.7344},
    "rgb_raw": {"count": 1, "max": 0.6802, "top3_mean": 0.6802},
    "ir_raw": {"count": 1, "max": 0.1694, "top3_mean": 0.1694}
  },
  "tracker": {"confirmed": 1, "tentative": 0, "static": 0,
              "unknown": 0, "alert_allowed": 1},
  "intrusion": {"hit": true, "region_ids": [41]}
}
```

- `FrameOut.state` 返回；WS `frame` 消息也带 `state`；
- 旧记录 state=NULL；
- 图像质量统计每 5 帧算一次，其余复用并记录来源帧；检测置信度/轨迹/入侵每帧实时；
- 关闭：`FRAME_STATE_ENABLED=false`。

### E. 单张图片修复（aab62ec）

- 上传支持 `image/*`（可选 IR 图片）；
- 图片任务 `is_video=false`，单帧 `frame_index=0, ts_ms=0`；
- 任务页图片分支轮询 pending/running，完成后刷新；
- **单张图片告警修复**：tracker 第一帧永远 tentative，改为仅图片任务中 `score >= 0.65` 的框 `confirmed + alert_allowed=true`；低于 0.65 保持 tentative；
- 实测：上传 AVID frame272 为 media 131，任务 198：score 0.6729，tracker confirmed，产生 alert 235，region 42，snapshot `frames/131/0.jpg`。
- 限制：单帧不能使用 tracker 连续确认/运动判断；<0.65 的目标不告警。

### F. 任务取消/超时（da14a50）

- `POST /api/detect-tasks/{task_id}/cancel`；
- `TaskStatus.cancelled`；
- `TASK_TIMEOUT_S`（0 不限制）；取消/超时保留已处理结果；
- 前端 pending/running 显示取消按钮；取消后重试/删除可用。

### G. 非推理性能优化（da14a50）

- 视频默认不再逐帧保存 JPEG；只保存告警帧（图片任务仍保存）；
- 帧目录只创建一次；
- 快照 JPEG 质量 85；
- `SAVE_ALL_FRAMES=false` 可恢复旧行为；
- 任务 195：总耗时 7945ms / 推理 6992ms / 34.9 FPS；播放监控 min 38 FPS，lead_ms +685~+4790ms，未出现播放超过处理。

## 3. 前端交接（重点）

改动文件：

```text
frontend/app/pages/task.js
frontend/app/common.js
frontend/app/task.html
frontend/app/tasks.html
frontend/app/upload.html
frontend/app/alerts.html
frontend/app/login.html
frontend/app/register.html
```

当前脚本版本：

```text
task/tasks/upload: v=20261222b（task）
其余页面：v=20261221a 或 v=20261221a
```

`task.js` 已包含：

1. `confirmed` 实线 / `tentative` 橙色虚线 / `static` 灰色虚线；
2. `tentative/static` 不告警；
3. “取消任务”按钮；
4. “合并重叠框（演示）”开关（仅显示层，不改 DB/告警）；
5. rAF 播放重绘（修复框落后 200-250ms）；
6. live 轮询改为**合并**（不清空 WS 未 commit 新帧）；
7. “查看选择依据”折叠区（初始 stats + 分段 evidence）；
8. 图片任务 pending/running 轮询。
9. `cancelled` 状态标签。

**给同事**：

- 如果你本地 `task.js` 有改动，**不要用这个分支整文件覆盖**；按功能段逐项合入；
- 前端依赖新增字段：`Detection.track_id/track_state/alert_allowed`、`TaskOut.decision_evidence/decision_evidence`、`FrameOut.state`、`TaskStatus.cancelled`；
- 调用了 `POST /api/detect-tasks/{id}/cancel`；
- 当前 `task.js` 和 HTML 的版本号必须保留 bump，否则浏览器缓存旧 JS。

## 4. 数据库迁移

main 之后共有 3 个新迁移（按顺序）：

```text
a1f2c3d4e5f6_add_track_fields.py       # detections.track_id/track_state/alert_allowed
b2c3d4e5f6a7_add_decision_evidence.py  # detect_tasks.decision_evidence
c3d4e5f6a7b8_add_frame_state.py        # frame_results.state
```

执行：

```bash
docker compose -f uav-alert-system/docker-compose.yml exec -T api \
  alembic upgrade head
```

当前 head：`c3d4e5f6a7b8`。

不需要重建镜像；代码通过 `./backend:/app` 热更新。  
改 `.env`/compose 环境变量后需要：

```bash
docker compose -f uav-alert-system/docker-compose.yml up -d --force-recreate api
```

## 5. 配置（.env 不在 git）

当前运行值：

```dotenv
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
FRAME_STATE_ENABLED=true
FRAME_STATE_IMAGE_EVERY=5
TRACKING_ENABLED=true
TRACK_CONFIRM_HITS=3
TRACK_MAX_MISSES=3
TRACK_MIN_MOTION=0.08
TRACK_HIGH_SCORE_CONFIRM=0.65
FUSION_CANDIDATE_CONFIDENCE=0.01
SELECTOR_SAMPLE_FRAMES=5
SELECTOR_SEGMENT_FRAMES=25
SELECTOR_MIN_DWELL_FRAMES=50
SELECTOR_CONF_THRESHOLD=0.35
SELECTOR_CONF_HIGH=0.60
SELECTOR_CONF_PATIENCE=2
SELECTOR_IR_MIN_CONTRAST=8
SELECTOR_IR_MIN_SHARPNESS=4
```

AVID 权重与 UAV-CB 权重不能混用；AVID 权重在 UAV-CB 上几乎失效。

## 6. 验证/测试

```text
backend unittest：41 个通过
新增：
  test_selector.py：分段规则/滞回/最短保持/置信度反馈/IR 质量
  test_frame_state.py：逐帧 state 结构/空框/top3
  test_tracker.py 7 个
  test_fusion.py 5 个
  test_frames.py（pytest 风格，unittest discover 不跑）
前端 node --check task.js 通过
```

真实任务：

```text
任务 195（media 130，277 帧，auto，分段）：
  elapsed=7945ms / inference=6992ms / 34.9 FPS
  segments=11，全部 fusion（AVID sharpness 低）
  播放监控：最小处理 38 FPS，lead_ms 始终为正(+685~+4790ms)

任务 196（临时强制切换）：
  初始 rgb；段0 pending；段1 连续2段 + >=50帧 → fusion
  277帧：rgb 50，fusion 227；first fusion frame=50
  已删除

任务 197（单张图片 media38，无目标）：
  rgb, frames=1, state 正常, no detections

任务 198（单张图片 media131，frame272 有目标 + 区域42）：
  rgb, frames=1, elapsed=934ms
  score=0.6729, track_state=confirmed, alert_allowed=true
  alert 235, region 42, frame 0, snapshot frames/131/0.jpg
```

当前最新任务 198 可用于单图演示；任务 195 可用于视频/分段演示。

## 7. 已知未完成/注意

- 结果对比、结果统计页面/API：**未实现**；
- 自适应策略的系统级有效性验证（固定 RGB/IR/fusion vs 自适应、日/夜混合场景）：**未完成**；
- 当前是规则 + 分段置信度反馈，不是学习式分类器；
- AVID 目前全段 fusion，分段切换靠强制测试验证；
- 图片任务没有时间序列，高置信单帧才告警（>=0.65），低分只显示 tentative；
- 图片不参与分段反馈；
- 图像质量每 5 帧统计，state 中 `image_reused` 表示复用；
- 告警位置通过 region_id + detection_id + snapshot 追溯，没有单独 center/bbox 字段；
- 演示区域需覆盖目标；当前任务 195/198 有区域 41/42；
- 视频 176/旧素材原始帧存在单帧亮度异常（AVID 源图也有），不是播放器/检测造成。

## 8. 离线交付（备用）

本次已通过本地代理把 feature 分支推到远端；如果你端 GitHub 无法访问，仍可使用工作区根目录的全量 patch/bundle：

```text
handoff-2026-12-22-main-to-latest.patch
handoff-2026-12-22-main-to-latest.bundle
```

应用 patch：

```bash
git checkout -b feature/avid-latest main
git am handoff-2026-12-22-main-to-latest.patch
```

fetch bundle：

```bash
git fetch /path/handoff-2026-12-22-main-to-latest.bundle \
  feature/predictive-roi-tracking:feature/predictive-roi-tracking
```

如果同事已有自己的前端改动：仍建议 **先 fetch 分支、再手动合并 task.js**，不要整文件覆盖。
