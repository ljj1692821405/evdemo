import { PageHeader, Tag, Mono } from '@/components/eval/primitives'
import { ReviewBoard } from '@/components/eval/review-board'
import { RunPicker } from '@/components/eval/run-picker'
import { AgentDataGate } from '@/components/eval/agent-data-gate'
import { runContext, reviewTurnsFromBackend } from '@/lib/runs'
import { API_BASE } from '@/lib/api-client'

export const metadata = { title: '核对看板 · 评测平台' }

export default function ReviewPage(props: { searchParams: Promise<{ run?: string }> }) {
  return (
    <AgentDataGate index={8} title="核对看板">
      <ReviewContent {...props} />
    </AgentDataGate>
  )
}

async function fetchRunFromBackend(runId: string) {
  try {
    const res = await fetch(`${API_BASE}/api/experiments/runs/${encodeURIComponent(runId)}`, {
      headers: { 'x-org-id': 'default' },
      cache: 'no-store',
    })
    if (!res.ok) return null
    const body = await res.json()
    return body.ok ? body.data : null
  } catch {
    return null
  }
}

async function ReviewContent({ searchParams }: { searchParams: Promise<{ run?: string }> }) {
  const { run: runId } = await searchParams

  // 演示数据优先；找不到时回落后端真实 run（核对看板必须能看真实结果）
  const mockCtx = runContext(runId)
  if (mockCtx) {
    const { run, dimKeys } = mockCtx
    return (
      <div>
        <PageHeader
          index={8}
          title="核对看板"
          back="/review"
          actions={<Tag tone="primary">review_schema · 3 选项</Tag>}
        />
        <ReviewBoard key={run.id} dimKeys={dimKeys} />
      </div>
    )
  }

  const runData = runId ? await fetchRunFromBackend(runId) : null
  if (!runData) {
    return (
      <div>
        <PageHeader
          index={8}
          title="核对看板"
          meta={runId ? <span className="text-xs text-warn">未找到 run <Mono>{runId}</Mono>，请从下方列表重新选择</span> : undefined}
        />
        <RunPicker basePath="/review" />
      </div>
    )
  }

  const turns = reviewTurnsFromBackend(runData.detail)
  const dimKeys = Array.from(new Set(turns.flatMap((t) => t.judgments.map((j) => j.dim))))

  return (
    <div>
      <PageHeader
        index={8}
        title="核对看板"
        back="/review"
        meta={
          <span className="flex flex-wrap items-center gap-2">
            <Tag tone={runData.status === 'completed' ? 'pass' : runData.status === 'partial' ? 'warn' : 'fail'}>
              {runData.status}
            </Tag>
            <span className="font-mono text-xs text-muted-foreground">单元 {runData.units}</span>
          </span>
        }
        actions={<Tag tone="primary">review_schema · 3 选项</Tag>}
      />
      <ReviewBoard key={runId} dimKeys={dimKeys} turns={turns} />
    </div>
  )
}
