# -*- coding: utf-8 -*-
"""FastAPI 应用装配。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import __version__
from .config import server_settings
from .middleware.tenant_middleware import TenantMiddleware
from .responses import ServiceError, fail
from .routers import llm, oss, pg, system
from .services import llm_service
from .routers import (
    auth_router,
    capability_router,
    dataset_router,
    experiment_router,
    flow_config_router,
    judge_router,
    pipeline_router,
    result_router,
    scorer_router,
    snapshot_router,
    task_router,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
log = logging.getLogger("eval.backend")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """应用生命周期：启动任务执行器；关闭时停协程并释放 LLM 连接池。"""
    import asyncio

    from .services.task_execution import task_executor_service

    worker = asyncio.create_task(task_executor_service.start_task_executor())

    # 上次进程退出时可能留有半截任务（内存队列会丢），启动时按三件事收尾：
    #   1. 租约过期的明细 → 退回 pending（worker 已死）
    #   2. 久无动静的 running 任务 → 退回 pending（整进程崩了）
    #   3. 其余 pending 任务 → 重新入队
    # 顺序不能反：先把状态回滚干净，再补投，否则会把半截任务当正常任务捡起来。
    try:
        dead_tasks = task_executor_service.reclaim_dead_worker_items()
        reclaimed_items = task_executor_service.reclaim_stale_items()
        orphan_tasks = task_executor_service.reclaim_orphan_tasks()
        reclaimed_tasks = task_executor_service.reclaim_stale_tasks()
        if dead_tasks or reclaimed_items or orphan_tasks or reclaimed_tasks:
            log.info("启动回收：死进程遗留任务 %d %s、过期租约明细 %d 条、"
                     "孤儿任务 %d %s、无明细僵死任务 %d %s",
                     len(dead_tasks), dead_tasks, reclaimed_items,
                     len(orphan_tasks), orphan_tasks,
                     len(reclaimed_tasks), reclaimed_tasks)
        pending = await task_executor_service.requeue_pending_tasks()
        if pending:
            log.info("重启补投 pending 任务 %d 个：%s", len(pending), pending)
    except Exception as exc:  # noqa: BLE001 回收失败不该阻止服务启动
        log.warning("启动回收/补投失败：%s", exc)

    # 实验 run 回收：task_executor 管的是仿真任务，这里独立回收 eval_experiment_runs
    # 的僵尸记录（前端建的实验 run 在进程崩溃时会卡住 queued/running，没其他人管）。
    from .services.experiment_management import experiment_service as _exp_svc
    try:
        reaped = _exp_svc.reap_stale_runs(stale_minutes=60)
        if reaped:
            log.info("启动回收：实验 run 僵尸 %d 条", reaped)
    except Exception as exc:  # noqa: BLE001
        log.warning("回收实验僵尸 run 失败：%s", exc)

    # 常驻回收协程：每 5 分钟扫一次。频率够低不占资源；够高让 1 小时阈值不至于错过
    # 新建的 run 自己触达阈值的那段时间（PM 等得起 5 分钟，等不起整小时）。
    async def _reap_loop() -> None:
        while True:
            try:
                await asyncio.sleep(300)
                n = _exp_svc.reap_stale_runs(stale_minutes=60)
                if n:
                    log.info("定时回收：实验 run 僵尸 %d 条", n)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 单次失败不要终结协程
                log.warning("定时回收实验 run 失败：%s", exc)

    reaper = asyncio.create_task(_reap_loop())

    try:
        yield
    finally:
        worker.cancel()
        reaper.cancel()
        for t in (worker, reaper):
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await llm_service.close_client()


def create_app() -> FastAPI:
    settings = server_settings()
    app = FastAPI(
        title="评测平台后端",
        version=__version__,
        description="前后端分离后端服务：LLM 代理 / PostgreSQL / OSS",
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins or ["http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # 租户上下文：解析 x-org-id / x-product-line-id / x-agent-id
    app.add_middleware(TenantMiddleware)

    @app.middleware("http")
    async def token_guard(request: Request, call_next):
        """可选内部令牌校验：API_TOKEN 为空时不做任何拦截（本地开发）。"""
        token = server_settings().api_token
        if token and not request.url.path.startswith(("/docs", "/openapi.json", "/api/health")):
            if request.headers.get("x-api-token") != token:
                return JSONResponse(status_code=401, content=fail("缺少或错误的 x-api-token"))
        return await call_next(request)

    @app.exception_handler(ServiceError)
    async def handle_service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=fail(exc.message, **exc.extra))

    app.include_router(system.router)
    app.include_router(llm.router)
    app.include_router(pg.router)
    app.include_router(oss.router)

    # 评测平台 API 路由
    app.include_router(auth_router.router)
    app.include_router(flow_config_router.router)
    app.include_router(task_router.router)
    app.include_router(result_router.router)
    app.include_router(dataset_router.router)
    app.include_router(judge_router.router)
    app.include_router(scorer_router.router)
    app.include_router(capability_router.router)
    app.include_router(experiment_router.router)
    app.include_router(snapshot_router.router)
    app.include_router(pipeline_router.router)

    return app


app = create_app()
