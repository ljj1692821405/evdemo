# -*- coding: utf-8 -*-
"""产线管理 API 路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from .. import rbac
from ..responses import ServiceError, ok
from ..services.pipeline_management import pipeline_service
from ..tenant import resolve_org

router = APIRouter(prefix="/api/pipelines", tags=["产线管理"])


class CreatePipelineRequest(BaseModel):
    name: str = Field(description="产线名称，如「剧梦 B 端」")
    code: str = Field(description="英文代码，唯一，如 manjv-b")
    bizType: str = Field(default="workflow", alias="biz_type",
                         description="业务类型：agent | workflow")
    owner: str = Field(default="")
    description: str = Field(default="")
    config: dict[str, Any] = Field(default_factory=dict)
    model_config = {"populate_by_name": True}


class UpdatePipelineRequest(BaseModel):
    name: str | None = None
    owner: str | None = None
    description: str | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None


class UpsertNodeRequest(BaseModel):
    code: str = Field(description="节点唯一代码，如 element_extract")
    name: str = Field(description="节点显示名称")
    stage: str = Field(default="text", description="text | visual | input")
    ordinal: int = Field(default=0)
    producesArtifact: str = Field(default="", alias="produces_artifact")
    dataSource: dict[str, Any] = Field(default_factory=dict, alias="data_source")
    evalTypes: list[str] = Field(default_factory=list, alias="eval_types",
                                  description="rule|text_llm|vlm|video|human")
    pendingQuestions: list[str] = Field(default_factory=list, alias="pending_questions")
    enabled: bool = Field(default=True)
    model_config = {"populate_by_name": True}


# ── 产线 CRUD ──

@router.get("")
async def list_pipelines() -> dict[str, Any]:
    """列出当前 org 所有产线。"""
    org_id = resolve_org(None)
    pipelines = pipeline_service.list_pipelines(org_id=org_id)
    return ok({"pipelines": pipelines, "total": len(pipelines)})


@router.post("")
async def create_pipeline(
    req: CreatePipelineRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    """新建产线。"""
    org_id = resolve_org(None)
    pipeline = pipeline_service.create_pipeline(
        name=req.name,
        code=req.code,
        biz_type=req.bizType,
        owner=req.owner,
        description=req.description,
        config=req.config,
        org_id=org_id,
        created_by="current_user",
    )
    return ok(pipeline)


@router.get("/{pipeline_id}")
async def get_pipeline(pipeline_id: str) -> dict[str, Any]:
    pipeline = pipeline_service.get_pipeline(pipeline_id)
    if not pipeline:
        raise ServiceError(f"产线 '{pipeline_id}' 不存在", 404)
    return ok(pipeline)


@router.patch("/{pipeline_id}")
async def update_pipeline(
    pipeline_id: str,
    req: UpdatePipelineRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    updated = pipeline_service.update_pipeline(
        pipeline_id,
        name=req.name,
        owner=req.owner,
        description=req.description,
        enabled=req.enabled,
        config=req.config,
    )
    if not updated:
        raise ServiceError(f"产线 '{pipeline_id}' 不存在", 404)
    return ok(updated)


@router.delete("/{pipeline_id}")
async def delete_pipeline(
    pipeline_id: str,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    if not pipeline_service.delete_pipeline(pipeline_id):
        raise ServiceError(f"产线 '{pipeline_id}' 不存在", 404)
    return ok({"pipelineId": pipeline_id, "message": "产线已删除"})


# ── 节点 ──

@router.get("/{pipeline_id}/nodes")
async def list_nodes(pipeline_id: str) -> dict[str, Any]:
    nodes = pipeline_service.list_nodes(pipeline_id)
    return ok({"pipelineId": pipeline_id, "nodes": nodes, "total": len(nodes)})


@router.put("/{pipeline_id}/nodes/{node_code}")
async def upsert_node(
    pipeline_id: str,
    node_code: str,
    req: UpsertNodeRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    node = pipeline_service.upsert_node(
        pipeline_id=pipeline_id,
        code=node_code,
        name=req.name,
        stage=req.stage,
        ordinal=req.ordinal,
        produces_artifact=req.producesArtifact,
        data_source=req.dataSource,
        eval_types=req.evalTypes,
        pending_questions=req.pendingQuestions,
        enabled=req.enabled,
    )
    return ok(node)


@router.delete("/{pipeline_id}/nodes/{node_code}")
async def delete_node(
    pipeline_id: str,
    node_code: str,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    if not pipeline_service.delete_node(pipeline_id, node_code):
        raise ServiceError(f"节点 '{node_code}' 不存在", 404)



# ── 产线业务 ──

class UpsertAgentRequest(BaseModel):
    code: str = Field(description="业务唯一代码，如 manjv-workflow")
    name: str = Field(description="业务显示名称")
    endpoint: str = Field(default="")
    protocol: str = Field(default="HTTP")
    owner: str = Field(default="")
    description: str = Field(default="")
    enabled: bool = Field(default=True)
    config: dict[str, Any] = Field(default_factory=dict)


@router.get("/{pipeline_id}/agents")
async def list_agents(pipeline_id: str) -> dict[str, Any]:
    """列出某条产线下的业务。切换产线时前端刷新用。"""
    agents = pipeline_service.list_agents(pipeline_id)
    return ok({"pipelineId": pipeline_id, "agents": agents, "total": len(agents)})


@router.put("/{pipeline_id}/agents/{agent_code}")
async def upsert_agent(
    pipeline_id: str,
    agent_code: str,
    req: UpsertAgentRequest,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    agent = pipeline_service.upsert_agent(
        pipeline_id=pipeline_id,
        code=agent_code,
        name=req.name,
        endpoint=req.endpoint,
        protocol=req.protocol,
        owner=req.owner,
        description=req.description,
        enabled=req.enabled,
        config=req.config,
    )
    return ok(agent)


@router.delete("/{pipeline_id}/agents/{agent_code}")
async def delete_agent(
    pipeline_id: str,
    agent_code: str,
    _role: str = rbac.require(rbac.PERM_EVAL_WRITE),
) -> dict[str, Any]:
    if not pipeline_service.delete_agent(pipeline_id, agent_code):
        raise ServiceError(f"业务 '{agent_code}' 不存在", 404)
    return ok({"agentCode": agent_code, "message": "业务已删除"})

    return ok({"nodeCode": node_code, "message": "节点已删除"})
