# UI 设计规范

> 描述现有页面结构与组件约定。新增页面先对照这里，不要另起一套风格。

## 1. 页面清单

| 路由 | 页面 | 主组件 | 用途 |
|---|---|---|---|
| `/` | 首页 | — | 跳转 |
| `/login`、`/auth/feishu/callback` | 登录 | — | 飞书登录 |
| `/dashboard` | 看板 | `app/dashboard/page.tsx` | 维度通过率、趋势 |
| `/lines` | 产线管理 | `lines-view.tsx`、`pipelines-view.tsx` | 产线与业务 |
| `/lines/contract` | 仿真契约 | `simulation-contract-view.tsx` | 输入输出字段约定 |
| `/datasets` | 数据集 | `datasets-view.tsx` | case 管理 |
| `/simulations` | 仿真 | `simulations-view.tsx` | 跑任务、看进度 |
| `/scorers` | 评分器 | `scorers-view.tsx` | 评分器版本 |
| `/experiments` | 实验 | `experiments-view.tsx` | 快照 × 评分器打分 |
| `/review` | 评审 | `review-board.tsx` | 结果复核 |
| `/annotation` | 标注 | `annotation-workspace-view.tsx` | 人工标注 |
| `/capabilities` | 能力注册 | `capabilities-registry-view.tsx` | 能力版本 |
| `/field-dict` | 字段字典 | `field-dict-view.tsx` | 字段路径映射 |
| `/models` | 模型 | `models-view.tsx` | 模型渠道与能力 |
| `/export` | 导出 | `export-view.tsx` | 结果导出 |

所有页面外层包 `app-shell.tsx`（左侧导航 + 顶部业务切换器）。需要业务上下文的页面再包 `agent-data-gate.tsx`。

## 2. 布局约定

- 一级页面**没有返回按钮**；子页面返回按钮回到父路由（见 git 历史 58dda18、8000d50）。
- 页面标题前的序号与左侧导航序号一致。
- 列表页：顶部筛选条 → 表格 → 右侧详情抽屉/对话框。不要做多层嵌套弹窗。
- 详情用 Dialog（如 `case-detail-dialog.tsx`、`scorer-version-detail-dialog.tsx`）。

## 3. 通用组件

| 组件 | 文件 | 用于 |
|---|---|---|
| 基础展示块 | `primitives.tsx` | 标签、比例、进度条等 |
| 实体 ID | `entity-id.tsx` | 显示并复制 ID，统一截断规则 |
| 确认框 | `confirm-dialog.tsx` | 所有删除/覆盖操作必须走它 |
| 证据展示 | `evidence-view.tsx` | 判分证据 |
| 工作区对比 | `workspace-diff.tsx` | Skill 文件前后 diff |
| Prompt 编辑 | `prompt-editor.tsx` | 带字段插槽的模板编辑 |
| UI 原子 | `components/ui/` | shadcn 生成，不手改 |

新需求先在这里找，找不到再新建，新建后补进这张表。

## 4. 视觉约定

- 状态颜色：通过 = pass，警告 = warn，失败 = fail（`primitives.tsx` 的 `tone`），不要直接写颜色值。
- 样式只用 Tailwind 类 + `cn()`（`lib/utils.ts`），不写内联 style、不新增 CSS 文件。
- 图标只用 `lucide-react`。
- 文案用中文；ID、字段名、代码用等宽字体。

## 5. 数据加载

- 远端数据用 SWR，key 必须包含租户三元组，否则切换业务时会串数据。
- 空状态要区分"加载中 / 真的为空 / 加载失败"，不要都显示空表格。
- 写操作后手动 `mutate`，不要依赖轮询。

## 6. 待建页面（下期）

| 页面 | 布局 |
|---|---|
| 人工对照台 | 左原文全文（可搜索高亮）/ 右产物卡片 + 固定选项勾选区 |
| 三层下钻报表 | 总览矩阵（模式 × 桶）→ 桶内评测点明细 → case 逐实体详情 |
| 仲裁队列 | 与标注队列分开入口，各自计数 |
