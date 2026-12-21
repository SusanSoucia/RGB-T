# Feature: 预测辅助的轨迹门控

分支：`feature/predictive-roi-tracking`  
状态：tracker/gating 已实现；ROI 局部检测已实测后排除；轨迹落库/UI 尚未做。

> 分支名保留历史命名，但当前代码不再包含 ROI。

## 目标

把逐帧 YOLO 检测升级为：

```text
检测 → 轨迹关联 → 速度预测 → tentative/confirmed/static/lost
→ 只允许 confirmed 轨迹进入区域告警
→ 后续可做轨迹 UI / 更细的轨迹评分
```

当前解决的核心问题：单帧 IR 热斑落在区域内时，不再直接产生告警。

## 已实现

- `backend/app/services/tracker.py`
  - 贪心最近邻关联；
  - 常数速度预测；
  - `tentative / confirmed / static / lost` 状态；
  - 静止热斑（`static`）不允许告警；
  - 单帧目标（`tentative`）不允许告警；
  - 连续命中且运动的目标才 `confirmed`；
  - 高置信度目标允许低运动确认；
  - `snapshot()` 输出轨迹历史，供 WS/前端使用。
- `Box` 增加 `track_id / track_state / track_score / alert_allowed / source_modality`。
- `pipeline.py`
  - `TRACKING_ENABLED=false` 时行为完全不变；
  - 开启后在告警判定前执行 tracker；
  - 只有 `alert_allowed` 的框才参与区域命中；
  - WS `frame` 消息增加轨迹字段和 `tracks` 快照。
- `docker-compose.yml` / `.env.example`
  - 增加 `TRACKING_*` 环境变量，默认全部关闭。
- `backend/tests/test_tracker.py`
  - 7 个纯单元测试，不依赖 DB/模型。
- `backend/app/scripts/tracker_replay_task.py`
  - 回放任务 150 的真实检测，验证第 5 帧不再告警。
- `backend/app/scripts/tracker_eval_avid.py`
  - AVID val 13 个视频的离线 A/B。
- `backend/app/scripts/stride_experiment.py`
  - frame_stride 5 vs 3 的真实任务 A/B。

## 回放结果：任务 150

```text
frame5 detection score=0.389 center=(0.2832, 0.6084)
state=tentative allowed=False track=4
raw_region_hits=1
confirmed_region_hits=0
```

原始规则第 5 帧会告警；tracker 后不再告警。

## 单视频 A/B（媒体 121 / 区域 33）

| 配置 | alerts | frame5 alerts | detections |
|---|---|---|---|
| baseline | 1 | 1 | 61 |
| tracker | **0** | **0** | **61** |

## AVID val 13 视频离线 A/B（新 AVID 单类权重）

指标为“逐视频 recall 的平均值”；bird FPR 为 4 条 bird 视频“有框帧/总帧”。

| 模态 | raw recall | tracker confirmed recall | 掉点 | bird raw FPR | bird confirmed FPR |
|---|---|---|---|---|---|
| RGB | 0.8308 | **0.8166** | -1.42 | 0/1104 | 0/1104 |
| IR | 0.5243 | **0.5013** | -2.30 | 0/1104 | 0/1104 |

主要弱点：

- IR 的 `DRONE_088198`、`DRONE_094204`、`DRONE_095205` 轨迹数为 0；
- IR `DRONE_094204` 从 0.4202 掉到 0.2819；
- RGB `DRONE_094204` 从 0.6862 掉到 0.6064。

结论：bird FPR 仍为 0；tracker 的代价是真实无人机 recall 下降 1.4（RGB）/ 2.3（IR）个点。当前 `TRACK_CONFIRM_HITS=2` 对弱模态偏严格。

## frame_stride 5 vs 3（媒体 121，真实任务）

| 权重 | stride | frames | alerts | frame5 alerts | detections | elapsed_ms | inference_ms |
|---|---|---|---|---|---|---|---|
| old IR 640 | 5 | 56 | 0 | 0 | 61 | 10053* | 2102 |
| old IR 640 | 3 | 93 | 0 | 0 | 109 | 4382 | 1414 |
| AVID IR 320 | 5 | 56 | 0 | 0 | 50 | 4673 | 1446 |
| AVID IR 320 | 3 | 93 | 0 | 0 | 79 | 4240 | 1295 |

`*` 第一组含冷启动，不能直接和后面比。

结论：

- stride 3 下告警仍为 0，frame 5 仍不误报；
- 处理帧数 56→93（+66%），AVID IR 的 elapsed 4673→4240 ms，差异在单次测量噪声内；不能据此断言“更快”，但至少没有出现 1.66 倍的耗时增长；
- 检测框数量 50→79，覆盖帧更多；
- 在当前 4050 + AVID IR 320 权重下，**stride 3 可行**；但这是单视频结果，长视频/多任务仍需再测。

## 配置

```yaml
TRACKING_ENABLED=false        # 默认关闭
TRACK_CONFIRM_HITS=2
TRACK_MAX_MISSES=3
TRACK_GATE_MIN=0.02
TRACK_MIN_MOTION=0.003        # 归一化坐标/秒
TRACK_HIGH_SCORE_CONFIRM=0.65
TRACK_TENTATIVE_SCORE_SCALE=0.5
TRACK_STATIC_SCORE_SCALE=0.3
```

开启：

```bash
# .env
TRACKING_ENABLED=true
docker compose up -d --force-recreate api
```

## 测试

```bash
docker compose exec -T api python -m unittest discover -s tests -p "test_tracker.py" -v
docker compose exec -T api python -m app.scripts.tracker_replay_task
docker compose exec -T api python -m app.scripts.stride_experiment
```

## 暂不推荐 / 尚未实现

1. **ROI 局部检测已排除**
   - 实测没有额外告警收益，部分配置还会丢检测（61→40、61→6）；
   - 当前 4050 + 旧/新权重下 ROI 也不快；
   - 代码已移除，分支名仅保留历史。
2. **轨迹落库**
   - `Detection.track_id / track_state / source_modality` 字段和 Alembic migration。
3. **前端轨迹显示**
   - WS `tracks` 已开始返回；前端 polyline 尚未画。
4. **更多 stride 组合**
   - 长视频、RGB、fusion 模式下的 stride 3 还没系统化测。

## 下一步

- 对 IR 单独试更宽松的确认参数（`confirm_hits=1`、`max_misses=5`），重新测 bird FPR；
- RGB 可以直接保留 `confirm_hits=2`；
- 继续用 stride 3 做长视频/多任务压测，再决定是否默认改 `frame_stride`。
