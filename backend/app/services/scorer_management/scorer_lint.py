# -*- coding: utf-8 -*-
"""评分器发布前校验（lint）。

目标：把「跑完实验才发现配错」提前到「点发布就被挡住」，并给前端逐条可读的原因。
规则全部基于能力声明的 input_schema 与模型能力登记表，不写死任何业务字段名。

设计取舍：
  · error 阻止发布；warning 只提示，不拦——否则会逼用户乱填绕过；
  · 能力解析不到时只报 CAPABILITY_NOT_FOUND，不做后续字段校验（避免连环报错）；
  · 不查字段字典、不调用 LLM，纯内存计算，可在保存时高频调用。
"""
from __future__ import annotations

import re
from typing import Any

from ..capability_management import capability_version_service
from ..model_capabilities import get_capability
from ..script_judges import REGISTRY
from .scorer_config import MEDIA_MODALITIES, normalize_capability_config, normalize_scorer_config

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_RUBRIC_HEAD = re.compile(r"#\s*(?:评测裁判判定准绳|判定准绳|Rubrics)", re.IGNORECASE)

_MAX_PER_RULE = 10


def _issue(code: str, message: str, *, field: str | None = None, hint: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"code": code, "message": message}
    if field:
        out["field"] = field
    if hint:
        out["hint"] = hint
    return out


def _resolve_capability(capability_id: str, capability_version: str) -> dict[str, Any] | None:
    """取能力版本；版本号留空时取最新（评分器发布时不强制填版本）。

    DB 不可用或版本不存在统一返回 None，由调用方决定怎么报，不向上抛异常——
    lint 是「给用户看的检查」，不应该变成一个 500。
    """
    if not capability_id:
        return None
    try:
        if capability_version:
            return capability_version_service.get_version(capability_id, capability_version)
        return capability_version_service.latest_version(capability_id)
    except Exception:
        return None


def _rubric_text(template: str) -> str:
    m = _RUBRIC_HEAD.search(template or "")
    return (template[m.end():] if m else "").strip()


def lint_scorer_config(
    config: dict[str, Any] | None,
    *,
    scorer_id: str = "",
    capability_id: str = "",
    capability_version: str = "",
    capability: dict[str, Any] | None = None,
    strict_capability: bool = False,
) -> dict[str, Any]:
    """校验评分器草稿，返回 {ok, errors, warnings, summary}。

    strict_capability=True 用于发布拦截：此时「绑定能力没有已发布版本」算错误
    （发布出去也跑不了）；编辑中的实时检查传 False，只提醒不阻塞配置流程。
    """
    sc = normalize_scorer_config(config)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    cap_id = (capability_id or str(sc.get("referenceCapabilityId") or sc.get("capabilityId") or "")).strip()
    cap_ver = (capability_version or str(sc.get("capabilityVersion") or "")).strip()
    cap_row = capability if capability is not None else _resolve_capability(cap_id, cap_ver)
    resolved_ver = str((cap_row or {}).get("version") or cap_ver)
    cap_cfg = normalize_capability_config((cap_row or {}).get("config") or {})
    schema: list[dict[str, Any]] = cap_cfg.get("input_schema") or []
    by_name = {f["name"]: f for f in schema}
    selected: list[str] = sc["selected_fields"]

    # ---------- 1. 能力绑定 ----------
    if not cap_id:
        warnings.append(_issue(
            "CAPABILITY_MISSING",
            "评分器未绑定评测能力，发布后实验运行器无法解析字段与提示词",
            hint="在「新建维度(绑定能力)」里选择能力底座后再发布",
        ))
    elif cap_row is None:
        issue = _issue(
            "CAPABILITY_NOT_PUBLISHED",
            f"绑定能力 {cap_id}{('@' + cap_ver) if cap_ver else ''} 没有已发布版本",
            field="capabilityId",
            hint="去「能力注册表」发布该能力版本；否则实验运行时无法解析字段与提示词",
        )
        (errors if strict_capability else warnings).append(issue)
    elif not schema:
        errors.append(_issue(
            "INPUT_SCHEMA_EMPTY",
            f"能力 {cap_id}@{resolved_ver} 的 input_schema 为空，无法校验字段",
            field="input_schema",
        ))

    # ---------- 2. 消费字段 ----------
    if not selected:
        errors.append(_issue(
            "NO_FIELDS_SELECTED",
            "没有选择任何消费字段，裁判将拿不到任何依据",
            field="inputFields",
        ))
    unknown = [f for f in selected if by_name and f not in by_name]
    for f in unknown[:_MAX_PER_RULE]:
        errors.append(_issue(
            "FIELD_NOT_IN_CAPABILITY",
            f"字段 {f} 不在能力 {cap_id}@{resolved_ver} 声明的输入中",
            field=f,
            hint=("可选：" + " / ".join(list(by_name))) if by_name else None,
        ))

    fixed_names = {
        str(fi.get("name") or "").strip()
        for fi in (sc.get("fixedInputs") or [])
        if isinstance(fi, dict) and str(fi.get("name") or "").strip()
    }
    for f in sorted(fixed_names):
        if by_name and f not in by_name:
            errors.append(_issue(
                "FIXED_INPUT_UNKNOWN",
                f"固定素材 {f} 不是该能力声明的字段",
                field=f,
            ))
    if by_name:
        for name, f in by_name.items():
            if f.get("required") and name not in selected and name not in fixed_names:
                warnings.append(_issue(
                    "REQUIRED_FIELD_NOT_SELECTED",
                    f"能力标记为必填的字段 {name} 未被评分器消费，判定可能缺少依据",
                    field=name,
                ))
                if len(warnings) >= 30:
                    break

    # ---------- 3. 提示词 ----------
    # 评分器没写模板时，能力可能自带默认模板（如内置 safety-judge），不能误判为空。
    template = sc["user_prompt_template"] or cap_cfg.get("user_prompt_template") or ""
    if sc["implType"] != "script":
        if not template.strip():
            errors.append(_issue(
                "PROMPT_EMPTY",
                "提示词模板为空，LLM 裁判将收到空指令",
                field="promptTemplate",
            ))
        else:
            declared = set(selected) | fixed_names
            unbound = [v for v in dict.fromkeys(_VAR_RE.findall(template)) if v not in declared]
            for v in unbound[:_MAX_PER_RULE]:
                errors.append(_issue(
                    "UNBOUND_VARIABLE",
                    f"模板引用了未消费的变量 {{{{{v}}}}}",
                    field=v,
                    hint="勾选该字段，或从模板里删除这个占位符",
                ))
            unused = [f for f in selected if "{{" + f + "}}" not in template and "{{ " + f + " }}" not in template]
            for f in unused[:_MAX_PER_RULE]:
                warnings.append(_issue(
                    "UNUSED_SELECTED_FIELD",
                    f"字段 {f} 已选择但模板中没有引用，裁判看不到它",
                    field=f,
                ))

    # ---------- 4. 裁判模型 × 模态 ----------
    model = sc["modelName"]
    required_modalities = {
        by_name[f]["modality"]
        for f in selected
        if by_name.get(f) and by_name[f].get("modality") in MEDIA_MODALITIES
    }
    if model:
        cap = get_capability(model)
        supported = set(cap["modalities"])
        missing = sorted(required_modalities - supported)
        if missing:
            errors.append(_issue(
                "MODEL_MODALITY_UNSUPPORTED",
                f"裁判模型 {model} 不支持 {missing} 输入（支持：{sorted(supported)}）",
                field="judgeModel",
                hint="换 doubao-seed-2.1-pro / gemini-2.5-pro，或改用文本派生字段",
            ))
        if not cap["registered"]:
            warnings.append(_issue(
                "MODEL_UNREGISTERED",
                f"模型 {model} 未登记能力，按仅文本保守处理",
                field="judgeModel",
            ))
    elif required_modalities:
        warnings.append(_issue(
            "MODEL_NOT_SET",
            "含图片/视频输入但未指定裁判模型，将使用能力默认模型，可能不支持该模态",
            field="judgeModel",
        ))

    # ---------- 5. 执行方式 ----------
    script_id = sc["scriptId"]
    if sc["implType"] == "script":
        if not script_id:
            errors.append(_issue(
                "SCRIPT_NOT_FOUND",
                "实现方式为脚本但未指定 scriptId",
                field="scriptId",
            ))
        elif script_id not in REGISTRY:
            errors.append(_issue(
                "SCRIPT_NOT_FOUND",
                f"脚本 {script_id} 未注册",
                field="scriptId",
                hint="已注册：" + " / ".join(REGISTRY),
            ))
    elif script_id and script_id not in REGISTRY:
        warnings.append(_issue(
            "SCRIPT_IGNORED",
            f"实现方式是 LLM 裁判，脚本 {script_id} 不会被执行",
            field="scriptId",
        ))

    # ---------- 6. 输出维度 ----------
    # 运行器并不消费 outputs（维度归 judge_dim/评分器名），因此缺输出维度只提示，
    # 不阻断发布——否则会挡住只做「能力级判分」的历史配置。
    if not sc["outputs"]:
        warnings.append(_issue(
            "OUTPUTS_EMPTY",
            "没有绑定输出维度，看板不会按维度聚合这条评分结果",
            field="outputs",
            hint="在维度注册表里把该评分器绑定到一个维度",
        ))

    # ---------- 7. 评分标准质量 ----------
    if template.strip():
        rubric = _rubric_text(template)
        if "5分" in rubric or "5 分" in rubric:
            buckets: dict[str, str] = {}
            for line in rubric.splitlines():
                m = re.match(r"\s*([1-5])\s*分\s*[:：]\s*(.*)", line)
                if m:
                    buckets[m.group(1)] = m.group(2).strip()
            missing_buckets = [str(i) for i in range(1, 6) if not buckets.get(str(i))]
            if missing_buckets:
                warnings.append(_issue(
                    "RUBRIC_INCOMPLETE",
                    f"{'/'.join(missing_buckets)} 分的档位定义为空，1~5 分量表不完整",
                    field="rubric",
                ))
            filled = [v for v in buckets.values() if v]
            if len(filled) != len(set(filled)):
                warnings.append(_issue(
                    "RUBRIC_DUPLICATED",
                    "存在文字完全相同的档位，模型无法区分档位边界",
                    field="rubric",
                ))
        elif rubric and len(rubric) < 20:
            warnings.append(_issue(
                "RUBRIC_TOO_SHORT",
                "判定准绳过短，建议写清通过条件与一个反例",
                field="rubric",
            ))

    return {
        "ok": not errors,
        "scorerId": scorer_id,
        "capabilityId": cap_id,
        "capabilityVersion": resolved_ver,
        "errors": errors,
        "warnings": warnings,
        "summary": {"errors": len(errors), "warnings": len(warnings)},
    }
