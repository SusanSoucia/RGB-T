# 方案 A：检测任务异步化 + 流式推送

> 状态：**已完成，待验收**（未提交 git）
> 范围：只动"检测任务怎么执行、结果怎么回传"，不换模型、不改表结构、不改坐标约定

## 1. 为什么要改

改造前后端是**同步执行**：`POST /api/detect-tasks` 在请求里把整条流水线跑完才返回。
配置注释里已经写明代价——"100 帧 / 93 秒视频 → 约 35 秒，已接近反向代理 60 秒超时线"。

改造后：

- `POST` 只做校验 + 建任务 + 提交后台线程，**立刻返回 202 + `pending`**
- 后台线程逐帧处理，**每处理一帧就推送一条消息**
- 前端用 WebSocket 实时叠加检测框；WS 不可用时自动降级为轮询

## 2. 改动清单

### 新增

| 文件 | 作用 |
|---|---|
| `backend/app/services/events.py` | 进程内事件总线（线程 → asyncio 用 `call_soon_threadsafe` 投递，队列满丢最旧） |
| `backend/app/services/runner.py` | 后台线程池（`max_workers=1`，理由见 §6）；每个任务独立 DB Session |
| `backend/app/api/ws.py` | `WS /api/ws/tasks/{id}?token=`：鉴权、状态快照、逐帧推送、15s 心跳 |
| `backend/app/scripts/plan_a_selftest.py` | 不依赖数据库/模型的自测：事件总线、抽帧规划、流式编排、失败路径、路由注册 |
| `backend/app/scripts/plan_a_live_check.py` | 黑盒验收：上传真实视频 → 202 → WS → 终态 → 查结果，并统计首帧延迟/帧率 |

### 修改

| 文件 | 改动 |
|---|---|
| `backend/app/api/tasks.py` | `create_task` 改异步：`202`、`pending`、并发保护（`TASK_ALREADY_RUNNING` 409）、**手动模式校验提前到入队前**（保住 422 契约） |
| `backend/app/services/pipeline.py` | 去掉 `list(iter_frame_pairs(...))`；改成逐帧循环 + 每 10 帧 flush / 每 50 帧 commit；告警归并加内存缓存（只有新建告警才 flush）；每帧发 `frame` 事件；失败写回状态并发 `error` 事件 |
| `backend/app/services/frames.py` | 抽出 `effective_stride` / `expected_samples`，让流水线**在解码前**就能算出总帧数用于进度 |
| `backend/app/core/config.py` | 新增 `detect_workers / db_flush_every / db_commit_every / ws_backlog / ws_idle_timeout_s / warmup_on_start` |
| `backend/app/main.py` | lifespan 里绑定事件循环、**启动时预热模型**、停服时关闭线程池 |
| `backend/app/services/detector.py` | 新增 `warmup_detectors()`：把首次推理的 10–20 秒从"第一个任务"挪到"服务启动"（实测首帧 23.7 s → 1.77 s） |
| `backend/app/api/ws.py` | 重连快照补全 `mode/reason/total`（原来只能给 `progress`，前端不知道模式和总帧数） |
| `backend/app/api/__init__.py` | 挂载 WS 路由 |
| `backend/app/scripts/e2e_test.py` | 适配异步：新增 `wait_task` 轮询；断言 `202 + pending → succeeded` |
| `docker/backend.Dockerfile` | 生产 CMD 从 `--workers 2` 改为 `--workers 1`（进程内总线要求，见 §6） |
| `docker-compose.yml` | 暴露 `DETECT_WORKERS / DB_FLUSH_EVERY / DB_COMMIT_EVERY`，更新帧数上限注释 |
| `frontend/mvp/index.html` | 提交后 `watchTask()`：WS 实时进度 + 逐帧画框；WS 失败自动轮询；点帧即暂停"自动跟随" |
| `frontend/app/pages/task.js` | 任务还在跑时显示进度条横幅，终态后自动刷新 |
| `docs/api.md` | 补 §7.0 WebSocket 协议、202/pending 语义、降级说明 |

## 3. 行为变化（需要知会前端/测试）

| 项 | 改造前 | 改造后 |
|---|---|---|
| `POST /api/detect-tasks` | 201，`succeeded` | **202，`pending`** |
| 手动模式不匹配 | 422 | **仍然 422**（校验在入队前，契约不变） |
| 同媒体重复提交 | 允许（会排队变慢） | **409 `TASK_ALREADY_RUNNING`** |
| 结果获取 | 只能等接口返回 | WS 逐帧推送；或轮询 `GET /api/detect-tasks/{id}` |
| 任务失败 | 500 | 202 后由状态/WS `error` 告知 |

## 4. 验收步骤

### 4.1 免数据库自测（最快）

```bash
cd backend
PYTHONPATH=. DATABASE_URL=sqlite:////tmp/uav.db python -m app.scripts.plan_a_selftest
```

预期输出：

```
[1] EventBus 线程安全          2 项 ok
[2] 抽帧规划                    1 项 ok
[3] pipeline 流式执行          30 帧 -> started + 30 frame + done；flush 个位数；告警归并
                               失败路径 -> status=failed
[4] 路由注册                   /api/ws/tasks/{task_id}
方案 A 自测全部通过 ✅
```

### 4.2 黑盒验收（推荐，对着真服务跑）

```bash
# 服务已起（docker compose up -d）
docker compose exec api python -m app.scripts.plan_a_live_check
```

它会上传 demo 视频、连真实 WebSocket、跑真实模型，逐项校验：

- 上传 → `ready`
- POST → **202 + pending**，耗时 < 1.5 s
- 立刻重复 POST → **409 TASK_ALREADY_RUNNING**
- WS 收到 `started/progress → frame* → done`，并统计**首帧延迟**与帧间隔
- 终态 `succeeded`、`frames_processed`、`/frames`、`/detections` 都有数据
- 结束后自动删除测试媒体

实测输出（本机）：

```
[ok] POST 耗时 26 ms
[ok] 409 + TASK_ALREADY_RUNNING
[ok] 收到逐帧消息 100 条
[ok] POST 到首个 frame 的延迟 1765 ms
     帧间隔中位 87 ms（≈ 11.5 fps）
[ok] 最终状态 succeeded / frames_processed=100 / actual_mode=rgb
方案 A 黑盒验收通过 ✅
```

### 4.3 接口契约回归（需要 stub 检测器）

`e2e_test.py` 用合成图 + 假框来测业务闭环，**必须配 stub 检测器**（真实模型在合成渐变图上检不出目标，第 9 步会误报失败）。
不想动正在跑的服务时，可以起一个临时 stub 容器：

```bash
docker compose run --rm -d --name uav-stub \
  -e DETECTOR_BACKEND=stub -e WARMUP_ON_START=false \
  api uvicorn app.main:app --host 0.0.0.0 --port 8000

docker compose exec api python -m app.scripts.e2e_test --base http://uav-stub:8000
docker rm -f uav-stub
```

预期：`全部通过 ✅`（第 5 步会打印"POST 立即返回 pending（异步执行）"）。

### 4.4 手工观察（重点）

**两套前端都已接实时推送：**

- 模块化前端（团队主用）：`http://localhost:17880/` → 上传 → 开始检测 → **任务详情页的视频播放区域本身就是实时预览**
- MVP 单页：`http://localhost:17800/ui/`

> 静态文件会被浏览器缓存，请 **Ctrl+F5** 强刷一次。

模块化前端的行为（方案 A 第二阶段：缓冲式播放）：

1. 打开任务页时视频立即加载；**能播的部分先播**，和视频网站一样
2. 进度条上多了一层**浅色"已处理区间"**（缓冲条），深色是当前播放位置；
   播放头走到缓冲边界会**自动暂停**，角标显示「缓冲中…」，处理跟上来后自动续播
3. 拖动进度条 / 点「全部处理帧 / 报警帧」chip 只能跳到**已处理区间**；
   拖到还没处理的位置会被钳制到边界并提示
4. 拖到已处理区间内任意位置都能看到那一帧的框（不再有"拿最近帧硬套"的问题）
5. chip 列表和进度条上的红色告警标记**随处理实时增长**
6. 任务结束后缓冲条铺满、解除限制，恢复成完整播放器
7. **降级验证**：DevTools → Network → 右键 WS 连接 → 关闭，角标变成"WS 不可用，轮询中"，仍能分段播放

### 4.5 接口级验证（可选）

```bash
# 202 + pending
curl -i -X POST http://localhost:17800/api/detect-tasks \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"media_id": 1, "requested_mode": "auto"}'
```

## 5. 实测结果（2026-12-03，本机 RTX 4050 / 服务真实运行）

用例：`uavcb_outdoor_30s.mp4`（30 MB，900 帧，stride=5 → 处理 100 帧，真实 yolo11s 权重）

| 指标 | 改造前（同步） | 改造后（实测） |
|---|---|---|
| POST 返回耗时 | 整条流水线跑完 ≈ **11 s** | **26 ms** |
| POST 返回状态 | `succeeded` | `pending`（**202**） |
| 首个 frame 推送 | 不存在 | **POST 后 1.77 s** |
| 逐帧推送 | 无 | 100 条，帧间隔中位 87 ms（≈ 11.5 fps） |
| 任务总耗时 | ≈ 11 s（阻塞请求） | 10.5 s（后台，接口不阻塞） |
| 并发提交 | 允许，两条都变慢 | **409 TASK_ALREADY_RUNNING** |
| 结果 | 只能等返回 | WS `started/progress/frame/done`，可断线重连 |

> 首帧 1.77 s 里有约 1.3 s 是**解码 + 模型首次推理之外的固定开销**；
> 改造前这个数字是 **23.7 s**——因为模型懒加载（CUDA 初始化 + 权重加载 + 预热）
> 发生在第一个任务里。现在预热挪到了服务启动阶段（`WARMUP_ON_START=true`）。

### 5.1 预热带来的一个注意点

`WARMUP_ON_START=true` 会让**服务启动多花约 20 秒**（GPU 上 CUDA 上下文 + 权重加载）。
开发时 `--reload` 每改一次代码都会重启，嫌慢可以：

```bash
WARMUP_ON_START=false docker compose up -d api
```

## 6. 已知限制（不要误解为 bug）

1. **单进程部署**。事件总线是进程内实现，生产 CMD 已改成 `--workers 1`。
   要横向扩展必须把总线换成 Redis Pub/Sub（方案 C），否则 WS 会连到错误的进程。
2. **单线程串行**。`DETECT_WORKERS=1` 是刻意的：ultralytics `predict` 非线程安全，
   同进程并发会得到错乱结果。需要并发请上多进程（方案 C）。
3. **CPU 是硬瓶颈**。`DETECT_DEVICE=cpu` 时 960 输入约 200 ms/帧，流式也快不了；
   演示/验收建议 GPU（compose 默认 `DETECT_DEVICE=0` + `DETECT_HALF=true`）。
4. **帧图仍逐帧落盘**。方案 A 没动存储策略，3250 帧会产生约 300 MB 图片；
   后续可改成"只存告警帧 + 缩略图"。
5. **WS 可能被企业代理拦截**。前端已内置轮询降级，不是错误路径。

## 7. 回滚

```bash
# 查看改动
git status
# 全部撤销（未提交）
git checkout -- backend frontend docs docker docker-compose.yml
```

本次**没有提交任何 commit**，也没有 push。

## 8. 建议的下一步

1. 验收通过后提交一个 commit（建议信息：`feat(detect): 检测任务异步化 + WebSocket 流式推送`）
2. 把 `MAX_PROCESS_FRAMES` 上调到 300 左右（异步后不再受限），抽帧更密
3. 帧图落盘策略改为"告警帧 + 每 10 帧一张"，为长视频做准备
4. 若要多用户并发，再评估方案 C-lite（Redis Streams + 2 个 worker 进程）
