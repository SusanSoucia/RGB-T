# 分段级自适应选择（segmented confidence feedback）

日期：2026-12-22  
状态：本地实现 + 本地验证；**按用户要求未 push 远程**。

## 1. 策略

替换此前“只在开头 5 帧做一次反馈”的 one-shot 逻辑，改为段边界控制：

```dotenv
SELECTOR_SEGMENT_FRAMES=25       # 25 帧/段（约 1 秒）
SELECTOR_MIN_DWELL_FRAMES=50     # 切换后至少保持 2 段
SELECTOR_CONF_THRESHOLD=0.35     # 低置信度阈值
SELECTOR_CONF_HIGH=0.60          # fusion 降级门槛
SELECTOR_CONF_PATIENCE=2         # 连续 2 个段确认
FRAME_STATE_IMAGE_EVERY=5
```

每个段末（每 25 帧）聚合本段 state：

- RGB/IR 图像质量中位数；
- `mean_max_score`、`max_score`、`box_frames`；
- 统计来自 `frame_results.state`，不额外推理。

候选模式：

```text
图像规则：暗 → IR；质量差 → fusion；正常 → RGB
当前单模态 + 本段平均最高检测分 < 0.35 → 候选 fusion
当前 fusion + 图像支持单模态 + 本段平均最高检测分 ≥ 0.60 → 才允许降级
```

滞回：

```text
候选变化必须连续 2 个段
且距上次切换 ≥ 50 帧
才真正切换
```

只在段边界切换，不逐帧切换。

## 2. 切换时的处理

- 更新 `task.actual_mode`；
- 更新 `task.decision_reason`；
- `ref_modality`：IR 模式用 IR，fusion/RGB 用 RGB；
- **重置 tracker**：旧轨迹的几何/来源假设在模式切换后不再成立，避免误关联；
- 每段证据追加到 `decision_evidence.segments`；
- 每帧 `state.segment_index` 标记所属段；
- 每帧 state 继续落库。

## 3. 真实任务验证

### 正常 AVID 任务 195（auto）

```text
media 130 / 277 帧 / 初始 fusion
elapsed = 7945 ms
inference = 6992 ms
处理速度 = 34.9 FPS
segments = 11
所有段候选 base_candidate=fusion, candidate=fusion, switched=false
```

段证据示例：

```json
{
  "segment_index": 0,
  "frames": 25,
  "current": "fusion",
  "base_candidate": "fusion",
  "candidate": "fusion",
  "mean_max_score": 0.7402,
  "box_frames": 25,
  "switched": false,
  "pending": null,
  "pending_count": 0,
  "stats_rgb": {"brightness": 123.947, "contrast": 27.949, "sharpness": 9.826},
  "stats_ir": {"brightness": 99.006, "contrast": 43.228, "sharpness": 18.874}
}
```

### 强制切换测试（临时任务 196，已清理）

临时把低阈值提高、并要求 RGB 初始，验证段切换：

```text
初始 mode = rgb
段 0 (frame 0–24): pending fusion, count=1，不切换
段 1 (frame 25–49): pending count=2，满足 min_dwell，切换到 fusion
结果：
  actual_mode = fusion
  277 帧中 rgb=50 帧，fusion=227 帧
  first fusion frame = 50
  segments = 11
  reason 包含“分段反馈：rgb → fusion（本段平均最高检测分 0.527，连续 2 段确认）”
```

说明滞回、连续段确认、最短保持都实际生效。

## 4. 播放速度监控

任务 195 运行期间每 200ms 轮询一次，计算：

```text
处理 FPS = frames_processed / 运行墙上时间
lead_ms = frames_processed / 25 * 1000 - 运行墙上时间
```

若 `lead_ms < 0`，说明播放速度（25 FPS）超过处理速度；本次采样：

```text
最小处理 FPS：38.0
lead_ms 最小： +685 ms
lead_ms 最大： +4790 ms
```

**所有采样点 lead_ms 均为正，处理速度始终快于 25 FPS 视频播放，没有出现播放超过处理的情况。**

最终：

```text
elapsed = 7945 ms
277 帧 / 7.945s = 34.9 FPS > 25 FPS
```

## 5. 测试

```text
backend tests：41 个通过
新增 segmented 测试：
  - 低置信 rgb 需连续 2 段 + min dwell
  - min dwell 阻断提前切换
  - 高置信 rgb 保持
  - fusion 高置信才降级 rgb
  - fusion 中置信保持 fusion
  - 低照度候选 ir
```

## 6. 文件

- `backend/app/services/selector.py`：`evaluate_segment` / `probe_confidence`
- `backend/app/services/pipeline.py`：段边界、滞回、tracker 重置、segment evidence
- `backend/app/services/frame_state.py`：`segment_index`
- `backend/app/core/config.py`
- `backend/tests/test_selector.py`
- `.env` / `.env.example` / `docker-compose.yml`
- `docs/exp-segmented-selector-2026-12-22.md`

## 7. 备注

- 本轮**没有新增数据库迁移**；`state` 和 `decision_evidence` 已有；
- 本轮**没有 push 远程仓库**；
- 任务 196 是测试临时任务，已删除；
- 任务 195 保留用于查看 effect。
- 当前仍是规则 + 置信度反馈 + 分段滞回，不是学习式分类器。
