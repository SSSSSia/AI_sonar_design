import { useQueries } from '@tanstack/react-query'
import type { DesignSession } from '../api/types'
import { getIrVersion, getIrHead, type IrEnvelope } from '../api/workflow'

const types = ['IR0', 'IR1', 'IR2', 'IR3', 'IR4', 'IR5'] as const

/** 只用已落库的阶段决定查询范围，推送先到也不会提前显示下一阶段的旧产物。 */
export function useSessionSnapshots(session: DesignSession | undefined, canRetry: boolean) {
  const id = session?.id
  const stage = session?.currentStage
  const status = session?.pipelineStatus
  const active = (status === 'running' || status === 'paused') && stage && /^A[1-5]$/.test(stage)
    ? Number(stage[1]) : null
  // 已归档、失败或旧版阶段不假定快照连续存在。
  const limit = active ?? (status === 'pending' ? 0 : stage === 'gate1' ? 2 : stage === 'gate2' ? 4 : 5)
  const headQuery = (type: IrEnvelope['ir_type']) => ({
    queryKey: ['ir', id, type, status, stage, session?.updatedAt],
    queryFn: () => getIrHead(id!, type),
    enabled: !!id,
    retry: false,
  })
  const heads = useQueries({
    queries: types.slice(0, limit + 1).map((type, i) => ({
      ...headQuery(type),
      // 阶段回调及 WS 同时丢失时，仍能发现刚写入的结果。
      refetchInterval: canRetry && active === i ? 30_000 : false as const,
    })),
  })

  // 只在有恢复候选时检查后续产物。已有任一下游结果或检查失败都不能恢复。
  const checkLater = canRetry && active !== null && !!heads[active].data
  const later = useQueries({ queries: checkLater ? types.slice(limit + 1).map(headQuery) : [] })

  // 失效事件只重查版本。正文不可变，未生成、已失效和读取失败的版本不复用旧内容。
  const bodies = useQueries({
    queries: heads.map((head, i) => {
      const type = types[i]
      const version = head.isSuccess ? head.data?.version : undefined
      return {
        queryKey: ['ir-content', id, type, version],
        queryFn: () => getIrVersion(id!, type, version!),
        enabled: !!id && version != null,
        staleTime: Infinity,
        retry: false,
      }
    }),
  })
  const snapshots = bodies.map((q, i) => {
    const row = q.data
    return q.isSuccess && row && !row.invalidated && row.ir_type === types[i]
      && row.version === heads[i].data?.version ? row : undefined
  })
  return {
    snapshots,
    failed: [...heads, ...later, ...bodies].some(q => q.isError),
    canRecover: checkLater && later.every(q => q.isSuccess && !q.data),
    missingIr3: heads[3]?.isSuccess && !heads[3].data,
    checkedIr4: heads[4]?.isSuccess && (!heads[4].data || bodies[4].isSuccess),
  }
}
