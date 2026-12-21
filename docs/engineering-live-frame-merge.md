# Live 播放间歇性缺框修复

日期：2026-12-21

## 现象

新任务 189（media 128，DRONE_085195，277 帧）识别过程中，页面某些时刻不显示框；任务完成后回放正常。  
数据库确认 189 实际有 **277/277 帧、309 个框**，不是漏检。任务耗时 7.63s，36.4 FPS，也不是处理速度。

## 根因

### 1. 轮询兜底把 WS 新帧清掉了

`pollFallback` 每 2 秒拉一次 `/detect-tasks/{id}/frames` 和 `/detections`，然后：

```js
frames.length = 0;
frames.push(...all);
boxesByFrame.clear();
```

但数据库 `DB_COMMIT_EVERY=50`，API 看到的是**已 commit** 的子集；WebSocket 已经推送了更靠后的帧。  
轮询会把 WS 刚推送、尚未 commit 的帧清掉，直到下一批 commit / WS 再推，造成间歇性缺框。

### 2. 前端缓存版本没变

`task.html` 的 JS 版本参数一直是 `v=20261207f`，改完 `task.js` 后浏览器可能继续用旧 JS（旧逻辑没有 rAF 重绘等）。

## 修复

1. **轮询改为合并，不清空**
   - `frames` 按 `frame_index` 合并，已存在的取 DB 更新，WS 更新的帧保留；
   - `boxesByFrame` 已有 WS 框的帧保留 WS 版本，只为缺失帧补 DB 版本；
   - 不再 `frames.length = 0` / `boxesByFrame.clear()`。

2. **终端状态补齐 `cancelled`**（取消任务也能正确结束 live）。

3. **WS fallback 时显式 `LIVE.wsOk = false`**。

4. **所有页面脚本版本 bump 到 `v=20261221a`**（task/tasks/upload/alerts/login/register），避免旧 JS 缓存。

## 验证

- `node --check task.js` 通过；
- `http://127.0.0.1:17880/task.html` 已引用 `task.js?v=20261221a`；
- 任务 189：277/277 帧、309 个框，帧覆盖无缺；
- 任务 189 总耗时 7.63s / 36.4 FPS，高于 25 FPS。

## 页面操作

需要**强刷一次**让新 HTML/JS 生效：

```text
Ctrl+F5
```

然后重新发起一个任务观察 live（189 已完成，只能看回放）。

## 涉及文件

- `frontend/app/pages/task.js`：轮询合并、cancelled、wsOk
- `frontend/app/*.html`：`?v=20261221a`
- `docs/engineering-live-frame-merge.md`
