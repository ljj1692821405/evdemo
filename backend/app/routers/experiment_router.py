# -*- coding: utf-8 -*-
"""实验 API 路由。

实验是唯一持久化的评测对象。创建时后端会校验 scorerRefs 指向的版本都存在，
把 (id, version) 写死，之后评分器升版不影响该实验——这是「结果可复现」的底座。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from .. import rbac
from ..responses import ServiceError, ok
from ..services.experiment_management import experiment_service
from ..services.experiment_runner_service import run_experiment
from ..services.scorer_management import scorer_version_service

router = APIRouter(prefix="/api/experiments", tags=["实验"])

logger = logging.getLogger(__name__)


class ScorerRef(BaseModel):
    """评分器版本引用。"""

    id: str = Field(description="评分器 ID")
    version: int = Field(description="已发布的评分器版本号")


class CreateExperimentRequest(BaseModel):
    name: str = Field(description="实验名称")
    scorerRefs: list[ScorerRef] = Field(alias="scorer_refs", description="评分器版本引用列表")
    experimentId: str = Field(default="", alias="experiment_id", description="留空自动生成")
    description: str = Field(default="")
    snapshotId: str = Field(default="", alias="snapshot_id", description="仿真数据快照 ID，必填")
    fieldDictVersion: str = Field(default="", alias="field_dict_version")
    weights: dict[str, Any] = Field(default_factory=dict)
    createdBy: str = Field(default="system", alias="created_by")

    model_config = {"populate_by_name": True}


class CreateRunRequest(BaseModel):
    units: int = Field(default=0, description="本次运行的评测单元总数")
    status: str = Field(default="queued")
    summary: dict[str, Any] = Field(default_factory=dict)
    detail: list[Any] = Field(default_factory=list)
    # 幂等键：PM 连点两下「跑」只应起一个 run。前端生成一个 UUID 传过来，
    # 后端在最近窗口内按 (experiment_id, clientNonce) 复用；留空 = 不去重。
    clientNonce: str = Field(default="", alias="client_nonce", description="客户端幂等键（UUID）")

    model_config = {"populate_by_name": True}


class UpdateRunRequest(BaseModel):
    status: str | None = None
    doneUnits: int | None = Field(default=None, alias="done_units")
    errors: int | None = None
    cost: str | None = None
    summary: dict[str, Any] | None = None
    detail: list[Any] | None = None
    finished: bool = False

    model_config = {"populate_by_name": True}


# ========== 实验 ==========

@router.post("")
async def create_experiment(
    req: CreateExperimentRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """创建实验。先校验所有 scorerRefs 的版本真实存在，缺一个就整体拒绝。"""
    refs = [{"id": r.id, "version": r.version} for r in req.scorerRefs]
    # 版本存在性校验（缺失会抛 400 SCORER_VERSION_MISSING）
    scorer_version_service.resolve_refs(refs)

    experiment = experiment_service.create_experiment(
        req.name,
        refs,
        experiment_id=req.experimentId,
        description=req.description,
        snapshot_id=req.snapshotId,
        field_dict_version=req.fieldDictVersion,
        weights=req.weights,
        created_by=req.createdBy,
    )
    return ok(experiment)


@router.get("")
async def list_experiments(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """实验列表（当前租户）。"""
    experiments = experiment_service.list_experiments(limit=limit, offset=offset)
    return ok({"experiments": experiments, "total": len(experiments), "limit": limit, "offset": offset})


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str) -> dict[str, Any]:
    """实验详情。"""
    experiment = experiment_service.get_experiment(experiment_id)
    if not experiment:
        raise ServiceError(f"实验 '{experiment_id}' 不存在", 404)
    return ok(experiment)


@router.get("/{experiment_id}/resolved")
async def get_experiment_resolved(experiment_id: str) -> dict[str, Any]:
    """实验详情 + 把 scorerRefs 解析成完整版本快照（运行前预览 / 复现核对用）。"""
    experiment = experiment_service.get_experiment(experiment_id)
    if not experiment:
        raise ServiceError(f"实验 '{experiment_id}' 不存在", 404)
    resolved = scorer_version_service.resolve_refs(experiment.get("scorerRefs") or [])
    return ok({**experiment, "resolvedScorers": resolved})


@router.delete("/{experiment_id}")
async def delete_experiment(
    experiment_id: str,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """删除实验（连带其运行记录）。"""
    if not experiment_service.delete_experiment(experiment_id):
        raise ServiceError(f"实验 '{experiment_id}' 不存在", 404)
    return ok({"experimentId": experiment_id, "message": "实验已删除"})


# ========== 实验运行 ==========

@router.post("/{experiment_id}/runs")
async def create_run(
    experiment_id: str,
    req: CreateRunRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """创建并启动一次实验运行。

    幂等 & 互斥：
    - 若带 clientNonce，近 5 分钟内同实验同 nonce 已有 run，直接返回那条（不再起新任务）。
    - 该实验当前有 running/queued 的 run → 409，避免并行跑同一实验把结果搅成一团。
    """
    nonce = (req.clientNonce or "").strip()
    if nonce:
        existing = experiment_service.find_run_by_nonce(experiment_id, nonce, window_minutes=5)
        if existing:
            return ok({**existing, "idempotent": True})

    active = experiment_service.find_active_run(experiment_id)
    if active:
        raise ServiceError(
            f"实验 {experiment_id} 已有运行中的 run（{active.get('runId')}），请等它结束或取消后再起新的",
            409,
            code="RUN_ALREADY_ACTIVE",
            details={"activeRunId": active.get("runId"), "status": active.get("status")},
        )

    summary = dict(req.summary or {})
    if nonce:
        summary["clientNonce"] = nonce

    run = experiment_service.create_run(
        experiment_id,
        units=req.units,
        status="queued",  # 先入队；执行器拿到并发名额后才置 running
        summary=summary,
        detail=req.detail,
    )

    run_id = run.get("runId") or run.get("run_id")
    if not run_id:
        raise ServiceError("创建运行记录失败：run_id 缺失", 500)

    # 后台执行（不阻塞响应）
    async def _run_background():
        try:
            logger.info(f"后台执行实验 {experiment_id}, run_id={run_id}")
            await run_experiment(experiment_id, run_id)
        except Exception as e:
            logger.error(f"实验执行失败: {e}", exc_info=True)
            experiment_service.update_run(
                run_id,
                status="failed",
                finished=True,
                summary={"error": str(e)},
            )

    asyncio.create_task(_run_background())

    return ok(run)


@router.post("/{experiment_id}/rerun")
async def rerun_experiment(
    experiment_id: str,
    req: CreateRunRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """按上次配置重跑：与 create_run 完全一致，只是语义上更明确（UI 可直接挂到「重跑」按钮）。

    实验的 scorerRefs / snapshotId 已固化，这里不需要再传——拿到 experimentId 就能复现。
    """
    return await create_run(experiment_id, req, _role)


@router.get("/{experiment_id}/runs")
async def list_runs(experiment_id: str, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    """某实验的运行列表（新的在前）。"""
    runs = experiment_service.list_runs(experiment_id, limit=limit)
    return ok({"experimentId": experiment_id, "runs": runs, "total": len(runs)})


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    """单次运行详情（含 summary / detail 结果）。"""
    run = experiment_service.get_run(run_id)
    if not run:
        raise ServiceError(f"运行 '{run_id}' 不存在", 404)
    return ok(run)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """协作式取消一次 run。

    返回最新 run；若 run 已终态则不改状态（返回当前记录即可），不报错——
    这是幂等语义，前端取消按钮可以连点，不用防重。
    """
    cancelled = experiment_service.mark_run_cancelled(run_id, reason="user")
    if cancelled:
        return ok({**cancelled, "cancelled": True})
    # 未命中 queued/running：可能已经完成 / 本来就不存在。两者都返回当前状态，交给前端判断。
    run = experiment_service.get_run(run_id)
    if not run:
        raise ServiceError(f"运行 '{run_id}' 不存在", 404)
    return ok({**run, "cancelled": False, "note": "run 已非活跃状态，未执行取消"})


@router.put("/runs/{run_id}")
async def update_run(
    run_id: str,
    req: UpdateRunRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """更新运行进度与结果（供运行器回写）。"""
    run = experiment_service.update_run(
        run_id,
        status=req.status,
        done_units=req.doneUnits,
        errors=req.errors,
        cost=req.cost,
        summary=req.summary,
        detail=req.detail,
        finished=req.finished,
    )
    if not run:
        raise ServiceError(f"运行 '{run_id}' 不存在", 404)
    return ok(run)
