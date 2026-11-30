# evdemo 项目索引

> 新人（包括 AI）先读这一页，再按需跳转。
> 本目录进 git。`项目介绍/` 在 .gitignore 里，是个人分析草稿，不是标准。

## 一句话

垂类评测平台：**跑数据 → 拉数据 → 评测 → 统计**。当前覆盖 Agent 评测（Skill-Agent C 端），正在接入 AIGC 产线评测（漫剧 B 端）。

## 技术栈

| 层 | 选型 | 入口 |
|---|---|---|
| 前端 | Next.js 16 + React 19 + Tailwind 4 + SWR + shadcn | `app/`、`components/eval/`、`lib/` |
| 后端 | FastAPI + psycopg3 + httpx，Python 3.11 | `backend/app/main.py` |
| 存储 | PostgreSQL（业务表 `eval_*`）、阿里云 OSS（产物） | `backend/init_db.py` |
| 任务 | 自研 Postgres 租约队列（无 Celery） | `backend/app/services/task_execution/` |
| 启停 | `python start.py` / `python stop.py` | 根目录 |

## 文件导航

| 想知道 | 看 |
|---|---|
| 现在做到哪、改过什么、哪些事已拍板 | [项目记忆.md](./项目记忆.md)（含变更日志） |
| 产品要做什么、不做什么 | [docs/PRD.md](./docs/PRD.md) |
| **后续开发怎么做（内核、接入包、表、API、路线）** | [docs/开发架构.md](./docs/开发架构.md) |
| 页面怎么排、组件怎么用 | [docs/UI设计.md](./docs/UI设计.md) |
| **改某个文件会影响哪里** | [docs/模块地图.md](./docs/模块地图.md) |
| 以前踩过什么坑 | [docs/错误台账.md](./docs/错误台账.md) |
| AI 写代码要守什么规矩 | [skills/evdemo-coding/SKILL.md](./skills/evdemo-coding/SKILL.md) |
| 接口字段 | 根目录 `API_CONTRACT.md` |

## 核心概念（统一用词）

| 词 | 含义 | 不要混用成 |
|---|---|---|
| 组织 / 产线 / 业务 | 租户三元组 `org_id / product_line_id / agent_id` | 团队、项目 |
| 仿真 | 调被测 Agent 跑 case，产出事实源 `eval_results` | 实验、测试 |
| 快照 | 把仿真结果固化成只读副本 `eval_snapshots` | 备份 |
| 实验 | 在快照上用一组评分器重打分 | 仿真 |
| 评分器 | 一个可版本化的判分单元（规则 / LLM / VLM / 人工） | 裁判、维度 |
| 维度 | 评测指标定义（名称、阈值、口径） | 评分器 |
| case | 数据集里的一条样本 | 用例、题 |

## 本地运行

```powershell
python start.py          # 起前后端
python stop.py           # 停
npx tsc --noEmit         # 前端类型检查
npm run build            # 前端构建
```

`config.json`（含 cookie / API key / PG 密码 / OSS AK·SK）在 .gitignore 中，**不允许提交、不允许打印到日志**。

## 维护规则

- **每次改动（代码、表、配置、文档）：在 `项目记忆.md` 的「变更日志」最上面登记一条。没登记不算完成。**
- 模块状态变化：更新 `项目记忆.md` 的"当前状态"。
- 每修一个线上/联调 bug：在 `docs/错误台账.md` 加一行。
- 新增文件或改依赖关系：更新 `docs/模块地图.md`。
- 文档和代码冲突时**以代码为准**，并当场修文档。
