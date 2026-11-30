'use client'

import { useCallback, useEffect, useState } from 'react'
import { X, RotateCcw, FileText, Boxes, Cpu, ListChecks, Target, Code2 } from 'lucide-react'
import { Mono, Tag, Btn } from './primitives'
import type { ScorerVersionMeta, ScorerVersionFull } from '@/lib/api-client'

/**
 * 评分器历史版本详情模态（二级页面）。
 *
 * 从版本历史表某一行点「查看」后弹出：遮罩 + 居中卡片，Esc 或点遮罩关闭。
 * 列表接口不含 config 大字段，这里按 scorerId+version 拉完整快照后分区展示：
 * 基本信息 / 能力绑定 / 输入字段 / 产出维度 / 判定配置（LLM prompt 或脚本规则）。
 */
export function ScorerVersionDetailDialog({
  scorerId,
  meta,
  currentVersion,
  onClose,
  onRestore,
}: {
  scorerId: string
  meta: ScorerVersionMeta
  currentVersion: number
  onClose: () => void
  onRestore?: (version: number) => void
}) {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [full, setFull] = useState<ScorerVersionFull | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const { getScorerVersion } = await import('@/lib/api-client')
      setFull(await getScorerVersion(scorerId, meta.version))
    } catch (e: any) {
      setError(e?.message || String(e))
      setFull(null)
    } finally {
      setLoading(false)
    }
  }, [scorerId, meta.version])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const cfg: Record<string, any> = full?.config ?? {}
  const isScript = (cfg.implType || '').toLowerCase() === 'script'
  const capId = cfg.capabilityRef?.id || cfg.referenceCapabilityId || meta.capabilityId || '—'
  const capVer = cfg.capabilityRef?.version || meta.capabilityVersion || '—'
  const inputFields: string[] = cfg.inputFields || cfg.selected_fields || []
  const outputs: string[] = cfg.outputs || []
  const systemPrompt = cfg.system_prompt || cfg.background || ''
  const userPrompt = cfg.user_prompt_template || cfg.promptTemplate || ''

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`${scorerId} v${meta.version} 详情`}
        className="flex max-h-[90vh] w-full max-w-3xl flex-col rounded-xl border bg-card shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* 头部 */}
        <header className="flex flex-wrap items-center gap-3 border-b px-5 py-3">
          <FileText className="size-5 text-primary" aria-hidden="true" />
          <Mono className="text-base font-semibold">v{meta.version}</Mono>
          {meta.version === currentVersion ? <Tag tone="primary">当前</Tag> : null}
          <span className="text-sm font-medium">{meta.name || scorerId}</span>
          <Tag tone={isScript ? 'warn' : 'primary'}>{isScript ? '脚本判定' : 'LLM 裁判'}</Tag>
          <div className="ml-auto flex items-center gap-1.5">
            {onRestore ? (
              <Btn size="sm" onClick={() => onRestore(meta.version)}>
                <RotateCcw className="size-3.5" aria-hidden="true" />取回
              </Btn>
            ) : null}
            <button
              type="button"
              onClick={onClose}
              aria-label="关闭"
              className="inline-flex size-8 items-center justify-center rounded-md border border-input bg-card hover:bg-muted"
            >
              <X className="size-4" aria-hidden="true" />
            </button>
          </div>
        </header>

        {/* 正文 */}
        <div className="flex-1 overflow-y-auto p-5 text-sm">
          {loading ? (
            <p className="text-xs text-muted-foreground">加载完整快照中…</p>
          ) : error ? (
            <div className="rounded-md border border-fail/30 bg-fail-soft px-3 py-2 text-xs text-fail">
              读取版本详情失败：{error}
            </div>
          ) : (
            <div className="space-y-5">
              {/* 基本信息 */}
              <Section icon={<FileText className="size-4" />} title="基本信息">
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                  <Field k="评分器 ID" v={<Mono>{scorerId}</Mono>} />
                  <Field k="版本" v={<Mono>v{meta.version}</Mono>} />
                  <Field k="发布人" v={meta.createdBy || '—'} />
                  <Field k="发布时间" v={(meta.createdAt || '').replace('T', ' ').slice(0, 19) || '—'} />
                  <Field k="试跑通过" v={meta.trialPassed ? '是' : '否'} />
                  <Field k="备注" v={meta.note || '—'} />
                </dl>
              </Section>

              {/* 能力绑定 */}
              <Section icon={<Boxes className="size-4" />} title="能力绑定">
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                  <Field k="能力 ID" v={<Mono>{capId}</Mono>} />
                  <Field k="能力版本" v={<Mono>{capVer}</Mono>} />
                  <Field k="执行类型" v={isScript ? '脚本（确定性规则）' : 'LLM 裁判'} />
                  {cfg.gtKey ? <Field k="GT 键" v={<Mono>{cfg.gtKey}</Mono>} /> : null}
                </dl>
              </Section>

              {/* 输入字段 + 产出维度 */}
              <div className="grid gap-5 md:grid-cols-2">
                <Section icon={<ListChecks className="size-4" />} title="输入字段">
                  {inputFields.length ? (
                    <div className="flex flex-wrap gap-1.5">
                      {inputFields.map((f) => (
                        <Tag key={f}>{f}</Tag>
                      ))}
                    </div>
                  ) : (
                    <p className="text-xs text-muted-foreground">未声明输入字段</p>
                  )}
                </Section>
                <Section icon={<Target className="size-4" />} title="产出维度">
                  {outputs.length ? (
                    <div className="flex flex-wrap gap-1.5">
                      {outputs.map((o) => (
                        <Tag key={o} tone="primary">{o}</Tag>
                      ))}
                    </div>
                  ) : (
                    <p className="text-xs text-muted-foreground">未声明产出维度</p>
                  )}
                </Section>
              </div>

              {/* 判定配置：脚本 or LLM */}
              {isScript ? (
                <Section icon={<Code2 className="size-4" />} title="脚本判定">
                  <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                    <Field k="脚本 ID" v={<Mono>{cfg.scriptId || '—'}</Mono>} />
                    {cfg.scriptHash ? <Field k="脚本指纹" v={<Mono>{cfg.scriptHash}</Mono>} /> : null}
                    {cfg.evidenceScript ? <Field k="证据脚本" v={<Mono>{cfg.evidenceScript}</Mono>} /> : null}
                  </dl>
                </Section>
              ) : (
                <Section icon={<Cpu className="size-4" />} title="判定配置（LLM）">
                  {cfg.judgeModel ? (
                    <div className="mb-2 text-xs">
                      <span className="text-muted-foreground">裁判模型：</span>
                      <Mono>{cfg.judgeModel}</Mono>
                    </div>
                  ) : null}
                  {systemPrompt ? <PromptBlock label="System Prompt" text={systemPrompt} /> : null}
                  {userPrompt ? <PromptBlock label="User Prompt 模板" text={userPrompt} /> : null}
                  {!systemPrompt && !userPrompt ? (
                    <p className="text-xs text-muted-foreground">无 prompt 配置</p>
                  ) : null}
                </Section>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function Section({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <section>
      <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-muted-foreground">
        {icon}
        {title}
      </h3>
      {children}
    </section>
  )
}

function Field({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{k}</dt>
      <dd className="min-w-0 break-words">{v}</dd>
    </>
  )
}

function PromptBlock({ label, text }: { label: string; text: string }) {
  return (
    <div className="mb-3">
      <p className="mb-1 text-[11px] font-medium text-muted-foreground">{label}</p>
      <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-md border bg-muted/30 p-3 font-mono text-[11px] leading-relaxed">
        {text}
      </pre>
    </div>
  )
}
