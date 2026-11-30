'use client'

import { useState } from 'react'
import { Copy, Check } from 'lucide-react'
import { cn } from '@/lib/utils'

/** 把不透明哈希 ID 截成尾部短码（默认尾 6 位）。空值回 '—'。 */
export function shortId(id: string | null | undefined, tail = 6): string {
  if (!id) return '—'
  const s = String(id)
  return s.length <= tail + 1 ? s : '…' + s.slice(-tail)
}

/**
 * 不透明 ID 的收敛展示：等宽灰字短码 + 点击复制完整 ID。
 *
 * 用于 task_/snap-/run_/exp_ 这类用户无需记忆、但偶尔要复制排障的哈希。
 * 主身份（数据集名 / 时间）由调用方负责，这里只做「降级的 ID 角标」。
 */
export function EntityId({
  id,
  tail = 6,
  prefix,
  className,
}: {
  id: string | null | undefined
  tail?: number
  /** 可选前缀标签，如 "run"、"快照"，显示在短码前 */
  prefix?: string
  className?: string
}) {
  const [copied, setCopied] = useState(false)
  const full = id ? String(id) : ''

  if (!full) return <span className="font-mono text-[11px] text-muted-foreground">—</span>

  const copy = async (e: React.MouseEvent) => {
    e.stopPropagation()
    e.preventDefault()
    try {
      await navigator.clipboard.writeText(full)
      setCopied(true)
      setTimeout(() => setCopied(false), 1200)
    } catch {
      /* 剪贴板不可用时静默，短码仍可见 */
    }
  }

  return (
    <button
      type="button"
      onClick={copy}
      title={`点击复制：${full}`}
      className={cn(
        'group inline-flex items-center gap-1 font-mono text-[11px] text-muted-foreground transition-colors hover:text-foreground',
        className,
      )}
    >
      {prefix ? <span className="text-muted-foreground/70">{prefix}</span> : null}
      <span>{shortId(full, tail)}</span>
      {copied ? (
        <Check className="size-3 text-pass" aria-hidden="true" />
      ) : (
        <Copy className="size-3 opacity-0 transition-opacity group-hover:opacity-60" aria-hidden="true" />
      )}
    </button>
  )
}
