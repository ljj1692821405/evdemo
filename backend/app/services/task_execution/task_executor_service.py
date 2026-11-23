# -*- coding: utf-8 -*-
"""任务执行服务：管理评测任务的异步执行。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from typing import Any

from ..pg_service import execute, execute_many, query
from ...responses import ServiceError
from ...tenant import (
    Tenant,
    get_tenant,
    reset_tenant,
    resolve_agent,
    resolve_org,
    resolve_product_line,
    scope_conditions,
    set_tenant,
)

log = logging.getLogger(__name__)

# 全局任务队列和执行状态
_task_queue: asyncio.Queue | None = None
_running_tasks: dict[str, asyncio.Task] = {}
_max_concurrent_tasks = 5

# 后台执行协程脱离了请求上下文（ContextVar 丢失），这里按 task_id 记住
# 提交时的租户三元组，执行时再恢复，保证写 eval_results 落到正确的组织/产线/Agent。
_task_tenants: dict[str, Tenant] = {}

# ========== 任务明细（eval_task_items）相关 ==========
#
# 租约（lease）：worker 领取一条 case 时写下"我占到什么时候"。
# 到期没续 = 这个 worker 死了，该行可以被别人回收重跑。
# 取 15 分钟是因为单 case 最长约 4 分钟（多轮 + 4 次自动作答），留足余量；
# 代价是崩溃后最多等这么久才回收，换来的是"绝不误抢活着的任务"。
LEASE_MINUTES = 15
# 任务级僵死判定：每跑完一条 case 都会回写 completed/failed，所以 updated_at
# 一直不动的 running 任务（超过该阈值）就是孤儿。
STALE_TASK_MINUTES = 15

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"


def case_ids_of(input_list: list[dict[str, Any]]) -> list[str]:
    """从提交的 input_data 里取出每条 case 的标识，保证同一任务内唯一。

    优先级：case_id / caseId / id，都没有就用序号兜底。
    同一批里出现重复标识时加 #2、#3 后缀——因为 (task_id, case_id) 是唯一键，
    直接用重复值会让整批写入失败，而"用户重复提交同一条 case"是合法输入。
    """
    seen: dict[str, int] = {}
    out: list[str] = []
    for idx, item in enumerate(input_list or []):
        raw = ""
        if isinstance(item, dict):
            for key in ("case_id", "caseId", "id"):
                if item.get(key):
                    raw = str(item[key]).strip()
                    break
        cid = raw or f"case_{idx + 1:03d}"
        n = seen.get(cid, 0) + 1
        seen[cid] = n
        out.append(cid if n == 1 else f"{cid}#{n}")
    return out


def create_task_items(
    task_id: str,
    input_list: list[dict[str, Any]],
    org_id: str,
    product_line_id: str,
    agent_id: str,
) -> int:
    """为任务建 N 行明细（全部 pending）。返回写入行数。"""
    ids = case_ids_of(input_list)
    rows = [
        (task_id, cid, idx, org_id, product_line_id, agent_id)
        for idx, cid in enumerate(ids)
    ]
    sql = """
        INSERT INTO eval_task_items
            (task_id, case_id, seq, org_id, product_line_id, agent_id, status)
        VALUES (%s, %s, %s, %s, %s, %s, 'pending')
        ON CONFLICT (task_id, case_id) DO NOTHING
    """
    return execute_many(sql, rows)


def claim_task_item(task_id: str, case_id: str) -> bool:
    """抢占一条明细。返回 True 表示抢到（这次由我跑）。

    用 UPDATE ... WHERE status='pending' 做原子抢占：两个 worker 同时抢同一条，
    只有一个能改到 1 行，另一个拿到 0 行直接跳过——不需要额外加锁。
    """
    rows = execute(
        "UPDATE eval_task_items "
        "SET status = 'running', worker = %s, lease_until = now() + (%s * interval '1 minute'), "
        "    started_at = COALESCE(started_at, now()), attempt = attempt + 1, updated_at = now() "
        "WHERE task_id = %s AND case_id = %s AND status = 'pending' "
        "RETURNING id",
        (WORKER_ID, LEASE_MINUTES, task_id, case_id),
        fetch=True,
    )
    return bool(rows)


def finish_task_item(
    task_id: str,
    case_id: str,
    ok: bool,
    result_id: int | None = None,
    error: str | None = None,
) -> None:
    """把一条明细落到终态。"""
    execute(
        "UPDATE eval_task_items "
        "SET status = %s, result_id = %s, error = %s, "
        "    finished_at = now(), lease_until = NULL, updated_at = now() "
        "WHERE task_id = %s AND case_id = %s",
        ("done" if ok else "failed",
         result_id if ok else None,
         None if ok else (error or "")[:2000],
         task_id, case_id),
    )


def _pid_alive(pid: int) -> bool:
    """判断本机某进程是否还活着（跨平台，Windows 不能对 pid 0 用 os.kill）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def reclaim_dead_worker_items() -> list[str]:
    """回收「同机、且那个进程已经不在了」的明细，并把这些明细所属任务退回 pending。

    只靠租约回收的话，崩溃后要等满 LEASE_MINUTES（15 分钟）才续跑，
    对本地演示和多实例调试都太慢。既然 worker 记的是 host:pid，
    同一台机器上就能直接问一句"那个 pid 还活着吗"——死了立即回收。
    跨机的情况仍走租约超时，避免误抢活着的远端 worker。

    顺带把任务也退回 pending：否则任务仍是 running，补投逻辑不会捡起它，
    明细虽然回到 pending 也没人跑。返回被回收的 task_id 列表。
    """
    rows = query(
        "SELECT id, task_id, worker FROM eval_task_items "
        "WHERE status = 'running' AND worker IS NOT NULL")
    dead: list[int] = []
    task_ids: set[str] = set()
    me = os.getpid()
    host = socket.gethostname()
    for r in rows or []:
        worker_host, _, pid_text = str(r["worker"]).rpartition(":")
        if worker_host != host:
            continue
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid == me:
            continue
        if not _pid_alive(pid):
            dead.append(int(r["id"]))
            task_ids.add(str(r["task_id"]))
    if not dead:
        return []

    execute(
        "UPDATE eval_task_items "
        "SET status = 'pending', worker = NULL, lease_until = NULL, updated_at = now() "
        "WHERE id = ANY(%s)",
        (dead,),
    )
    execute(
        "UPDATE eval_tasks SET status = 'pending', updated_at = now() "
        "WHERE task_id = ANY(%s) AND status = 'running'",
        (list(task_ids),),
    )
    return sorted(task_ids)


def reclaim_stale_items() -> int:
    """把租约过期的 running 明细退回 pending（worker 已死）。"""
    n = execute(
        "UPDATE eval_task_items "
        "SET status = 'pending', worker = NULL, lease_until = NULL, updated_at = now() "
        "WHERE status = 'running' AND lease_until IS NOT NULL AND lease_until < now()",
    )
    return int(n or 0)


def reclaim_orphan_tasks() -> list[str]:
    """回收「没有 worker 在跑」的 running 任务（明细可续跑的那些）。

    判据比时间更可靠：任务下所有明细都不在 running，且 2 分钟没动静，
    就说明没有活人在跑它（有 case 在执行时，对应明细一定是 running）。
    2 分钟窗口留给"跑完一条、正要领下一条"的空档。
    """
    rows = execute(
        "UPDATE eval_tasks t SET status = 'pending', updated_at = now() "
        "WHERE t.status = 'running' "
        "  AND t.updated_at < now() - (2 * interval '1 minute') "
        "  AND EXISTS (SELECT 1 FROM eval_task_items i WHERE i.task_id = t.task_id) "
        "  AND NOT EXISTS (SELECT 1 FROM eval_task_items i "
        "                  WHERE i.task_id = t.task_id AND i.status = 'running') "
        "RETURNING t.task_id",
        fetch=True,
    )
    return [r["task_id"] for r in rows or []]


def reclaim_stale_tasks() -> list[str]:
    """把长时间没动静的 running 任务退回 pending（针对没有明细的老任务）。"""
    rows = execute(
        "UPDATE eval_tasks SET status = 'pending', updated_at = now() "
        "WHERE status = 'running' "
        "  AND updated_at < now() - (%s * interval '1 minute') "
        "  AND NOT EXISTS (SELECT 1 FROM eval_task_items i "
        "                  WHERE i.task_id = eval_tasks.task_id) "
        "RETURNING task_id",
        (STALE_TASK_MINUTES,),
        fetch=True,
    )
    return [r["task_id"] for r in rows or []]


def row_to_task(row: dict[str, Any]) -> dict[str, Any]:
    """数据库行 → 前端 DTO（snake_case 转 camelCase）。

    与 dataset_service 的 _row_to_xxx 保持同一约定：接口层统一输出 camelCase，
    前端 api-client 不需要再做键名映射。
    """
    total = int(row.get("total_cases") or 0)
    completed = int(row.get("completed_cases") or 0)
    return {
        "taskId": row.get("task_id"),
        "flowId": row.get("flow_id"),
        "status": row.get("status"),
        "totalCases": total,
        "completedCases": completed,
        "failedCases": int(row.get("failed_cases") or 0),
        # 进度百分比：前端直接用于进度条，不用自己算
        "progress": int((completed / total) * 100) if total > 0 else 0,
        "createdBy": row.get("created_by"),
        "createdAt": str(row.get("created_at") or ""),
        "updatedAt": str(row.get("updated_at") or ""),
    }


# ========== 单 case 失败重试 ==========
#
# 为什么只重试「部分」错误：仿真失败里有一类是确定性的（输入不合法、cookie 过期到
# 401/403、配置缺失），重试只是浪费时间并放大对上游的压力；网络抖动、超时、5xx
# 才有重试价值。默认 retries 取流程 simulation_config.retries（0~3）。

_RETRYABLE_STATUS = (429, 500, 502, 503, 504)


def _is_retryable(exc: Exception) -> bool:
    """判断单 case 的失败是否值得重试。"""
    if isinstance(exc, ServiceError):
        # ServiceError 带 status_code：只有限流/服务端错误才重试
        return exc.status_code in _RETRYABLE_STATUS
    # 非业务异常（httpx 超时、连接重置等）一律重试
    return isinstance(exc, (asyncio.TimeoutError, TimeoutError, OSError)) or exc.__class__.__name__ in (
        "ConnectError",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "RemoteProtocolError",
        "HTTPError",
    )


def _retry_count(sim_cfg: dict[str, Any]) -> int:
    """重试次数来自流程配置，夹在 0~3 之间，避免配错导致长时间卡死。"""
    try:
        n = int(sim_cfg.get("retries", 0) or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(n, 3))


async def _run_case_with_retry(
    case_input: dict[str, Any],
    sim_cfg: dict[str, Any],
    *,
    title: str,
    retries: int,
    base_delay: float = 1.0,
) -> tuple[dict[str, Any], int]:
    """跑单个 case，可重试错误按指数退避重试。

    返回 (轨迹, 重试次数)。最后一次仍失败则原样抛出，由调用方记 failed。
    """
    from ..simulation import simulation_service  # 延迟导入，避免模块级循环依赖

    attempt = 0
    while True:
        try:
            trajectory = await simulation_service.run_simulation(case_input, sim_cfg, title=title)
            return trajectory, attempt
        except Exception as exc:  # noqa: BLE001
            if attempt >= retries or not _is_retryable(exc):
                raise
            delay = base_delay * (2**attempt)
            attempt += 1
            log.warning(
                f"[任务执行器] {title} 第 {attempt} 次重试（{delay:.1f}s 后）：{type(exc).__name__}: {exc}"
            )
            await asyncio.sleep(delay)


async def _judge_result_safely(
    result_id: int,
    case_input: dict[str, Any],
    processed: dict[str, Any],
    judge_cfg: dict[str, Any],
    task_id: str,
    idx: int,
) -> None:
    """跑一次 LLM 评判；任何异常只记日志，绝不影响已成功的仿真结果。"""
    if not judge_cfg.get("enabled", True):
        return
    from ..judging import judge_service  # 延迟导入

    try:
        judgement = await judge_service.judge_one(case_input, processed, judge_cfg)
        judge_service.save_judgement(
            result_id=result_id,
            case_id=str(case_input.get("case_id") or case_input.get("id") or ""),
            dimension=str(judge_cfg.get("dimension") or "default"),
            judgement=judgement,
        )
        log.info(
            f"[任务执行器] {task_id}#{idx + 1} 评判完成：score={judgement['score']} "
            f"pass={judgement['pass']}"
        )
    except Exception as exc:  # noqa: BLE001 评判是增强项，失败不降级主流程
        log.warning(f"[任务执行器] {task_id}#{idx + 1} 评判失败（忽略）：{exc}")


async def _get_task_queue() -> asyncio.Queue:
    """获取全局任务队列。"""
    global _task_queue
    if _task_queue is None:
        _task_queue = asyncio.Queue()
    return _task_queue


async def enqueue(task_id: str) -> None:
    """把任务放进执行队列（供接口层与启动补投共用）。"""
    queue = await _get_task_queue()
    await queue.put(task_id)


def pending_tasks(limit: int = 20) -> list[dict[str, Any]]:
    """库里仍处于 pending 的任务（含租户三元组，供补投时恢复上下文）。

    不按当前请求的租户过滤：启动时没有请求上下文，而任务可能属于任意组织；
    用任务自己那一行里的 org/line/agent 还原，才不会出现「任务不存在」。
    """
    try:
        rows = query(
            "select task_id, org_id, product_line_id, agent_id "
            "from eval_tasks where status = 'pending' "
            "order by created_at desc limit %s", (limit,))
    except Exception as exc:  # noqa: BLE001 补投失败不影响启动
        log.warning("查询 pending 任务失败：%s", exc)
        return []
    return list(rows)


async def requeue_pending_tasks(limit: int = 20) -> list[str]:
    """把库里 pending 的任务重新投进队列，返回补投的 id 列表。

    进程重启后内存队列会丢，若不补投，任务会永远停在 pending。
    补投前按任务自身的 org/line/agent 还原租户快照，否则执行时查不到该任务。
    """
    ids: list[str] = []
    for row in pending_tasks(limit):
        tid = row["task_id"]
        _task_tenants[tid] = Tenant(
            org_id=row.get("org_id") or "default",
            product_line_id=row.get("product_line_id") or "",
            agent_id=row.get("agent_id") or "",
        )
        await enqueue(tid)
        ids.append(tid)
        log.info("[任务执行器] 补投 pending 任务 %s", tid)
    return ids


def create_task(
    task_id: str,
    flow_id: str,
    input_data: list[dict[str, Any]],
    org_id: str,
    created_by: str = "system",
) -> str:
    """创建评测任务。"""
    total_cases = len(input_data)
    org_id = resolve_org(org_id)
    product_line_id = resolve_product_line(None)
    agent_id = resolve_agent(None)

    # 快照当前请求的租户，供后台执行协程恢复上下文
    _task_tenants[task_id] = Tenant(
        org_id=org_id,
        product_line_id=product_line_id,
        agent_id=agent_id,
        user=get_tenant().user,
    )

    sql = """
        INSERT INTO eval_tasks (
            task_id, flow_id, org_id, product_line_id, agent_id, status, 
            total_cases, completed_cases, failed_cases,
            input_data, created_by
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING task_id
    """
    params = (
        task_id,
        flow_id,
        org_id,
        product_line_id,
        agent_id,
        "pending",
        total_cases,
        0,
        0,
        json.dumps(input_data),
        created_by,
    )
    
    try:
        execute(sql, params=params)
    except Exception as e:
        raise ServiceError(f"创建任务失败：{e}", 500) from e

    # 建任务明细：每条 case 一行，之后 worker 按行领活、崩了按行续跑。
    # 这里失败不阻断任务创建——没有明细时执行器会退回"整任务顺序跑"的老逻辑，
    # 保证功能可用，只是失去断点续跑能力。
    try:
        create_task_items(task_id, input_data, org_id, product_line_id, agent_id)
    except Exception as e:  # noqa: BLE001
        log.warning("[任务执行器] 任务 %s 建明细失败（将退回顺序执行）：%s", task_id, e)

    return task_id


def get_task(task_id: str) -> dict[str, Any] | None:
    """查询任务详情（自动附加租户过滤）。"""
    conditions, params = scope_conditions()
    sql = f"""
        SELECT 
            task_id, flow_id, org_id, product_line_id, agent_id, status,
            total_cases, completed_cases, failed_cases,
            input_data, created_by, created_at, updated_at
        FROM eval_tasks
        WHERE task_id = %s AND {' AND '.join(conditions)}
    """
    
    try:
        rows = query(sql, params=(task_id, *params), limit=1)
        return rows[0] if rows else None
    except Exception as e:
        raise ServiceError(f"查询任务失败：{e}", 500) from e


def list_tasks(
    org_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """查询任务列表（默认限制在当前租户内）。"""
    conditions = ["org_id = %s"]
    params = [resolve_org(org_id)]
    line = resolve_product_line(None)
    if line:
        conditions.append("product_line_id = %s")
        params.append(line)
    agent = resolve_agent(None)
    if agent:
        conditions.append("agent_id = %s")
        params.append(agent)
    
    if status:
        conditions.append("status = %s")
        params.append(status)
    
    where_clause = " AND ".join(conditions)
    
    sql = f"""
        SELECT 
            task_id, flow_id, org_id, status,
            total_cases, completed_cases, failed_cases,
            created_by, created_at, updated_at
        FROM eval_tasks
        WHERE {where_clause}
        ORDER BY created_at DESC
        LIMIT %s OFFSET %s
    """
    params.extend([limit, offset])
    
    try:
        return query(sql, params=tuple(params))
    except Exception as e:
        raise ServiceError(f"查询任务列表失败：{e}", 500) from e


def delete_task(task_id: str) -> None:
    """彻底删除任务及其关联的明细与评测结果（级联删除）。"""
    execute("DELETE FROM eval_results WHERE task_id = %s", (task_id,))
    execute("DELETE FROM eval_task_items WHERE task_id = %s", (task_id,))
    affected = execute("DELETE FROM eval_tasks WHERE task_id = %s", (task_id,))
    if not affected:
        raise ServiceError(f"任务 {task_id} 不存在或删除失败", 404)
    # 同步清理内存态记录
    _task_tenants.pop(task_id, None)
    t = _running_tasks.pop(task_id, None)
    if t and not t.done():
        t.cancel()


def update_task_status(
    task_id: str,
    status: str,
    completed_cases: int | None = None,
    failed_cases: int | None = None,
) -> bool:
    """更新任务状态（限定在当前租户内）。"""
    updates = ["status = %s", "updated_at = CURRENT_TIMESTAMP"]
    params = [status]
    
    if completed_cases is not None:
        updates.append("completed_cases = %s")
        params.append(completed_cases)
    
    if failed_cases is not None:
        updates.append("failed_cases = %s")
        params.append(failed_cases)
    
    conditions, scope_params = scope_conditions()
    params.extend([task_id, *scope_params])
    
    sql = f"UPDATE eval_tasks SET {', '.join(updates)} WHERE task_id = %s AND {' AND '.join(conditions)}"
    
    try:
        affected = execute(sql, params=tuple(params))
        return affected > 0
    except Exception as e:
        raise ServiceError(f"更新任务状态失败：{e}", 500) from e


async def submit_task_for_execution(task_id: str) -> None:
    """提交任务到执行队列。"""
    queue = await _get_task_queue()
    await queue.put(task_id)
    log.info(f"[任务执行器] 任务 {task_id} 已加入队列")


async def execute_single_task(task_id: str) -> None:
    """执行单个评测任务：逐 case 跑仿真 → 后处理 → 写 eval_results。

    后台协程脱离了请求上下文，先恢复提交时快照的租户，保证查配置、写结果
    都落在正确的 (org, product_line, agent) 三元组内。单个 case 失败不中断
    整批，仅累加 failed_cases 并把错误信息写进该 case 的结果行。
    """
    # 延迟导入：避免模块级 import 把仿真/后处理的依赖问题带到任务执行器导入期
    from ..simulation import simulation_service
    from ..flow_management import flow_config_service
    from ..result_processing import post_processor, result_service

    log.info(f"[任务执行器] 开始执行任务 {task_id}")

    tenant = _task_tenants.get(task_id, Tenant())
    token = set_tenant(tenant)
    try:
        task = get_task(task_id)
        if not task:
            log.error(f"[任务执行器] 任务 {task_id} 不存在，跳过")
            return

        update_task_status(task_id, "running")

        flow_id = task["flow_id"]
        input_list: list[dict[str, Any]] = task.get("input_data") or []
        if isinstance(input_list, str):
            input_list = json.loads(input_list)

        # 取流程配置，拿仿真参数与输出 schema
        flow = flow_config_service.get_flow_config(flow_id)
        sim_cfg = (flow or {}).get("simulation_config") or {}
        out_schema = (flow or {}).get("output_schema") or {}
        judge_cfg = (flow or {}).get("judge_config") or {}
        if isinstance(sim_cfg, str):
            sim_cfg = json.loads(sim_cfg)
        if isinstance(out_schema, str):
            out_schema = json.loads(out_schema)
        if isinstance(judge_cfg, str):
            judge_cfg = json.loads(judge_cfg)

        retries = _retry_count(sim_cfg)

        async def _run_one(idx: int, case_input: dict[str, Any],
                           case_id: str | None) -> tuple[bool, int | None, str]:
            """跑一条 case 并落结果，返回 (是否成功, result_id, 错误信息)。

            成功与失败都写 eval_results（失败行便于事后看，error_message 带原因）；
            传 case_id 时依赖 (task_id, case_id) 唯一索引做幂等 upsert。
            """
            try:
                trajectory, retried = await _run_case_with_retry(
                    case_input,
                    sim_cfg,
                    title=f"{task_id}#{idx + 1}",
                    retries=retries,
                )
                processed = post_processor.post_process(trajectory, out_schema)
                result_id = result_service.create_result(
                    task_id=task_id,
                    flow_id=flow_id,
                    org_id=tenant.org_id,
                    input_data=case_input,
                    raw_output=trajectory,
                    processed_output=processed,
                    status="completed",
                    latency_ms=int(trajectory.get("total_latency_ms") or 0),
                    case_id=case_id,
                )

                # 流程配了 judge（裁判）就跑一次打分；失败不影响结果落库
                if judge_cfg:
                    await _judge_result_safely(result_id, case_input, processed, judge_cfg, task_id, idx)

                if retried:
                    log.info(f"[任务执行器] {task_id}#{idx + 1} 重试 {retried} 次后成功")
                return True, result_id, ""
            except Exception as case_err:  # noqa: BLE001 单 case 失败不拖垮整批
                log.warning(f"[任务执行器] 任务 {task_id} 第 {idx + 1} 个 case 失败：{case_err}")
                try:
                    result_service.create_result(
                        task_id=task_id,
                        flow_id=flow_id,
                        org_id=tenant.org_id,
                        input_data=case_input,
                        raw_output={},
                        processed_output={},
                        status="failed",
                        error_message=str(case_err)[:1000],
                        case_id=case_id,
                    )
                except Exception as save_err:  # noqa: BLE001
                    log.error(f"[任务执行器] 失败结果落库也失败：{save_err}")
                return False, None, str(case_err)

        # ---- 有明细就按明细领活（断点续跑 / 可并行）；没有就退回整任务顺序跑 ----
        items = list(query(
            "SELECT case_id, seq, status FROM eval_task_items "
            "WHERE task_id = %s ORDER BY seq", (task_id,)) or [])

        completed = sum(1 for it in items if it["status"] == "done")
        failed = sum(1 for it in items if it["status"] == "failed")

        if items:
            todo = [it for it in items if it["status"] not in ("done", "failed")]
            log.info("[任务执行器] 任务 %s 明细 %d 条：已完成 %d、已失败 %d、本次待跑 %d",
                     task_id, len(items), completed, failed, len(todo))
            for it in todo:
                idx = int(it["seq"])
                if idx >= len(input_list):
                    # 明细与 input_data 不一致（理论不该发生）：标失败而不是静默跳过
                    log.warning("[任务执行器] 任务 %s 明细 %s 序号越界", task_id, it["case_id"])
                    finish_task_item(task_id, it["case_id"], False, error="明细序号越界")
                    failed += 1
                    update_task_status(task_id, "running",
                                       completed_cases=completed, failed_cases=failed)
                    continue

                # 抢占：抢不到说明别的 worker 正在跑同一条，跳过即可
                if not claim_task_item(task_id, it["case_id"]):
                    log.info("[任务执行器] 任务 %s 明细 %s 已被其他 worker 领走",
                             task_id, it["case_id"])
                    continue

                case_input = input_list[idx]
                try:
                    ok, result_id, err = await _run_one(idx, case_input, it["case_id"])
                    finish_task_item(task_id, it["case_id"], ok,
                                     result_id=result_id, error=err or None)
                except Exception as loop_err:  # noqa: BLE001 明细状态必须落，避免永远 running
                    log.error("[任务执行器] 明细 %s 执行异常：%s", it["case_id"], loop_err)
                    finish_task_item(task_id, it["case_id"], False, error=str(loop_err))
                    ok = False

                if ok:
                    completed += 1
                else:
                    failed += 1
                update_task_status(task_id, "running",
                                   completed_cases=completed, failed_cases=failed)
        else:
            log.info("[任务执行器] 任务 %s 无明细记录，按老逻辑顺序执行 %d 条",
                     task_id, len(input_list))
            for idx, case_input in enumerate(input_list):
                ok, _rid, _err = await _run_one(idx, case_input, None)
                if ok:
                    completed += 1
                else:
                    failed += 1
                update_task_status(task_id, "running",
                                   completed_cases=completed, failed_cases=failed)

        final_status = "completed" if failed == 0 else ("partial_failed" if completed > 0 else "failed")
        update_task_status(task_id, final_status, completed_cases=completed, failed_cases=failed)
        log.info(f"[任务执行器] 任务 {task_id} 结束：成功 {completed}，失败 {failed}，状态 {final_status}")

    except Exception as e:  # noqa: BLE001
        log.error(f"[任务执行器] 任务 {task_id} 执行失败：{e}")
        try:
            update_task_status(task_id, "failed")
        except Exception:  # noqa: BLE001
            pass
    finally:
        reset_tenant(token)
        _task_tenants.pop(task_id, None)


async def start_task_executor() -> None:
    """启动任务执行器（后台协程）。"""
    log.info("[任务执行器] 启动")
    queue = await _get_task_queue()

    def _on_done(task_id: str, fut: asyncio.Task) -> None:
        """任务结束即摘除登记，避免并发闸门被「已完成但没清理」的记录卡死。"""
        _running_tasks.pop(task_id, None)
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc:  # execute_single_task 内部已兜底，这里只记日志
            log.error("[任务执行器] 任务 %s 协程异常：%s", task_id, exc)

    while True:
        try:
            # 并发闸门：等待期间也要清理已完成任务，否则一旦有任务挂住就永不释放
            while len(_running_tasks) >= _max_concurrent_tasks:
                await asyncio.sleep(0.5)

            task_id = await queue.get()

            task = asyncio.create_task(execute_single_task(task_id))
            _running_tasks[task_id] = task
            task.add_done_callback(lambda f, tid=task_id: _on_done(tid, f))

        except asyncio.CancelledError:
            log.info("[任务执行器] 收到取消信号，退出")
            raise
        except Exception as e:
            log.error(f"[任务执行器] 发生错误：{e}")
            await asyncio.sleep(1)
