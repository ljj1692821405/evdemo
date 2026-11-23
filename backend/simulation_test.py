# -*- coding: utf-8 -*-
"""仿真引擎封装测试（mock httpx，不碰真实 Agent 服务与数据库）。

覆盖三层：
  1. SSE 解析与文本抽取的纯函数
  2. run_simulation 多轮会话编排（mock httpx 建会话 + 发消息）
  3. post_process 按 output_schema 提字段

运行：python simulation_test.py
"""
from __future__ import annotations

import asyncio
import sys

PASSED = 0
FAILED = 0


def check(cond: bool, label: str, detail: str = "") -> None:
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  OK {label}{(' ' + detail) if detail else ''}")
    else:
        FAILED += 1
        print(f"  FAILED: {label} {detail}")


def section(title: str) -> None:
    print(f"\n{'=' * 58}\n{title}\n{'=' * 58}")


# ---- mock httpx：模拟建会话响应 + SSE 流 ----

class _FakeResponse:
    def __init__(self, status_code, json_data=None, lines=None):
        self.status_code = status_code
        self._json = json_data or {}
        self._lines = lines or []

    def json(self):
        return self._json

    @property
    def text(self):
        return str(self._json)

    async def aread(self):
        return b"error body"

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeClient:
    """按调用顺序回放预设响应：post=建会话，stream=发消息。"""

    def __init__(self, session_resp, stream_resps):
        self._session_resp = session_resp
        self._stream_resps = list(stream_resps)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, **kw):
        return self._session_resp

    def stream(self, method, url, **kw):
        return self._stream_resps.pop(0)


def test_sse_parsing() -> None:
    section("1. SSE 解析与文本抽取纯函数")
    from app.services.simulation import simulation_service as sim

    check(sim._parse_sse_line("") is None, "空行返回 None")
    check(sim._parse_sse_line(": comment") is None, "注释行返回 None")
    check(sim._parse_sse_line("data: [DONE]") is None, "[DONE] 返回 None")
    check(sim._parse_sse_line('data: {"content":"hi"}') == {"content": "hi"}, "data 行解析为 dict")
    check(sim._parse_sse_line("data: not json") is None, "坏 JSON 返回 None（不抛错）")

    # 真实协议：type=text-delta 的 payload.text 才是正式回复
    check(sim._extract_text({"type": "text-delta", "payload": {"text": "你好"}}) == "你好", "text-delta 抽正式回复")
    check(sim._extract_text({"type": "reasoning-delta", "payload": {"text": "思考"}}) == "", "reasoning-delta 不算正式回复")
    check(sim._extract_reasoning({"type": "reasoning-delta", "payload": {"text": "思考"}}) == "思考", "reasoning-delta 单独抽取")
    check(sim._extract_reasoning({"type": "text-delta", "payload": {"text": "你好"}}) == "", "text-delta 不算思考")
    # 兜底：非本协议的通用字段
    check(sim._extract_text({"content": "A"}) == "A", "兜底 content 字段抽取")
    check(sim._extract_text({"delta": {"content": "B"}}) == "B", "兜底 delta.content 抽取")
    check(sim._extract_text({"foo": "bar"}) == "", "无匹配字段返回空串")


def test_messages_from_input() -> None:
    section("2. case 输入 → 多轮消息解析")
    from app.services.simulation import simulation_service as sim
    from app.responses import ServiceError

    msgs, ws = sim._messages_from_input({"messages": ["a", "b"]})
    check(msgs == ["a", "b"], "messages[] 原样")
    check(ws is None, "无工作区时返回 None")

    check(sim._messages_from_input({"user_query": "q"})[0] == ["q"], "user_query 单轮")
    check(sim._messages_from_input({"query": "q2"})[0] == ["q2"], "query 单轮")
    check(sim._messages_from_input({"prompt": "q3"})[0] == ["q3"], "prompt 单轮")

    # 04 生成的标准用例：user_query 是 dict，按 turn_N 的**数字**排序
    got, _ = sim._messages_from_input(
        {"user_query": {"turn_10": "j", "turn_2": "b", "turn_1": "a"}})
    check(got == ["a", "b", "j"], "user_query dict 按数字排序（turn_10 不排到 turn_2 前）",
          f"-> {got}")

    got, _ = sim._messages_from_input({"turns": [{"query": "t1"}, {"query": "t2"}]})
    check(got == ["t1", "t2"], "turns[] 提取 query")

    _, ws = sim._messages_from_input(
        {"user_query": "q", "initial_workspace": {"skillName": "x", "files": []}})
    check(ws is not None and ws.get("skillName") == "x", "initial_workspace 透传（对象）")

    # task_router 的示例里 initial_workspace 写成了字符串 "{}"，必须兼容
    _, ws = sim._messages_from_input(
        {"user_query": "q", "initial_workspace": '{"skillName": "y"}'})
    check(ws is not None and ws.get("skillName") == "y", "initial_workspace 兼容 JSON 字符串")

    _, ws = sim._messages_from_input(
        {"user_query": "q", "initial_workspace": "not-json"})
    check(ws is None, "非法 JSON 字符串不崩，按无工作区处理")

    try:
        sim._messages_from_input({"nothing": 1})
        check(False, "缺消息应抛 ServiceError")
    except ServiceError:
        check(True, "缺消息抛 ServiceError")



def _fake_traj(sid: str = "sess_123") -> dict:
    """模拟 agent_db_adapter.thread_to_sim_traj 的返回形状。"""
    base = {"reasoning": "", "action_sequence": ["getEditingSkill", "emitSkillFile"],
            "interactive_cards": [], "write_confirm": None, "pending_writes": [],
            "suspension_context": {"is_suspended": False, "suspend_tool": None},
            "errors": []}
    return {
        "session_id": sid,
        "turns": [
            {**base, "turn": 1, "query": "第一轮", "agent_reply": "你好世界",
             "file_actions": [{"path": "SKILL.md", "op": "upsert", "content": "c1"}]},
            {**base, "turn": 2, "query": "第二轮", "agent_reply": "第二轮回复",
             "reasoning": "思考中",
             "file_actions": [{"path": "SKILL.md", "op": "upsert", "content": "c2"}]},
        ],
        "stable": True,
        "_source": "agent_db",
    }


def test_run_simulation() -> None:
    section("3. run_simulation 多轮编排（mock httpx + mock 源库）")
    from app.services.simulation import simulation_service as sim
    import httpx

    session_resp = _FakeResponse(200, json_data={"sessionId": "sess_123"})
    turn1 = _FakeResponse(200, lines=[
        'data: {"type":"text-delta","payload":{"text":"你好"}}',
        'data: {"type":"finish","payload":{}}',
    ])
    turn2 = _FakeResponse(200, lines=[
        'data: {"type":"reasoning-delta","payload":{"text":"思考中"}}',
        'data: {"type":"finish","payload":{}}',
    ])
    fake_client = _FakeClient(session_resp, [turn1, turn2])

    orig = {"client": httpx.AsyncClient, "ensure": sim._ensure_ready,
            "settle": sim._wait_settle, "susp": sim._wait_suspension,
            "traj": sim.db.thread_to_sim_traj}

    async def _ok(*a, **k):
        return True

    async def _none(*a, **k):
        return None

    httpx.AsyncClient = lambda *a, **k: fake_client  # type: ignore[assignment]
    sim._ensure_ready = lambda: None  # type: ignore[assignment]
    sim._wait_settle = _ok  # type: ignore[assignment]
    sim._wait_suspension = _none  # type: ignore[assignment]
    sim.db.thread_to_sim_traj = lambda sid: _fake_traj(sid)  # type: ignore[assignment]
    try:
        traj = asyncio.run(sim.run_simulation(
            {"messages": ["第一轮", "第二轮"],
             "initial_workspace": {"skillName": "x", "files": []}},
            {"max_turns": 3}))
    finally:
        httpx.AsyncClient = orig["client"]  # type: ignore[assignment]
        sim._ensure_ready = orig["ensure"]  # type: ignore[assignment]
        sim._wait_settle = orig["settle"]  # type: ignore[assignment]
        sim._wait_suspension = orig["susp"]  # type: ignore[assignment]
        sim.db.thread_to_sim_traj = orig["traj"]  # type: ignore[assignment]

    check(traj["session_id"] == "sess_123", "会话 id 解析正确")
    check(len(traj["turns"]) == 2, "两轮都执行", f"-> {len(traj['turns'])}")
    check(traj["turns"][0]["reply"] == "你好世界",
          "第 1 轮 reply 来自库（不再拼 SSE）", f"-> {traj['turns'][0]['reply']}")
    check(traj["turns"][0]["message"] == "第一轮", "query 同样以库为准")
    check(traj["turns"][1]["reasoning"] == "思考中", "reasoning 来自库")
    check(traj["turns"][0]["file_actions"][0]["content"] == "c1",
          "file_actions 逐条带出（旧实现没有这个字段）")
    check(traj["final_reply"] == "第二轮回复", "final_reply 取最后一轮")
    check(traj["source"] == "agent_db", "标记数据源为 agent_db")
    check(traj["stable"] is True, "stable 透传")



def test_resume_flow() -> None:
    section("4. 挂起 → 自动 resume")
    from app.services.simulation import simulation_service as sim
    import httpx

    suspended = _FakeResponse(200, lines=[
        'data: {"type":"tool-call-suspended","payload":{}}',
    ])
    resumed = _FakeResponse(200, lines=['data: {"type":"finish","payload":{}}'])
    captured: dict = {}

    orig = {"client": httpx.AsyncClient, "ensure": sim._ensure_ready,
            "settle": sim._wait_settle, "susp": sim._wait_suspension,
            "build": sim.db.build_resume_payload, "traj": sim.db.thread_to_sim_traj}

    async def _ok(*a, **k):
        return True

    async def _susp(*a, **k):
        return {"kind": "overwrite", "run_id": "r1", "tool_call_id": "t1",
                "path": "SKILL.md", "content_len": 10, "suspend_payload": {}}

    def _build(s, answer=None):
        captured["called"] = True
        captured["kind"] = s.get("kind")
        return {"type": "overwrite", "runId": "r1", "toolCallId": "t1",
                "answer": {"confirmed": True}}

    httpx.AsyncClient = lambda *a, **k: _FakeClient(  # type: ignore[assignment]
        _FakeResponse(200, json_data={"sessionId": "sess_r"}), [suspended, resumed])
    sim._ensure_ready = lambda: None  # type: ignore[assignment]
    sim._wait_settle = _ok  # type: ignore[assignment]
    sim._wait_suspension = _susp  # type: ignore[assignment]
    sim.db.build_resume_payload = _build  # type: ignore[assignment]
    sim.db.thread_to_sim_traj = lambda sid: _fake_traj(sid)  # type: ignore[assignment]
    try:
        r = asyncio.run(sim.run_simulation({"messages": ["改一下"]}))
    finally:
        httpx.AsyncClient = orig["client"]  # type: ignore[assignment]
        sim._ensure_ready = orig["ensure"]  # type: ignore[assignment]
        sim._wait_settle = orig["settle"]  # type: ignore[assignment]
        sim._wait_suspension = orig["susp"]  # type: ignore[assignment]
        sim.db.build_resume_payload = orig["build"]  # type: ignore[assignment]
        sim.db.thread_to_sim_traj = orig["traj"]  # type: ignore[assignment]

    check(captured.get("called") is True, "检测到挂起后调用了 resume 构造")
    check(captured.get("kind") == "overwrite", "挂起类型正确传入")
    check(r["turns"][0]["resume_rounds"] == 1, "resume 轮次记为 1",
          f"-> {r['turns'][0]['resume_rounds']}")

    # resume_policy=none：不应触发作答
    captured.clear()
    httpx.AsyncClient = lambda *a, **k: _FakeClient(  # type: ignore[assignment]
        _FakeResponse(200, json_data={"sessionId": "sess_n"}),
        [_FakeResponse(200, lines=['data: {"type":"tool-call-suspended","payload":{}}'])])
    sim._ensure_ready = lambda: None  # type: ignore[assignment]
    sim._wait_settle = _ok  # type: ignore[assignment]
    sim.db.thread_to_sim_traj = lambda sid: _fake_traj(sid)  # type: ignore[assignment]
    try:
        r2 = asyncio.run(sim.run_simulation({"messages": ["x"]},
                                            {"resume_policy": "none"}))
    finally:
        httpx.AsyncClient = orig["client"]  # type: ignore[assignment]
        sim._ensure_ready = orig["ensure"]  # type: ignore[assignment]
        sim._wait_settle = orig["settle"]  # type: ignore[assignment]
        sim.db.build_resume_payload = orig["build"]  # type: ignore[assignment]
        sim.db.thread_to_sim_traj = orig["traj"]  # type: ignore[assignment]

    check(not captured, "resume_policy=none 时不自动作答")
    check(r2["turns"][0]["resume_rounds"] == 0, "该策略下轮次为 0")


def test_post_process() -> None:
    section("5. post_process 按 output_schema 提字段")
    from app.services.result_processing import post_processor as pp

    traj = {
        "session_id": "s1",
        "turns": [{"turn": 1, "reply": "r1",
                   "action_sequence": ["getEditingSkill"],
                   "file_actions": [{"path": "SKILL.md", "op": "upsert",
                                     "content": "x" * 10}],
                   "write_confirm": {"affectedPaths": ["SKILL.md"]},
                   "interactive_cards": [{"deckId": "d1"}],
                   "reasoning": "think", "errors": []},
                  {"turn": 2, "reply": "r2",
                   "action_sequence": ["emitSkillFile"],
                   "file_actions": [], "write_confirm": None,
                   "interactive_cards": [], "reasoning": "", "errors": ["boom"]}],
        "final_reply": "r2",
        "total_latency_ms": 500,
        "source": "agent_db",
        "stable": True,
    }

    # 无 schema → 默认摘要
    summary = pp.post_process(traj, None)
    check(summary["final_reply"] == "r2", "默认摘要含 final_reply")
    check(summary["turn_count"] == 2, "默认摘要含 turn_count")
    check(summary["session_id"] == "s1", "默认摘要含 session_id（溯源）")
    check(summary["source"] == "agent_db", "默认摘要含 source")
    check(summary["stable"] is True, "默认摘要含 stable")
    check(summary["action_sequence"] == ["getEditingSkill", "emitSkillFile"],
          "默认摘要聚合全部工具调用", f"-> {summary['action_sequence']}")
    check(summary["files"] == [{"path": "SKILL.md", "op": "upsert", "chars": 10}],
          "默认摘要含文件索引（只记字符数，不复制正文）")
    check(summary["write_confirms"] == [{"turn": 1, "paths": ["SKILL.md"]}],
          "默认摘要含写入确认记录")
    check(summary["card_count"] == 1, "默认摘要统计卡片数")
    check(summary["reasoning_chars"] == 5, "默认摘要统计思维链长度")
    check(summary["error_count"] == 1, "默认摘要统计错误数")
    check(summary["turns"][0]["actions"] == ["getEditingSkill"], "逐轮 actions")
    check(summary["turns"][0]["has_write_confirm"] is True, "逐轮 write_confirm 标记")
    check("content" not in str(summary.get("files")), "摘要里不出现文件正文")

    # resume 之后库里 state 变成 result，write_confirm 为空；
    # 只有运行期记录的 suspend_events 能证明"曾经弹过确认卡"
    traj2 = {
        "session_id": "s2",
        "turns": [{"turn": 1, "reply": "ok", "file_actions": [],
                   "write_confirm": None, "suspend_events": [
                       {"kind": "overwrite", "path": "SKILL.md",
                        "tool_call_id": "t1", "content_chars": 100}]}],
        "final_reply": "ok", "source": "agent_db", "stable": True,
    }
    s2 = pp.post_process(traj2, None)
    check(s2["write_confirms"] == [{"turn": 1, "paths": ["SKILL.md"],
                                    "answered": True}],
          "suspend_events 能补回「确认卡曾被作答」的证据",
          f"-> {s2['write_confirms']}")
    check(s2["turns"][0]["has_write_confirm"] is True,
          "逐轮 has_write_confirm 也认得 suspend_events")

    # 带 schema → 精确提取
    schema = {
        "fields": [
            {"name": "ans", "source": "final_reply"},
            {"name": "n", "source": "turns_count"},
            {"name": "first", "source": "turns.0.reply"},
            {"name": "sid", "source": "session_id"},
        ]
    }
    out = pp.post_process(traj, schema)
    check(out["ans"] == "r2", "final_reply 映射到 ans")
    check(out["n"] == 2, "turns_count 映射到 n")
    check(out["first"] == "r1", "turns.0.reply 取第一轮")
    check(out["sid"] == "s1", "session_id 提取")

    # 越界 turns 索引 → None，不抛错
    out2 = pp.post_process(traj, {"fields": [{"name": "x", "source": "turns.9.reply"}]})
    check(out2["x"] is None, "越界索引返回 None（不抛错）")


def main() -> int:
    print("开始仿真引擎封装测试（mock httpx，无需真实 Agent / DB）")
    test_sse_parsing()
    test_messages_from_input()
    test_run_simulation()
    test_resume_flow()
    test_post_process()

    print(f"\n{'=' * 58}")
    print(f"结果：通过 {PASSED}，失败 {FAILED}")
    print(f"{'=' * 58}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

