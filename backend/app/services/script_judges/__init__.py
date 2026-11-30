# -*- coding: utf-8 -*-
"""脚本判定服务包：确定性规则打分（与 LLM 裁判并列的另一条执行路径）。"""
from .skill_structure import REGISTRY, run_script

__all__ = ["REGISTRY", "run_script"]
