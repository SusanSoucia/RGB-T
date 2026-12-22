"""应用配置。

值全部来自环境变量（由 docker-compose 注入），不在代码里硬编码密码。
Host 直接跑时，先 `export` 同名环境变量，或用 `docker compose run` 进容器。
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    # 数据库：容器内主机名是 db，不是 localhost
    database_url: str = "postgresql+psycopg://uav:uav@db:5432/uav"

    # 认证
    secret_key: str = "dev-only-change-me"
    access_token_expire_minutes: int = 720
    jwt_algorithm: str = "HS256"

    # 是否开放自主注册。
    # 需求说明书 V1.0 的 FR-01 原本写的是"不开放自主注册"，**经确认该条为笔误**，
    # 实际要支持用户在登录页自行注册，所以默认开启。
    # 自主注册只能拿到 user 角色，注册不出管理员。
    # 如需临时关闭（比如演示前锁定），把 ALLOW_SELF_REGISTER 设为 false 即可。
    allow_self_register: bool = True

    # 前端独立部署时的跨域来源（独立前端跑在 5173）
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]

    # 存储（与 compose 里的挂载点一致）
    upload_dir: str = "/data/uploads"
    snapshot_dir: str = "/data/uploads/snapshots"
    frames_dir: str = "/data/uploads/frames"
    max_upload_mb: int = 2048

    # 推理默认参数（写进任务记录，便于复现）
    default_confidence: float = 0.25
    default_iou: float = 0.45
    default_imgsz: int = 640

    # ---- 双模态结果级融合 ----
    # 检测器先以较低候选阈值出框，融合后再按 default_confidence 输出；
    # 这样跨模态只在一路弱时也能由另一路带起来，同时不把低分框暴露给告警。
    fusion_candidate_confidence: float = 0.01
    fusion_min_iou: float = 0.10
    fusion_max_dist: float = 0.60       # 中心距离 / 框对角线；容忍 AVID 弱对齐
    fusion_max_size_ratio: float = 2.5
    fusion_dist_weight: float = 0.5
    fusion_score_mode: str = "or"       # or / max / avg / boost
    fusion_geometry: str = "rgb"        # rgb / wbf；弱对齐下用 RGB 几何更稳
    fusion_post_nms: float = 0.50
    fusion_boost: float = 0.10

    # ---- 检测管线 ----
    # 每个任务最多处理多少帧。0 或负数表示**不限制**：按 media.frame_stride
    # 处理完整段视频（stride=1 即逐帧）。
    # 正数时仍按均匀铺满整段视频的逻辑（见 services/frames.py）。
    max_process_frames: int = 0
    # 单个任务的墙钟时间上限（秒）；0 / 负数 = 不限制。
    # 逐帧 + 无帧数上限时建议在演示环境按需设置；到点后任务标记 timeout 并保留已处理结果。
    task_timeout_s: float = 0.0
    # 视频默认不逐帧落 JPEG（视频播放用 <video>，只需告警快照）；设 true 可恢复旧行为。
    save_all_frames: bool = False
    # 推理后端：stub（假框，模型没训好时用）/ ultralytics（接真实权重）
    detector_backend: str = "stub"
    rgb_weights: str = ""
    ir_weights: str = ""
    # **每个模态各自的推理分辨率，必须和训练时一致**，否则精度会掉几个点：
    #   热红外模型在 640x512 原生尺寸上训的 -> 640
    #   可见光 1920x1080，为匹配目标像素尺度用 960 训的 -> 960
    # default_imgsz 只作为兜底，正常走 rgb_imgsz / ir_imgsz。
    rgb_imgsz: int = 960
    ir_imgsz: int = 640
    # 推理设备："0" = 第一块 GPU；"cpu" = 纯 CPU。
    # 容器里没有 GPU 时必须设 cpu，否则 ultralytics 报 invalid device。
    detect_device: str = ""
    # 半精度只在 GPU 上有意义（CPU 上会报错），默认关。
    detect_half: bool = False

    # ---- 运动轨迹 / 预测辅助 ----
    # 默认关闭，feature 分支验证通过后再打开；关闭时行为与原来完全一致。
    tracking_enabled: bool = True
    # 新轨迹至少命中多少帧才允许进入确认态
    track_confirm_hits: int = 3
    # 连续丢失多少帧后删除轨迹
    track_max_misses: int = 3
    # 关联门限（归一化坐标）：至少 2 倍目标尺寸，避免小目标因 IoU=0 丢配
    track_gate_min: float = 0.02
    # 归一化坐标/秒；低于该速度视为静止热斑，不告警。
    # 逐帧推理时热斑的像素级抖动会被除以 0.04s 放大，原 0.003 会误确认，
    # 所以默认提高到 0.08（真实无人机在 AVID 上通常约 0.1–0.3/s）。
    track_min_motion: float = 0.08
    # 高置信度目标允许在低运动时也确认（给悬停/真实目标留口子）
    track_high_score_confirm: float = 0.65
    # tentative / static 轨迹的分数缩放
    track_tentative_score_scale: float = 0.5
    track_static_score_scale: float = 0.3

    # ---- 后台执行（方案 A：异步 + 流式）----
    # 任务不再同步跑在请求里，而是丢进线程池，接口立刻返回。
    # **线程数固定为 1**：ultralytics 的 predict 非线程安全，同一个模型实例
    # 被多线程并发调用会得到错乱的框；要并发必须多进程（方案 C）。
    detect_workers: int = 1
    # 每 N 帧 flush / 每 M 帧 commit。GPU 很快时 DB 才是瓶颈，批量提交能快 2–3 倍。
    db_flush_every: int = 10
    db_commit_every: int = 50
    # WebSocket 订阅队列上限（满了丢最旧，绝不让慢客户端拖住后台线程）
    ws_backlog: int = 256
    # 多久没有事件就发一次心跳（秒），同时用来发现半死连接
    ws_idle_timeout_s: float = 15.0
    # 启动时预热检测模型：把首次推理的 10–20 秒从"第一个任务"挪到"服务启动"。
    # 开发时改代码会触发 --reload，每次重启都预热会变慢，可临时设 false。
    warmup_on_start: bool = True
    # 抽帧步长 >= 该值时改用 seek 采样（不再顺序解完整段视频）。
    # 实测：9777 帧的视频顺序解码 20.7s，seek 采 100 帧约 5.9s（3.5 倍）。
    # 步长小的时候顺序解码更划算（视频短、几乎每帧都要），所以用阈值切换。
    seek_sample_threshold: int = 16

    # ---- 标注视频导出 ----
    render_dir: str = "/data/uploads/renders"
    # 导出视频最多渲染多少帧（防止长视频把 CPU 占满）
    render_max_frames: int = 900

    # ---- 自适应模态选择阈值（需求 FR-06 / README §7.3）----
    # 注意：这三个值是**待标定**的初始经验值，必须用基线实验重定
    #   亮度均值低于此值 → 判为低照度，倾向热红外
    selector_dark_threshold: float = 40.0
    #   对比度（灰度标准差）低于此值 → 判为低质量
    selector_contrast_threshold: float = 25.0
    #   清晰度（拉普拉斯方差）低于此值 → 判为模糊
    selector_sharpness_threshold: float = 100.0
    # 低照度切 IR 前，额外确认 IR 是否可用；这两个值只看 IR 自身的灰度统计。
    selector_ir_min_contrast: float = 8.0
    selector_ir_min_sharpness: float = 4.0
    # 自动模式取前 N 帧统计的中位数（视频默认 5；图片恒为 1），避免首帧黑屏/转场误判。
    selector_sample_frames: int = 5
    # 逐帧保存光照/图像质量/检测置信度/轨迹/入侵状态到 frame_results.state（JSON）。
    # 为 false 时只保留原有 frame_results 字段，用于极端性能场景。
    frame_state_enabled: bool = True
    # 图像质量统计是慢变量：每 N 帧计算一次，其余帧复用最近一次统计并标注来源帧。
    # 检测置信度/轨迹/入侵仍逐帧实时计算；设为 1 恢复逐帧计算。
    frame_state_image_every: int = 5
    # ---- 分段置信度反馈（视频级，每段边界最多评估一次）----
    # 每 25 帧（1 秒 @25fps）一个决策段
    selector_segment_frames: int = 25
    # 切换后至少保持 50 帧，避免抖动
    selector_min_dwell_frames: int = 50
    # 低置信度升级 fusion / 高置信度才允许 fusion 降级 RGB
    selector_conf_threshold: float = 0.35
    selector_conf_high: float = 0.60
    # 连续多少个段满足候选才允许切换
    selector_conf_patience: int = 2

    # ---- 告警归并（视频场景必须，见 docs/api.md §8.1）----
    # 同一 (media, region) 上，间隔小于该秒数且位置相近的判定并入原告警，
    # 只累加 occurrence_count，不新增记录。避免 25fps 下告警刷屏。
    alert_merge_window_s: float = 3.0
    # 中心点距离阈值（归一化单位）
    alert_merge_distance: float = 0.1

    # ---- 侵入判定 ----
    # True = 落在区域边界上的点视为区域内（需求里的候选规则）
    region_boundary_inclusive: bool = True

    # ---- 前端分页 ----
    max_page_size: int = 100


settings = Settings()
