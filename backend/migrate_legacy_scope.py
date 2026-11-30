# -*- coding: utf-8 -*-
"""把老 demo（agent_id='ag_skill'）名下的评估资产迁移到 C 端真实业务。

迁移目标：
    agent_id        : ag_skill  ->  ag_skill_agent
    product_line_id : ''        ->  pl_manjv_c

只动 org_id='default' 且 product_line_id='' 的行，
不碰 org_alpha / pl_heyreel 等其他组织的历史数据。

用法：
    python _migrate_scope.py           # dry-run，只打印将要改动的行数
    python _migrate_scope.py --apply   # 真正执行
"""
import sys

from app.services.pg_service import execute, query

OLD_AGENT = "ag_skill"
NEW_AGENT = "ag_skill_agent"
NEW_LINE = "pl_manjv_c"
ORG = "default"

# 只迁移本组织（default）名下、仍挂在废弃 agent 上的老数据。
# 不再限定 product_line_id 为空：pl_heyreel / pl_L1 这些废产线也是同一批孤儿数据。
# org_alpha 等其他组织的记录一律不碰。
WHERE = "org_id = %s AND agent_id = %s"
PARAMS = (ORG, OLD_AGENT)

TABLES = [
    "eval_datasets",
    "eval_cases",
    "eval_flow_configs",
    "eval_tasks",
    "eval_task_items",
    "eval_results",
]

apply = "--apply" in sys.argv
print(f"mode = {'APPLY' if apply else 'DRY-RUN'}")

for table in TABLES:
    rows = query(
        f"SELECT COUNT(1) AS n FROM {table} WHERE {WHERE}",
        params=PARAMS,
        limit=1,
    )
    n = rows[0]["n"] if rows else 0
    print(f"{table:22s} 待迁移 {n} 行", end="")
    if apply and n:
        affected = execute(
            f"UPDATE {table} SET agent_id = %s, product_line_id = %s WHERE {WHERE}",
            params=(NEW_AGENT, NEW_LINE) + PARAMS,
        )
        print(f"  -> 已更新 {affected} 行")
    else:
        print()

print("\n==== 迁移后按 (org, line, agent) 汇总 ====")
for table in TABLES:
    rows = query(
        f"SELECT org_id, product_line_id, agent_id, COUNT(1) AS n FROM {table} "
        f"WHERE agent_id IN (%s, %s) GROUP BY org_id, product_line_id, agent_id "
        f"ORDER BY n DESC",
        params=(OLD_AGENT, NEW_AGENT),
        limit=50,
    )
    print(f"--- {table}")
    for r in rows:
        print("   ", r["org_id"], "|", r["product_line_id"], "|", r["agent_id"], "|", r["n"])
