# -*- coding: utf-8 -*-
"""实验运行器：快照 × 能力(input_schema) × 评分器(selected_fields) → LLM 裁判 → 落库。

数据流：
  eval_snapshots.items (sim_traj)
    → 按能力的 input_schema 提取字段（path 指向 turns[i].query / turns[-1].agent_reply）
    → 只保留评分器 selected_fields 声明的字段
    → 渲染能力的 user_prompt_template / system_prompt
    → 调 LLM，解析 JSON
    → 写 judge_results（逐条）+ eval_experiment_runs（聚合）

职责边界：
  · 能力（eval_capability_versions）= 定义模态、可用字段、prompt、模型参数
  · 评分器（eval_scorer_versions）= 选字段 + 覆盖模型 + 挂 rubric
  · 执行器 = 只做「按声明提取 → 渲染 → 调用 → 落库」，不含任何写死的字段名
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from ..responses import ServiceError
from ..services.experiment_management import experiment_service
from ..services.llm_service import chat as llm_chat
from ..services.pg_service import execute, query
from ..services.scorer_management import scorer_version_service
from ..services.snapshot_management import snapshot_service
from ..services import script_judges
from ..services.scorer_management.scorer_config import (
    normalize_capability_config,
    normalize_scorer_config,
)

logger = logging.getLogger(__name__)

# 单次实验内 case×评分器 的并发上限：受控并发，避免一次性把 N×M 个请求全推给上游。
# 取 5 与 llm_service 的连接池(10)/信号量(3)配合——真正的上游限流在 llm_service，
# 这里只是不要无脑铺开几百个协程。
_EXPERIMENT_CONCURRENCY = 5

# 同一时刻允许「并行运行」的实验数上限：多个实验同时提交时排队，避免一起冲垮上游。
# 绑定创建它的事件循环（与 llm_service 同理），换循环重建。
_MAX_PARALLEL_RUNS = 2
_run_gate: asyncio.Semaphore | None = None
_run_gate_loop: asyncio.AbstractEventLoop | None = None


def _get_run_gate() -> asyncio.Semaphore:
    """取当前事件循环专属的实验级并发闸门。"""
    global _run_gate, _run_gate_loop
    loop = asyncio.get_running_loop()
    if _run_gate is None or _run_gate_loop is not loop:
        _run_gate = asyncio.Semaphore(_MAX_PARALLEL_RUNS)
        _run_gate_loop = loop
    return _run_gate



# ========== 路径提取 ==========

def extract_field(data: Any, path: str) -> Any:
    """按 path 从 dict/list 中取值。

    支持：a.b.c / a[0].b / a[-1].b（负数索引即倒数）
    取不到时返回 None，不抛异常。
    """
    if not path:
        return data
    if not isinstance(data, (dict, list)):
        return None

    tokens: list[tuple[str, Any]] = []
    buf = ""
    i = 0
    while i < len(path):
        c = path[i]
        if c == ".":
            if buf:
                tokens.append(("key", buf))
                buf = ""
        elif c == "[":
            if buf:
                tokens.append(("key", buf))
                buf = ""
            j = path.find("]", i + 1)
            if j == -1:
                return None
            try:
                tokens.append(("index", int(path[i + 1:j])))
            except ValueError:
                return None
            i = j
        else:
            buf += c
        i += 1
    if buf:
        tokens.append(("key", buf))

    cur: Any = data
    for kind, val in tokens:
        if cur is None:
            return None
        if kind == "key":
            if not isinstance(cur, dict):
                return None
            cur = cur.get(val)
        else:
            if not isinstance(cur, (list, tuple)):
                return None
            try:
                cur = cur[val]
            except IndexError:
                return None
    return cur


# ========== 主流程 ==========

async def run_experiment(experiment_id: str, run_id: str) -> dict[str, Any]:
    """执行一次实验运行。"""
    logger.info("[实验 %s] 开始执行 run=%s", experiment_id, run_id)

    experiment = experiment_service.get_experiment(experiment_id)
    if not experiment:
        raise ServiceError(f"实验 '{experiment_id}' 不存在", 404)

    snapshot_id = experiment.get("snapshotId") or ""
    if not snapshot_id:
        raise ServiceError(f"实验 '{experiment_id}' 未关联快照", 400)

    scorer_refs = experiment.get("scorerRefs") or []
    if not scorer_refs:
        raise ServiceError(f"实验 '{experiment_id}' 未配置评分器", 400)

    resolved = scorer_version_service.resolve_refs(scorer_refs)
    snapshot = snapshot_service.get_snapshot(snapshot_id)
    if not snapshot:
        raise ServiceError(f"快照 '{snapshot_id}' 不存在", 404)

    items = snapshot.get("items") or []

    # 实验级并发闸门：同一时刻只允许 _MAX_PARALLEL_RUNS 个实验真正在跑。
    # 闸门被占满时，本 run 先落 queued（前端能看到"排队中"），拿到名额后再转 running。
    gate = _get_run_gate()
    if gate.locked():
        try:
            experiment_service.update_run(run_id, status="queued")
        except Exception as exc:  # 标记失败不影响排队
            logger.warning("[实验 %s] 置 queued 失败：%s", experiment_id, exc)
        logger.info("[实验 %s] 运行名额已满，run=%s 排队中", experiment_id, run_id)

    async with gate:
        try:
            experiment_service.update_run(run_id, status="running")
        except Exception as exc:
            logger.warning("[实验 %s] 置 running 失败：%s", experiment_id, exc)
        return await _run_experiment_body(
            experiment_id, run_id, resolved, snapshot_id, items
        )


async def _run_experiment_body(
    experiment_id: str,
    run_id: str,
    resolved: list[dict[str, Any]],
    snapshot_id: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """实验正式跑分主体（已持有并发闸门）。"""
    # 前端建 run 时传的 units 是估算值（快照轮次 × 维度），与后端实际执行单元
    # （case 数 × 评分器数）可能不一致，这里以实际执行单元为准覆盖，避免出现 3/1。
    actual_units = len(items) * max(1, len(resolved))
    if actual_units and actual_units != 0:
        try:
            execute(
                "UPDATE eval_experiment_runs SET units = %s WHERE run_id = %s",
                (actual_units, run_id),
            )
        except Exception as exc:  # 进度基数覆盖失败不影响打分
            logger.warning("[实验 %s] units 覆盖失败：%s", experiment_id, exc)
    logger.info("[实验 %s] 快照 %s 共 %d 条 case，评分器 %d 个",
                experiment_id, snapshot_id, len(items), len(resolved))

    if not items:
        return _finish_run(run_id, [], 0.0, 0, 0)

    results: list[dict[str, Any]] = []
    errors = 0
    error_details: list[dict[str, Any]] = []
    # 同一 scorer 的"配置级错误"（能力不存在 / 模板无变量 / 模型不认）
    # 只要挂上 _FAST_FAIL_THRESHOLD 次就跳过它后续所有 case，避免把 N 条 case × 失败评分器
    # 全部打成对上游的无效 LLM 请求。按 case×scorer 粒度隔离的语义保持不变。
    _FAST_FAIL_THRESHOLD = 2
    scorer_fail_count: dict[str, int] = {}
    scorer_blocked_logged: set[str] = set()

    # 协作式取消：PM 在 UI 点「取消」只会把 run.status 置成 cancelled，
    # 不能真的 kill 协程（Python 不允许远程取消一个 Task）。运行器自己定时查数据库，
    # 看到 cancelled 就抛 _RunCancelled，让 gather 快速收敛。
    # 频率取 2 秒：响应快又不至于把 PG 打垮。
    cancel_flag = {"stop": False, "reason": ""}

    async def _watch_cancel() -> None:
        while True:
            try:
                await asyncio.sleep(2)
                row = experiment_service.get_run(run_id)
                if row and row.get("status") == "cancelled":
                    cancel_flag["stop"] = True
                    cancel_flag["reason"] = (row.get("summary") or {}).get("cancelReason", "")
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 数据库抖动不影响跑分
                logger.debug("[实验 %s] 取消监视器查询失败：%s", experiment_id, exc)

    # 受控并发：把 case×评分器 展开成一批任务，用信号量限流后 gather。
    # 单个任务失败只记录，不拖垮整批（与原串行语义一致）。
    sem = asyncio.Semaphore(_EXPERIMENT_CONCURRENCY)

    async def _run_unit(case_id: str, item: dict[str, Any], scorer: dict[str, Any]) -> None:
        async with sem:
            nonlocal errors
            if cancel_flag["stop"]:
                # 已被取消：直接跳过，不占 LLM 槽位。不计入 errors（这是用户主动取消，
                # 不是失败）；但在 error_details 记一条，方便复盘。
                error_details.append({
                    "caseId": case_id,
                    "scorerId": scorer.get("scorerId"),
                    "error": "CANCELLED：用户取消 run",
                })
                return
            sid = str(scorer.get("scorerId") or "?")
            if scorer_fail_count.get(sid, 0) >= _FAST_FAIL_THRESHOLD:
                # 已判定该评分器配置不可用：仍记一条 error_detail 占位，让 run 聚合时看到
                # "该评分器全挂"而不是"没跑"。不消耗 LLM 额度。
                errors += 1
                error_details.append({
                    "caseId": case_id,
                    "scorerId": sid,
                    "error": "SCORER_FAST_FAILED：同一评分器连续失败，已跳过剩余 case",
                })
                if sid not in scorer_blocked_logged:
                    scorer_blocked_logged.add(sid)
                    logger.warning("[实验 %s] 评分器 %s 连续失败 ≥%d 次，跳过剩余 case",
                                   experiment_id, sid, _FAST_FAIL_THRESHOLD)
                return
            try:
                results.append(await _judge_one(run_id, case_id, item, scorer))
            except Exception as exc:  # 单个 case/评分器失败不拖垮整批
                errors += 1
                scorer_fail_count[sid] = scorer_fail_count.get(sid, 0) + 1
                err_text = f"{type(exc).__name__}: {exc}"
                error_details.append({
                    "caseId": case_id,
                    "scorerId": sid,
                    "error": err_text[:300],
                })
                logger.error("[实验 %s] case=%s scorer=%s 失败：%s",
                             experiment_id, case_id, sid, err_text)

    watcher = asyncio.create_task(_watch_cancel())
    try:
        tasks = []
        for idx, item in enumerate(items):
            case_id = str(item.get("case_id") or item.get("caseId") or f"case_{idx}")
            for scorer in resolved:
                tasks.append(_run_unit(case_id, item, scorer))
        await asyncio.gather(*tasks)
    finally:
        watcher.cancel()
        try:
            await watcher
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    # 被取消：不走 _finish_run（它会把状态置成 completed/partial 覆盖掉 cancelled）。
    # 只补一次 summary 合并，把部分结果留在 detail 里供复盘。
    if cancel_flag["stop"]:
        experiment_service.update_run(
            run_id,
            done_units=len(results),
            errors=errors,
            summary={
                "cancelled": True,
                "cancelReason": cancel_flag["reason"] or "manual",
                "cases": len(items),
                "scorers": len(resolved),
                "judged": len(results),
                "errorDetails": error_details,
                "dimensions": _aggregate_dimensions(results),
            },
            detail=[{
                "caseId": r.get("case_id"), "scorerId": r.get("scorer_id"),
                "dim": r.get("dim") or r.get("scorer_id"),
                "score": r.get("score"), "pass": r.get("pass"),
                "reason": _as_text(r.get("reason"))[:1200],
            } for r in results],
        )
        return experiment_service.get_run(run_id) or {}

    return _finish_run(
        run_id, results, errors, len(items), len(resolved), error_details,
        experiment_id=experiment_id,
    )



# ========== 单条打分 ==========

async def _judge_one(
    run_id: str,
    case_id: str,
    item: dict[str, Any],
    scorer: dict[str, Any],
) -> dict[str, Any]:
    """对一条 case 用一个评分器打分并落库。"""
    scorer_id = scorer.get("scorerId") or "?"
    scorer_version = str(scorer.get("version") or 1)
    # 前端发布的是 camelCase（inputFields / promptTemplate / judgeModel），
    # 历史执行器读 snake_case。这里统一归一化，否则用户配的字段/prompt/模型会被静默忽略。
    scorer_cfg: dict[str, Any] = normalize_scorer_config(scorer.get("config") or {})

    cap_ref = scorer.get("capability") or {}
    cap_id = str(cap_ref.get("id") or "")
    cap_ver = str(cap_ref.get("version") or "").strip()
    if not cap_id:
        raise ServiceError(f"评分器 {scorer_id} v{scorer_version} 未绑定能力", 400)

    # 版本留空 = 取最新（评分器早期发布没有写 capabilityVersion）。
    # 显式版本查不到时也回落到最新，但要留痕：否则会拿错版本的字段表静默跑分。
    cap = _get_capability(cap_id, cap_ver)
    if not cap and cap_ver:
        cap = _get_capability(cap_id, "")
        if cap:
            logger.warning(
                "[实验 %s] 评分器 %s 绑定的能力 %s@%s 不存在，已回落到最新版本 %s",
                run_id, scorer_id, cap_id, cap_ver, cap.get("version"),
            )
    if not cap:
        raise ServiceError(
            f"能力 {cap_id}{('@' + cap_ver) if cap_ver else ''} 不存在；请在能力注册库发布版本后重新发布评分器",
            400,
        )

    cap_cfg: dict[str, Any] = normalize_capability_config(cap.get("config") or {})
    # 执行方式以评分器声明为准（UI 里可选 LLM / 脚本），未声明时回落到能力。
    # 之前只看能力，导致「实现方式」这个下拉在真实实验里完全没有作用。
    scorer_impl = str(scorer_cfg.get("implType") or "").strip().lower()
    if scorer_impl == "script":
        exec_type = "script"
    elif scorer_impl in ("llm_judge", "hybrid"):
        exec_type = "llm_judge"
    else:
        exec_type = str(
            cap.get("execution_type") or cap_cfg.get("execution_type") or "llm_judge"
        ).lower()

    # 1) 能力声明的字段表
    schema: list[dict[str, Any]] = cap_cfg.get("input_schema") or []
    if not schema:
        raise ServiceError(f"能力 {cap_id} v{cap.get('version')} 未声明 input_schema", 400)
    by_name = {f.get("name"): f for f in schema if f.get("name")}

    # 2) 评分器选择要哪些字段（未声明=能力提供的全选；声明但为空=配置错误）
    selected = scorer_cfg.get("selected_fields") or []
    if not selected:
        if scorer_cfg.get("_fields_declared"):
            raise ServiceError(
                f"评分器 {scorer_id} v{scorer_version} 声明了消费字段但列表为空；"
                "请在「消费输入字段列表」里至少勾选一个字段",
                400,
            )
        selected = list(by_name.keys())
    unknown = [n for n in selected if n not in by_name]
    if unknown:
        raise ServiceError(
            f"评分器 {scorer_id} 选择了能力未提供的字段：{unknown}；可选：{list(by_name)}", 400
        )

    # 3) 按声明提取
    extracted: dict[str, Any] = {}
    missing_required: list[str] = []
    # 评分器固定素材（能力导入时上传的 base64 图片/视频或固定文本）：对所有 case 共用，
    # 覆盖按 path 从快照提取的值。name 以字段名为键。
    fixed_by_name = {
        fi.get("name"): fi.get("value")
        for fi in (scorer_cfg.get("fixedInputs") or [])
        if fi.get("name") and fi.get("value") not in (None, "")
    }
    for name in selected:
        f = by_name[name]
        if name in fixed_by_name:
            extracted[name] = fixed_by_name[name]
            continue
        value = extract_field(item, f.get("path") or "")
        if value is None and f.get("required"):
            missing_required.append(name)
        extracted[name] = value
    if missing_required:
        raise ServiceError(f"必填字段缺失：{missing_required}", 400)

    # 3.5) 脚本执行路径：execution_type=script 时走确定性规则，不调 LLM。
    if exec_type == "script":
        script_id = scorer_cfg.get("scriptId") or cap_cfg.get("script_id") or ""
        if not script_id:
            raise ServiceError(f"评分器 {scorer_id} 声明为 script 但未指定 scriptId", 400)
        result = script_judges.run_script(script_id, extracted)
        record = {
            "run_id": run_id,
            "case_id": case_id,
            "scorer_id": scorer_id,
            "scorer_version": scorer_version,
            "raw_output": json.dumps(result, ensure_ascii=False),
            "score_data": result,
            "score": _as_int(result.get("score")),
            "pass": _as_bool(result.get("pass")),
            "reason": _as_text(result.get("reason")) or None,
            "judged_at": datetime.now(timezone.utc).replace(tzinfo=None),
            "llm_cost": 0.0,
            "input_preview": {k: _as_text(v)[:120] for k, v in extracted.items()},
            "dim": scorer.get("name") or scorer_id,
            "dialogue": _extract_dialogue(item),
        }
        _insert_judge_result(record)
        logger.info("[实验] case=%s scorer=%s(script:%s) score=%s pass=%s",
                    case_id, scorer_id, script_id, record["score"], record["pass"])
        return record

    # 4) 渲染 prompt：评分器可覆盖能力的 prompt（不同维度需要各自的判定要点），
    #    未覆盖时回落到能力默认模板。
    #    按字段模态分流：文本字段渲染进 prompt 的 {name} 占位；image/video 字段无法塞进
    #    字符串模板，改为在 user content 末尾追加多模态块，占位符替换成一句引用说明，
    #    交给 llm_service 的三层路由按模型能力分门发送（OpenAI 兼容门 / Gemini 原生门）。
    system_prompt = scorer_cfg.get("system_prompt") or cap_cfg.get("system_prompt") or ""
    user_prompt = scorer_cfg.get("user_prompt_template") or cap_cfg.get("user_prompt_template") or ""
    if not str(user_prompt).strip():
        # 能力没有模板、评分器也没写：按「已选字段」自动拼一个最小可跑模板，
        # 保证老数据不会因为空 prompt 直接崩；真正可用的判定准绳仍应由评分器提供。
        user_prompt = "\n\n".join(
            f"## {by_name[name].get('label') or name}\n{{{name}}}"
            for name in selected
            if name in by_name
        )
    if not str(user_prompt).strip():
        raise ServiceError(
            f"评分器 {scorer_id} v{scorer_version} 没有提示词模板，且能力 {cap_id} 也没有默认模板；"
            "发布前请在「裁判提示词模板」里补全",
            400,
        )
    media_blocks: list[dict[str, Any]] = []
    for name, value in extracted.items():
        modality = _modality_of(by_name.get(name) or {})
        if modality in ("image", "video") and value not in (None, "", [], {}):
            media_blocks.append(
                {"type": f"{modality}_url", f"{modality}_url": {"url": _as_text(value)}}
            )
            note = f"（见下方{'图片' if modality == 'image' else '视频'}素材：{name}）"
            user_prompt = _fill_placeholder(user_prompt, name, note)
            system_prompt = _fill_placeholder(system_prompt, name, note)
        else:
            text = _as_text(value)
            user_prompt = _fill_placeholder(user_prompt, name, text)
            system_prompt = _fill_placeholder(system_prompt, name, text)

    # 5) LLM 参数：能力默认，评分器可覆盖
    llm_cfg: dict[str, Any] = dict(cap_cfg.get("llm_config") or {})
    if scorer_cfg.get("modelName"):
        llm_cfg["model"] = scorer_cfg["modelName"]
    if scorer_cfg.get("temperature") is not None:
        llm_cfg["temperature"] = scorer_cfg["temperature"]
    if scorer_cfg.get("max_tokens"):
        llm_cfg["max_tokens"] = scorer_cfg["max_tokens"]

    model = llm_cfg.get("model")
    # 含图/视频时 user content 用多模态数组（文本块 + 媒体块），纯文本压回字符串，
    # 与 judge_service.build_messages_from_inputs 的组装口径一致。
    if media_blocks:
        user_content: Any = [{"type": "text", "text": user_prompt}, *media_blocks]
    else:
        user_content = user_prompt
    response = await llm_chat(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        model=model,
        temperature=float(llm_cfg.get("temperature") or 0.0),
        max_tokens=int(llm_cfg.get("max_tokens") or 2000),
        json_mode=bool(llm_cfg.get("json_mode", True)),
    )

    raw_output = response.get("content") or ""
    score_data = _parse_json(raw_output)
    if not score_data or score_data.get("score") is None:
        # 裁判没按 JSON 返回（模板缺输出格式要求 / 模型不听话）：
        # 不伪造分数，只留痕，保证聚合时这条被当作"无判定"而不是"通过"。
        logger.warning(
            "[实验] case=%s scorer=%s 裁判输出无法解析为 JSON，原文前 200 字：%s",
            case_id, scorer_id, _as_text(raw_output)[:200],
        )

    record = {
        "run_id": run_id,
        "case_id": case_id,
        "scorer_id": scorer_id,
        "scorer_version": scorer_version,
        "raw_output": raw_output,
        "score_data": score_data,
        "score": _as_int(score_data.get("score")),
        "pass": _as_bool(score_data.get("pass")),
        "reason": _as_text(score_data.get("reason")) or None,
        "judged_at": datetime.now(timezone.utc).replace(tzinfo=None),
        "llm_cost": (response.get("usage") or {}).get("total_cost") or 0.0,
        "input_preview": {k: _as_text(v)[:120] for k, v in extracted.items()},
        # 维度显示名（评分器名）+ 原始多轮对话，供核对看板回放
        "dim": scorer.get("name") or scorer_id,
        "dialogue": _extract_dialogue(item),
    }
    _insert_judge_result(record)
    logger.info("[实验] case=%s scorer=%s score=%s pass=%s",
                case_id, scorer_id, record["score"], record["pass"])
    return record



# ========== 工具函数 ==========

def _get_capability(capability_id: str, version: str) -> dict[str, Any] | None:
    """取能力版本。version 为空表示取最新发布版本。"""
    if version:
        rows = query(
            """
            SELECT capability_id, version, name, execution_type, config
            FROM eval_capability_versions
            WHERE capability_id = %s AND version = %s
            ORDER BY created_at DESC
            """,
            (capability_id, str(version)),
            limit=1,
        )
    else:
        rows = query(
            """
            SELECT capability_id, version, name, execution_type, config
            FROM eval_capability_versions
            WHERE capability_id = %s
            ORDER BY created_at DESC, id DESC
            """,
            (capability_id,),
            limit=1,
        )
    return rows[0] if rows else None


def _insert_judge_result(rec: dict[str, Any]) -> None:
    execute(
        """
        INSERT INTO judge_results (
            run_id, case_id, scorer_id, scorer_version, judge_dim,
            raw_output, score_data, score, pass, reason,
            judged_at, evidence
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
        """,
        (
            rec.get("run_id"),
            rec.get("case_id"),
            rec.get("scorer_id"),
            rec.get("scorer_version"),
            # judge_dim 是读取方（list_judgements / 核对看板）取维度名的权威列，
            # 与 judge_service.save_judgement 写入口径对齐，避免同表两套列集。
            rec.get("dim") or rec.get("scorer_id"),
            rec.get("raw_output"),
            json.dumps(rec.get("score_data") or {}, ensure_ascii=False),
            rec.get("score"),
            rec.get("pass"),
            rec.get("reason"),
            rec.get("judged_at"),
            json.dumps(rec.get("input_preview") or {}, ensure_ascii=False),
        ),
    )


def _finish_run(
    run_id: str,
    results: list[dict[str, Any]],
    errors: int,
    case_count: int,
    scorer_count: int,
    error_details: list[dict[str, Any]] | None = None,
    experiment_id: str = "",
) -> dict[str, Any]:
    """聚合结果写回 eval_experiment_runs。"""
    scores = [r["score"] for r in results if r.get("score") is not None]
    passes = [bool(r.get("pass")) for r in results if r.get("pass") is not None]

    avg_score = round(sum(scores) / len(scores), 2) if scores else None
    pass_rate = round(sum(passes) / len(passes), 4) if passes else None
    total_cost = round(sum(float(r.get("llm_cost") or 0) for r in results), 6)

    summary = {
        "avgScore": avg_score,
        "passRate": pass_rate,
        "passed": sum(passes),
        "judged": len(passes),
        "cases": case_count,
        "scorers": scorer_count,
        "errors": errors,
        "errorDetails": error_details or [],
        "llmCost": total_cost,
        "dimensions": _aggregate_dimensions(results),
    }
    # 不再手动读旧 summary 回填 clientNonce：update_run 默认 summary_merge=True，
    # JSONB `||` 会把未传的字段（nonce / 自定义埋点等）原样留住。

    detail = [
        {
            "caseId": r.get("case_id"),
            "scorerId": r.get("scorer_id"),
            "scorerVersion": r.get("scorer_version"),
            "dim": r.get("dim") or r.get("scorer_id"),
            "score": r.get("score"),
            "pass": r.get("pass"),
            "reason": _as_text(r.get("reason"))[:1200],
            "dialogue": r.get("dialogue") or [],
        }
        for r in results
    ]

    experiment_service.update_run(
        run_id,
        status="completed" if errors == 0 else "partial",
        done_units=len(results),
        errors=errors,
        cost=f"${total_cost:.4f}",
        summary=summary,
        detail=detail,
        finished=True,
    )

    logger.info("[实验] run=%s 完成：%d 条，均分=%s，通过率=%s，失败=%d",
                run_id, len(results), avg_score, pass_rate, errors)

    # 实验状态回写：首跑后状态被置为 running，跑完应落到完成态，
    # 否则列表里永远显示"运行中"
    if experiment_id:
        final_status = "completed" if errors == 0 else "partial"
        try:
            execute(
                "UPDATE eval_experiments SET status = %s, updated_at = CURRENT_TIMESTAMP "
                "WHERE experiment_id = %s",
                (final_status, experiment_id),
            )
        except Exception as exc:  # 状态回写失败不影响打分结果
            logger.warning("[实验 %s] 状态回写失败：%s", experiment_id, exc)

    return {
        "runId": run_id,
        "judged": len(results),
        "avgScore": avg_score,
        "passRate": pass_rate,
        "errors": errors,
        "summary": summary,
    }


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _fill_placeholder(template: str, name: str, value: str) -> str:
    """把 {{name}} / {{ name }} / {name} 三种占位符都替换成值。

    前端模板统一用双花括号，能力内置模板用单花括号；只替换单花括号会把
    "{{user_query}}" 变成 "{实际值}"，把花括号一起喂给模型。
    """
    pattern = re.compile(
        r"\{\{\s*" + re.escape(name) + r"\s*\}\}|\{" + re.escape(name) + r"\}"
    )
    return pattern.sub(lambda _m: value, template)

    """判断字段的模态：优先显式 modality，其次从 type 推导。

    能力 input_schema 的 type 既可能是数据类型（string/array/object/code），
    也可能直接是模态（image/video/audio）。显式 modality 优先；为空时按 type
    映射：image→image、video→video、audio→audio，其余一律按 text 处理
    （喂给模型时走文本块，不生成多模态块）。
    """
    mod = (field.get("modality") or "").strip().lower()
    if mod in ("image", "video", "audio", "text"):
        return mod
    t = (field.get("type") or "").strip().lower()
    if t in ("image", "video", "audio"):
        return t
    return "text"


def _extract_dialogue(item: dict[str, Any]) -> list[dict[str, Any]]:
    """从快照 case 里提取原始多轮对话，供核对看板回放。

    只认 turns 容器与 turn/query/agent_reply/action_sequence 这组通用轨迹字段，
    取不到就返回空列表，不抛异常。
    """
    turns = item.get("turns")
    if not isinstance(turns, list):
        return []
    out: list[dict[str, Any]] = []
    for t in turns:
        if not isinstance(t, dict):
            continue
        tools = t.get("action_sequence")
        out.append({
            "turn": t.get("turn"),
            "user": _as_text(t.get("query")),
            "agent": _as_text(t.get("agent_reply")),
            "tools": [str(x) for x in tools] if isinstance(tools, list) else [],
        })
    return out


def _aggregate_dimensions(results: list[dict[str, Any]]) -> dict[str, float]:
    """按维度（评分器名）聚合通过率，不写死任何维度名。"""
    buckets: dict[str, list[bool]] = {}
    for r in results:
        if r.get("pass") is None:
            continue
        k = str(r.get("dim") or r.get("scorer_id") or "unknown")
        buckets.setdefault(k, []).append(bool(r.get("pass")))
    return {k: round(sum(v) / len(v), 4) for k, v in buckets.items() if v}


def _as_int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "pass", "1"):
            return True
        if low in ("false", "no", "fail", "0"):
            return False
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    return None


def _parse_json(raw: str) -> dict[str, Any]:
    """从模型输出里抠 JSON：优先 ```json 代码块，其次整段，最后首尾花括号之间。"""
    text = (raw or "").strip()
    if not text:
        return {"error": "empty_output"}

    candidates: list[str] = []
    if "```" in text:
        parts = text.split("```")
        for p in parts:
            body = p.strip()
            if body.lower().startswith("json"):
                body = body[4:].strip()
            if body.startswith("{") and body.endswith("}"):
                candidates.append(body)
    candidates.append(text)
    if "{" in text and "}" in text:
        candidates.append(text[text.find("{"): text.rfind("}") + 1])

    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return {"error": "invalid_json", "raw": text[:500]}

    return record
