# state → 自适应选择器：置信度反馈 + 图像系数采样

日期：2026-12-22

## 1. 把 state 送进选择器

新增纯函数（`backend/app/services/selector.py`）：

```text
probe_confidence(probe_states)
    → 从每帧 state.detection.output.max 汇总前 N 帧：
      frames / mean_max_score / max_score / box_frames

refine_mode(initial_decision, probe_states=...)
    → 视频级置信度反馈
```

策略（只在 `requested_mode=auto` 的视频任务、前 N 帧后执行一次）：

```text
初始 rgb / ir
  ├── 前 N 帧平均最高检测分 ≥ 0.35 → 保持初始模式
  └── 低于 0.35
        ├── RGB/IR 都存在，且 IR 可用 → 升级 fusion
        ├── 初始 rgb 但 IR 对比度/清晰度不足 → 保持 rgb
        └── 缺少双模态输入 → 保持原模式
初始 fusion → 保持 fusion
手动模式 → 不参与反馈
```

配置：

```dotenv
SELECTOR_PROBE_FRAMES=5
SELECTOR_CONF_THRESHOLD=0.35
```

效果写入 `detect_tasks.decision_evidence.confidence_feedback`：

```json
{
  "frames": 5,
  "mean_max_score": 0.7892,
  "max_score": 0.8214,
  "box_frames": 5,
  "threshold": 0.35,
  "switched": false,
  "note": "初始已是 fusion，保持"
}
```

- 不逐帧切换，不会抖动；
- 只在前 N 帧评估一次；
- 升级 fusion 后更新 `task.actual_mode`、`decision_reason`；`ir→fusion` 时参考模态切回 RGB；
- 只做「单模态 → fusion」升级，不降级 fusion。

## 2. 降低逐帧 state 开销

原实现每帧对 RGB/IR 都做：

```text
BGR→gray + mean + std + Laplacian.var
```

开销约 1.3s/277 帧。图像质量是慢变量，改为：

```dotenv
FRAME_STATE_IMAGE_EVERY=5
```

- 每 5 帧计算一次图像质量；
- 中间帧复用最近一次统计，state 记录：
  - `image_source_frame`：最近一次统计来源帧；
  - `image_reused`：是否复用；
- 检测置信度、框数量、tracker、入侵状态仍然逐帧实时计算；
- 每帧 state 仍落库（没有省掉行）。

### 实测

| 任务 | state 图像统计 | 总耗时 | 推理 | 非推理 | FPS |
|---|---|---:|---:|---:|---:|
| 191 | 无 state | 8176ms | 7252ms | 924ms | 33.9 |
| 192 | 每帧计算 | 9480ms | 7682ms | 1798ms | 29.2 |
| **193** | **每 5 帧计算** | **9211ms** | **8184ms** | **1027ms** | **30.1** |

- 非推理开销：1798ms → 1027ms，约 **-771ms**；
- 相对无 state 任务，state 额外非推理约 **+103ms/277 帧**；
- 检测仍高于 25 FPS。

## 3. 任务 193 验证

```text
id=193 / media 130 / 277 帧 / fusion
elapsed=9211ms / inference=8184ms
第 272 帧 state：
  image_source_frame=270
  image_reused=true
  detection.output.max=0.7344
  tracker.confirmed=1
  intrusion.hit=true, region_ids=[41]
confidence_feedback:
  frames=5, mean_max_score=0.7892, switched=false
```

## 4. 测试

新增：

- `test_selector.py`：`probe_confidence` / 低置信 rgb→fusion / 高置信保持 / IR 差保持 / ir→fusion / fusion 保持；
- `test_frame_state.py`：state 结构、空框、top3；
- 全部 backend tests：**35 个通过**。

## 5. 文件

- `backend/app/services/selector.py`
- `backend/app/services/frame_state.py`
- `backend/app/services/pipeline.py`
- `backend/app/core/config.py`
- `backend/tests/test_selector.py` / `test_frame_state.py`
- `.env` / `.env.example` / `docker-compose.yml`

## 6. 未做

- 置信度反馈目前只在任务开头做一次；不是分段/逐帧闭环；
- 初始 mode 仍由图像规则决定；
- 没有真正学习式 classifier；这是规则 + 置信度反馈版本。
