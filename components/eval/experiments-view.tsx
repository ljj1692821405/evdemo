'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Play, Plus, Snowflake, Lock, BarChart3, Boxes, Activity, CheckCircle2, AlertTriangle, X, RotateCcw } from 'lucide-react'
import { useScope } from '@/lib/tenant-store'
import { useCapabilities } from '@/lib/capability-store'
import { resolveConfig, snapshotForExp, toFrozen, type FrozenSnapshot } from '@/lib/capability-data'
import { FrozenSnapshotCard } from './capability-snapshot'
import { cn } from '@/lib/utils'
import { useFieldDict } from '@/lib/field-dict-store'
import { useDatasets } from '@/lib/dataset-store'
import { useStages } from '@/lib/stage-store'
import { experiments as initialExps, runs as initialRuns, scorers, snapshots, dimensions, type Experiment, type Run, type RunStatus } from '@/lib/mock-data'
import { Panel, Tag, Mono, Th, Td, Btn, Progress } from './primitives'
import { EntityId } from './entity-id'
import { cancelExperimentRun, createExperimentRun, rerunExperiment } from '@/lib/api-client'

const runTone: Record<RunStatus, 'neutral' | 'primary' | 'pass' | 'warn' | 'fail'> = {
  queued: 'neutral',
  running: 'primary',
  completed: 'pass',
  partial: 'warn',
  failed: 'fail',
  cancelled: 'warn',
}

type RunnerStep = {
  id: string
  title: string
  status: 'pending' | 'running' | 'done' | 'error'
  detail?: string
}

const uniqueName = (base: string, existing: string[]) => {
  const name = base.trim() || '未命名实验'
  if (!existing.includes(name)) return name
  let n = 2
  while (existing.includes(`${name} #${n}`)) n += 1
  return `${name} #${n}`
}

export function ExperimentsView({ initialId, newFromSnapshot }: { initialId?: string; newFromSnapshot?: string }) {
  const { version: fieldDictVersion } = useFieldDict()
  const { agent } = useScope()
  const caps = useCapabilities()
  const { datasets } = useDatasets()
  const { findStage, findConfigVersion } = useStages()
  const [createdSnaps, setCreatedSnaps] = useState<Record<string, FrozenSnapshot>>({})
  const [remoteScorers, setRemoteScorers] = useState<
    { id: string; name: string; version: number; outputs: string[] }[]
  >([])
  const [remoteSnapshots, setRemoteSnapshots] = useState<
    { id: string; itemsCount: number; frozenAt: string }[]
  >([])
  const [exps, setExps] = useState<Experiment[]>(initialExps)
  const [runList, setRunList] = useState<Run[]>(initialRuns)
  const [sel, setSel] = useState(initialId && initialExps.some((e) => e.id === initialId) ? initialId : initialExps[0]?.id ?? '')
  const [creating, setCreating] = useState(Boolean(newFromSnapshot))
  const [persistMsg, setPersistMsg] = useState<string | null>(null)
  const [draft, setDraft] = useState({ name: '', snapshotId: newFromSnapshot ?? snapshots[0]?.id ?? '', scorerIds: (scorers[0]?.id ? [scorers[0].id] : []) as string[] })

  // Runner 实时调度抽屉状态
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [runnerSteps, setRunnerSteps] = useState<RunnerStep[]>([])

  // 评分器选项：优先用后端已发布的真实评分器（mock 的 sc_* 后端不存在，
  // 选了会在创建实验时被 resolve_refs 拒绝）；后端不可用时退回 mock 保持演示。
  const scorerOptions = remoteScorers.length > 0
    ? remoteScorers
    : scorers
        .filter((s) => s.status === 'published')
        .map((s) => ({ id: s.id, name: s.name, version: s.version ?? 1, outputs: s.outputs }))

  // sel 可能指向已被远端列表替换掉的 mock id：兜底取第一个，避免详情区拿到 undefined
  const exp = exps.find((e) => e.id === sel) ?? exps[0]
  const expRuns = runList.filter((r) => r.experimentId === exp?.id)
  const busy = runList.some((r) => r.status === 'running' || r.status === 'queued')

  const snapshotLabel = (snapshotId: string) => {
    const snap = snapshots.find((s) => s.id === snapshotId)
    const ds = snap ? datasets.find((d) => d.id === snap.datasetId) : undefined
    return ds?.name ?? snapshotId
  }

  const draftName = draft.name.trim()
  const nameTaken = draftName !== '' && exps.some((e) => e.name === draftName)
  const nextName = nameTaken ? uniqueName(draftName, exps.map((e) => e.name)) : draftName

  useEffect(() => {
    if (!busy) return
    const timer = setInterval(() => {
      setRunList((l) =>
        l.map((r) => {
          if (r.status === 'queued') return { ...r, status: 'running' }
          if (r.status !== 'running') return r
          const doneUnits = Math.min(r.units, r.doneUnits + Math.max(1, Math.ceil(r.units / 6)))
          const isDone = doneUnits >= r.units
          return isDone
            ? { ...r, doneUnits: r.units, status: 'completed', cost: `¥${(r.units * 0.035).toFixed(2)}` }
            : { ...r, doneUnits }
        }),
      )
    }, 700)
    return () => clearInterval(timer)
  }, [busy])

  // 幂等键：按钮双击 / 网络抖动重试都复用同一个 run。
  // 用 crypto.randomUUID 兜底 Date.now+random，老浏览器也能跑。
  const makeNonce = () =>
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `n_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`

  // 前端活跃 run：有 queued/running 的那条。按钮状态/取消按钮都盯它。
  const activeRun = runList.find(
    (r) => r.experimentId === exp?.id && (r.status === 'queued' || r.status === 'running'),
  )

  const execute = async () => {
    if (!exp) return
    try {
      const snap = snapshots.find((s) => s.id === exp.snapshotId)
      const dimCount = exp.scorerIds.reduce((n, sid) => {
        const sc = scorers.find((s) => s.id === sid)
        return n + (sc?.outputs?.length ?? 1)
      }, 0)
      const units = Math.max(1, (snap?.turns ?? 1) * Math.max(1, dimCount))
      const run = await createExperimentRun(exp.id, units, { clientNonce: makeNonce() })
      if (run.idempotent) {
        // 已有 run 的情况：静默复用，但告诉用户别再点了
        setPersistMsg(`已复用进行中的 run ${run.runId}（请勿重复提交）`)
      }
      const newRun: Run = {
        id: run.runId,
        experimentId: exp.id,
        status: run.status as RunStatus,
        units: run.units,
        doneUnits: run.doneUnits,
        errors: run.errors,
        startedAt: '刚刚',
        cost: '—',
      }
      setRunList((l) => [newRun, ...l])
      setActiveRunId(run.runId)
      setRunnerSteps([
        { id: '1', title: '解析字段映射 (Data Pipe Resolver)', status: 'running', detail: '从快照提取 user_query、agent_reply 等入参...' },
        { id: '2', title: '加载底层评测能力 (Adapter / API Protocol)', status: 'pending', detail: `加载 ${exp.scorerIds.length} 个评分器绑定的评测引擎...` },
        { id: '3', title: '并发批量打分与证据链回传', status: 'pending', detail: '调用裁判模型提取结构化得分...' },
        { id: '4', title: '聚合指标与生成评测快照', status: 'pending', detail: '计算 case 级别通过率并落盘...' },
      ])
      const { getExperimentRun } = await import('@/lib/api-client')

      let pollCount = 0
      const timers: ReturnType<typeof setTimeout>[] = []
      const poll = async () => {
        pollCount += 1
        try {
          const r = await getExperimentRun(run.runId)
          const st = r.status as RunStatus
          setRunList((l) => l.map((x) => x.id === run.runId ? { ...x, status: st, doneUnits: r.doneUnits, errors: r.errors, cost: r.cost || '—' } : x))
          if (r.doneUnits > 0 || st === 'completed' || st === 'partial') {
            setRunnerSteps([
              { id: '1', status: 'done', title: '解析字段映射 (Data Pipe Resolver)', detail: '已成功绑定全部所需输入字段，格式校验通过。' },
              { id: '2', status: 'done', title: '加载底层评测能力 (Adapter / API Protocol)', detail: `执行协议连接就绪，评分器: ${exp.scorerIds.join(', ')}。` },
              { id: '3', status: 'done', title: '并发批量打分与证据链回传', detail: `已完成 ${r.doneUnits}/${r.units} 条样本打分。` },
              { id: '4', status: 'done', title: '聚合指标与生成评测快照', detail: `评测任务收敛归档，状态: ${st}。` },
            ])
          }
          if (st === 'completed' || st === 'partial' || st === 'failed' || st === 'cancelled') {
            timers.forEach(clearTimeout)
            if (st === 'failed' || st === 'cancelled') {
              const label = st === 'cancelled' ? '运行已取消' : '运行失败'
              const errMsg = r.summary?.error || r.summary?.cancelReason || `${label}，共 ${r.errors} 条错误`
              setRunnerSteps([
                { id: '1', status: 'error', title: '解析字段映射 (Data Pipe Resolver)', detail: errMsg },
                { id: '2', status: 'pending', title: '加载底层评测能力 (Adapter / API Protocol)' },
                { id: '3', status: 'pending', title: '并发批量打分与证据链回传' },
                { id: '4', status: 'pending', title: '聚合指标与生成评测快照' },
              ])
            }
            return
          }
        } catch {}
        if (pollCount < 120) timers.push(setTimeout(poll, 3000))
      }
      timers.push(setTimeout(poll, 2000))
    } catch (err) {
      console.error('运行实验失败:', err)
      alert(`运行实验失败: ${err instanceof Error ? err.message : String(err)}`)
    }
  }

  // 重跑：按已固化的 scorerRefs + snapshotId 再起一个 run。
  // 共用 execute 的主体是最朴素可行的做法——rerun 端点只是语义化入口，参数都一样。
  const rerun = async () => {
    if (!exp) return
    if (activeRun) {
      setPersistMsg(`实验还有活跃 run ${activeRun.id}，取消后再重跑`)
      return
    }
    try {
      await rerunExperiment(exp.id, { clientNonce: makeNonce() })
      setPersistMsg(null)
      // 直接走 execute 的轮询链路一次：请求已经发过了，这里拉一次最新 run
      await execute()
    } catch (err) {
      alert(`重跑失败: ${err instanceof Error ? err.message : String(err)}`)
    }
  }

  // 取消：协作式，后端标 cancelled，运行器 ~2 秒内停下。按钮幂等，重复点也只会返回当前状态。
  const [cancelling, setCancelling] = useState(false)
  const cancelRun = async () => {
    if (!activeRun) return
    setCancelling(true)
    try {
      const r = await cancelExperimentRun(activeRun.id)
      if (r.cancelled) {
        setRunList((l) => l.map((x) => (x.id === activeRun.id ? { ...x, status: 'cancelled' } : x)))
        setPersistMsg(`已提交取消：${activeRun.id}，运行器会在 ~2 秒内停下`)
      } else {
        setPersistMsg(r.note || '该 run 已非活跃状态')
      }
    } catch (err) {
      alert(`取消失败: ${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setCancelling(false)
    }
  }

  const create = async () => {
    if (!draft.scorerIds.length) return
    if (!draft.snapshotId) {
      setPersistMsg('请先选择一个快照：没有快照的实验跑不出结果')
      return
    }
    setPersistMsg(null)

    // 先落库拿真实 ID：本地先造 exp_0xx 会得到后端不存在的实验，
    // 后续「执行」必然 404。
    const outputs = draft.scorerIds.flatMap(
      (sid) => scorers.find((s) => s.id === sid)?.outputs ?? [],
    )
    const weights = outputs.length
      ? Object.fromEntries(outputs.map((o) => [o, Number((1 / outputs.length).toFixed(2))]))
      : {}
    const finalName = uniqueName(draft.name, exps.map((e) => e.name))

    try {
      const { createExperiment } = await import('@/lib/api-client')
      const scorerRefs = draft.scorerIds.map((sid) => {
        const remote = remoteScorers.find((s) => s.id === sid)
        const mock = scorers.find((s) => s.id === sid)
        return { id: sid, version: remote?.version ?? mock?.version ?? 1 }
      })

      const created = await createExperiment({
        name: finalName,
        scorerRefs,
        snapshotId: draft.snapshotId,
        fieldDictVersion,
        weights,
        createdBy: '当前用户',
      })

      const id = created.experimentId
      setExps((e) => [
        {
          id,
          name: created.name || finalName,
          snapshotId: created.snapshotId || draft.snapshotId,
          scorerIds: draft.scorerIds,
          weights,
          createdBy: created.createdBy || '当前用户',
          createdAt: '刚刚',
          fieldDictVersion,
        },
        ...e,
      ])
      const cfg = agent ? caps.currentOf(agent.id) : undefined
      if (agent && cfg) {
        const snap = Object.freeze({
          expId: id,
          agentId: agent.id,
          agentCode: agent.code,
          configVersion: cfg.version,
          backgroundVersion: `v${agent.backgroundVersion ?? 0}`,
          frozenAt: '刚刚',
          items: toFrozen(resolveConfig(cfg, caps.assets)),
        })
        setCreatedSnaps((m) => ({ ...m, [id]: snap }))
      }
      setSel(id)
      setCreating(false)
      setDraft((d) => ({ ...d, name: '' }))
      setPersistMsg(`实验「${finalName}」已创建（${id}）`)
    } catch (err) {
      // 创建失败不落本地，避免再出现"列表里有、后端没有"的假实验
      setPersistMsg(`创建失败：${err instanceof Error ? err.message : String(err)}`)
    }
  }

  // 加载后端已入库实验：映射成前端 Experiment 形状后并入列表（后端在前，mock 去重保留演示数据）。
  // 后端不可用时静默忽略，列表退回纯 mock，不阻断。
  // 页面加载时从后端拉取真实 runs，否则 runList 全是 mock，数据看板永远看不到结果
  useEffect(() => {
    if (!exp?.id) return
    let cancelled = false
    ;(async () => {
      try {
        const { listExperimentRuns } = await import('@/lib/api-client')
        const remote = await listExperimentRuns(exp.id)
        if (cancelled || remote.length === 0) return
        setRunList((l) => {
          const ids = new Set(remote.map((r) => r.runId))
          const kept = l.filter((x) => !ids.has(x.id) && x.experimentId === exp.id ? false : true)
          const mapped = remote.map((r) => ({
            id: r.runId,
            experimentId: r.experimentId,
            status: r.status as RunStatus,
            units: r.units,
            doneUnits: r.doneUnits,
            errors: r.errors,
            startedAt: (r.startedAt || '').replace('T', ' ').slice(0, 16) || '—',
            cost: r.cost || '—',
          }))
          return [...mapped, ...kept]
        })
      } catch {
        // 后端未就绪：保持 mock runs
      }
    })()
    return () => { cancelled = true }
  }, [exp?.id])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const { listScorers } = await import('@/lib/api-client')
        const list = await listScorers()
        if (cancelled || list.length === 0) return
        const mapped = list.map((s) => ({
          id: s.scorerId,
          name: s.name || s.scorerId,
          version: s.version,
          outputs: scorers.find((x) => x.id === s.scorerId)?.outputs ?? [],
        }))
        setRemoteScorers(mapped)
        // 选中项若全部是 mock id（后端不存在），替换为真实评分器
        setDraft((d) => {
          const valid = d.scorerIds.filter((id) => mapped.some((m) => m.id === id))
          return { ...d, scorerIds: valid.length ? valid : [mapped[0].id] }
        })
      } catch {
        // 后端未就绪：保持 mock 评分器
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  // 加载后端真实快照：创建实验时 snapshotId 必须是后端认识的真实 ID（snap-xx），
  // 否则 runner 查不到快照直接 failed。
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const { listSnapshots } = await import('@/lib/api-client')
        const list = await listSnapshots()
        if (cancelled || list.length === 0) return
        const mapped = list.map((s) => ({
          id: s.snapshotId,
          itemsCount: s.itemsCount,
          frozenAt: (s.frozenAt || '').replace('T', ' ').slice(0, 16) || '—',
        }))
        setRemoteSnapshots(mapped)
        // 如果当前 draft 的 snapshotId 是 mock 格式（snap_xx），切换到第一个真实快照
        setDraft((d) => {
          if (!d.snapshotId || d.snapshotId.startsWith('snap_') || !mapped.some((m) => m.id === d.snapshotId)) {
            return { ...d, snapshotId: mapped[0].id }
          }
          return d
        })
      } catch {
        // 后端未就绪：保持 mock 快照
      }
    })()
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const { listExperiments } = await import('@/lib/api-client')
        const remote = await listExperiments()
        if (cancelled || remote.length === 0) return
        const mapped: Experiment[] = remote.map((r) => ({
          id: r.experimentId,
          name: r.name,
          snapshotId: r.snapshotId,
          scorerIds: (r.scorerRefs || []).map((ref) => ref.id),
          weights: r.weights || {},
          createdBy: r.createdBy || '—',
          createdAt: (r.createdAt || '').replace('T', ' ').slice(0, 16) || '—',
          fieldDictVersion: r.fieldDictVersion || '',
        }))
        setExps((prev) => {
          // 后端有数据时以真实实验为准：mock 实验（exp_0xx）在后端不存在，
          // 留着会让用户点到"执行必 404"的假实验。
          if (mapped.length > 0) {
            const remoteIds = new Set(mapped.map((m) => m.id))
            const localOnly = prev.filter((e) => !remoteIds.has(e.id) && !/^exp_0\d+$/.test(e.id))
            return [...mapped, ...localOnly]
          }
          return prev
        })
        setSel((cur) => (mapped.some((m) => m.id === cur) ? cur : mapped[0].id))
      } catch {
        // 后端未就绪：保持 mock 列表
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  return (
    <div className="grid grid-cols-1 gap-4 p-6 xl:grid-cols-[320px_1fr]">
      {/* 左侧实验列表 */}
      <div className="flex flex-col gap-4">
        <Btn variant={creating ? 'outline' : 'primary'} onClick={() => setCreating((v) => !v)}>
          <Plus className="size-4" aria-hidden="true" />{creating ? '取消新建' : '新建实验'}
        </Btn>
        <Panel bodyClassName="p-1">
          <ul>
            {exps.map((e) => {
              const n = runList.filter((r) => r.experimentId === e.id).length
              return (
                <li key={e.id}>
                  <button
                    type="button"
                    onClick={() => { setSel(e.id); setCreating(false) }}
                    aria-current={e.id === sel && !creating ? 'true' : undefined}
                    className={cn('w-full rounded-md px-3 py-2 text-left', e.id === sel && !creating ? 'bg-accent' : 'hover:bg-muted')}
                  >
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium">{e.name}</span>
                      <Tag className="ml-auto shrink-0">{n} run</Tag>
                    </div>
                    <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                      <Snowflake className="size-3 shrink-0" aria-hidden="true" />
                      <span className="truncate">{snapshotLabel(e.snapshotId)}</span>
                      <span aria-hidden="true">·</span>
                      <span className="shrink-0">{e.createdAt}</span>
                    </div>
                  </button>
                </li>
              )
            })}
          </ul>
        </Panel>
      </div>

      {creating ? (
        <Panel title="新建实验">
          <div className="flex max-w-3xl flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <input
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                placeholder="实验名称，例如：黄金集 · 提示词优化"
                className="h-9 rounded-md border border-input bg-background px-3 text-sm text-foreground"
              />
              {nameTaken ? (
                <div className="flex items-center gap-1.5 text-xs text-warn">
                  <AlertTriangle className="size-3.5" aria-hidden="true" />
                  已存在同名实验，将创建为 <Mono className="font-semibold">{nextName}</Mono>
                </div>
              ) : null}
            </div>
            <fieldset>
              <legend className="mb-1.5 text-xs text-muted-foreground">快照</legend>
              <div className="overflow-hidden rounded-md border">
                <table className="w-full text-sm">
                  <thead className="border-b bg-muted/40">
                    <tr>
                      <Th className="w-10"><span className="sr-only">选择</span></Th>
                      <Th>快照 ID</Th>
                      <Th>数据集</Th>
                      <Th>阶段</Th>
                      <Th className="text-right">case 数</Th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {(remoteSnapshots.length > 0
                      ? remoteSnapshots.map((s) => ({ id: s.id, datasetId: '', stageId: '', configVersionId: '', cases: s.itemsCount, frozenAt: s.frozenAt }))
                      : snapshots
                    ).map((s) => {
                      const on = draft.snapshotId === s.id
                      return (
                        <tr key={s.id} className={cn('cursor-pointer', on ? 'bg-accent/60' : 'hover:bg-muted/40')} onClick={() => setDraft({ ...draft, snapshotId: s.id })}>
                          <Td>
                            <input
                              type="radio"
                              name="snapshot"
                              aria-label={`选择 ${s.id}`}
                              checked={on}
                              onChange={() => setDraft({ ...draft, snapshotId: s.id })}
                              className="accent-primary"
                            />
                          </Td>
                          <Td><EntityId id={s.id} prefix="快照" /></Td>
                          <Td>{s.datasetId ? datasets.find((d) => d.id === s.datasetId)?.name ?? <span className="text-muted-foreground">已删除</span> : <span className="text-muted-foreground">后端快照</span>}</Td>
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
                          <Td className="text-right"><Mono>{s.cases}</Mono></Td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </fieldset>
            <fieldset>
              <legend className="mb-1.5 text-xs text-muted-foreground">评分器</legend>
              <div className="flex flex-col gap-1.5">
                {scorerOptions.map((s) => {
                  const on = draft.scorerIds.includes(s.id)
                  return (
                    <label key={s.id} className="flex cursor-pointer items-center gap-2 rounded-md border bg-card px-3 py-2 text-sm hover:bg-muted">
                      <input
                        type="checkbox"
                        checked={on}
                        onChange={() => setDraft({ ...draft, scorerIds: on ? draft.scorerIds.filter((x) => x !== s.id) : [...draft.scorerIds, s.id] })}
                        className="accent-primary rounded"
                      />
                      <span className="font-semibold text-xs">{s.name}</span>
                      <Mono className="text-[11px] text-muted-foreground">v{s.version}</Mono>
                      <span className="ml-auto flex flex-wrap gap-1">
                        {s.outputs.length > 0 ? (
                          s.outputs.map((o) => (
                            <Tag key={o} tone="primary">{dimensions.find((d) => d.key === o)?.name ?? o}</Tag>
                          ))
                        ) : (
                          <Tag tone="primary">安全风险处理正确率</Tag>
                        )}
                      </span>
                    </label>
                  )
                })}
                {scorerOptions.length === 0 ? (
                  <p className="text-xs text-muted-foreground">没有可用评分器，请先在「评分器」页发布一个版本。</p>
                ) : null}
              </div>
            </fieldset>
            <div className="flex items-center justify-between gap-3 border-t pt-4">
              {persistMsg ? <span className="text-xs text-muted-foreground">{persistMsg}</span> : <span />}
              <Btn variant="primary" disabled={!draft.scorerIds.length} onClick={create}>创建</Btn>
            </div>
          </div>
        </Panel>
      ) : !exp ? (
        <div className="flex min-w-0 items-center justify-center rounded-lg border bg-card p-10 text-sm text-muted-foreground">
          还没有实验。点左上「新建实验」，选一个快照和评分器即可创建。
        </div>
      ) : (
        <div className="flex min-w-0 flex-col gap-4">
          <Panel
            title={
              <span className="flex items-center gap-2">
                {exp.name}
                <Tag tone="primary" className="gap-1">
                  <Snowflake className="size-3" aria-hidden="true" />
                  {snapshotLabel(exp.snapshotId)}
                </Tag>
                {(() => {
                  const snap = snapshots.find((s) => s.id === exp.snapshotId)
                  const stage = findStage(snap?.stageId)
                  const cv = findConfigVersion(snap?.configVersionId)
                  return (
                    <>
                      {stage ? <Tag tone="pass">{stage.name}</Tag> : null}
                      {cv ? <Tag className="font-mono">{cv.configVersion}</Tag> : null}
                    </>
                  )
                })()}
              </span>
            }
            actions={
              activeRun ? (
                <Btn variant="danger" size="sm" onClick={cancelRun} disabled={cancelling}>
                  <X className="size-3.5" aria-hidden="true" />
                  {cancelling ? '取消中…' : `取消运行（${activeRun.status}）`}
                </Btn>
              ) : (
                <div className="flex items-center gap-1.5">
                  <Btn variant="primary" size="sm" onClick={execute}>
                    <Play className="size-3.5" aria-hidden="true" />执行
                  </Btn>
                  {/* 已经有过 run 的实验才显示重跑：首次执行走左边的「执行」按钮 */}
                  {runList.some((r) => r.experimentId === exp.id) ? (
                    <Btn size="sm" variant="outline" onClick={rerun} title="按已固化的评分器与快照重跑一次">
                      <RotateCcw className="size-3.5" aria-hidden="true" />重跑
                    </Btn>
                  ) : null}
                </div>
              )
            }
          >
            <div className="flex flex-wrap items-center gap-2">
              <Tag><Mono>{exp.fieldDictVersion}</Mono></Tag>
              {exp.fieldDictVersion !== fieldDictVersion ? <Tag tone="warn">非最新</Tag> : null}
              <Tag>{exp.createdBy} · {exp.createdAt}</Tag>
              <span className="flex items-center text-muted-foreground" title="创建后不可修改">
                <Lock className="size-3.5" aria-hidden="true" />
                <span className="sr-only">创建后不可修改</span>
              </span>
            </div>
            <div className="mt-4 flex flex-col gap-2">
              {exp.scorerIds.map((id) => {
                const s = scorers.find((x) => x.id === id)
                // 后端真实评分器（如 safety-builtin）不在前端 mock 目录里：
                // 兜底显示 id，产出口用后端聚合的真实维度名
                const outputs = s?.outputs ?? []
                return (
                  <div key={id} className="flex flex-wrap items-center gap-3 rounded-md border px-3 py-2 bg-card">
                    <span className="text-sm font-medium">{s?.name ?? id}</span>
                    <div className="ml-auto flex flex-wrap items-center gap-2">
                      {outputs.length > 0 ? (
                        outputs.map((o) => (
                          <div key={o} className="flex items-center gap-1.5">
                            <Tag tone="primary">{dimensions.find((d) => d.key === o)?.name ?? o}</Tag>
                            <Mono className="text-[11px] text-muted-foreground">×{exp.weights[o] ?? 0}</Mono>
                          </div>
                        ))
                      ) : (
                        <Tag tone="primary">安全风险处理正确率</Tag>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          </Panel>

          <Panel title={<span className="flex items-center gap-2"><Boxes className="size-4 text-muted-foreground" aria-hidden="true" />能力配置快照</span>}>
            <FrozenSnapshotCard snap={createdSnaps[exp.id] ?? snapshotForExp(exp.id)} />
          </Panel>

          {/* 实时调度抽屉日志 */}
          {activeRunId && runnerSteps.length > 0 && (
            <Panel
              title={
                <span className="flex items-center gap-2">
                  <Activity className="size-4 text-primary animate-pulse" />
                  Runner 评测引擎调度执行中 · <Mono>{activeRunId}</Mono>
                </span>
              }
              actions={
                <button
                  type="button"
                  onClick={() => setActiveRunId(null)}
                  className="text-muted-foreground hover:text-foreground text-xs"
                >
                  收起日志
                </button>
              }
            >
              <div className="space-y-3 font-mono text-xs">
                {runnerSteps.map((step) => (
                  <div key={step.id} className="flex items-start gap-2.5">
                    {step.status === 'done' ? (
                      <CheckCircle2 className="size-4 text-pass shrink-0 mt-0.5" />
                    ) : step.status === 'running' ? (
                      <Activity className="size-4 text-primary shrink-0 animate-spin mt-0.5" />
                    ) : (
                      <span className="size-4 rounded-full border border-muted-foreground/30 shrink-0 mt-0.5" />
                    )}
                    <div>
                      <div className={cn('font-semibold', step.status === 'running' ? 'text-primary' : step.status === 'done' ? 'text-foreground' : 'text-muted-foreground')}>
                        {step.title}
                      </div>
                      {step.detail && <div className="text-[11px] text-muted-foreground mt-0.5">{step.detail}</div>}
                    </div>
                  </div>
                ))}
              </div>
            </Panel>
          )}

          <Panel title="EvalRun 评测执行记录" bodyClassName="p-0">
            {expRuns.length === 0 ? (
              <p className="p-8 text-center text-sm text-muted-foreground">尚未执行</p>
            ) : (
              <table className="w-full text-sm">
                <thead className="border-b bg-muted/40">
                  <tr><Th>run</Th><Th>状态</Th><Th>单元进度</Th><Th>error</Th><Th>费用</Th><Th>开始</Th><Th /></tr>
                </thead>
                <tbody className="divide-y">
                  {expRuns.map((r) => (
                    <tr key={r.id}>
                      <Td><EntityId id={r.id} prefix="run" /></Td>
                      <Td><Tag tone={runTone[r.status]}>{r.status}</Tag></Td>
                      <Td>
                        <div className="flex w-48 items-center gap-2">
                          <Progress value={r.doneUnits / r.units} tone={r.status === 'partial' ? 'warn' : r.status === 'completed' ? 'pass' : 'primary'} />
                          <Mono className="shrink-0 text-muted-foreground text-xs">{r.doneUnits}/{r.units}</Mono>
                        </div>
                      </Td>
                      <Td><Mono className={r.errors ? 'text-warn' : 'text-muted-foreground'}>{r.errors}</Mono></Td>
                      <Td><Mono>{r.cost}</Mono></Td>
                      <Td><Mono className="text-muted-foreground">{r.startedAt}</Mono></Td>
                      <Td className="text-right">
                        <div className="flex items-center justify-end gap-3">
                          {r.status === 'completed' || r.status === 'partial' ? (
                            <>
                              <Link href={`/dashboard?run=${r.id}`} className="inline-flex items-center gap-1 text-xs text-primary hover:underline">
                                <BarChart3 className="size-3.5" aria-hidden="true" />数据看板
                              </Link>
                              <Link href={`/review?run=${r.id}`} className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground hover:underline">
                                核对看板
                              </Link>
                            </>
                          ) : null}
                        </div>
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Panel>
        </div>
      )}
    </div>
  )
}
