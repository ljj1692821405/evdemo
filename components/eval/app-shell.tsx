'use client'

import Link from 'next/link'
import { usePathname, useRouter } from 'next/navigation'
import {
  Database,
  BookA,
  Scale,
  Snowflake,
  FlaskConical,
  Gauge,
  Microscope,
  FileDown,
  Building2,
  Cpu,
  PenTool,
  Server,
  FileCheck2,
  ChevronDown,
  LogOut,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { useScope, useScopePipelines } from '@/lib/tenant-store'
import { useAuth } from '@/lib/auth-store'

const selectCls =
  'h-7 w-full rounded border border-sidebar-border bg-sidebar-accent/40 px-1.5 text-xs text-sidebar-accent-foreground focus-visible:outline-2 focus-visible:outline-sidebar-primary'

/**
 * 侧边栏产线/业务切换器。
 *
 * 数据源：useScope() 内部从后端 /api/pipelines + /api/pipelines/{id}/agents 拉取真实数据，
 * SWR 全局去重。所有页面只需要用 useScope() 就能拿到当前选中项，切换会自动响应式更新。
 */
function ScopeSwitcher() {
  const { line, agent, setLine, setAgent } = useScope()
  // pipelines 列表直接从同一 SWR 缓存读（避免二次请求）
  const allPipelines = useScopePipelines()

  return (
    <div className="flex flex-col gap-1.5 border-b border-sidebar-border px-3 py-3">
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-medium uppercase tracking-wider text-sidebar-foreground/60">产线</span>
        <select
          className={selectCls}
          value={line?.id ?? ''}
          onChange={(e) => setLine(e.target.value)}
          disabled={!allPipelines.length}
        >
          {allPipelines.length ? (
            allPipelines.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))
          ) : (
            <option value="">加载中…</option>
          )}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-medium uppercase tracking-wider text-sidebar-foreground/60">业务</span>
        <select
          className={selectCls}
          value={agent?.id ?? ''}
          onChange={(e) => setAgent(e.target.value)}
          disabled={!line?.agents.length}
        >
          {line?.agents.length ? (
            line.agents.map((a) => (
              <option key={a.id} value={a.id}>{a.name}</option>
            ))
          ) : (
            <option value="">暂无业务</option>
          )}
        </select>
      </label>
    </div>
  )
}

const nav = [
  { group: 'L0 平台', items: [
    {
      href: '/lines',
      label: '产线管理',
      icon: Building2,
      children: [
        { href: '/lines', label: '产线与 Agent 配置', icon: Building2 },
        { href: '/lines/contract', label: '仿真契约注册台', icon: FileCheck2 },
      ],
    },
    { href: '/capabilities', label: '评测能力注册', icon: Cpu },
  ] },
  { group: 'L1 资产', items: [
    { href: '/datasets', label: '数据集 / Case', icon: Database },
    { href: '/field-dict', label: '字段字典', icon: BookA },
    { href: '/scorers', label: '维度与评分器', icon: Scale },
  ] },
  { group: 'L3 执行', items: [
    { href: '/simulations', label: '仿真与快照', icon: Snowflake },
    { href: '/experiments', label: '实验与评测', icon: FlaskConical },
  ] },
  { group: 'L5 消费与对齐', items: [
    { href: '/dashboard', label: '数据看板', icon: Gauge },
    { href: '/review', label: '核对看板', icon: Microscope },
    { href: '/annotation', label: '标注工作台', icon: PenTool },
    { href: '/export', label: '报告 / 导出', icon: FileDown },
  ] },
  { group: 'L6 模型', items: [
    { href: '/models', label: '模型服务', icon: Server },
  ] },
]

function UserFooter() {
  const router = useRouter()
  const { user, loading, logout, isLoggedIn } = useAuth()

  const onLogout = async () => {
    await logout()
    // 登出后显式跳登录页：仅清状态的话当前这屏不会自动跳走
    router.replace('/login')
  }

  if (loading) {
    return (
      <div className="border-t border-sidebar-border px-3 py-3 text-[11px] text-sidebar-foreground/50">
        检查登录状态…
      </div>
    )
  }

  if (!isLoggedIn) {
    return (
      <div className="border-t border-sidebar-border px-3 py-3">
        <Link
          href="/login"
          className="flex h-8 items-center justify-center rounded-md bg-sidebar-primary text-xs font-medium text-sidebar-primary-foreground hover:opacity-90"
        >
          去登录
        </Link>
      </div>
    )
  }

  const initial = (user?.name || '?').slice(0, 1).toUpperCase()

  return (
    <div className="border-t border-sidebar-border px-3 py-3">
      <div className="flex items-center gap-2">
        {user?.avatarUrl ? (
          // 飞书头像是外部域名，用原生 img 避免 next/image 域名白名单配置
          <img src={user.avatarUrl} alt="" className="size-7 shrink-0 rounded-full object-cover" />
        ) : (
          <div className="flex size-7 shrink-0 items-center justify-center rounded-full bg-sidebar-accent text-[11px] font-semibold">
            {initial}
          </div>
        )}
        <div className="min-w-0 flex-1 leading-tight">
          <div className="truncate text-xs font-medium text-sidebar-accent-foreground">{user?.name}</div>
          {user?.email && (
            <div className="truncate text-[10px] text-sidebar-foreground/50" title={user.email}>
              {user.email}
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={() => void onLogout()}
          title="退出登录"
          className="shrink-0 rounded p-1 text-sidebar-foreground/50 transition-colors hover:bg-sidebar-accent/60 hover:text-sidebar-accent-foreground"
        >
          <LogOut className="size-3.5" aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname()

  // 登录页与回跳页是全屏独立页面，不套侧边栏
  if (pathname.startsWith('/login') || pathname.startsWith('/auth/')) {
    return <>{children}</>
  }

  let i = -1
  return (
    <div className="flex min-h-dvh">
      <aside className="sticky top-0 flex h-dvh w-56 shrink-0 flex-col bg-sidebar text-sidebar-foreground">
        <div className="flex items-center gap-2 border-b border-sidebar-border px-4 py-4">
          <div className="flex size-7 items-center justify-center rounded-md bg-sidebar-primary font-mono text-xs font-bold text-sidebar-primary-foreground">
            EV
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold text-sidebar-accent-foreground">评测平台</div>
          </div>
        </div>
        <ScopeSwitcher />
        <nav aria-label="主导航" className="flex-1 overflow-y-auto px-2 py-3">
          {nav.map((g) => (
            <div key={g.group} className="mb-4">
              <div className="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-wider text-sidebar-foreground/60">{g.group}</div>
              <ul className="flex flex-col gap-0.5">
                {g.items.map((item) => {
                  i += 1
                  const isParentActive = pathname.startsWith(item.href)
                  const Icon = item.icon
                  const hasChildren = Boolean(item.children?.length)

                  return (
                    <li key={item.href} className="flex flex-col gap-0.5">
                      <Link
                        href={item.href}
                        aria-current={pathname === item.href ? 'page' : undefined}
                        className={cn(
                          'flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm transition-colors',
                          pathname === item.href || (isParentActive && !hasChildren)
                            ? 'bg-sidebar-accent text-sidebar-accent-foreground font-semibold'
                            : 'hover:bg-sidebar-accent/60 hover:text-sidebar-accent-foreground',
                        )}
                      >
                        <span className={cn('w-3 font-mono text-[10px]', isParentActive ? 'text-sidebar-primary' : 'text-sidebar-foreground/40')}>{i}</span>
                        <Icon className="size-4 shrink-0" aria-hidden="true" />
                        <span className="truncate flex-1">{item.label}</span>
                        {hasChildren && (
                          <ChevronDown className={cn('size-3.5 text-sidebar-foreground/40 transition-transform duration-200', isParentActive && 'rotate-180')} />
                        )}
                      </Link>

                      {/* 子导航展开 */}
                      {hasChildren && isParentActive && (
                        <ul className="ml-5 flex flex-col gap-0.5 border-l border-sidebar-border pl-2 my-0.5">
                          {item.children!.map((child) => {
                            const isChildActive = pathname === child.href
                            const ChildIcon = child.icon
                            return (
                              <li key={child.href}>
                                <Link
                                  href={child.href}
                                  className={cn(
                                    'flex items-center gap-2 rounded px-2 py-1 text-xs transition-colors',
                                    isChildActive
                                      ? 'bg-sidebar-primary/10 text-sidebar-primary font-bold'
                                      : 'text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-accent-foreground',
                                  )}
                                >
                                  <ChildIcon className="size-3 shrink-0" />
                                  <span className="truncate">{child.label}</span>
                                </Link>
                              </li>
                            )
                          })}
                        </ul>
                      )}
                    </li>
                  )
                })}
              </ul>
            </div>
          ))}
        </nav>
        <UserFooter />
      </aside>
      <main className="min-w-0 flex-1">{children}</main>
    </div>
  )
}
