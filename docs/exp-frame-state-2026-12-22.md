# 逐帧状态保存（frame_results.state）实现

日期：2026-12-22

## 目标

按第三阶段要求，逐帧保存：

- 光照 / 图像质量：RGB、IR 的 brightness / contrast / sharpness；
- 检测置信度：最终输出 max / top3 mean / 框数，以及 RGB/IR 原始候选置信度；
- 轨迹状态：confirmed / tentative / static / alert_allowed；
- 入侵状态：是否命中、命中区域 ID；
- 当前实际检测模式。

## 为什么改数据库

`frame_results` 原有字段只覆盖 target_count / intrusion_count / max_score / inference_ms，无法保存逐帧图像质量与分模态置信度。  
采用一个可扩展 JSON 列，而不是十几列：

```text
frame_results.state  JSON  NULL
```

旧记录为 NULL，兼容；无需数据迁移。

### 迁移

```text
backend/alembic/versions/c3d4e5f6a7b8_add_frame_state.py
down_revision: b2c3d4e5f6a7
```

已执行：

```bash
docker compose exec -T api alembic upgrade head
```

当前 head：`c3d4e5f6a7b8`。

## 每帧 state 结构

```json
{
  "version": 1,
  "frame_index": 272,
  "mode": "fusion",
  "image": {
    "rgb": {"brightness": 123.9, "contrast": 27.956, "sharpness": 10.485},
    "ir":  {"brightness": 99.028, "contrast": 43.392, "sharpness": 16.55}
  },
  "detection": {
    "output": {"count": 1, "max": 0.7344, "top3_mean": 0.7344},
    "rgb_raw": {"count": 1, "max": 0.6802, "top3_mean": 0.6802},
    "ir_raw":  {"count": 1, "max": 0.1694, "top3_mean": 0.1694}
  },
  "tracker": {"confirmed": 1, "tentative": 0, "static": 0,
              "unknown": 0, "alert_allowed": 1},
  "intrusion": {"hit": true, "region_ids": [41]}
}
```

说明：

- `rgb_raw` / `ir_raw` 是融合前各模态检测器候选（候选阈值 0.01），用于比较单模态置信度；
- `output` 是经过融合输出阈值、tracker 后的最终框；
- `tracker` 里的状态由 `Box.track_state` 计数；
- `intrusion.region_ids` 是命中并触发的区域 ID。

## 写入时机

在每帧：

```text
检测/融合
→ tracker
→ 区域入侵判定
→ 计算 ImageStats（RGB/IR）
→ build_frame_state(...)
→ FrameResult(state=...)
→ 同批 flush / commit
```

`FRAME_STATE_ENABLED=true`（默认）；设 false 可跳过逐帧统计（恢复较低开销）。

## API / WS

- `GET /api/detect-tasks/{id}/frames` 返回的 `FrameOut` 增加 `state: dict | null`；
- WebSocket `frame` 消息也带 `state`；
- 旧任务 `state=null`；前端兼容。

## 代码

- `backend/app/services/frame_state.py`：`build_frame_state` 纯函数
- `backend/app/services/pipeline.py`：逐帧构造写入
- `backend/app/models/frame_result.py`：`state` JSON 列
- `backend/app/schemas/task.py`：`FrameOut.state`
- `backend/alembic/versions/c3d4e5f6a7b8_add_frame_state.py`
- `backend/tests/test_frame_state.py`（3 个）
- `backend/app/core/config.py`：`frame_state_enabled`
- `.env` / `.env.example` / `docker-compose.yml`：`FRAME_STATE_ENABLED`

## 验证

- Alembic head `c3d4e5f6a7b8`；
- backend tests：**29 个通过**（原 26 + state 3）；
- 真实任务 192（media 130，277 帧，region 41）：
  - `status=succeeded`，`frames=277`；
  - `actual_mode=fusion`；
  - `elapsed=9480ms`，`inference=7682ms`；
  - 第 272 帧命中区域 41，`state` 已落库：
    ```json
    {"version":1,"frame_index":272,"mode":"fusion",
     "image":{"rgb":{"brightness":123.9,"contrast":27.956,"sharpness":10.485},
              "ir":{"brightness":99.028,"contrast":43.392,"sharpness":16.55}},
     "detection":{"output":{"count":1,"max":0.7344,"top3_mean":0.7344},
                  "rgb_raw":{"count":1,"max":0.6802,"top3_mean":0.6802},
                  "ir_raw":{"count":1,"max":0.1694,"top3_mean":0.1694}},
     "tracker":{"confirmed":1,"tentative":0,"static":0,"unknown":0,"alert_allowed":1},
     "intrusion":{"hit":true,"region_ids":[41]}}
    ```
- 状态额外开销：任务 191（无 state）8176ms → 任务 192（有 state）9480ms，约 +1.3s，29.2 FPS，仍高于 25 FPS。

## 未做

- state 尚未反馈进选择器（本轮只做“逐帧保存”）；
- 前端还没有把 state 做可视化面板（API 已返回）；
- 若逐帧调用 RGB/IR `ImageStats` 需要进一步省时，可改为降采样统计或按帧间隔采样。
