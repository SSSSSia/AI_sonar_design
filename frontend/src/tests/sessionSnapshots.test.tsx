import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { DesignSession } from '../api/types'
import { get } from '../api/client'
import { useSessionSnapshots } from '../hooks/useSessionSnapshots'

vi.mock('../api/client', () => ({ get: vi.fn(), post: vi.fn() }))

const session: DesignSession = {
  id: 's', projectId: 'p', title: 'test', currentStage: 'A1', pipelineStatus: 'running',
  createdAt: '', updatedAt: '1',
}
const base = '/workflow/sessions/s/irs/'
const http = vi.mocked(get)

function setup(initial = session) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 5000 } } })
  const hook = renderHook(s => useSessionSnapshots(s, true), {
    initialProps: initial,
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  })
  const refresh = () => act(async () => { await client.invalidateQueries({ queryKey: ['ir', 's'] }) })
  return { ...hook, refresh }
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  http.mockReset()
})

function server(versions: Record<string, number>) {
  http.mockImplementation(async url => {
    const [type, path, version] = url.slice(base.length).split('/')
    if (path !== 'versions') throw Error('不应直接取未确认存在的最新快照')
    const head = versions[type]
    if (!version) {
      if (!head) return []
      if (head < 0) return [{ version: -head, invalidated: true }, { version: 1, invalidated: false }]
      return [{ version: head, invalidated: false }]
    }
    return { ir_type: type, version: Number(version), created_by: 'A' + type[2], invalidated: false, content: {} }
  })
}

it('A1 未产出只查 IR0 和 IR1 的版本，30 秒轮询发现已落库结果后检查恢复条件', async () => {
  vi.useFakeTimers()
  const versions = { IR0: 1, IR1: 0 }
  server(versions)
  const { result } = setup()
  const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
  await tick(10)
  await tick(10)
  expect(http.mock.calls.map(([url]) => url)).toEqual([
    base + 'IR0/versions', base + 'IR1/versions', base + 'IR0/versions/1',
  ])
  expect(result.current.snapshots[0]?.version).toBe(1)
  expect(result.current.canRecover).toBe(false)
  versions.IR1 = 2
  await tick(30_000)
  await tick(10)
  await tick(10)
  expect(result.current.snapshots[1]?.version).toBe(2)
  expect(result.current.canRecover).toBe(true)
  expect(http.mock.calls.filter(([url]) => url.includes('IR0'))).toHaveLength(2)
})

it('刷新时不重复下载相同正文，失效版本不回退，重算后只展示新版本', async () => {
  const versions = { IR2: 2 }
  server(versions)
  const { result, refresh, rerender } = setup({ ...session, currentStage: 'gate1', pipelineStatus: 'paused' })
  await waitFor(() => expect(result.current.snapshots[2]?.version).toBe(2))
  await refresh()
  expect(http.mock.calls.filter(([url]) => url.endsWith('/versions/2'))).toHaveLength(1)
  versions.IR2 = -2
  await refresh()
  await waitFor(() => expect(result.current.snapshots[2]).toBeUndefined())
  expect(http).not.toHaveBeenCalledWith(base + 'IR2/versions/1')
  versions.IR2 = 3
  await refresh()
  await waitFor(() => expect(result.current.snapshots[2]?.version).toBe(3))
  rerender({ ...session, updatedAt: '2' })
  expect(result.current.snapshots[2]).toBeUndefined()
})

it('投入恢复前检查下游，已有校验则不恢复，也不提前加载校验正文', async () => {
  server({ IR2: 1, IR3: 1, IR4: 1 })
  const { result } = setup({ ...session, currentStage: 'A3' })
  await waitFor(() => expect(result.current.snapshots[3]?.version).toBe(1))
  expect(http).toHaveBeenCalledWith(base + 'IR4/versions')
  expect(http).not.toHaveBeenCalledWith(base + 'IR4/versions/1')
  expect(result.current.canRecover).toBe(false)
})

it('旧会话按各版本独立读取，校验查询失败不当作未校验，刷新后再判断', async () => {
  server({ IR3: 7, IR5: 2 })
  const { result, refresh } = setup({ ...session, pipelineStatus: 'completed', currentStage: null })
  await waitFor(() => expect(result.current.snapshots[5]?.version).toBe(2))
  expect(result.current.snapshots[3]?.version).toBe(7)
  expect(result.current.snapshots[0]).toBeUndefined()
  http.mockRejectedValue(Error('网络错误'))
  await refresh()
  await waitFor(() => expect(result.current.failed).toBe(true))
  expect(result.current.checkedIr4).toBe(false)
  expect(result.current.snapshots[3]).toBeUndefined()
  server({ IR3: 7 })
  await refresh()
  await waitFor(() => expect(result.current.checkedIr4).toBe(true))
  expect(result.current.failed).toBe(false)
})
