"""后端入口。

分层约定（不要破坏）：
    app/api/        ← HTTP 层：只做参数校验、鉴权、调用服务、返回 schema
    app/services/   ← 业务层：不碰 HTTP，可被脚本/测试直接调用
    app/models/     ← ORM
    app/schemas/    ← 请求/响应模型
    app/core/       ← 配置、安全、依赖、错误

依赖方向单向：api → services → models/schemas。services 不许 import api。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api import api_router
from app.core.config import settings  # noqa: F401
from app.core.errors import ApiError
from app.db.session import engine
from app.services.events import bus
from app.services.runner import shutdown as shutdown_runner

# MVP 前端：单文件、无需构建。后续换成 Vue 时，把这里指向构建产物即可。
FRONTEND_DIR = Path("/app/frontend/mvp")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 事件总线需要拿到当前事件循环：后台线程 publish 时用它 call_soon_threadsafe
    bus.bind_loop(asyncio.get_running_loop())
    try:
        with engine.connect() as conn:
            conn.execute(text("select 1"))
        print("[info] 数据库连接正常")
        print(f"[info] 推理后端 = {settings.detector_backend}")
        print(f"[info] 后台检测线程数 = {settings.detect_workers}")
        # 预热放在启动阶段：否则首个任务会先卡 10–20 秒（CUDA 初始化 + 模型加载）
        if settings.warmup_on_start and settings.detector_backend == "ultralytics":
            from app.services.detector import warmup_detectors

            warmup_detectors()
            print("[info] 检测模型预热完成")

        # 启动恢复：把崩溃/重启前遗留的 pending/running 任务重新排队。
        # 队列在进程内，不恢复的话这些任务会永远停在"排队中"。
        from app.db.session import SessionLocal
        from app.services.recovery import recover_orphan_tasks

        _db = SessionLocal()
        try:
            info = recover_orphan_tasks(_db)
            if info["requeued"] or info["failed"]:
                print(
                    f"[info] 启动恢复：重新排队 {len(info['requeued'])} 个任务"
                    f"（{info['requeued']}），标记失败 {len(info['failed'])} 个（{info['failed']}）"
                )
        finally:
            _db.close()
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 初始化失败: {exc}")
    yield
    # 停服时不再接新任务；正在跑的放到一半会被取消，前端会收到 WS 断开
    shutdown_runner(wait=False)


app = FastAPI(
    title="UAV Alert API",
    version="0.3.0",
    lifespan=lifespan,
    description="反无人机检测与预警系统。接口契约见 docs/api.md。",
)

# 独立前端与后端不同源，需要放行跨域。
#
# 除了配置里列出的来源，再用正则放行「本机任意端口」：
# Windows 的保留端口段会变（实测 5142–5241 被 Hyper-V 占掉，5173 正好在里面），
# 前端被迫换端口时不该还要改后端。只放行 localhost/127.0.0.1，不放公网来源。
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
)


# ---- 统一错误响应（docs/api.md §2.2）----
@app.exception_handler(ApiError)
async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message, "detail": exc.detail},
    )


app.include_router(api_router)


# ---- 健康检查（保留，环境自检用）----
@app.get("/health", tags=["health"])
def health() -> dict:
    return {"status": "ok", "service": "uav-alert-api"}


@app.get("/health/db", tags=["health"])
def health_db():
    try:
        with engine.connect() as conn:
            version = conn.execute(text("select version()")).scalar_one()
            tables = conn.execute(
                text(
                    "select count(*) from information_schema.tables "
                    "where table_schema = 'public'"
                )
            ).scalar_one()
        return {
            "db": "ok",
            "version": version,
            "public_tables": tables,
            "detector_backend": settings.detector_backend,
        }
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"db": "error", "detail": str(exc)}, status_code=503)


# ---- MVP 前端 ----
if FRONTEND_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="ui")


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/ui/")
