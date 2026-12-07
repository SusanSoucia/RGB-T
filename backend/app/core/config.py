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

    # ---- 检测管线 ----
    # 每个任务最多处理多少帧。帧会**均匀铺满整段视频**（见 services/frames.py），
    # 不会被长视频拖死，但取值决定时间分辨率与响应时间：
    #   100 帧 / 93 秒视频 -> 每 0.96 秒一个样本，同步请求约 35 秒
    #   200 帧 / 93 秒视频 -> 每 0.48 秒一个样本，同步请求约 59 秒
    # 取 100 是因为**检测目前是同步的**，59 秒已接近浏览器/反代的 60 秒超时线。
    # 等后端同学把它改成异步（立刻返回 task_id + 前端轮询进度），可以再往上调。
    max_process_frames: int = 100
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
    detect_device: str = "cpu"
    # 半精度只在 GPU 上有意义（CPU 上会报错），默认关。
    detect_half: bool = False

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
