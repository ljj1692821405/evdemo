# -*- coding: utf-8 -*-
"""Agent 源库 → sim_traj 适配器（P0-0A）。

把 ``mastra_threads`` + ``mastra_messages`` 还原成与 ``04_sim_demo`` 同构的轨迹，
供快照 / 评分器 / 看板消费。**只读**，任何写操作都会被 agent_db_service 拒绝。

与 simulation_service.run_simulation 的关系：
    simulation_service  → 驱动 Agent 现跑（产数据，慢、花钱）
    本模块               → 读已有 thread（消费数据，毫秒级）
两者输出同构，下游不区分来源。这正是「离线模式 / 线上模式」共用一个内核的基础。

字段来源约定：有 = 库里确实有；派生 = 平台按规则算出来；缺失 = 库里没有。
"""

from __future__ import annotations

import json
from typing import Any

from .. import agent_db_service as db
from ...responses import ServiceError

# 同一轮内 resume 后 emitSkillFile 会**新增**一条 message，
# 所以必须按 createdAtZ 排序后再按 role=user 切轮。
_MESSAGES_SQL = """
    select role, type, content, "createdAtZ" as created_at
      from {schema}.mastra_messages
     where thread_id = %s
     order by "createdAtZ"
"""

_THREAD_SQL = """
    select id, title, "resourceId" as resource_id, metadata,
           "createdAtZ" as created_at
      from {schema}.mastra_threads
     where id = %s
"""

_THREAD_LIST_SQL = """
    select id, title, "resourceId" as resource_id, metadata,
           "createdAtZ" as created_at
      from {schema}.mastra_threads
     where metadata->>'agentId' = %s
       and "createdAtZ" >= %s
       and "createdAtZ" <  %s
     order by "createdAtZ" desc
     limit %s
"""


def _parse_content(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return []
    parts = obj.get("parts")
    return parts if isinstance(parts, list) else []


def _unpack(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """把一条消息的 parts 摊平成可消费的几类。"""
    out = {
        "text": "",           # 正式回复（只取 type=text）
        "reasoning": "",      # 思维链（现成的 badcase 资产）
        "tools": [],          # 工具名，按出现顺序
        "emits": [],          # emitSkillFile
        "asks": [],           # askClarification
        "errors": [],         # type=error
        "has_call": False,    # 是否存在未完成的工具调用
    }
    texts: list[str] = []
    for p in parts:
        t = p.get("type")
        if t == "text":
            texts.append(p.get("text") or "")
        elif t == "reasoning":
            out["reasoning"] += p.get("reasoning") or ""
        elif t == "error":
            out["errors"].append(str(p.get("error") or p)[:500])
        elif t == "tool-invocation":
            ti = p.get("toolInvocation") or {}
            name = ti.get("toolName")
            state = ti.get("state")
            out["tools"].append(name)
            if state == "call":
                out["has_call"] = True
            item = {
                "state": state,
                "args": ti.get("args") or {},
                "result": ti.get("result"),
                "toolCallId": ti.get("toolCallId"),
                "runId": ti.get("runId"),
            }
            if name == "emitSkillFile":
                out["emits"].append(item)
            elif name == "askClarification":
                out["asks"].append(item)
    out["text"] = "".join(texts)
    return out


def _write_confirm_from_emit(emit: dict[str, Any]) -> dict[str, Any]:
    """直连 Agent 不写 metadata.suspendPayload，确认卡文案只能由平台补。

    打 ``_derived=true`` 以区分「库里有」与「平台推断」——字段契约要求这种区分显式。
    """
    path = (emit.get("args") or {}).get("path") or ""
    return {
        "title": "覆盖当前内容并写入吗？",
        "confirmLabel": "覆盖写入",
        "declineLabel": "先不写入",
        "affectedPaths": [path] if path else [],
        "_derived": True,
        "_source": "toolInvocation.state=call",
    }


def split_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 role=user 切轮次。

    **不能按消息条数推算轮数**：assistant 数量随工具调用和 resume 变化
    （1 轮无卡 3 条、1 轮带确认卡 5 条）。
    """
    turns: list[dict[str, Any]] = []
    for m in messages:
        parts = _parse_content(m.get("content"))
        u = _unpack(parts) if parts else None
        if m.get("role") == "user":
            turns.append({
                "query": (u or {}).get("text", ""),
                "texts": [], "tools": [], "emits": [], "asks": [],
                "reasoning": [], "errors": [], "has_call": False,
            })
            continue
        if not turns:
            continue  # 没有 user 开头的 assistant 消息忽略
        cur = turns[-1]
        if not u:
            continue
        if u["text"].strip():
            cur["texts"].append(u["text"])
        if u["reasoning"]:
            cur["reasoning"].append(u["reasoning"])
        cur["tools"].extend(u["tools"])
        cur["emits"].extend(u["emits"])
        cur["asks"].extend(u["asks"])
        cur["errors"].extend(u["errors"])
        cur["has_call"] = cur["has_call"] or u["has_call"]
    return turns


def load_thread(thread_id: str) -> dict[str, Any] | None:
    schema = db._settings().schema
    thread = db.query_one(_THREAD_SQL.format(schema=schema), (thread_id,))
    if not thread:
        return None
    msgs = db.query(_MESSAGES_SQL.format(schema=schema), (thread_id,), limit=5000)
    return {"thread": thread, "messages": msgs}


def thread_to_sim_traj(thread_id: str) -> dict[str, Any]:
    """把一个 thread 还原成 sim_traj 结构。"""
    loaded = load_thread(thread_id)
    if not loaded:
        raise ServiceError(f"thread 不存在：{thread_id}", 404)

    thread, messages = loaded["thread"], loaded["messages"]
    meta = thread.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}

    turns: list[dict[str, Any]] = []
    for idx, t in enumerate(split_turns(messages), start=1):
        emits_done = [e for e in t["emits"] if e.get("state") == "result"]
        emits_call = [e for e in t["emits"] if e.get("state") == "call"]

        file_actions = []
        for e in emits_done:
            args = e.get("args") or {}
            file_actions.append({
                "path": args.get("path"),
                "op": args.get("op"),
                "content": args.get("content") or "",
            })

        pending_writes = []
        for e in emits_call:
            args = e.get("args") or {}
            pending_writes.append({
                "path": args.get("path"),
                "op": args.get("op"),
                "content": args.get("content") or "",
            })

        cards = []
        for a in t["asks"]:
            args = a.get("args") or {}
            res = a.get("result")
            cards.append({
                "deckId": args.get("deckId"),
                "title": args.get("title"),
                "questions": args.get("questions") or [],
                "state": a.get("state"),
                "answer": (res or {}).get("answer") if isinstance(res, dict) else None,
            })

        pending_card = any(c["state"] == "call" for c in cards)
        turns.append({
            "turn": idx,
            "query": t["query"],
            # 取**最后一个完成**的 text：resume 后最终回复可能落在新的 message 里
            "agent_reply": t["texts"][-1] if t["texts"] else "",
            "action_sequence": t["tools"],
            "file_actions": file_actions,
            "has_interactive_cards": bool(cards),
            "interactive_cards": cards,
            "write_confirm": (_write_confirm_from_emit(emits_call[-1])
                              if emits_call else None),
            "pending_writes": pending_writes,
            "suspension_context": {
                "is_suspended": bool(emits_call) or pending_card,
                "suspend_tool": "emitSkillFile" if emits_call else
                                ("askClarification" if pending_card else None),
            },
            # —— 库里的现成资产，旧 sim_traj 没有，但对评分有用 ——
            "reasoning": "\n".join(t["reasoning"]),
            "errors": t["errors"],
        })

    unstable = any(t["suspension_context"]["is_suspended"] for t in turns)
    return {
        "session_id": thread_id,
        "agent_id": meta.get("agentId", ""),
        "user_id": str(thread.get("resource_id") or ""),
        "title": thread.get("title") or "",
        "created_at": str(thread.get("created_at") or ""),
        "turns": turns,
        "final_reply": turns[-1]["agent_reply"] if turns else "",
        # 会话没跑完时数据是半成品，调用方据此决定是否入快照
        "stable": not unstable,
        "_source": "agent_db",
    }


def find_suspension(thread_id: str) -> dict[str, Any] | None:
    """找出当前挂起、等待作答的卡（若有）。

    只返回**未完成**的那个：emitSkillFile/askClarification 的 state == "call"。
    参数全部来自库，调用方不需要解析 SSE。
    """
    loaded = load_thread(thread_id)
    if not loaded:
        return None
    for m in loaded["messages"]:
        parts = _parse_content(m.get("content"))
        if not parts:
            continue
        md = {}
        try:
            md = (json.loads(m.get("content") or "") or {}).get("metadata") or {}
        except ValueError:
            md = {}
        for p in parts:
            if p.get("type") != "tool-invocation":
                continue
            ti = p.get("toolInvocation") or {}
            if ti.get("state") != "call":
                continue
            name = ti.get("toolName")
            if name == "askClarification":
                args = ti.get("args") or {}
                return {
                    "kind": "clarification",
                    "tool_name": name,
                    "run_id": ti.get("runId") or md.get("runId"),
                    "tool_call_id": ti.get("toolCallId"),
                    "deck_id": args.get("deckId"),
                    "title": args.get("title"),
                    "questions": args.get("questions") or [],
                }
            if name == "emitSkillFile":
                args = ti.get("args") or {}
                suspend = md.get("suspendPayload") or {}
                return {
                    "kind": "overwrite",
                    "tool_name": name,
                    "run_id": ti.get("runId") or md.get("runId"),
                    "tool_call_id": ti.get("toolCallId"),
                    "path": args.get("path"),
                    "content_len": len(args.get("content") or ""),
                    "suspend_payload": suspend,
                }
    return None


def build_resume_payload(susp: dict[str, Any], answer: dict[str, Any] | None = None) -> dict[str, Any]:
    """按挂起类型组装 /resume 的请求体。

    answer 为空时用默认策略：澄清卡选每题的第一个选项，覆盖卡同意写入。
    """
    answer = answer or {}
    if susp["kind"] == "clarification":
        if "answers" in answer:
            body_answer = {"deckId": susp.get("deck_id"),
                           "answers": answer["answers"]}
        else:
            picked = []
            for q in susp.get("questions") or []:
                opts = q.get("options") or []
                if opts:
                    picked.append({"questionId": q.get("questionId"),
                                   "selectedOptionIds": [opts[0].get("id")]})
            body_answer = {"deckId": susp.get("deck_id"), "answers": picked}
        return {"type": "clarification", "runId": susp["run_id"],
                "toolCallId": susp["tool_call_id"], "answer": body_answer}

    confirmed = answer.get("confirmed", True)
    return {"type": "overwrite", "runId": susp["run_id"],
            "toolCallId": susp["tool_call_id"],
            "answer": {"confirmed": bool(confirmed)}}


def is_stable(thread_id: str) -> bool:
    """会话是否已跑完（没有 state=call 的工具调用）。

    读库前必须判这个：挂在半路的 thread 数据是半成品。
    """
    return find_suspension(thread_id) is None


def list_threads(agent_id: str, date_from: str, date_to: str,
                 limit: int = 200) -> list[dict[str, Any]]:
    """列出某 agent 在时间窗内的 thread（供批量导入）。"""
    if not agent_id:
        raise ServiceError("必须指定 agent_id，禁止全表扫描", 400)
    rows = db.query(
        _THREAD_LIST_SQL.format(schema=db._settings().schema),
        (agent_id, date_from, date_to, limit), limit=limit)
    out = []
    for r in rows:
        meta = r.get("metadata") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        out.append({
            "session_id": r["id"],
            "title": r.get("title") or "",
            "agent_id": meta.get("agentId", ""),
            "user_id": str(r.get("resource_id") or ""),
            "created_at": str(r.get("created_at") or ""),
        })
    return out

