# -*- coding: utf-8 -*-
"""Agent 源库（Mastra 运行时）只读访问层。

设计要点（与 pg_service.py 刻意区分开，**不要合并**）：

|              | pg_service          | 本模块                        |
|--------------|---------------------|-------------------------------|
| 目标库        | HeyReel_Eval        | drama-agent-oversea           |
| 端口          | 5432                | 5433                          |
| 权限          | 读写                 | **只读**                       |
| 用途          | 平台业务数据          | 读 Agent 的 thread / message   |

「只读」不是靠自觉，是两层硬约束：
  1. 连接设 ``conn.read_only = True`` → PostgreSQL 发 ``BEGIN READ ONLY``，
     任何写语句直接报 ``cannot execute INSERT in a read-only transaction``
  2. 入口再做一次语句白名单校验（只放行 SELECT / WITH），拦住明显误用

源库账号 agent_oversea_user 实测拥有 INSERT/UPDATE/DELETE/TRUNCATE 全权，
所以第 1 条是唯一真正生效的技术兜底，**删掉它等于取消只读**。
"""
from __future__ import annotations

import re
from typing import Any

from ..config import agent_source_settings
from ..responses import ServiceError

try:  # 允许在未装驱动时仍可导入（便于纯前端联调 / 单元测试）
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]


# 只放行这两类语句；WITH 后面接写操作的情况极罕见，且 read_only 会兜住
_ALLOWED = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


def _require_driver() -> None:
    if psycopg is None:
        raise ServiceError("未安装 psycopg，请执行 pip install -r requirements.txt", 500)


def _settings():
    cfg = agent_source_settings()
    if not cfg.ready:
        raise ServiceError(
            "未配置 Agent 源库（config.json 的 AgentSource.postgres）", 500)
    return cfg


def table(name: str) -> str:
    """拼成 schema 限定的表名，避免 search_path 依赖。"""
    return f'{_settings().schema}.{name}'


def _readonly_connect():
    cfg = _settings()
    conn = psycopg.connect(cfg.conninfo(), row_factory=dict_row)
    # ⚠️ 这一行是「只读」的唯一技术保障，不要删
    conn.read_only = True
    return conn


def query(sql: str, params: tuple[Any, ...] | None = None,
          limit: int = 500) -> list[dict[str, Any]]:
    """执行只读查询。非 SELECT/WITH 语句直接拒绝，不发给数据库。"""
    _require_driver()
    if not _ALLOWED.match(sql):
        raise ServiceError(
            "Agent 源库只允许 SELECT 查询（禁止写入）", 403)
    try:
        with _readonly_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchmany(limit)
        return list(rows)
    except psycopg.Error as exc:  # type: ignore[union-attr]
        raise ServiceError(f"Agent 源库查询失败：{exc}", 502) from exc


def query_one(sql: str, params: tuple[Any, ...] | None = None) -> dict[str, Any] | None:
    rows = query(sql, params, limit=1)
    return rows[0] if rows else None


def probe() -> dict[str, Any]:
    """分层探测：建连 → 只读生效性 → 元信息。

    readonly_ok 为 True 说明写操作确实被 PostgreSQL 拒绝了。
    """
    cfg = agent_source_settings()
    result: dict[str, Any] = {
        "target": f"{cfg.user}@{cfg.host}:{cfg.port}/{cfg.db}",
        "schema": cfg.schema,
        "checks": [],
    }
    if not cfg.ready:
        result.update(ok=False, error="AgentSource.postgres 未配置完整")
        return result

    _require_driver()
    try:
        with _readonly_connect() as conn:
            result["checks"].append({"step": "connect", "ok": True,
                                     "detail": "建连成功（application_name=eval_platform_reader）"})
            with conn.cursor() as cur:
                cur.execute("select current_user as usr, current_database() as db, version() as v")
                info = cur.fetchone() or {}
                result["user"] = info.get("usr")
                result["database"] = info.get("db")
                result["server"] = (info.get("v") or "").split(",")[0]

                cur.execute(
                    "select count(*) as n from information_schema.tables "
                    "where table_schema = %s", (cfg.schema,))
                result["table_count"] = (cur.fetchone() or {}).get("n", 0)

                # 只读自检：对真实表插 NULL 主键。
                #   只读生效 → cannot execute INSERT in a read-only transaction
                #   只读失效 → null value in column "id" violates not-null constraint
                # 两种情况都不会真正写入数据，所以这个探测是安全的。
                cur.execute("savepoint ro_probe")
                try:
                    cur.execute(
                        "insert into {}.mastra_threads (id) values (null)".format(
                            cfg.schema))
                    readonly_ok = False
                except psycopg.Error as exc:
                    readonly_ok = "read-only transaction" in str(exc)
                finally:
                    cur.execute("rollback to savepoint ro_probe")
                result["readonly_ok"] = readonly_ok
                result["checks"].append({
                    "step": "readonly",
                    "ok": readonly_ok,
                    "detail": "写操作被拒绝" if readonly_ok else
                              "⚠️ 未检测到只读约束，请检查 conn.read_only",
                })
        result["ok"] = True
    except psycopg.Error as exc:  # type: ignore[union-attr]
        result["ok"] = False
        result["error"] = str(exc).strip()
        result["checks"].append({"step": "connect", "ok": False, "detail": result["error"]})
    return result
