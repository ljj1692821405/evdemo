import Link from 'next/link'
import { ChevronRight } from 'lucide-react'
import { experiments, runStats } from '@/lib/mock-data'
import { backendRunRows, viewableRuns, type RunPickerRow } from '@/lib/runs'
import { Panel, Tag, Mono, Th, Td } from './primitives'
import { EntityId } from './entity-id'

/** mock 演示 run 也转成同一行形状，后端不可用时保持原演示效果。 */
function mockRows(): RunPickerRow[] {
  return viewableRuns.map((r) => {
    const exp = experiments.find((e) => e.id === r.experimentId)
    const st = runStats[r.id]
    return {
      runId: r.id,
      experimentId: r.experimentId,
      experimentName: exp?.name ?? r.experimentId,
      snapshotId: exp?.snapshotId ?? '—',
      status: r.status,
      passed: st ? st.pass : null,
      judged: st ? st.pass + st.fail : null,
      startedAt: r.startedAt,
      cost: r.cost,
    }
  })
}

export async function RunPicker({ basePath }: { basePath: string }) {
  // 首屏必须能看到刚跑完的实验：优先拉后端真实 run，拉不到再退回演示数据。
  const remote = await backendRunRows()
  const rows = remote.length > 0 ? remote : mockRows()

  if (rows.length === 0) {
    return (
      <div className="p-6">
        <Panel title="选择实验" bodyClassName="p-0">
          <p className="p-8 text-center text-sm text-muted-foreground">暂无运行记录，先去「实验」页创建快照并执行一次评测</p>
        </Panel>
      </div>
    )
  }

  return (
    <div className="p-6">
      <Panel title="选择实验" bodyClassName="p-0">
        <table className="w-full text-sm">
          <thead className="border-b bg-muted/40">
            <tr><Th>实验</Th><Th>状态</Th><Th>检查点</Th><Th>开始</Th><Th>费用</Th><Th /></tr>
          </thead>
          <tbody className="divide-y">
            {rows.map((r) => {
              const href = `${basePath}?run=${r.runId}`
              const tone = r.status === 'completed' ? 'pass' : r.status === 'partial' ? 'warn' : r.status === 'failed' ? 'fail' : 'primary'
              return (
                <tr key={r.runId} className="group relative hover:bg-muted/40">
                  <Td>
                    <Link href={href} className="font-medium after:absolute after:inset-0">{r.experimentName}</Link>
                    <div className="mt-0.5 flex items-center gap-2">
                      <EntityId id={r.runId} prefix="run" />
                      <EntityId id={r.snapshotId} prefix="快照" />
                    </div>
                  </Td>
                  <Td><Tag tone={tone}>{r.status}</Tag></Td>
                  <Td>
                    {r.passed !== null && r.judged !== null ? (
                      <Mono className={r.passed < r.judged ? 'font-semibold text-fail' : 'text-pass'}>{r.passed}/{r.judged}</Mono>
                    ) : (
                      <Mono className="text-muted-foreground">—</Mono>
                    )}
                  </Td>
                  <Td><Mono className="text-muted-foreground">{r.startedAt}</Mono></Td>
                  <Td><Mono>{r.cost}</Mono></Td>
                  <Td className="text-right">
                    <ChevronRight className="ml-auto size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary" aria-hidden="true" />
                  </Td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </Panel>
    </div>
  )
}
