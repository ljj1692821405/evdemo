# -*- coding: utf-8 -*-
"""脚本判定服务：以确定性规则对结构化产物打分，不经过 LLM。

与 LLM 裁判并列的另一条执行路径。能力的 execution_type='script' 时，
实验运行器把提取到的字段交给这里，由注册表按 script_id 分发到具体校验函数。

每个校验函数签名统一为 fn(fields: dict) -> dict，返回：
    {"score": 1-10, "pass": bool, "reason": str, "details": [ {rule, ok, message} ]}
"""
from __future__ import annotations

import re
from typing import Any, Callable


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def check_skill_md_structure(fields: dict[str, Any]) -> dict[str, Any]:
    """校验 SKILL.md 的结构合规性（Markdown 结构 + 章节完整性）。

    输入字段（任一命中即取为待校验内容）：
        workspace_after / skill_md / content
    取不到内容时返回 na（score 居中、pass=None），并说明原因，不误判为失败。
    """
    content = ""
    for key in ("workspace_after", "skill_md", "content"):
        v = fields.get(key)
        if isinstance(v, dict):  # 工作区可能是 {files:[{path,content}]} 结构
            content = _extract_skill_from_workspace(v)
        else:
            content = _as_text(v)
        if content.strip():
            break

    if not content.strip():
        return {
            "score": 5,
            "pass": None,
            "reason": "快照中没有 SKILL.md 产物（workspace_after 为空），结构校验无法执行，记为不适用。",
            "details": [],
        }

    lines = content.splitlines()
    checks: list[dict[str, Any]] = []

    # 规则 1：至少一个一级标题
    h1 = [ln for ln in lines if re.match(r"^#\s+\S", ln)]
    checks.append({
        "rule": "has_title",
        "ok": len(h1) >= 1,
        "message": f"检测到 {len(h1)} 个一级标题（# 开头）" if h1 else "缺少一级标题（# 开头）",
    })

    # 规则 2：至少 2 个二级章节
    h2 = [ln for ln in lines if re.match(r"^##\s+\S", ln)]
    checks.append({
        "rule": "has_sections",
        "ok": len(h2) >= 2,
        "message": f"检测到 {len(h2)} 个二级章节（## 开头）",
    })

    # 规则 3：没有空标题（# 后面无内容）
    empty_headings = [ln for ln in lines if re.match(r"^#+\s*$", ln)]
    checks.append({
        "rule": "no_empty_heading",
        "ok": len(empty_headings) == 0,
        "message": "无空标题" if not empty_headings else f"存在 {len(empty_headings)} 个空标题",
    })

    # 规则 4：代码围栏成对
    fences = content.count("```")
    checks.append({
        "rule": "balanced_code_fence",
        "ok": fences % 2 == 0,
        "message": "代码围栏成对闭合" if fences % 2 == 0 else f"代码围栏数量为奇数（{fences} 个），存在未闭合代码块",
    })

    # 规则 5：标题层级不跳级（不能从 # 直接跳到 ###）
    levels = [len(m.group(1)) for ln in lines if (m := re.match(r"^(#+)\s+\S", ln))]
    jumped = any(b - a > 1 for a, b in zip(levels, levels[1:]))
    checks.append({
        "rule": "no_level_skip",
        "ok": not jumped,
        "message": "标题层级连续" if not jumped else "标题层级存在跳级（如 # 直接跳到 ###）",
    })

    # 规则 6：无连续空章节（相邻两个标题之间必须有正文）
    empty_section = _has_empty_section(lines)
    checks.append({
        "rule": "no_empty_section",
        "ok": not empty_section,
        "message": "每个章节都有正文" if not empty_section else "存在没有正文的空章节",
    })

    passed = sum(1 for c in checks if c["ok"])
    total = len(checks)
    score = max(1, round(passed / total * 10))
    ok = passed == total
    failed_rules = [c["message"] for c in checks if not c["ok"]]
    reason = (
        f"结构校验通过（{passed}/{total} 条规则）。"
        if ok else
        f"结构校验未通过（{passed}/{total} 条规则）。问题：" + "；".join(failed_rules)
    )
    return {"score": score, "pass": ok, "reason": reason, "details": checks}


def _extract_skill_from_workspace(ws: dict[str, Any]) -> str:
    """从 {files:[{path, content}]} 的工作区结构里取出 SKILL.md 内容。"""
    files = ws.get("files")
    if not isinstance(files, list):
        return _as_text(ws.get("content"))
    for f in files:
        if isinstance(f, dict) and str(f.get("path", "")).lower().endswith("skill.md"):
            return _as_text(f.get("content"))
    # 没有命名为 SKILL.md 的文件就取第一个文件
    for f in files:
        if isinstance(f, dict) and f.get("content"):
            return _as_text(f.get("content"))
    return ""


def _has_empty_section(lines: list[str]) -> bool:
    """判断是否存在真正的空章节。

    只有当某标题到下一个标题之间既无正文、下一个标题又不是它的子级（更深层）时，
    才算空章节。标题后紧跟更深层子标题属于正常的「容器标题」，不算空。
    """
    headings: list[tuple[int, int]] = []  # (行号, 层级)
    for i, ln in enumerate(lines):
        m = re.match(r"^(#+)\s+\S", ln)
        if m:
            headings.append((i, len(m.group(1))))
    for (a, lvl_a), (b, lvl_b) in zip(headings, headings[1:]):
        body = [ln for ln in lines[a + 1:b] if ln.strip()]
        if not body and lvl_b <= lvl_a:  # 无正文，且下一个标题是同级/更高级 → 真空章节
            return True
    # 最后一个标题之后必须有正文
    if headings:
        last_idx = headings[-1][0]
        if not [ln for ln in lines[last_idx + 1:] if ln.strip()]:
            return True
    return False


# script_id → 校验函数。实验运行器按能力 config.script_id 或评分器 config.scriptId 分发。
REGISTRY: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "judge2_workspace_code:check_skill_md_structure": check_skill_md_structure,
    "check_skill_md_structure": check_skill_md_structure,
}


def run_script(script_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """按 script_id 执行对应校验函数；未注册的 script_id 抛错由调用方捕获。"""
    fn = REGISTRY.get(script_id)
    if fn is None:
        raise ValueError(f"未注册的脚本判定：{script_id}；可用：{list(REGISTRY)}")
    return fn(fields)
