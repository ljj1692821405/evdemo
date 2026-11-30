# -*- coding: utf-8 -*-
"""评分器 / 能力配置的键名归一化（前后端契约适配层）。

背景：前端草稿用 camelCase（inputFields / promptTemplate / judgeModel），
运行器历史代码读 snake_case（selected_fields / user_prompt_template / modelName）。
两边没有一个适配层，结果是「PM 在 UI 里配的字段、提示词、裁判模型在真实实验里
被静默忽略」——试跑看着正常，跑分却用能力默认值。

本模块是唯一适配入口：
  · 读之前统一过一次，两类键都认，不改库、不改前端；
  · 新写入的配置仍然保留原键，避免影响历史数据与回滚；
  · 模态推导与执行器保持一致（显式 modality 优先，其次从 type 推导）。

只做纯函数，不查库，方便单测。
"""
from __future__ import annotations

from typing import Any

# 会被当成多模态素材送进模型块的模态
MEDIA_MODALITIES = ("image", "video", "audio")


def modality_of(field: dict[str, Any]) -> str:
    """字段模态：显式 modality 优先，其次从 type 推导，其余按 text。

    与 experiment_runner_service._modality_of 完全同口径；两处都保留是因为
    执行器不想依赖管理层的模块，这里也刻意不 import 执行器，避免循环引用。
    """
    mod = str(field.get("modality") or "").strip().lower()
    if mod in ("image", "video", "audio", "text"):
        return mod
    t = str(field.get("type") or "").strip().lower()
    if t in MEDIA_MODALITIES:
        return t
    return "text"


def split_model_id(model_id: str) -> tuple[str, str]:
    """'openai/gpt-5.4' → ('openai', 'gpt-5.4')；裸名 → ('', 原名)。

    模型能力登记表用的是裸名（gpt-5.4 / gemini-2.5-pro），
    而前端选择器里存的是带阵营前缀的写法，查表前必须剥掉前缀。
    """
    mid = str(model_id or "").strip()
    if "/" not in mid:
        return "", mid
    provider, _, rest = mid.partition("/")
    rest = rest.strip()
    return provider.strip(), rest or mid


def normalize_capability_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """能力版本 config 归一化：inputSchema→input_schema 等，并补齐字段 modality。"""
    cfg: dict[str, Any] = dict(config or {})

    raw_schema = cfg.get("input_schema") or cfg.get("inputSchema") or []
    if not isinstance(raw_schema, list):
        raw_schema = []

    normalized: list[dict[str, Any]] = []
    for f in raw_schema:
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or "").strip()
        if not name:
            continue
        nf = dict(f)
        nf["name"] = name
        nf["label"] = str(f.get("label") or name)
        nf["modality"] = modality_of(f)
        nf["type"] = str(f.get("type") or ("text" if nf["modality"] == "text" else nf["modality"]))
        nf["path"] = str(f.get("path") or "")
        nf["required"] = bool(f.get("required"))
        normalized.append(nf)

    cfg["input_schema"] = normalized
    # 保留 camelCase 原值，供 diff / 回放使用
    cfg["inputSchema"] = raw_schema

    cfg["execution_type"] = str(
        cfg.get("execution_type") or cfg.get("executionType") or "llm_judge"
    ).strip().lower()
    cfg["script_id"] = str(cfg.get("script_id") or cfg.get("scriptId") or "")

    cfg["user_prompt_template"] = str(
        cfg.get("user_prompt_template")
        or cfg.get("userPromptTemplate")
        or cfg.get("promptTemplate")
        or ""
    )
    cfg["system_prompt"] = str(cfg.get("system_prompt") or cfg.get("systemPrompt") or "")

    llm = cfg.get("llm_config") or cfg.get("llmConfig") or {}
    cfg["llm_config"] = dict(llm) if isinstance(llm, dict) else {}

    # 能力自带的脚本判定入口（execution_type=script 时使用）
    cfg["script_id"] = cfg["script_id"] or str(cfg.get("scriptId") or "")
    return cfg


def normalize_scorer_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """评分器 config 归一化：selected_fields / user_prompt_template / modelName 等。

    归一后同时保留两套键名：运行器读 snake，前端/历史 diff 读 camel。
    """
    cfg: dict[str, Any] = dict(config or {})

    # ---- 消费字段 ----
    # 先记录「原始 config 里是否声明过字段」，用于区分「没配置」（全选兜底）
    # 与「明确一个都不选」（应当报错）——否则清空勾选后会静默把所有字段塞给模型。
    fields_declared = any(
        k in cfg for k in ("selected_fields", "inputFields", "input_fields", "inputs")
    )
    fields = cfg.get("selected_fields")
    if not fields:
        fields = cfg.get("inputFields") or cfg.get("input_fields") or []
    if not fields and isinstance(cfg.get("inputs"), list):
        # 历史版本用的是 inputs[{name, field, modality}] 结构
        fields = [
            str(i.get("field") or i.get("name") or "")
            for i in cfg.get("inputs") or []
            if isinstance(i, dict)
        ]
    if not isinstance(fields, list):
        fields = []
    cleaned: list[str] = []
    for f in fields:
        name = str(f or "").strip()
        if name and name not in cleaned:
            cleaned.append(name)
    cfg["selected_fields"] = cleaned
    cfg["inputFields"] = list(cleaned)
    cfg["_fields_declared"] = fields_declared

    # ---- 提示词 ----
    template = str(
        cfg.get("user_prompt_template")
        or cfg.get("promptTemplate")
        or cfg.get("prompt_template")
        or ""
    )
    cfg["user_prompt_template"] = template
    cfg["promptTemplate"] = template

    system = str(cfg.get("system_prompt") or cfg.get("systemPrompt") or "")
    # 前端把「判定说明/背景」写在 background；没有显式 system_prompt 时用它。
    if not system:
        system = str(cfg.get("background") or "")
    cfg["system_prompt"] = system

    # ---- 裁判模型 ----
    # 优先用前端写法（可能带阵营前缀），回落到运行器写法；
    # 否则回读历史 config 时会把前缀丢掉，UI 下拉框对不上选项。
    model = str(cfg.get("judgeModel") or cfg.get("modelName") or cfg.get("model") or "")
    _, bare = split_model_id(model)
    cfg["modelName"] = bare
    # 前端读 judgeModel：保留原始写法（可能带前缀），没有则回填裸名
    cfg["judgeModel"] = model or bare

    # ---- 执行方式 / 脚本 ----
    cfg["implType"] = str(cfg.get("implType") or cfg.get("impl_type") or "llm_judge")
    cfg["scriptId"] = str(cfg.get("scriptId") or cfg.get("script_id") or "")

    # ---- 输出维度 ----
    outputs = cfg.get("outputs") or cfg.get("outputFields") or []
    cfg["outputs"] = [str(o) for o in outputs] if isinstance(outputs, list) else []

    # ---- 数值参数 ----
    for camel, snake in (("temperature", "temperature"), ("maxTokens", "max_tokens")):
        if cfg.get(snake) is None and cfg.get(camel) is not None:
            cfg[snake] = cfg.get(camel)

    return cfg
