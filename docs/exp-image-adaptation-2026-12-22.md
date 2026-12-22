# 单张图片适配与修复

日期：2026-12-22

## 已支持

- 上传页面主文件支持 `video/*, image/*`（可选 IR 文件同样支持图片）；
- 图片媒体：`media_type=image`、`total_frames=1`、`frame_stride=1`；
- 本地图片预览；上传前画区域；
- 任务 `is_video=false`：
  - 取单帧 `FramePair(frame_index=0, ts_ms=0)`；
  - 初始模式选择用单帧 RGB/IR 统计（无多帧中值、无视频分段反馈）；
  - 检测 → 轨迹/门控 → 区域判定 → 告警 → state 落库；
- 任务详情页静态图片分支：`<img>` + overlay，读取 `/media/{id}/frames/0`；
- 图片任务始终保存唯一帧，`has_image=true`；
- state 正常写入（`segment_index=0`、`image_source_frame=0`、`image_reused=false`）。

## 本次发现并修复的两个缺口

### 1. 单张图片原先无法告警

原 tracker 逻辑要求连续命中 `confirm_hits=3` 才 `confirmed`，而第一帧新轨迹永远是 `tentative` 且 `alert_allowed=false`。  
对单张图片，tracker 只看到一帧，所以即使图片里有高分无人机 + 已画区域，也不会产生告警。

修复（`pipeline.py`，仅 `is_video=false`）：

```text
单帧框 score >= track_high_score_confirm（当前 0.65）
→ track_state = confirmed
→ alert_allowed = true
否则：
→ track_state = tentative
→ alert_allowed = false
```

不引入跨帧假设；低分单帧仍然不告警。

### 2. 图片任务页不会等待任务完成

原 `task.js` 在静态图片分支直接请求 `/frames/0` 并 `return`，如果此时任务还在 pending/running，会 404 或显示“加载中”后不再刷新。

修复：

```text
/ 图片任务 pending / running
→ 每 400ms 轮询任务状态
→ succeeded 后 location.reload()
→ failed / timeout / cancelled 则提示
```

缓存版本 bump 到 `task.js?v=20261222b`。

## 验证结果

### 无目标图片

任务 197（media 38，原 png 截图）：

```text
mode=rgb
frames=1
elapsed=1364ms
state 正常：image_reused=false，image_source_frame=0
dets=0
```

### 带目标图片

用 media 130 第 272 帧（含无人机）作为单张图片上传为 media 131，并画区域 42：

```text
任务 198
mode=rgb
frames=1
elapsed=934ms
检测：score=0.6729, track_state=confirmed, alert_allowed=true
告警：alert 235, region 42, frame 0, occurrence=1
snapshot_path=frames/131/0.jpg
```

说明单张图片现在可以：

```text
上传 → 检测 → 区域入侵判断 → 告警 → 现场截图
```

## 测试/检查

- task.js 语法检查；
- 任务 198 实际告警 API 返回；
- state 对图片正常；
- 无数据库迁移（图片仍用 media / frame_results / alerts 现有结构）；
- 本轮未 push 远程。

## 限制

- 单张图片没有时间序列，无法使用 `tracker` 的连续确认/运动判断；
- 因此告警门限是“单帧高分 >= 0.65”，不是多帧确认；
- 图片任务不参与分段自适应（只做初始模式选择）；
- 低置信目标（<0.65）即使进入区域也不会告警，只会显示 tentative；
- 如果以后要支持“图片 + IR 对”的融合告警，需要两张图片都上传，仍适用此单帧阈值。
