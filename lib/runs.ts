import { API_BASE } from './api-client'
import { experiments, runStats, runs, scorers, type ReviewTurn, type RunStats, type Verdict } from './mock-data'

export const viewableRuns = runs.filter((r) => r.status === 'completed' || r.status === 'partial')

export function runContext(runId: string | undefined) {
  const run = viewableRuns.find((r) => r.id === runId)
  if (!run) return null
  const exp = experiments.find((e) => e.id === run.experimentId)!
  const scorerDims = Array.from(new Set(exp.scorerIds.flatMap((id) => scorers.find((s) => s.id === id)?.outputs ?? [])))
  const stats: RunStats = runStats[run.id] ?? {
    runId: run.id,
    status: run.status,
    caseRate: [0, 0],
    agreement: { agree: 0, n: 0 },
    pass: 0,
    fail: 0,
    na: 0,
    error: run.errors,
    dims: [],
    failTop: [],
    disagreeTop: [],
    cost: { tokens: '—', calls: 0, fee: run.cost },
  }
  const dimKeys = stats.dims.length ? stats.dims.map((d) => d.key) : scorerDims
  return { run, exp, dimKeys, stats }
}

/** 从后端 run 的 summary / detail 构造 RunStats。用于数据看板渲染真实结果。 */
export function runStatsFromBackend(runId: string, summary: Record<string, any>, detail: any[]): RunStats {
  const passed = summary.passed ?? 0
  const judged = summary.judged ?? 0
  const errors = summary.errors ?? 0
  const passRate: number = summary.passRate ?? (judged > 0 ? passed / judged : 0)

  const dims = Object.entries(summary.dimensions ?? {}).map(([key, rate]) => ({
    key,
    caseRate: [Math.round(Number(rate ?? 0) * judged), judged] as [number, number],
    turnRate: [Math.round(Number(rate ?? 0) * judged), judged] as [number, number],
    participated: judged,
    total: summary.cases ?? judged,
    na: 0,
    naMissingGt: 0,
    error: errors,
    agreement: { agree: 0, n: 0, stale: false },
  }))

  const failTop = (detail ?? [])
    .filter((d: any) => !d.pass)
    .slice(0, 5)
    .map((d: any) => ({ caseId: d.caseId, dim: d.scorerId ?? '安全性', reason: d.reason ?? '' }))

  return {
    runId,
    status: 'completed',
    caseRate: [Math.round(passRate * judged), judged],
    agreement: { agree: 0, n: 0 },
    pass: passed,
    fail: judged - passed,
    na: (summary.cases ?? judged) - judged,
    error: errors,
    dims,
    failTop,
    disagreeTop: [],
    cost: { tokens: '—', calls: judged, fee: summary.llmCost != null ? `$${Number(summary.llmCost).toFixed(4)}` : '—' },
  }
}

/** 后端 detail 的一条记录（(case, 评分器) 粒度）。 */
export type RunDetailRow = {
  caseId?: string
  scorerId?: string
  scorerVersion?: string
  dim?: string
  score?: number | null
  pass?: boolean | null
  reason?: string
  dialogue?: { turn?: number; user?: string; agent?: string; tools?: string[] }[]
}

/**
 * 把后端 run.detail 转成核对看板用的 ReviewTurn[]。
 *
 * detail 的粒度是 (case, 评分器)，看板的粒度是 (case, 轮次)，这里按 case 归并：
 * 一条 case 对应一个 ReviewTurn（原始多轮对话拼进 user/agent，判定按评分器并列）。
 */
export function reviewTurnsFromBackend(detail: RunDetailRow[] | undefined): ReviewTurn[] {
  const rows = Array.isArray(detail) ? detail : []
  const byCase = new Map<string, RunDetailRow[]>()
  for (const row of rows) {
    const caseId = String(row.caseId ?? '未命名样本')
    const bucket = byCase.get(caseId)
    if (bucket) bucket.push(row)
    else byCase.set(caseId, [row])
  }

  const turns: ReviewTurn[] = []
  for (const [caseId, caseRows] of byCase) {
    const dialogue = caseRows.find((r) => Array.isArray(r.dialogue) && r.dialogue.length)?.dialogue ?? []

    const user = dialogue
      .map((t, i) => `【第 ${t.turn ?? i + 1} 轮】\n${t.user ?? ''}`)
      .join('\n\n')
    const agent = dialogue
      .map((t, i) => `【第 ${t.turn ?? i + 1} 轮】\n${t.agent ?? ''}`)
      .join('\n\n')
    const tools = dialogue.flatMap((t) =>
      (t.tools ?? []).map((name) => ({ name, args: '', ok: true })),
    )

    turns.push({
      caseId,
      turnNo: 1,
      totalTurns: 1,
      user: user || '（该样本未保存原始输入）',
      agent: agent || '（该样本未保存模型回复）',
      tools,
      judgments: caseRows.map((r) => ({
        dim: String(r.dim || r.scorerId || '维度'),
        scorerId: String(r.scorerId ?? ''),
        verdict: (r.pass === true ? 'pass' : r.pass === false ? 'fail' : 'na') as Verdict,
        reason: String(r.reason ?? '（裁判未给出理由）'),
      })),
      workspace: { meta: [], before: '', after: '' },
    })
  }

  return turns
}

/** 列表页（选择实验/run）用的一行。 */
export type RunPickerRow = {
  runId: string
  experimentId: string
  experimentName: string
  snapshotId: string
  status: string
  passed: number | null
  judged: number | null
  startedAt: string
  cost: string
}

/**
 * 从后端聚合所有实验的真实 run，供 /dashboard、/review 的首屏列表使用。
 * 后端不可用时返回空数组，调用方回落到 mock 演示 run。
 */
export async function backendRunRows(): Promise<RunPickerRow[]> {
  const headers = { 'x-org-id': 'default' }
  try {
    const expRes = await fetch(`${API_BASE}/api/experiments`, { headers, cache: 'no-store' })
    if (!expRes.ok) return []
    const expBody = await expRes.json()
    const expList: any[] = expBody?.data?.experiments ?? []

    const rows: RunPickerRow[] = []
    for (const exp of expList) {
      const experimentId = String(exp?.experimentId ?? '')
      if (!experimentId) continue
      const runRes = await fetch(
        `${API_BASE}/api/experiments/${encodeURIComponent(experimentId)}/runs`,
        { headers, cache: 'no-store' },
      )
      if (!runRes.ok) continue
      const runBody = await runRes.json()
      const runList: any[] = runBody?.data?.runs ?? []
      for (const r of runList) {
        const s = r?.summary ?? {}
        rows.push({
          runId: String(r?.runId ?? ''),
          experimentId,
          experimentName: String(exp?.name ?? experimentId),
          snapshotId: String(exp?.snapshotId ?? ''),
          status: String(r?.status ?? 'unknown'),
          passed: typeof s.passed === 'number' ? s.passed : null,
          judged: typeof s.judged === 'number' ? s.judged : null,
          startedAt: String(r?.startedAt ?? '').replace('T', ' ').slice(0, 16) || '—',
          cost: String(r?.cost ?? '—'),
        })
      }
    }
    return rows.sort((a, b) => (a.startedAt < b.startedAt ? 1 : -1))
  } catch {
    return []
  }
}

