import type { Scorer, Verdict } from './mock-data'

export type TrialUnit = {
  key: string
  caseId: string
  turn: number
  turns: number
  query: string
  tags: string[]
  gtKeys: string[]
}

/** 试跑样本一律来自后端快照；前端不再持有演示轨迹。 */
export function trialUnits(_snapshotId: string): TrialUnit[] {
  return []
}

export function fieldValues(u: TrialUnit): Record<string, string | null> {
  return { user_query: u.query }
}

export type DimResult = {
  key: string
  verdict: Verdict
  gt: Verdict | null
  evidence: { field: string; quote: string }[]
  reason: string
}

export type TrialResult = {
  id: string
  unitKey: string
  model: string
  at: string
  latencyMs: number
  tokensIn: number
  tokensOut: number
  cost: number
  checks: { label: string; ok: boolean }[]
  dims: DimResult[]
  unbound: string[]
  raw: unknown
}

export function runTrial(scorer: Scorer, u: TrialUnit, template: string, refs: string[], model: string, seq: number): TrialResult {
  const values = fieldValues(u)
  const unbound = refs.filter((r) => !scorer.inputFields.includes(r))
  const tokensIn = Math.round(scorer.inputFields.reduce((s, f) => s + (values[f]?.length ?? 0), 0) * 1.4 + template.length * 0.8)

  const dims: DimResult[] = scorer.outputs.map((key) => ({
    key,
    verdict: (unbound.length ? 'error' : 'na') as Verdict,
    gt: null,
    evidence: [],
    reason: unbound.length ? `变量未绑定：${unbound.join(', ')}` : '前端试跑已停用，请通过实验执行获取真实判定',
  }))

  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return {
    id: `tr_${seq}`,
    unitKey: u.key,
    model,
    at: `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`,
    latencyMs: 0,
    tokensIn: unbound.length ? 0 : tokensIn,
    tokensOut: 0,
    cost: 0,
    checks: [
      { label: 'AST', ok: true },
      { label: 'import', ok: true },
      { label: '变量绑定', ok: unbound.length === 0 },
      { label: 'output_schema', ok: unbound.length === 0 },
    ],
    dims,
    unbound,
    raw: unbound.length
      ? { error: 'unbound_variable', vars: unbound }
      : { source: '05_eval_results 回放', ...Object.fromEntries(dims.map((d) => [d.key, { verdict: d.verdict, reason: d.reason }])) },
  }
}
