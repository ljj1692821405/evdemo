'use client'

import useSWR from 'swr'
import { simJobs as fallbackJobs, type SimJob, type SimJobStatus } from './mock-data'
import { useScope } from './tenant-store'
import {
  createTask,
  deleteTask,
  getFlows,
  getTasks,
  type FlowDTO,
  type TaskDTO,
  type TaskStatus,
} from './api-client'

/**
 * 仿真任务 store：把后端真实的 /api/tasks 接进前端。
 *
 * 设计沿用 dataset-store 的成熟套路：
 * - SWR 拉取 + 运行中自动轮询（后端是异步执行，必须轮询查进度）
 * - 后端不可用（没启动 / 没建库）时回退到 mock 列表，界面不空白
 *   但会打上 degraded 标记，由视图层显式提示"这是示例数据"，
 *   避免把 mock 里的脚本名当成真实任务看（之前就踩过这个坑）
 * - 保留 SimJob 这个前端类型，视图层一行不用改
 *
 * 前后端分离约定：流程（flow）与它的仿真参数都由后端 /api/flows 提供，
 * 前端不再硬编码流程名或超时/重试等运行参数。
 */

export const DEFAULT_FLOW_ID = 'flow_default_sim'

const swrOptions = { revalidateOnFocus: false, keepPreviousData: true }

/** 后端任务状态 → 前端 SimJobStatus。两边枚举已对齐，cancelled 归到 failed 展示。 */
function mapStatus(s: TaskStatus): SimJobStatus {
  if (s === 'cancelled') return 'failed'
  return s as SimJobStatus
}

/** 后端 TaskDTO → 前端 SimJob，补齐视图需要但后端没有的字段。 */
function taskToJob(t: TaskDTO, flowName?: string): SimJob {
  return {
    id: t.taskId,
    datasetId: '', // 后端任务不绑数据集概念
    flowId: t.flowId,
    flowName,
    script: t.flowId, // 兼容旧字段：视图在 mock 回退时仍按 script 显示
    status: mapStatus(t.status),
    done: t.completedCases,
    total: t.totalCases,
    failed: t.failedCases,
    startedAt: t.createdAt ? t.createdAt.slice(5, 16) : '刚刚',
    errors: [],
  }
}

type JobsPayload = { jobs: SimJob[]; degraded: boolean }

async function fetchJobs(
  agentId: string,
  lineId: string,
  flowNames: Map<string, string>,
): Promise<JobsPayload> {
  try {
    const tasks = await getTasks({ limit: 50, agentId, lineId })
    return { jobs: tasks.map((t) => taskToJob(t, flowNames.get(t.flowId))), degraded: false }
  } catch {
    // 后端不可用：回退 mock，保证页面可用（和 dataset-store 的回退种子同思路）
    return { jobs: fallbackJobs, degraded: true }
  }
}

async function fetchFlows(agentId: string, lineId: string): Promise<FlowDTO[]> {
  try {
    return await getFlows(agentId, lineId)
  } catch {
    return []
  }
}

export function useSimulations() {
  const { agent, line } = useScope()
  const agentId = agent?.id ?? ''
  const lineId = line?.id ?? ''
  const jobsKey = `sim-tasks:${lineId}:${agentId}`
  const flowsKey = `sim-flows:${lineId}:${agentId}`

  // 流程列表要先拿到，才能把 flowId 翻成流程名
  const { data: flows, isLoading: flowsLoading } = useSWR<FlowDTO[]>(
    flowsKey,
    () => fetchFlows(agentId, lineId),
    swrOptions,
  )
  const flowNames = new Map((flows ?? []).map((f) => [f.flow_id, f.name]))

  const { data, mutate } = useSWR<JobsPayload>(
    jobsKey,
    () => fetchJobs(agentId, lineId, flowNames),
    {
      ...swrOptions,
      // 有任务在跑时每 2s 轮询一次后端进度；都结束了就停
      refreshInterval: (d) =>
        (d?.jobs ?? []).some((j) => j.status === 'running' || j.status === 'pending') ? 2000 : 0,
    },
  )

  const jobs = data?.jobs ?? []

  return {
    jobs,
    loading: !data,
    /** true 表示列表是 mock 示例数据（后端不可用），视图需要显式提示 */
    degraded: data?.degraded ?? false,
    reload: () => mutate(),

    /** 流程列表（含 simulation_config），供视图展示真实运行参数 */
    flows: flows ?? [],
    flowsLoading,

    /** 提交一个真实仿真任务：POST /api/tasks，立即刷新列表开始轮询 */
    submit: async (cases: Array<Record<string, unknown>>, flowId: string = DEFAULT_FLOW_ID) => {
      await createTask({
        flowId,
        inputData: cases,
        agentId,
        lineId,
      })
      await mutate()
    },

    /** 彻底删除仿真任务及关联明细结果 */
    remove: async (taskId: string) => {
      await deleteTask(taskId)
      await mutate()
    },
  }
}

