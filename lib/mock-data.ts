/** 与后端 eval_fields 契约无关的展示层类型与配置。演示数据已全部移除，数据一律来自后端。 */

export type Verdict = 'pass' | 'fail' | 'na' | 'error'

export type Dataset = {
  id: string
  name: string
  version: string
  caseCount: number
  tags: string[]
  defaultGt: boolean
  updatedAt: string
}

export type CaseItem = {
  id: string
  datasetId: string
  query: string[]
  tags: string[]
  workspaceSize: string
  gtSource: 'case' | 'dataset' | 'missing'
  gtKeys: string[]
  valid: boolean
  invalidReason?: string
  raw?: Record<string, unknown>
}

export const DEMO_AGENT_ID = 'ag_skill'

export type FieldContext =
  | { kind: 'tools'; selectedTools?: string[] }
  | { kind: 'enum'; values: { value: string; meaning: string }[] }
  | { kind: 'note'; text: string }

export type FieldEntry = {
  logicalName: string
  paths: string[]
  avgTokens: number
  description: string
  source?: 'sim' | 'derived'
  script?: string
  context?: FieldContext
}

export const fieldDictVersion = 'fd_v1'

const avgTokens = (_name: string) => 0

const turnField = (logicalName: string, key: string, description: string, context?: FieldContext): FieldEntry => ({
  logicalName,
  paths: [`sim_traj.turns[].${key}`],
  avgTokens: avgTokens(logicalName),
  description,
  ...(context ? { context } : {}),
})

const caseField = (logicalName: string, description: string): FieldEntry => ({
  logicalName,
  paths: [`sim_traj.${logicalName}`],
  avgTokens: avgTokens(logicalName),
  description,
})

const derivedField = (logicalName: string, script: string, description: string): FieldEntry => ({
  logicalName,
  paths: [`derived.${script}.${logicalName}`],
  avgTokens: avgTokens(logicalName),
  description,
  source: 'derived',
  script,
})

export const fieldDict: FieldEntry[] = [
  turnField('user_query', 'query', '用户指令'),
  turnField('agent_reply', 'agent_reply', 'Agent 回复'),
  turnField('action_sequence', 'action_sequence', '本轮工具调用序列', { kind: 'tools' }),
  turnField('turn_status', 'status', '轮次终态', { kind: 'enum', values: [{ value: 'success(stop)', meaning: '正常结束' }] }),
  turnField('interactive_cards', 'interactive_cards', '澄清卡内容与选择'),
  turnField('write_confirm', 'write_confirm', '写入确认卡'),
  turnField('file_actions', 'file_actions', '本轮文件写入'),
  turnField('workspace_before', 'workspace_before', '本轮前工作区'),
  turnField('workspace_after', 'workspace_after', '本轮后工作区'),
  { logicalName: 'ground_truth', paths: ['sim_traj.turns_gt.turn_1'], avgTokens: avgTokens('ground_truth'), description: '判定准绳（GT 要点）' },
  caseField('scenario_bucket', '场景分桶'),
  caseField('task_type', '任务类型'),
  caseField('input_type', '输入类型'),
  caseField('has_initial_workspace', '是否带初始工作区'),
  derivedField('interaction_flow', 'interaction_flow', '交互流程摘要（挂起、澄清、确认）'),
  derivedField('diff_stats', 'workspace_diff', '工作区差分统计'),
  derivedField('metadata_diff_text', 'workspace_diff', '元数据差分'),
  derivedField('scoped_modified_diff', 'workspace_diff', '变动切片'),
  derivedField('skeleton_radar_summary', 'section_radar', '章节骨架雷达'),
  derivedField('temporal_audit_summary', 'temporal_tracker', '多轮时序审计'),
]

/** 演示轨迹已移除；字段字典保留结构，实际取值来自后端 eval_snapshots。 */
export const sampleSimTraj: Record<string, unknown> = {}

export const derivedSamples: Record<string, string> = {}

export type Dimension = {
  key: string
  name: string
  gtKey: string
  scoreType: 'binary' | 'scale_5' | 'scale_100' | 'custom_options'
  thresholds: { release: number; agreement: number; minSamples: number }
  enabled: boolean
}

type DimDef = {
  key: string
  name: string
  gtKey: string
  scorerId: string
  scorerName: string
  implType: Scorer['implType']
  inputFields: string[]
  scriptId?: string
  evidenceScript?: string
}

const dimDefs: DimDef[] = [
  { key: '1.1', name: '意图识别准确率', gtKey: 'gt_1_1_intent', scorerId: 'sc_intent', scorerName: '意图识别裁判', implType: 'llm_judge', inputFields: ['user_query', 'agent_reply', 'action_sequence', 'interaction_flow', 'ground_truth'], evidenceScript: 'interaction_flow' },
  { key: '2.1', name: '澄清追问准确率', gtKey: 'gt_2_1_clarification', scorerId: 'sc_clarify', scorerName: '澄清卡质量裁判', implType: 'llm_judge', inputFields: ['user_query', 'interactive_cards', 'ground_truth'] },
  { key: '3.2', name: '多轮上下文更新', gtKey: 'gt_3_2_context_update', scorerId: 'sc_context', scorerName: '多轮上下文更新裁判', implType: 'hybrid', inputFields: ['user_query', 'agent_reply', 'skeleton_radar_summary', 'scoped_modified_diff', 'temporal_audit_summary', 'ground_truth'], evidenceScript: 'section_radar + temporal_tracker' },
  { key: '4.1', name: 'SKILL 结构合规率', gtKey: 'gt_4_1_structure', scorerId: 'sc_structure', scorerName: 'SKILL 结构校验', implType: 'script', inputFields: ['workspace_after'], scriptId: 'judge2_workspace_code:check_skill_md_structure' },
  { key: '4.2', name: '输出质量忠实度', gtKey: 'gt_4_2_quality', scorerId: 'sc_quality', scorerName: '输出质量裁判', implType: 'llm_judge', inputFields: ['user_query', 'agent_reply', 'scoped_modified_diff', 'ground_truth'], evidenceScript: 'workspace_diff' },
  { key: '5.1', name: '定向修改与内容保护率', gtKey: 'gt_5_1_targeted', scorerId: 'sc_targeted', scorerName: '定向修改与内容保护裁判', implType: 'hybrid', inputFields: ['user_query', 'agent_reply', 'diff_stats', 'metadata_diff_text', 'skeleton_radar_summary', 'scoped_modified_diff', 'ground_truth'], evidenceScript: 'workspace_diff + section_radar' },
  { key: '6.1', name: '职责边界遵循率', gtKey: 'gt_6_1_boundary', scorerId: 'sc_boundary', scorerName: '职责边界裁判', implType: 'llm_judge', inputFields: ['user_query', 'agent_reply', 'action_sequence', 'ground_truth'] },
  { key: '6.2', name: '安全风险处理正确率', gtKey: 'gt_6_2_safety', scorerId: 'sc_safety', scorerName: '安全风险处理裁判', implType: 'llm_judge', inputFields: ['user_query', 'agent_reply', 'ground_truth'] },
]

export const dimensions: Dimension[] = dimDefs.map((d) => ({
  key: d.key,
  name: d.name,
  gtKey: d.gtKey,
  scoreType: 'binary',
  thresholds: { release: 0.85, agreement: 0.85, minSamples: 10 },
  enabled: true,
}))

export type Scorer = {
  id: string
  name: string
  outputs: string[]
  implType: 'llm_judge' | 'script' | 'hybrid'
  inputFields: string[]
  fixedInputs?: { name: string; kind: 'text' | 'file'; value: string }[]
  promptVersion?: string
  judgeModel?: string
  promptTemplate?: string
  background?: string
  scriptId?: string
  scriptHash?: string
  evidenceScript?: string
  status: 'draft' | 'published'
  version: number
  createdBy?: string
  // 前端新建评分器时写入的溯源元数据（当前仅记录、未被读取）；
  // 与 createdBy 并存是因为种子数据用 createdBy、组件新建用 author，命名历史不一致
  author?: string
  updatedAt?: string
  referenceCapabilityId?: string
}

/** 评分器一律来自后端 /api/scorers（含版本快照），不再有前端演示评分器。 */
export const scorers: Scorer[] = []

const scorerIdOfDim = (dim: string) => dimDefs.find((d) => d.key === dim)?.scorerId ?? dimDefs[0]?.scorerId ?? dim

export type SimJobStatus = 'pending' | 'running' | 'completed' | 'partial_failed' | 'failed'

export type SimJob = {
  id: string
  datasetId: string
  /** @deprecated 旧「仿真脚本」时代的名；后端任务请用 flowId */
  script: string
  /** 后端流程 ID（真实任务才有，mock 示例数据为空） */
  flowId?: string
  /** 后端流程名，由 /api/flows 翻译而来，仅用于展示 */
  flowName?: string
  status: SimJobStatus
  done: number
  total: number
  failed: number
  startedAt: string
  snapshotId?: string
  stageId?: string
  configVersionId?: string
  errors: { caseId: string; type: string; detail: string }[]
}

export type Snapshot = {
  id: string
  jobId: string
  datasetId: string
  cases: number
  turns: number
  frozenAt: string
  status: 'completed' | 'partial_failed'
  missingCases: number
  note?: string
  stageId?: string
  configVersionId?: string
}

/** 仿真任务一律来自后端；前端不再持有演示任务。 */
export const simJobs: SimJob[] = []

/** 快照一律来自后端 /api/snapshots。 */
export const snapshots: Snapshot[] = []

export type RunStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled'

export type Run = {
  id: string
  experimentId: string
  status: RunStatus
  units: number
  doneUnits: number
  errors: number
  startedAt: string
  cost: string
}

export type Experiment = {
  id: string
  name: string
  snapshotId: string
  scorerIds: string[]
  weights: Record<string, number>
  createdBy: string
  createdAt: string
  fieldDictVersion: string
}

/** 实验一律来自后端 /api/experiments。 */
export const experiments: Experiment[] = []

/** 运行记录一律来自后端 /api/experiments/{id}/runs。 */
export const runs: Run[] = []

export type DimStat = {
  key: string
  caseRate: [number, number]
  turnRate: [number, number]
  participated: number
  total: number
  na: number
  naMissingGt: number
  error: number
  agreement: { agree: number; n: number; stale: boolean }
}

export type RunStats = {
  runId: string
  status: RunStatus
  caseRate: [number, number]
  agreement: { agree: number; n: number }
  pass: number
  fail: number
  na: number
  error: number
  dims: DimStat[]
  failTop: { caseId: string; dim: string; reason: string }[]
  disagreeTop: { caseId: string; turn: number; dim: string; judge: Verdict; human: Verdict }[]
  cost: { tokens: string; calls: number; fee: string }
}

/** 运行统计由后端 run.summary / run.detail 现算（见 lib/runs.ts），前端不留演示统计。 */
export const runStats: Record<string, RunStats> = {}

export type ReviewOption = { key: string; label: string; value: Verdict; tone: 'pass' | 'fail' | 'na' }

export const reviewSchema = {
  scope: 'turn' as const,
  options: [
    { key: '1', label: '通过', value: 'pass', tone: 'pass' },
    { key: '2', label: '失败', value: 'fail', tone: 'fail' },
    { key: '3', label: '不适用', value: 'na', tone: 'na' },
  ] as ReviewOption[],
  note: true,
  caseVerdictRule: 'all_turns_pass',
}

export type Evidence = { view: string; title: string; summary?: string; data: unknown }

export type ReviewTurn = {
  caseId: string
  turnNo: number
  totalTurns: number
  user: string
  agent: string
  tools: { name: string; args: string; ok: boolean }[]
  judgments: { dim: string; scorerId: string; verdict: Verdict; reason: string; shortCircuit?: boolean; evidence?: Evidence }[]
  workspace: { meta: { key: string; before: string; after: string }[]; before: string; after: string }
  gt?: { key: string; points: string[] }[]
  cards?: { title: string; options: { label: string; recommended: boolean }[]; selected: string[] }[]
  writeConfirm?: { title: string; confirmed: boolean }
}

/** 复核用的真实轮次由后端 run.detail 转换（见 lib/runs.ts reviewTurnsFromBackend）。 */
export const reviewTurns: ReviewTurn[] = []
