'use client'

import { Fragment, useEffect, useState } from 'react'
import Link from 'next/link'
import { ChevronDown, Play, Trash2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { experiments, runs, snapshots as initialSnaps, type SimJobStatus, type Snapshot } from '@/lib/mock-data'
import { useDatasets } from '@/lib/dataset-store'
import { useSimulations, DEFAULT_FLOW_ID } from '@/lib/simulation-store'
import { useStages } from '@/lib/stage-store'
import { useCapabilities } from '@/lib/capability-store'
import { resolveConfig } from '@/lib/capability-data'
import { useScope } from '@/lib/tenant-store'
import { Panel, Mono, Th, Td, Btn, Progress, Tag } from './primitives'
import { EntityId } from './entity-id'

const statusLabel: Record<SimJobStatus, string> = {
  pending: '排队中',
  running: '运行中',
  completed: '已完成',
  partial_failed: '部分失败',
  failed: '失败',
}

const statusDot: Record<SimJobStatus, string> = {
  pending: 'bg-na',
  running: 'bg-primary',
  completed: 'bg-pass',
  partial_failed: 'bg-warn',
  failed: 'bg-fail',
}

const progressTone: Record<SimJobStatus, 'primary' | 'pass' | 'warn' | 'fail'> = {
  pending: 'primary',
  running: 'primary',
  completed: 'pass',
  partial_failed: 'warn',
  failed: 'fail',
}

// 失败率告警阈值：仅用于表格着色，不是后端配置项（流程配置里没有这个字段）
const FAIL_RATE_WARN = 0.2

const datasetName = (name: string | undefined) =>
  name ?? <span className="text-muted-foreground">已删除</span>

const selectCls = 'h-9 rounded-md border border-input bg-card px-2.5 text-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring'

export function SimulationsView() {
  const { datasets, cases } = useDatasets()
  const { agent } = useScope()
  const { freezeConfigVersion, attachSnapshot, findStage, findConfigVersion } = useStages(agent?.id)
  const { assets, currentOf } = useCapabilities()
  const { jobs, submit, remove, flows, flowsLoading, degraded } = useSimulations()
  const [snaps, setSnaps] = useState<Snapshot[]>(initialSnaps)
  const [dsId, setDsId] = useState(datasets[0]?.id ?? '')
  const [flowId, setFlowId] = useState(DEFAULT_FLOW_ID)
  const [openJob, setOpenJob] = useState<string | null>(null)
  const [openSnap, setOpenSnap] = useState<string | null>(null)
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null)
  const [isDeleting, setIsDeleting] = useState(false)

  // 选中流程的真实仿真参数（来自后端 /api/flows，前端只负责展示）
  const selectedFlow = flows.find((f) => f.flow_id === flowId)
  const flowConfig = (flowId: string) => flows.find((f) => f.flow_id === flowId)?.simulation_config ?? {}

  // 流程按租户 scope 过滤，默认流程不一定在列表里（例如 flow_default_sim 属于 line='' 的公共域），
  // 所以选中值必须跟着后端返回的列表走：优先保留当前选择，其次 DEFAULT_FLOW_ID，最后取第一个。
  // 不这么做会出现"下拉有选项但按钮是灰的"——因为 state 指向一个列表里不存在的 flowId。
  useEffect(() => {
    if (flows.length === 0) return
    if (flows.some((f) => f.flow_id === flowId)) return
    const preferred = flows.find((f) => f.flow_id === DEFAULT_FLOW_ID)
    setFlowId(preferred?.flow_id ?? flows[0].flow_id)
  }, [flows, flowId])

  // 任务进度由后端异步执行、useSimulations 轮询刷新，无需前端模拟进度

  // 真实任务跑完后，自动流入一份快照卡片（供后续实验使用）
  useEffect(() => {
    jobs.forEach((j) => {
      // 既支持后端带 snapshotId 的情况，也支持 completed 的真实任务自动生成 snap_<id>
      const snapId = j.snapshotId || (j.status === 'completed' ? `snap_${j.id.replace('task_', '')}` : null)
      if (snapId && !snaps.some((s) => s.id === snapId)) {
        setSnaps((s) => [
          {
            id: snapId,
            jobId: j.id,
            datasetId: j.datasetId || dsId,
            cases: j.total - j.failed,
            turns: Math.round((j.total - j.failed) * 1.5) || 1,
            frozenAt: j.startedAt || '刚刚',
            status: j.failed ? 'partial_failed' : 'completed',
            missingCases: j.failed,
            stageId: j.stageId,
            configVersionId: j.configVersionId,
          },
          ...s,
        ])
        if (j.configVersionId) attachSnapshot(j.configVersionId, snapId)
      }
    })
  }, [jobs, snaps, dsId, attachSnapshot])

  const start = async () => {
    const ds = datasets.find((d) => d.id === dsId) ?? datasets[0]
    if (!ds) return

    // 仿真前在当前阶段内自动冻结配置版本（配置未变则复用）—— 前端特有逻辑，保留
    if (agent) {
      const cfg = currentOf(agent.id)
      const items = cfg ? resolveConfig(cfg, assets) : []
      const target = agent.models.find((m) => m.role === 'target')?.model ?? '—'
      freezeConfigVersion({
        agentId: agent.id,
        configVersion: `${agent.code}@${cfg?.version ?? 'v1.0'}`,
        frozenAt: '刚刚',
        targetModel: target,
        backgroundVersion: agent.backgroundVersion ?? 0,
        skillVersionRefs: items
          .filter((i) => i.asset.kind === 'skill')
          .map((i) => ({ code: i.asset.code, name: i.asset.name, version: i.ver.version })),
        toolVersionRefs: items
          .filter((i) => i.asset.kind === 'tool')
          .map((i) => ({ code: i.asset.code, name: i.asset.name, version: i.ver.version })),
      })
    }

    // 把数据集里的 case 转成后端 input_data。
    //
    // initial_workspace 必须带上：Agent 只有在判断"我在改用户既有文件"时才会弹
    // 写入确认卡（emitSkillFile 挂起）；不带就会直接写入，5.1 定向修改 / 5.2 非目标
    // 保持这两个维度就失去了判定依据（write_confirm / pending_writes 全空）。
    // turns_gt / activated_dimensions 供裁判与维度归因使用，同样不能丢。
    const inputData = cases
      .filter((c) => c.datasetId === ds.id)
      .map((c) => ({
        case_id: c.id,
        user_query: c.query[0] ?? '',
        messages: c.query,
        initial_workspace: (c.raw?.initial_workspace as Record<string, unknown> | undefined) ?? null,
        turns_gt: c.raw?.turns_gt ?? null,
        activated_dimensions: (c.raw?.activated_dimensions as string[] | undefined) ?? [],
        tags: (c.raw?.tags as string[] | undefined) ?? [],
      }))
    if (inputData.length === 0) return

    // 真实提交到后端 POST /api/tasks；成功后 useSimulations 会轮询刷新进度
    await submit(inputData, flowId)
  }

  return (
    <div className="flex flex-col gap-6 p-6">
      <form
        className="flex flex-wrap items-end gap-3 rounded-lg border bg-card p-4"
        onSubmit={(e) => {
          e.preventDefault()
          start()
        }}
      >
        <label className="flex min-w-52 flex-col gap-1.5 text-sm font-medium">
          数据集
          <select value={dsId} onChange={(e) => setDsId(e.target.value)} className={cn(selectCls, 'font-normal')}>
            {datasets.map((d) => <option key={d.id} value={d.id}>{d.name}（{d.caseCount} case）</option>)}
          </select>
        </label>
        <label className="flex min-w-60 flex-col gap-1.5 text-sm font-medium">
          评测流程
          <select
            value={flowId}
            onChange={(e) => setFlowId(e.target.value)}
            disabled={flowsLoading || flows.length === 0}
            className={cn(selectCls, 'font-normal')}
          >
            {flows.length === 0 ? (
              <option value={flowId}>{flowsLoading ? '加载流程中…' : '当前租户下无流程'}</option>
            ) : (
              flows.map((f) => (
                <option key={f.flow_id} value={f.flow_id}>
                  {f.name}（{f.flow_id}）
                </option>
              ))
            )}
          </select>
        </label>
        <Btn
          variant="primary"
          type="submit"
          disabled={datasets.length === 0 || flows.length === 0}
          className="ml-auto h-9 px-4"
        >
          <Play className="size-4" aria-hidden="true" />开始仿真
        </Btn>
        {flows.length === 0 ? (
          <p className="w-full text-xs text-warn">
            后端没有返回任何流程，无法提交。请确认后端已启动，且当前租户（org / 产线 / Agent）下存在流程配置。
          </p>
        ) : null}
        {selectedFlow ? (
          <p className="w-full text-xs text-muted-foreground">
            {/* 只展示后端真正消费的字段：直连模式下 api_url / headers 已废弃 */}
            超时 <Mono className="text-xs">{String(flowConfig(flowId).timeout ?? '默认')}s</Mono>
            {' · '}重试 <Mono className="text-xs">{String(flowConfig(flowId).retries ?? 0)}</Mono>
            {' · '}最大轮数 <Mono className="text-xs">{String(flowConfig(flowId).max_turns ?? '默认')}</Mono>
            {' · '}挂起策略 <Mono className="text-xs">{String(flowConfig(flowId).resume_policy ?? 'auto')}</Mono>
            {' · '}Agent 地址由后端配置决定
          </p>
        ) : null}
      </form>

      {degraded ? (
        <div className="flex items-center gap-2 rounded-lg border border-warn/40 bg-warn/10 px-4 py-2.5 text-sm">
          <Tag tone="warn">示例数据</Tag>
          <span className="text-muted-foreground">
            后端 <Mono className="text-xs">/api/tasks</Mono> 不可用，下表是本地 mock 示例，不是真实仿真任务。
          </span>
        </div>
      ) : null}

      <Panel title="仿真任务" bodyClassName="overflow-x-auto p-0">
        <table className="w-full text-sm">
          <thead className="border-b bg-muted/40">
            <tr>
              <Th className="text-xs">任务</Th>
              <Th className="text-xs">数据集</Th>
              <Th className="text-xs">阶段</Th>
              <Th className="text-xs">状态</Th>
              <Th className="text-xs">进度</Th>
              <Th className="text-right text-xs">失败率</Th>
              <Th className="text-xs">快照</Th>
              <Th className="text-xs">开始时间</Th>
              <Th className="w-20 text-right"><span className="sr-only">操作</span></Th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {jobs.map((j) => {
              const ds = datasets.find((d) => d.id === j.datasetId)
              const rate = j.total ? j.failed / j.total : 0
              const open = openJob === j.id
              return (
                <Fragment key={j.id}>
                  <tr onClick={() => setOpenJob(open ? null : j.id)} className={cn('cursor-pointer', open ? 'bg-accent/40' : 'hover:bg-muted/40')}>
                    <Td><EntityId id={j.id} prefix="任务" className="text-sm" /></Td>
                    <Td>
                      {j.datasetId ? datasetName(ds?.name) : <span className="text-muted-foreground">不适用</span>}
                    </Td>
                    <Td>
                      {j.stageId ? (
                        <div className="flex flex-col items-start gap-0.5">
                          <Tag tone="primary">{findStage(j.stageId)?.name ?? j.stageId}</Tag>
                          {j.configVersionId ? (
                            <Mono className="text-[10px] text-muted-foreground">{findConfigVersion(j.configVersionId)?.configVersion}</Mono>
                          ) : null}
                        </div>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </Td>
                    <Td>
                      <span className="flex items-center gap-2 whitespace-nowrap">
                        <span className={cn('size-2 rounded-full', statusDot[j.status], j.status === 'running' && 'animate-pulse')} aria-hidden="true" />
                        {statusLabel[j.status]}
                      </span>
                    </Td>
                    <Td>
                      <div className="flex items-center gap-3">
                        <Progress value={j.done / j.total} tone={progressTone[j.status]} className="w-28" />
                        <Mono className="whitespace-nowrap text-sm">{j.done}/{j.total}</Mono>
                      </div>
                    </Td>
                    <Td className="text-right">
                      <Mono className={cn('text-sm', rate >= FAIL_RATE_WARN ? 'font-semibold text-fail' : rate > 0 ? 'text-warn' : 'text-muted-foreground')}>{(rate * 100).toFixed(1)}%</Mono>
                    </Td>
                    <Td>
                      {j.snapshotId ? (
                        <EntityId id={j.snapshotId} prefix="快照" className="text-sm" />
                      ) : j.status === 'completed' ? (
                        <EntityId id={`snap_${j.id.replace('task_', '')}`} prefix="快照" className="text-sm" />
                      ) : (
                        <span className="text-muted-foreground">{j.status === 'failed' ? '未生成' : '不适用'}</span>
                      )}
                    </Td>
                    <Td className="whitespace-nowrap text-muted-foreground">{j.startedAt}</Td>
                    <Td className="text-right">
                      <div className="flex items-center justify-end gap-1">
                        <button
                          type="button"
                          aria-label={`${j.id} 删除`}
                          onClick={(e) => {
                            e.stopPropagation()
                            setDeletingJobId(j.id)
                          }}
                          className="flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-fail/10 hover:text-fail"
                        >
                          <Trash2 className="size-4" aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          aria-expanded={open}
                          aria-label={`${j.id} 详情`}
                          onClick={(e) => {
                            e.stopPropagation()
                            setOpenJob(open ? null : j.id)
                          }}
                          className="flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
                        >
                          <ChevronDown className={cn('size-4 transition-transform', open && 'rotate-180')} aria-hidden="true" />
                        </button>
                      </div>
                    </Td>
                  </tr>
                  {open ? (
                    <tr className="bg-muted/20">
                      <td colSpan={9} className="px-4 py-4">
                        <div className="grid gap-6 lg:grid-cols-[240px_minmax(0,1fr)]">
                          <dl className="flex flex-col gap-2 text-sm">
                            <div className="flex flex-col gap-0.5">
                              <dt className="text-xs text-muted-foreground">流程</dt>
                              <dd>
                                <Mono className="break-all text-sm">{j.flowName ?? j.flowId ?? j.script}</Mono>
                                {j.flowId && j.flowName ? (
                                  <Mono className="mt-0.5 block break-all text-[10px] text-muted-foreground">{j.flowId}</Mono>
                                ) : null}
                              </dd>
                            </div>
                            {(() => {
                              // 运行参数取自该任务所用流程的 simulation_config（后端数据），不是前端常量。
                              // 只列 simulation_service 真正读的键：timeout / max_turns / resume_policy / max_resume，
                              // 以及执行器的 retries。api_url、headers 是 bff 时代的遗留字段，直连模式已不消费。
                              const cfg = flowConfig(j.flowId ?? '')
                              return (
                                <>
                                  <div className="flex items-center justify-between gap-2">
                                    <dt className="text-muted-foreground">超时</dt>
                                    <dd><Mono className="text-sm">{cfg.timeout ? `${cfg.timeout}s` : '默认'}</Mono></dd>
                                  </div>
                                  <div className="flex items-center justify-between gap-2">
                                    <dt className="text-muted-foreground">重试</dt>
                                    <dd><Mono className="text-sm">{String(cfg.retries ?? 0)}</Mono></dd>
                                  </div>
                                  <div className="flex items-center justify-between gap-2">
                                    <dt className="text-muted-foreground">最大轮数</dt>
                                    <dd><Mono className="text-sm">{String(cfg.max_turns ?? '默认')}</Mono></dd>
                                  </div>
                                  <div className="flex items-center justify-between gap-2">
                                    <dt className="text-muted-foreground">挂起策略</dt>
                                    <dd><Mono className="text-sm">{String(cfg.resume_policy ?? 'auto')}</Mono></dd>
                                  </div>
                                  <div className="flex items-center justify-between gap-2">
                                    <dt className="text-muted-foreground">最大自动作答</dt>
                                    <dd><Mono className="text-sm">{String(cfg.max_resume ?? '默认')}</Mono></dd>
                                  </div>
                                </>
                              )
                            })()}
                            <div className="flex items-center justify-between gap-2">
                              <dt className="text-muted-foreground">失败率</dt>
                              <dd><Mono className="text-sm">{(rate * 100).toFixed(1)}%</Mono></dd>
                            </div>
                          </dl>
                          {j.errors.length ? (
                            <table className="w-full self-start rounded-md border bg-card text-sm">
                              <thead className="border-b">
                                <tr><Th className="text-xs">Case</Th><Th className="text-xs">错误类型</Th><Th className="text-xs">详情</Th></tr>
                              </thead>
                              <tbody className="divide-y">
                                {j.errors.map((e) => (
                                  <tr key={e.caseId}>
                                    <Td><Mono className="text-sm">{e.caseId}</Mono></Td>
                                    <Td><Mono className={cn('text-sm', e.type === 'invalid_schema' ? 'text-fail' : 'text-warn')}>{e.type}</Mono></Td>
                                    <Td>{e.detail}</Td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          ) : (
                            <p className="self-center text-sm text-muted-foreground">无错误</p>
                          )}
                        </div>
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </Panel>

      <Panel title="快照" bodyClassName="overflow-x-auto p-0">
        <table className="w-full text-sm">
          <thead className="border-b bg-muted/40">
            <tr>
              <Th className="text-xs">快照</Th>
              <Th className="text-xs">数据集</Th>
              <Th className="text-xs">阶段</Th>
              <Th className="text-right text-xs">Case</Th>
              <Th className="text-right text-xs">Turn</Th>
              <Th className="text-xs">冻结时间</Th>
              <Th className="text-right text-xs">实验</Th>
              <Th className="text-right text-xs">执行</Th>
              <Th className="w-28"><span className="sr-only">操作</span></Th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {snaps.map((s) => {
              const ds = datasets.find((d) => d.id === s.datasetId)
              const refs = experiments.filter((e) => e.snapshotId === s.id)
              const runCount = runs.filter((r) => refs.some((e) => e.id === r.experimentId)).length
              const open = openSnap === s.id
              return (
                <Fragment key={s.id}>
                  <tr className={cn(open && 'bg-accent/40')}>
                    <Td><EntityId id={s.id} prefix="快照" className="text-sm" /></Td>
                    <Td>{datasetName(ds?.name)}</Td>
                    <Td>
                      {s.stageId ? (
                        <div className="flex flex-col items-start gap-0.5">
                          <Tag tone="primary">{findStage(s.stageId)?.name ?? s.stageId}</Tag>
                          {s.configVersionId ? (
                            <Mono className="text-[10px] text-muted-foreground">{findConfigVersion(s.configVersionId)?.configVersion}</Mono>
                          ) : null}
                        </div>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </Td>
                    <Td className="text-right">
                      <Mono className="text-sm">{s.cases}</Mono>
                      {s.missingCases ? <span className="ml-2 whitespace-nowrap text-warn">缺 <span className="font-mono">{s.missingCases}</span></span> : null}
                    </Td>
                    <Td className="text-right"><Mono className="text-sm">{s.turns}</Mono></Td>
                    <Td className="whitespace-nowrap text-muted-foreground">{s.frozenAt}</Td>
                    <Td className="text-right">
                      {refs.length ? (
                        <button
                          type="button"
                          onClick={() => setOpenSnap(open ? null : s.id)}
                          aria-expanded={open}
                          aria-label={`${s.id} 的 ${refs.length} 个实验`}
                          className="inline-flex h-7 items-center gap-1 rounded-md px-2 font-mono text-sm text-primary hover:bg-accent"
                        >
                          {refs.length}
                          <ChevronDown className={cn('size-3.5 transition-transform', open && 'rotate-180')} aria-hidden="true" />
                        </button>
                      ) : (
                        <Mono className="pr-2 text-sm text-muted-foreground">0</Mono>
                      )}
                    </Td>
                    <Td className="text-right"><Mono className="text-sm">{runCount}</Mono></Td>
                    <Td className="text-right">
                      <Link
                        href={`/experiments?snapshot=${s.id}`}
                        className="inline-flex h-8 items-center whitespace-nowrap rounded-md border border-input bg-card px-3 text-sm font-medium hover:bg-muted"
                      >
                        建实验
                      </Link>
                    </Td>
                  </tr>
                  {open && refs.length ? (
                    <tr className="bg-muted/20">
                      <td colSpan={9} className="px-4 py-3">
                        <ul className="flex flex-col divide-y rounded-md border bg-card text-sm">
                          {refs.map((e) => {
                            const last = runs.filter((r) => r.experimentId === e.id)[0]
                            return (
                              <li key={e.id} className="flex items-center gap-4 px-3 py-2">
                                <Link href={`/experiments?id=${e.id}`} className="min-w-0 flex-1 truncate text-primary hover:underline">{e.name}</Link>
                                <span className="text-muted-foreground">{e.createdBy}</span>
                                <span className="w-28 whitespace-nowrap text-right text-muted-foreground">{last?.startedAt ?? '未执行'}</span>
                              </li>
                            )
                          })}
                        </ul>
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </Panel>

      {/* 二级确认删除弹窗 */}
      {deletingJobId ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-background/80 backdrop-blur-sm">
          <div className="w-full max-w-md rounded-lg border bg-card p-6 shadow-lg">
            <h3 className="text-lg font-semibold text-foreground">确认删除仿真任务？</h3>
            <p className="mt-2 text-sm text-muted-foreground">
              即将删除仿真任务 <Mono className="font-semibold text-foreground">{deletingJobId}</Mono>。
              此操作将级联清理该任务的执行明细与落库评测结果，操作不可撤销。
            </p>
            <div className="mt-6 flex justify-end gap-3">
              <Btn
                variant="outline"
                disabled={isDeleting}
                onClick={() => setDeletingJobId(null)}
              >
                取消
              </Btn>
              <Btn
                variant="danger"
                disabled={isDeleting}
                onClick={async () => {
                  try {
                    setIsDeleting(true)
                    await remove(deletingJobId)
                    setDeletingJobId(null)
                  } catch (err) {
                    alert(`删除失败: ${err instanceof Error ? err.message : String(err)}`)
                  } finally {
                    setIsDeleting(false)
                  }
                }}
              >
                {isDeleting ? '正在删除…' : '确认彻底删除'}
              </Btn>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}
