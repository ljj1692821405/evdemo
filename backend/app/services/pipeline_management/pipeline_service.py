# -*- coding: utf-8 -*-
"""产线管理服务。

产线（Pipeline）是评测平台的顶层业务容器。
每条产线对应一套评测链路（B 端剧本模式 / C 端 Agent），
持有自己的节点定义、评测器、数据源规则，互不干扰。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from ...responses import ServiceError
from ..pg_service import execute, query


def _j(v: Any) -> str:
    if isinstance(v, str):
        return v or "{}"
    return json.dumps(v if v is not None else {}, ensure_ascii=False)


def _load(v: Any, default: Any = None) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return default
    return v if v is not None else default


def _row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["pipeline_id"],
        "name": row.get("name") or "",
        "code": row.get("code") or "",
        "bizType": row.get("biz_type") or "agent",   # agent | workflow
        "owner": row.get("owner") or "",
        "desc": row.get("description") or "",
        "enabled": bool(row.get("enabled", True)),
        "config": _load(row.get("config"), {}),
        "nodeCount": int(row.get("node_count") or 0),
        "createdAt": str(row.get("created_at") or ""),
        "updatedAt": str(row.get("updated_at") or ""),
    }


def list_pipelines(org_id: str = "default") -> list[dict[str, Any]]:
    rows = query(
        """
        SELECT p.*,
               (SELECT COUNT(*) FROM eval_pipeline_nodes n
                WHERE n.pipeline_id = p.pipeline_id) AS node_count
        FROM eval_pipelines p
        WHERE p.org_id = %s
        ORDER BY p.created_at ASC
        """,
        params=(org_id,),
    )
    return [_row(r) for r in rows]


def get_pipeline(pipeline_id: str) -> dict[str, Any] | None:
    rows = query(
        """
        SELECT p.*,
               (SELECT COUNT(*) FROM eval_pipeline_nodes n
                WHERE n.pipeline_id = p.pipeline_id) AS node_count
        FROM eval_pipelines p
        WHERE p.pipeline_id = %s
        """,
        params=(pipeline_id,),
        limit=1,
    )
    return _row(rows[0]) if rows else None


def create_pipeline(
    name: str,
    code: str,
    biz_type: str = "agent",
    owner: str = "",
    description: str = "",
    config: dict[str, Any] | None = None,
    org_id: str = "default",
    created_by: str = "system",
) -> dict[str, Any]:
    if not name.strip():
        raise ServiceError("产线名称不能为空", 400)
    if not code.strip():
        raise ServiceError("产线代码不能为空", 400)
    dup = query(
        "SELECT pipeline_id FROM eval_pipelines WHERE code = %s AND org_id = %s LIMIT 1",
        params=(code.strip(), org_id),
        limit=1,
    )
    if dup:
        raise ServiceError(f"产线代码 '{code}' 已存在", 409, code="PIPELINE_CODE_EXISTS")

    pid = f"pl_{uuid.uuid4().hex[:12]}"
    rows = execute(
        """
        INSERT INTO eval_pipelines
            (pipeline_id, name, code, biz_type, owner, description, config, org_id, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
        RETURNING *
        """,
        params=(
            pid, name.strip(), code.strip(), biz_type, owner, description,
            _j(config or {}), org_id, created_by,
        ),
        fetch=True, limit=1,
    )
    if not rows:
        raise ServiceError("创建产线失败", 500)
    r = dict(rows[0])
    r["node_count"] = 0
    return _row(r)


def update_pipeline(pipeline_id: str, **kwargs: Any) -> dict[str, Any] | None:
    sets, params = [], []
    for k, v in kwargs.items():
        if v is None:
            continue
        if k == "config":
            sets.append("config = %s::jsonb"); params.append(_j(v))
        else:
            col = {"name": "name", "owner": "owner", "description": "description",
                   "enabled": "enabled"}.get(k, k)
            sets.append(f"{col} = %s"); params.append(v)
    if not sets:
        return get_pipeline(pipeline_id)
    sets.append("updated_at = CURRENT_TIMESTAMP")
    params.append(pipeline_id)
    rows = execute(
        f"UPDATE eval_pipelines SET {', '.join(sets)} WHERE pipeline_id = %s RETURNING *",
        params=(*params,), fetch=True, limit=1,
    )
    if not rows:
        return None
    r = dict(rows[0])
    r["node_count"] = query(
        "SELECT COUNT(*) AS c FROM eval_pipeline_nodes WHERE pipeline_id = %s",
        params=(pipeline_id,), limit=1,
    )[0]["c"]
    return _row(r)


def delete_pipeline(pipeline_id: str) -> bool:
    rows = execute(
        "DELETE FROM eval_pipelines WHERE pipeline_id = %s RETURNING pipeline_id",
        params=(pipeline_id,), fetch=True, limit=1,
    )
    return bool(rows)


# ── 节点 ──

def _node_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["node_id"],
        "pipelineId": row["pipeline_id"],
        "code": row.get("code") or "",
        "name": row.get("name") or "",
        "stage": row.get("stage") or "text",
        "ordinal": int(row.get("ordinal") or 0),
        "producesArtifact": row.get("produces_artifact") or "",
        "dataSource": _load(row.get("data_source"), {}),
        "evalTypes": _load(row.get("eval_types"), []),
        "pendingQuestions": _load(row.get("pending_questions"), []),
        "enabled": bool(row.get("enabled", True)),
        "createdAt": str(row.get("created_at") or ""),
    }


def list_nodes(pipeline_id: str) -> list[dict[str, Any]]:
    rows = query(
        "SELECT * FROM eval_pipeline_nodes WHERE pipeline_id = %s ORDER BY ordinal ASC",
        params=(pipeline_id,),
    )
    return [_node_row(r) for r in rows]


def upsert_node(
    pipeline_id: str, code: str, name: str, stage: str = "text",
    ordinal: int = 0, produces_artifact: str = "",
    data_source: dict[str, Any] | None = None,
    eval_types: list[str] | None = None,
    pending_questions: list[str] | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    nid = f"nd_{uuid.uuid4().hex[:12]}"
    rows = execute(
        """
        INSERT INTO eval_pipeline_nodes
            (node_id, pipeline_id, code, name, stage, ordinal,
             produces_artifact, data_source, eval_types, pending_questions, enabled)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s)
        ON CONFLICT (pipeline_id, code)
        DO UPDATE SET name=EXCLUDED.name, stage=EXCLUDED.stage, ordinal=EXCLUDED.ordinal,
            produces_artifact=EXCLUDED.produces_artifact, data_source=EXCLUDED.data_source,
            eval_types=EXCLUDED.eval_types, pending_questions=EXCLUDED.pending_questions,
            enabled=EXCLUDED.enabled, updated_at=CURRENT_TIMESTAMP
        RETURNING *
        """,
        params=(
            nid, pipeline_id, code, name, stage, ordinal, produces_artifact,
            _j(data_source or {}),
            json.dumps(eval_types or [], ensure_ascii=False),
            json.dumps(pending_questions or [], ensure_ascii=False),
            enabled,
        ),
        fetch=True, limit=1,
    )
    if not rows:
        raise ServiceError("保存节点失败", 500)
    return _node_row(rows[0])


def delete_node(pipeline_id: str, node_code: str) -> bool:
    rows = execute(
        "DELETE FROM eval_pipeline_nodes WHERE pipeline_id = %s AND code = %s RETURNING node_id",
        params=(pipeline_id, node_code), fetch=True, limit=1,
    )


# ── 产线业务（挂在产线下的业务单元）──

def _agent_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["agent_id"],
        "pipelineId": row["pipeline_id"],
        "name": row.get("name") or "",
        "code": row.get("code") or "",
        "endpoint": row.get("endpoint") or "",
        "protocol": row.get("protocol") or "HTTP",
        "owner": row.get("owner") or "",
        "desc": row.get("description") or "",
        "enabled": bool(row.get("enabled", True)),
        "config": _load(row.get("config"), {}),
        "createdAt": str(row.get("created_at") or ""),
    }


def list_agents(pipeline_id: str) -> list[dict[str, Any]]:
    rows = query(
        "SELECT * FROM eval_pipeline_agents WHERE pipeline_id = %s ORDER BY created_at ASC",
        params=(pipeline_id,),
    )
    return [_agent_row(r) for r in rows]


def upsert_agent(
    pipeline_id: str,
    code: str,
    name: str,
    *,
    endpoint: str = "",
    protocol: str = "HTTP",
    owner: str = "",
    description: str = "",
    enabled: bool = True,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # 唯一键是 (pipeline_id, code)，先查已存在条目复用 agent_id，否则新发一个
    existing = query(
        "SELECT agent_id FROM eval_pipeline_agents WHERE pipeline_id = %s AND code = %s LIMIT 1",
        params=(pipeline_id, code), limit=1,
    )
    aid = existing[0]["agent_id"] if existing else f"ag_{uuid.uuid4().hex[:12]}"
    rows = execute(
        """
        INSERT INTO eval_pipeline_agents
            (agent_id, pipeline_id, name, code, endpoint, protocol, owner, description, enabled, config)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (pipeline_id, code)
        DO UPDATE SET name=EXCLUDED.name, endpoint=EXCLUDED.endpoint, protocol=EXCLUDED.protocol,
            owner=EXCLUDED.owner, description=EXCLUDED.description, enabled=EXCLUDED.enabled,
            config=EXCLUDED.config, updated_at=CURRENT_TIMESTAMP
        RETURNING *
        """,
        params=(aid, pipeline_id, name, code, endpoint, protocol, owner, description, enabled, _j(config or {})),
        fetch=True, limit=1,
    )
    if not rows:
        raise ServiceError("保存业务失败", 500)
    return _agent_row(rows[0])


def delete_agent(pipeline_id: str, agent_code: str) -> bool:
    rows = execute(
        "DELETE FROM eval_pipeline_agents WHERE pipeline_id = %s AND code = %s RETURNING agent_id",
        params=(pipeline_id, agent_code), fetch=True, limit=1,
    )
    return bool(rows)

    return bool(rows)
