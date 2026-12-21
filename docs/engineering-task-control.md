# 长视频任务保护：取消与墙钟超时

日期：2026-12-21  
背景：已改成 `frame_stride=1` + `MAX_PROCESS_FRAMES=0`，长视频可能跑数分钟；需要用户可取消、管理员可设超时，且不能丢已处理结果。

## 行为

- 每帧循环开始前做协作式检查：
  - 用户取消事件 → `TaskStatus.cancelled`；
  - 超过 `TASK_TIMEOUT_S` → `TaskStatus.timeout`；
- 命中后停止启动新帧，保留已写入的 detections / frame_results；
- `frames_processed`、`elapsed_ms`、`inference_ms_total` 记录实际处理量；
- WebSocket `done` 事件带真实终态 `cancelled` / `timeout`；
- 取消/超时后可以重试（复用已有 retry 接口），也可以删除任务；
- 任务列表/详情显示“已取消”“超时”。

## 配置

```dotenv
# 0 = 不限制
TASK_TIMEOUT_S=0
```

设置示例：演示环境可设 600 秒，长视频自动在 10 分钟后停下并保留结果。

## API

```http
POST /api/detect-tasks/{task_id}/cancel
```

- 仅允许 pending / running 状态；否则 409 `TASK_NOT_RUNNING`；
- 返回 `TaskOut`；实际状态由后台线程在下一帧前落库，前端轮询/WS 会收到终态；
- 若 pending 任务尚未被线程池接手，接口直接标记 `cancelled`。

## 前端

`task.html` 的待处理/执行中任务会出现 **“取消任务”** 按钮；点击后调用 cancel 接口并刷新。

## 涉及文件

- `backend/app/models/enums.py`：新增 `TaskStatus.cancelled`
- `backend/app/core/config.py`：`task_timeout_s`
- `backend/app/services/runner.py`：取消事件、超时传入
- `backend/app/services/pipeline.py`：每帧检查、终态与事件
- `backend/app/api/tasks.py`：`POST /{task_id}/cancel`
- `frontend/app/pages/task.js`：取消按钮
- `frontend/app/common.js`：cancelled 状态标签

## 验证

- `test_tracker.py` + `test_fusion.py`：12 个测试通过；
- `node --check task.js` / `common.js`：通过；
- 真实任务通过 HTTP 创建，执行中调用 `/cancel`：
  - 终态 `cancelled`，`frames_processed=1`（部分结果保留）；
- 直接 `run_task(timeout_s=0.05)`：
  - 终态 `timeout`，`frames_processed=0`；
- API healthy。

## 尚未做

- 取消后的中间态 UI 过渡（目前刷新页面看终态）；
- 多任务队列优先级 / 单任务 GPU 配额；
- 超时自动通知（目前靠任务列表/WS）。
