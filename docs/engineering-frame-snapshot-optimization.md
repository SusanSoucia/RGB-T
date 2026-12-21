# 非推理开销优化：视频不再逐帧落 JPEG

日期：2026-12-21

## 问题

热态任务 184（277 帧）总耗时 11.69s、推理 6.71s，非推理约 4.97s；处理仅 23.7 FPS，略低于 25 FPS。

warm pipeline 剖析（`cProfile`）显示非推理最大项：

```text
cv2.imwrite（277 张 JPEG）     2.98s
posix.mkdir（每帧建目录）       0.59s
posix.stat                      0.51s
```

视频页播放使用的是 `<video>`，并不读取逐帧 JPEG；只有告警才需要快照。此前每帧都保存属于纯浪费。这也解释了任务 176 之外的慢（任务 176 还叠加了首次冷启动）。

## 修改

1. **视频默认只保存告警帧快照**
   - `pipeline.py`：先做检测/轨迹/区域判定；只有 `hits` 非空（或有 `SAVE_ALL_FRAMES=true`）才调用 `save_frame_image`；
   - 图片任务仍然保存；
   - 视频页 `<video>` 不受影响；
   - 告警快照路径仍写入 `Alert.snapshot_path` / `frame_results.snapshot_path`。

2. **帧目录只创建一次**
   - `frames.py` 缓存已创建 media 帧目录，避免每帧 `mkdir/stat`。

3. **快照 JPEG 质量 85**
   - 只影响告警留证图片，默认 95 降到 85；此前每帧写入是主要瓶颈。

4. **配置**
   ```dotenv
   SAVE_ALL_FRAMES=false   # 默认；设为 true 恢复逐帧落 JPEG
   ```

## 效果

| 任务 | 状态 | 总耗时 | 推理 | 非推理 | 端到端 FPS |
|---|---|---:|---:|---:|---:|
| 184 | 优化前，热态 | 11.69s | 6.71s | 4.97s | 23.7 |
| 187 | 优化后，冷态 | 7.99s | 7.23s | 0.76s | 34.7 |
| **188** | **优化后，热态** | **7.00s** | **6.29s** | **0.71s** | **39.6** |

观察：

- 非推理开销从 **4.97s → 0.71s**；
- 热态总耗时 11.69s → 7.00s；
- 处理速度 23.7 FPS → **39.6 FPS**，高于视频 25 FPS；
- 实时播放不再追不上，**无需先跑完再播**；
- 冷启动任务 187 也达到 34.7 FPS。

## 保留的行为

- 告警帧快照仍然保存；
- 图片任务仍然保存唯一帧；
- 逐帧检测、轨迹、告警、WS 实时推送不变；
- 需要逐帧 JPEG 时设 `SAVE_ALL_FRAMES=true`。

## 注意

- `frame_results.has_image` 对视频非告警帧为 false（视频播放用 `<video>`，不依赖它）；
- 任务页告警列表的快照仍可用；
- 演示前仍需让模型处于热态（当前 API 已热；任务 188 为热态）。

## 涉及文件

- `backend/app/core/config.py`：`save_all_frames`
- `backend/app/services/pipeline.py`：按需快照
- `backend/app/services/frames.py`：目录缓存、JPEG quality
- `.env` / `.env.example` / `docker-compose.yml`：`SAVE_ALL_FRAMES`
- `docs/engineering-frame-snapshot-optimization.md`
