'use client'

import { useEffect, useState } from 'react'
import { Plus, Building2, Workflow, Bot, Trash2, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Btn, Mono, Tag } from './primitives'
import {
  listPipelines, createPipeline, deletePipeline, listPipelineNodes,
  type PipelineDTO, type PipelineNodeDTO,
} from '@/lib/api-client'

const stageLabel: Record<string, string> = { text: '文本', visual: '多模态', input: '输入' }
const stageTone: Record<string, 'neutral' | 'primary' | 'warn'> = { text: 'neutral', visual: 'primary', input: 'warn' }
const evalTypeLabel: Record<string, string> = {
  rule: '规则', text_llm: '文本LLM', vlm: 'VLM', video: '视频Judge', human: '人工',
}
export function PipelinesView() {

  const [pipelines, setPipelines] = useState<PipelineDTO[]>([])
  const [loading, setLoading] = useState(true)
  const [msg, setMsg] = useState<string | null>(null)
  const [selectedId, setSelectedId] = useState<string>('')
  const [nodes, setNodes] = useState<PipelineNodeDTO[]>([])
  const [nodesLoading, setNodesLoading] = useState(false)
  const [creating, setCreating] = useState(false)

  useEffect(() => {
    setLoading(true)
    listPipelines()
      .then((list) => { setPipelines(list); if (list.length) setSelectedId(list[0].id) })
      .catch((e) => setMsg(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    if (!selectedId) { setNodes([]); return }
    setNodesLoading(true)
    listPipelineNodes(selectedId).then(setNodes).catch(() => setNodes([])).finally(() => setNodesLoading(false))
  }, [selectedId])

  const selected = pipelines.find((p) => p.id === selectedId)

  return (
    <div className="flex flex-col gap-4 p-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold">产线管理</h1>
          <p className="mt-1 text-xs text-muted-foreground">每条产线对应一套评测链路，持有自己的节点、评测器和数据源，互不干扰。</p>
        </div>
        <Btn variant="primary" size="sm" onClick={() => setCreating(true)}>
          <Plus className="size-3.5" aria-hidden="true" /> 新增产线
        </Btn>
      </div>
      {msg ? <div className="rounded border border-fail/30 bg-fail/5 px-3 py-2 text-xs text-fail">{msg}</div> : null}
      {creating && <CreatePipelineForm onCancel={() => setCreating(false)} onCreated={(p) => { setCreating(false); setPipelines((l) => [...l, p]); setSelectedId(p.id) }} />}
      <div className="grid grid-cols-[260px_1fr] gap-4 items-start">
        <PipelineList pipelines={pipelines} loading={loading} selectedId={selectedId} onSelect={setSelectedId}
          onDelete={async (id) => {
            try { await deletePipeline(id); setPipelines((l) => l.filter((p) => p.id !== id)); if (selectedId === id) setSelectedId('') }
            catch (e) { setMsg(e instanceof Error ? e.message : String(e)) }
          }} />
        {selected ? <PipelineDetail pipeline={selected} nodes={nodes} nodesLoading={nodesLoading} /> : (
          <div className="flex items-center justify-center rounded-lg border border-dashed py-20 text-sm text-muted-foreground">选择左侧产线查看详情</div>
        )}
      </div>
    </div>
  )
}

function PipelineList({ pipelines, loading, selectedId, onSelect, onDelete }: {
  pipelines: PipelineDTO[]
  loading: boolean
  selectedId: string
  onSelect: (id: string) => void
  onDelete: (id: string) => void
}) {
  if (loading) return <div className="py-6 text-xs text-muted-foreground">加载中…</div>
  if (!pipelines.length) return (
    <div className="rounded-lg border border-dashed py-10 text-center text-xs text-muted-foreground">暂无产线</div>
  )
  return (
    <div className="flex flex-col gap-1.5">
      {pipelines.map((p) => (
        <button key={p.id} type="button" onClick={() => onSelect(p.id)}
          className={cn(
            'flex items-start gap-2.5 rounded-lg border p-3 text-left transition-colors',
            selectedId === p.id ? 'border-primary bg-primary/5' : 'border-border hover:bg-muted/50',
          )}>
          <div className={cn(
            'mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md',
            p.bizType === 'workflow' ? 'bg-blue-50 text-blue-600' : 'bg-amber-50 text-amber-600',
          )}>
            {p.bizType === 'workflow' ? <Workflow className="size-3.5" /> : <Bot className="size-3.5" />}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <span className="truncate text-sm font-medium">{p.name}</span>
              {!p.enabled && <Tag tone="warn">已停用</Tag>}
            </div>
            <div className="mt-0.5 flex items-center gap-1 text-[11px] text-muted-foreground">
              <Mono className="text-[10px]">{p.code}</Mono>
              <span>·</span>
              <span>{p.bizType === 'workflow' ? '工作流' : 'Agent'}</span>
              <span>·</span>
              <span>{p.nodeCount} 节点</span>
            </div>
          </div>
          <span role="button" tabIndex={0}
            onClick={(e) => { e.stopPropagation(); onDelete(p.id) }}
            onKeyDown={(e) => e.key === 'Enter' && onDelete(p.id)}
            className="shrink-0 cursor-pointer text-muted-foreground/40 hover:text-destructive">
            <Trash2 className="size-3.5" />
          </span>
        </button>
      ))}
    </div>
  )
}


function PipelineDetail({
  pipeline, nodes, nodesLoading,
}: {
  pipeline: PipelineDTO
  nodes: PipelineNodeDTO[]
  nodesLoading: boolean
}) {
  return (
    <div className="flex flex-col gap-4">
      <div className="rounded-lg border p-4">
        <div className="flex flex-wrap items-center gap-2">
          {pipeline.bizType === 'workflow'
            ? <Workflow className="size-4 text-blue-500" />
            : <Bot className="size-4 text-amber-500" />}
          <h2 className="text-sm font-semibold">{pipeline.name}</h2>
          <Mono className="text-[11px] text-muted-foreground">{pipeline.code}</Mono>
          <Tag tone={pipeline.bizType === 'workflow' ? 'primary' : 'neutral'}>
            {pipeline.bizType === 'workflow' ? '工作流评测' : 'Agent 评测'}
          </Tag>
        </div>
        {pipeline.desc && <p className="mt-2 text-xs leading-relaxed text-muted-foreground">{pipeline.desc}</p>}
        {pipeline.owner && <p className="mt-1 text-[11px] text-muted-foreground">负责人：{pipeline.owner}</p>}
      </div>
      <div className="rounded-lg border">
        <div className="flex items-center gap-2 border-b px-4 py-2.5">
          <Building2 className="size-4 text-muted-foreground" />
          <h3 className="text-sm font-medium">评测节点</h3>
          <Tag>{nodes.length}</Tag>
        </div>
        {nodesLoading ? (
          <div className="py-8 text-center text-xs text-muted-foreground">加载中…</div>
        ) : !nodes.length ? (
          <div className="py-8 text-center text-xs text-muted-foreground">暂无节点</div>
        ) : (
          <div>
            {nodes.map((n, i) => (
              <div key={n.id} className="flex items-start gap-3 border-b px-4 py-3 last:border-b-0">
                <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-muted font-mono text-[10px] text-muted-foreground">
                  {i + 1}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={cn('text-sm font-medium', !n.enabled && 'text-muted-foreground line-through')}>
                      {n.name}
                    </span>
                    <Mono className="text-[10px] text-muted-foreground">{n.code}</Mono>
                    <Tag tone={stageTone[n.stage] ?? 'neutral'}>{stageLabel[n.stage] ?? n.stage}</Tag>
                  </div>
                  {n.producesArtifact && (
                    <div className="mt-0.5 text-[11px] text-muted-foreground">产物：{n.producesArtifact}</div>
                  )}
                  <div className="mt-1 flex flex-wrap gap-1">
                    {n.evalTypes.map((t) => (
                      <span key={t} className="rounded border bg-muted/40 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                        {evalTypeLabel[t] ?? t}
                      </span>
                    ))}
                  </div>
                  {n.pendingQuestions.length > 0 && (
                    <div className="mt-1.5 flex flex-col gap-0.5">
                      {n.pendingQuestions.map((q, qi) => (
                        <div key={qi} className="flex items-start gap-1 text-[11px] text-amber-600">
                          <span className="shrink-0 font-medium">?</span>
                          <span>{q}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}


function CreatePipelineForm({
  onCancel,
  onCreated,
}: {
  onCancel: () => void
  onCreated: (p: PipelineDTO) => void
}) {
  const [name, setName] = useState('')
  const [code, setCode] = useState('')
  const [bizType, setBizType] = useState<'workflow' | 'agent'>('workflow')
  const [desc, setDesc] = useState('')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const cls = 'h-8 w-full rounded border border-input bg-card px-2.5 text-sm'

  const submit = async () => {
    if (!name.trim() || !code.trim()) {
      setErr('名称和代码不能为空')
      return
    }
    setSaving(true)
    setErr(null)
    try {
      onCreated(
        await createPipeline({
          name: name.trim(),
          code: code.trim(),
          bizType,
          description: desc.trim(),
        }),
      )
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="rounded-lg border p-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-sm font-medium">新增产线</h3>
        <Btn size="sm" variant="ghost" onClick={onCancel}>
          <X className="size-3.5" />
        </Btn>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-[11px] text-muted-foreground">名称 *</span>
          <input
            className={cls}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="如「剧梦 B 端」"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[11px] text-muted-foreground">代码 *</span>
          <input
            className={cn(cls, 'font-mono')}
            value={code}
            onChange={(e) => setCode(e.target.value)}
            placeholder="如 manjv-b"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[11px] text-muted-foreground">业务类型</span>
          <select
            className={cls}
            value={bizType}
            onChange={(e) => setBizType(e.target.value as 'workflow' | 'agent')}
          >
            <option value="workflow">工作流评测</option>
            <option value="agent">Agent 评测</option>
          </select>
        </label>
        <div />
        <label className="col-span-2 flex flex-col gap-1">
          <span className="text-[11px] text-muted-foreground">描述</span>
          <textarea
            className="w-full resize-y rounded border border-input bg-card p-2 text-sm"
            rows={2}
            value={desc}
            onChange={(e) => setDesc(e.target.value)}
            placeholder="产线简介…"
          />
        </label>
      </div>
      {err && <div className="mt-2 text-xs text-destructive">{err}</div>}
      <div className="mt-3 flex justify-end gap-2">
        <Btn size="sm" variant="ghost" onClick={onCancel}>
          取消
        </Btn>
        <Btn size="sm" variant="primary" onClick={submit} disabled={saving}>
          {saving ? '创建中…' : '创建'}
        </Btn>
      </div>
    </div>
  )
}


