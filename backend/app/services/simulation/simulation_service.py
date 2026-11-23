# -*- coding: utf-8 -*-
"""Agent 仿真服务：驱动被评测的 Agent 跑多轮会话，产出标准化轨迹。

架构（2026-11 换血后）：
    HTTP 只负责「把 Agent 跑起来」，**数据一律回库读**。

  1. 建会话：POST {base}/v1/sessions                    → session_id
  2. 发消息：POST {base}/v1/sessions/{sid}/messages     → SSE（仅作完成信号）
  3. 挂起：  POST {base}/v1/sessions/{sid}/resume       → 继续同一轮
  4. 取数：  agent_db_adapter.thread_to_sim_traj(sid)   ← 真正的数据源

为什么不再解析 SSE：
    SSE 给的是增量文本，resume 后不补发全量，拼出来的 reply 与库里不一致；
    库里存的是 AI SDK v2 结构化 parts，file_actions.content 逐字节准确
    （已验收 12/12）。所以 SSE 只判断 finish / tool-call-suspended 两个事件。

凭据：config.json → AgentSource.agent_api（无需 cookie，只带 x-user-id）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx

from ...config import agent_api_settings, sim_settings
from ...responses import ServiceError
from .. import agent_db_service
from . import agent_db_adapter as db

log = logging.getLogger(__name__)

# 挂起后最多自动作答几轮（一顿对话里可能先澄清、再确认写入）
MAX_RESUME_ROUNDS = 4
# 发完消息后等库落盘的轮询参数（秒）
DB_SETTLE_TIMEOUT = 8.0
DB_SETTLE_INTERVAL = 0.25


def _headers() -> dict[str, str]:
    cfg = agent_api_settings()
    return {
        "Content-Type": "application/json",
        # x-user-id 决定数据归属（mastra_threads.resourceId），不是鉴权 token
        "x-user-id": cfg.user_id,
    }


def _ensure_ready() -> None:
    cfg = agent_api_settings()
    if not cfg.base_url:
        raise ServiceError(
            "未配置 Agent 直连地址（config.json 的 AgentSource.agent_api.base_url）", 500)
    if not agent_db_ready():
        raise ServiceError(
            "未配置 Agent 源库（config.json 的 AgentSource.postgres），无法回读数据", 500)


def agent_db_ready() -> bool:
    from ...config import agent_source_settings
    return agent_source_settings().ready


def _describe_http_error(exc: Exception, timeout: float | None = None) -> str:
    """把 httpx 异常转成可排查的文案。

    httpx 的 ReadTimeout / ConnectTimeout 的 str() 是**空字符串**，
    直接拼进消息会得到「仿真流式请求失败：」这种毫无信息量的报错
    （2026-11-23 线上就撞上过：实际是 timeout=1 的流程配置导致秒断）。
    这里至少带上异常类型；超时类再补上当前阈值，方便一眼看出配置问题。
    """
    detail = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, httpx.TimeoutException):
        if timeout:
            detail += (f"（当前 timeout={timeout}s；流式响应下它表示"
                       f"「两个数据块之间的最长等待」，不是整轮上限）")
        else:
            detail += "（请求超时）"
    return detail


async def _create_session(client: httpx.AsyncClient, title: str,
                          agent_id: str = "") -> str:
    """建立一次会话，返回 session_id。"""
    cfg = agent_api_settings()
    url = f"{cfg.base_url}/v1/sessions"
    payload = {"agentId": agent_id or cfg.agent_id or sim_settings().agent_id,
               "title": title}
    try:
        resp = await client.post(url, headers=_headers(), json=payload)
    except httpx.HTTPError as exc:
        raise ServiceError(
            f"连接 Agent 失败：{_describe_http_error(exc)}", 502) from exc

    if resp.status_code not in (200, 201):
        raise ServiceError(
            f"创建仿真会话失败 HTTP {resp.status_code}：{resp.text[:300]}", 502)

    data = resp.json()
    sid = (data.get("result") or {}).get("id") or data.get("sessionId")
    if not sid:
        raise ServiceError(f"无法从响应解析 sessionId：{str(data)[:300]}", 502)
    return str(sid)



def _parse_sse_line(line: str) -> dict[str, Any] | None:
    """解析单行 SSE。只认 data: 行，忽略事件名/注释/空行。"""
    line = line.strip()
    if not line or line.startswith(":"):
        return None
    if line.startswith("data:"):
        payload = line[len("data:"):].strip()
        if not payload or payload == "[DONE]":
            return None
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            return None
    return None


def _extract_text(chunk: dict[str, Any]) -> str:
    """从一个 SSE chunk 抽取"正式回复"的文本增量。

    真实协议（comic-toc bff，2026-11 抓取确认）：
      {"type": "text-delta", "payload": {"id": "txt-0", "text": "你好"}, ...}
    只认 type=text-delta 的 payload.text。reasoning-delta 是模型思考过程，
    由 _extract_reasoning 单独收集，不混进正式回复。

    同时保留对几种通用字段的兜底（delta.content / content / text），
    便于将来 Agent 直连接口若用别的结构也能尽量抽到。
    """
    if chunk.get("type") == "text-delta":
        payload = chunk.get("payload")
        if isinstance(payload, dict) and isinstance(payload.get("text"), str):
            return payload["text"]
        return ""

    # 兜底：非本协议时按常见字段尝试
    for path in (
        ("delta", "content"),
        ("content",),
        ("text",),
        ("message", "content"),
        ("result", "content"),
    ):
        node: Any = chunk
        hit = True
        for key in path:
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                hit = False
                break
        if hit and isinstance(node, str) and node:
            return node
    return ""


def _extract_reasoning(chunk: dict[str, Any]) -> str:
    """抽取模型思考过程增量（type=reasoning-delta 的 payload.text）。"""
    if chunk.get("type") == "reasoning-delta":
        payload = chunk.get("payload")
        if isinstance(payload, dict) and isinstance(payload.get("text"), str):
            return payload["text"]
    return ""



async def _send_turn(client: httpx.AsyncClient, session_id: str, message: str,
                     editing_skill: dict[str, Any] | None = None,
                     timeout: float | None = None) -> dict[str, Any]:
    """发一轮消息。SSE **只**用来判断「结束了」还是「挂起了」，正文一律不取。

    editing_skill 是 case 的 initial_workspace：
      - 带它 → Agent 会认为在改**用户既有**工作区，覆盖前弹确认卡
      - 不带 → Agent 改自己刚创建的文件，直接写，不弹卡
    """
    cfg = agent_api_settings()
    url = f"{cfg.base_url}/v1/sessions/{session_id}/messages"
    payload = {"content": {"prompt": message, "refs": []},
               "editingSkill": editing_skill}

    started = time.perf_counter()
    events = suspended = 0
    finished = False
    try:
        async with client.stream("POST", url, headers=_headers(), json=payload) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise ServiceError(
                    f"仿真发送消息失败 HTTP {resp.status_code}："
                    f"{body.decode('utf-8', 'replace')[:300]}", 502)
            async for raw in resp.aiter_lines():
                chunk = _parse_sse_line(raw)
                if chunk is None:
                    continue
                events += 1
                t = chunk.get("type")
                if t == "tool-call-suspended":
                    suspended = 1
                elif t == "finish":
                    finished = True
                    break
    except httpx.HTTPError as exc:
        raise ServiceError(
            f"仿真流式请求失败：{_describe_http_error(exc, timeout)}", 502) from exc

    return {
        "message": message,
        "suspended": bool(suspended),
        "finished": finished,
        "event_count": events,
        "latency_ms": int((time.perf_counter() - started) * 1000),
    }


async def _resume(client: httpx.AsyncClient, session_id: str,
                  payload: dict[str, Any],
                  timeout: float | None = None) -> dict[str, Any]:
    """回答挂起的卡。返回结构与 _send_turn 一致。"""
    cfg = agent_api_settings()
    url = f"{cfg.base_url}/v1/sessions/{session_id}/resume"

    started = time.perf_counter()
    events = suspended = 0
    finished = False
    try:
        async with client.stream("POST", url, headers=_headers(), json=payload) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise ServiceError(
                    f"resume 失败 HTTP {resp.status_code}："
                    f"{body.decode('utf-8', 'replace')[:300]}", 502)
            async for raw in resp.aiter_lines():
                chunk = _parse_sse_line(raw)
                if chunk is None:
                    continue
                events += 1
                t = chunk.get("type")
                if t == "tool-call-suspended":
                    suspended = 1
                elif t == "finish":
                    finished = True
                    break
    except httpx.HTTPError as exc:
        raise ServiceError(
            f"resume 请求失败：{_describe_http_error(exc, timeout)}", 502) from exc

    return {"suspended": bool(suspended), "finished": finished,
            "event_count": events,
            "latency_ms": int((time.perf_counter() - started) * 1000)}


async def _wait_suspension(session_id: str, timeout: float = DB_SETTLE_TIMEOUT):
    """等**挂起信息**落库：轮询到 find_suspension 有结果为止。

    注意与 _wait_settle 的区别：
      _wait_settle      → 等「没有挂起」，用于整轮结束
      _wait_suspension  → 等「出现挂起」，用于准备 resume
    在 resume 前用错前者会白等到超时（因为挂起还在，永远不满足）。
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            susp = await asyncio.to_thread(db.find_suspension, session_id)
            if susp:
                return susp
        except ServiceError:
            pass
        await asyncio.sleep(DB_SETTLE_INTERVAL)
    log.warning("会话 %s 在 %.1fs 内未发现挂起记录", session_id, timeout)
    return None


async def _wait_settle(session_id: str, timeout: float = DB_SETTLE_TIMEOUT) -> bool:
    """等库里落盘完成：轮询到该会话没有 state=call 的工具调用为止。

    psycopg 是同步驱动，放进线程避免阻塞事件循环。
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            if await asyncio.to_thread(db.is_stable, session_id):
                return True
        except ServiceError:
            pass  # 刚建会话时表里可能还没有记录
        await asyncio.sleep(DB_SETTLE_INTERVAL)
    log.warning("会话 %s 在 %.1fs 内未落盘稳定", session_id, timeout)
    return False



def _messages_from_input(input_data: dict[str, Any]) -> tuple[list[str], dict[str, Any] | None]:
    """解析出「要依次发送的多轮消息」和「初始工作区」。

    兼容的写法（按优先级）：
      - {"messages": ["第一轮", "第二轮"]}
      - {"turns": [{"query": "..."}, {"query": "..."}]}
      - {"user_query": {"turn_1": "...", "turn_2": "..."}}   ← 04 生成的标准用例
      - {"user_query": "单轮问题"} / {"query"} / {"prompt"}
      - {"initial_workspace": {...}}                        ← 可选，带工作区才弹确认卡
    """
    workspace = input_data.get("initial_workspace")
    # 兼容三种写法：对象 / JSON 字符串 / 空
    if isinstance(workspace, str):
        try:
            workspace = json.loads(workspace) if workspace.strip() else None
        except ValueError:
            log.warning("initial_workspace 不是合法 JSON 字符串，已忽略")
            workspace = None
    if not isinstance(workspace, dict) or not workspace:
        workspace = None

    msgs = input_data.get("messages")
    if isinstance(msgs, list) and msgs:
        return [str(m) for m in msgs if str(m).strip()], workspace

    turns = input_data.get("turns")
    if isinstance(turns, list) and turns:
        out = []
        for t in turns:
            if isinstance(t, dict):
                q = t.get("query") or t.get("prompt") or t.get("message")
            else:
                q = t
            if isinstance(q, str) and q.strip():
                out.append(q.strip())
        if out:
            return out, workspace

    qd = input_data.get("user_query")
    if isinstance(qd, dict) and qd:
        # turn_1 / turn_2 ... 按数字排序，避免 turn_10 排在 turn_2 前面
        def _num(key: Any) -> int:
            m = re.search(r"\d+", str(key))
            return int(m.group()) if m else 999
        ordered = sorted(qd.values(), key=lambda v: 0)  # 保持插入顺序兜底
        if all(re.search(r"\d+", str(k)) for k in qd):
            ordered = [qd[k] for k in sorted(qd, key=_num)]
        out = [str(v).strip() for v in ordered if isinstance(v, str) and str(v).strip()]
        if out:
            return out, workspace

    for key in ("user_query", "query", "prompt"):
        val = input_data.get(key)
        if isinstance(val, str) and val.strip():
            return [val.strip()], workspace

    raise ServiceError(
        "case 输入缺少可发送的消息（需 messages[] / turns[] / user_query / query / prompt）",
        400,
    )



MIN_SIM_TIMEOUT = 30.0  # 秒


def _effective_timeout(sim_cfg: dict[str, Any], cfg: Any) -> float:
    """取生效的 httpx 超时，并给小值兜一道底。

    流式响应下 httpx 的 timeout 约束的是「两个数据块之间的最长等待」，
    而 Agent 做一次工具调用就可能静默十几秒。库里存在 timeout=1 的历史脏配置
    （2026-11-23 前端一点就报「仿真流式请求失败：」且消息为空，根因就是它），
    这里把过小的值抬到 MIN_SIM_TIMEOUT 并告警，避免一条脏配置让整批全失败。
    """
    raw = sim_cfg.get("timeout") or getattr(cfg, "timeout", None) or 120
    try:
        timeout = float(raw)
    except (TypeError, ValueError):
        timeout = 120.0
    if timeout < MIN_SIM_TIMEOUT:
        fallback = float(getattr(cfg, "timeout", None) or 120)
        log.warning("流程 timeout=%.0fs 明显过小（Agent 单轮约 30s，流式下该值只约束"
                    "两 chunk 间隔），按默认值 %.0fs 处理", timeout, fallback)
        return fallback
    return timeout


async def run_simulation(
    input_data: dict[str, Any],
    simulation_config: dict[str, Any] | None = None,
    title: str = "评测平台仿真会话",
) -> dict[str, Any]:
    """对单个 case 跑一次完整仿真，返回标准化轨迹。

    对外契约（task_executor 依赖，不能变）：
      {
        "session_id": str,
        "turns": [{"turn", "message", "reply", "event_count", "latency_ms"}],
        "final_reply": str,
        "total_latency_ms": int,
      }
    在其上新增（向后兼容，旧调用方忽略即可）：
      turns[].action_sequence / file_actions / write_confirm / interactive_cards
      "trajectory": 完整 sim_traj，"stable": 是否跑完，"source": "agent_db"
    """
    _ensure_ready()
    sim_cfg = simulation_config or {}
    cfg = sim_settings()

    messages, workspace = _messages_from_input(input_data)
    max_turns = int(sim_cfg.get("max_turns") or cfg.max_turns or 10)
    if len(messages) > max_turns:
        messages = messages[:max_turns]

    policy = str(sim_cfg.get("resume_policy") or "auto").lower()
    max_resume = int(sim_cfg.get("max_resume") or MAX_RESUME_ROUNDS)
    timeout = _effective_timeout(sim_cfg, cfg)
    agent_id = str(input_data.get("agent_id") or "")

    started = time.perf_counter()
    timings: list[dict[str, Any]] = []

    async with httpx.AsyncClient(
        timeout=timeout,
        limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
    ) as client:
        sid = await _create_session(client, title, agent_id)
        for idx, msg in enumerate(messages, start=1):
            # 只在首轮带工作区：模拟「用户上传了一次文件，之后继续改」
            ws = workspace if idx == 1 else None
            r = await _send_turn(client, sid, msg, ws, timeout=timeout)

            resume_rounds = 0
            suspend_events: list[dict[str, Any]] = []
            while r["suspended"] and policy != "none" and resume_rounds < max_resume:
                # 挂起参数必须从库读，SSE 里没有 toolCallId
                susp = await _wait_suspension(sid)
                if not susp:
                    break
                # resume 之后库里 emitSkillFile 会变成 state=result，
                # 「这里曾经挂起过、弹的是什么卡」只有在运行期才抓得到，必须记下来，
                # 否则 5.1 定向修改 / 5.2 非目标保持 就没有判分依据。
                suspend_events.append({
                    "kind": susp["kind"],
                    "tool_name": susp.get("tool_name"),
                    "tool_call_id": susp.get("tool_call_id"),
                    "path": susp.get("path"),
                    "content_chars": susp.get("content_len"),
                    "deck_id": susp.get("deck_id"),
                    "questions": len(susp.get("questions") or []),
                })
                log.info("会话 %s 第 %d 轮挂起(%s)，自动作答第 %d 次",
                         sid, idx, susp["kind"], resume_rounds + 1)
                r = await _resume(client, sid, db.build_resume_payload(susp),
                                  timeout=timeout)
                resume_rounds += 1

            timings.append({"turn": idx, "event_count": r["event_count"],
                            "latency_ms": r["latency_ms"],
                            "resume_rounds": resume_rounds,
                            "suspend_events": suspend_events})

        stable = await _wait_settle(sid)
        traj = await asyncio.to_thread(db.thread_to_sim_traj, sid)

    turns: list[dict[str, Any]] = []
    for i, t in enumerate(traj.get("turns") or []):
        tm = timings[i] if i < len(timings) else {}
        turns.append({
            # —— 旧契约字段 ——
            "turn": t["turn"],
            "message": t["query"],
            "reply": t["agent_reply"],
            "event_count": tm.get("event_count", 0),
            "latency_ms": tm.get("latency_ms", 0),
            # —— 本次新增：全部直接来自库，不经 SSE 拼接 ——
            "resume_rounds": tm.get("resume_rounds", 0),
            "suspend_events": tm.get("suspend_events", []),
            "reasoning": t["reasoning"],
            "action_sequence": t["action_sequence"],
            "file_actions": t["file_actions"],
            "interactive_cards": t["interactive_cards"],
            "write_confirm": t["write_confirm"],
            "pending_writes": t["pending_writes"],
            "suspension_context": t["suspension_context"],
            "errors": t["errors"],
        })

    return {
        "session_id": sid,
        "turns": turns,
        "final_reply": turns[-1]["reply"] if turns else "",
        "total_latency_ms": int((time.perf_counter() - started) * 1000),
        # 不再把适配器原始轨迹（query/agent_reply 那一套）整体塞进来：
        # 上面 turns 已经是它的归一化版本，两套一起存等于同一份数据写两遍，
        # 且下游拿到的 key 会有歧义（reply vs agent_reply）。
        "stable": bool(stable and traj.get("stable")),
        "source": "agent_db",
    }



async def probe() -> dict[str, Any]:
    """连通性自检：① 能建会话 ② 源库可读且只读生效。"""
    cfg = agent_api_settings()
    if not cfg.ready:
        return {"ok": False, "stage": "api_config",
                "error": "AgentSource.agent_api.base_url 未配置"}
    if not agent_db_ready():
        return {"ok": False, "stage": "db_config",
                "error": "AgentSource.postgres 未配置（数据要从库读，缺了无法评测）"}

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            sid = await _create_session(client, "连通性自检")
    except ServiceError as exc:
        return {"ok": False, "stage": "session", "error": exc.message,
                "base_url": cfg.base_url}

    db_result = await asyncio.to_thread(agent_db_service.probe)
    return {
        "ok": True,
        "stage": "session",
        "base_url": cfg.base_url,
        "user_id": cfg.user_id,
        "agent_id": cfg.agent_id,
        "session_id": sid,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "db": db_result,
    }


