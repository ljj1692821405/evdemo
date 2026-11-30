'use client'

import { useScope } from '@/lib/tenant-store'
import { PageHeader } from './primitives'

export function AgentDataGate({ index, title, children }: { index: number; title: string; children: React.ReactNode }) {
  const { agent } = useScope()
  // 旧门禁按 agent.id === DEMO_AGENT_ID 过滤，只有老 mock agent 能看页面。
  // 新架构下 C 端 Skill-Agent 和 B 端漫剧工作流都应该能进，都用 agent.code 判定。
  // 未来加新业务时不动这个门禁组件：只要 agent 存在就放行。
  if (agent?.id) return <>{children}</>
  return (
    <div>
      <PageHeader index={index} title={title} />
      <p className="p-10 text-center text-sm text-muted-foreground">请先在侧边栏选择业务</p>
    </div>
  )
}
