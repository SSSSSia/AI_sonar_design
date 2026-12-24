import { useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { App, ConfigProvider } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { PersonalPreferences } from '../components/PersonalPreferences'
import { TaskEvidence } from '../pages/session/MemoryReview'
import { RetrievalTrace } from '../pages/session/RetrievalTrace'
import { ReportTab } from '../pages/session/ReportTab'
import { useAuthStore } from '../stores/authStore'
import { defaults, type Preferences } from '../api/preferences'
import { http, ApiError } from '../api/client'

vi.mock('../components/EChart', () => ({ default: () => null, CHART_COLORS: [] }))

const custom: Preferences = { reportFormat: 'docx', expandEvidence: true, expandTrace: true, version: 7 }
const endpoint = '/workflow/preferences'
const evidence = () => screen.getByText(/本次设计文字依据/).closest('details')!
const trace = () => screen.getByText(/检索轨迹 ·/).closest('details')!
const buttons = () => screen.getAllByRole('button', { hidden: true })
  .map(b => b.textContent).filter(t => /^(批准版|工作稿)/.test(t ?? ''))
const pdfFirst = ['工作稿 PDF','工作稿 Word','批准版 PDF','批准版 Word']
const wordFirst = ['工作稿 Word','工作稿 PDF','批准版 Word','批准版 PDF']
const save = () => screen.getByText('保存偏好').closest('button')!
const dialog = () => within(screen.getByRole('dialog', { hidden: true }))

let client: QueryClient
function Workspace() {
  const owner = useAuthStore(s => s.username)
  const [editing, edit] = useState(false)
  return <ConfigProvider theme={{ token: { motion: false } }}><App>
    <MemoryRouter><QueryClientProvider client={client}>
      <button onClick={() => edit(true)}>个人偏好</button>
      <PersonalPreferences key={owner} open={editing} onClose={() => edit(false)}>
        <ReportTab sessionId="s" ir4={null} ir5={null} ir3={null} ir2Ready reviews={[]} onDecided={vi.fn()}/>
        <TaskEvidence memory={{ notes: [{topic:'安装', quote:'壁厚需要核查', source_ref:'IR0.raw_text', start:0}] }}/>
        <RetrievalTrace ir1={{objectives:[], missing_items:[], sub_queries:['尺寸'], retrieved_context:[],
          retrieval_trace:[{query:'尺寸',status:'empty',decision:'review',stop_reason:'unavailable',attempts:[],evidence_indices:[]}]}}/>
      </PersonalPreferences>
    </QueryClientProvider></MemoryRouter>
  </App></ConfigProvider>
}

function start() {
  const get = vi.spyOn(http, 'get').mockResolvedValue({ data: defaults })
  const post = vi.spyOn(http, 'post').mockResolvedValue({ data: { ...custom, version: 1 } })
  return {get,post}
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  useAuthStore.setState({ username:'alice', roles:['viewer'] })
  vi.stubGlobal('matchMedia', () => ({matches:false, addListener() {}, removeListener() {}}))
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(window,'getComputedStyle').mockImplementation(el => (el as HTMLElement).style)
})
afterEach(() => {
  cleanup()
  client.clear()
  localStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('在一个账号下共用读取结果，保存成功后才更新工作稿、批准版和两处展开状态，不自动下载', async () => {
  const {get,post} = start()
  render(<Workspace />)
  fireEvent.click(screen.getByText('个人偏好'))
  fireEvent.click(await screen.findByText('Word'))
  fireEvent.click(dialog().getByLabelText('默认展开文字依据'))
  fireEvent.click(dialog().getByLabelText('默认展开检索轨迹'))
  expect(buttons()).toEqual(pdfFirst)
  expect(evidence().open).toBe(false)
  expect(trace().open).toBe(false)
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(save())
  await waitFor(() => expect(buttons()).toEqual(wordFirst))
  expect(evidence().open).toBe(true)
  expect(trace().open).toBe(true)
  expect(post).toHaveBeenCalledTimes(1)
  expect(post).toHaveBeenCalledWith(endpoint, {...custom, version: 0})
  expect(get).toHaveBeenCalledTimes(1)
  expect(get).toHaveBeenCalledWith(endpoint, { signal: expect.any(AbortSignal) })
  expect((screen.getByText('批准版 Word').closest('button')!).disabled).toBe(true)
  fireEvent.click(screen.getByText('尺寸'))
  expect(screen.getByText('尺寸').closest('details')?.open).toBe(true)
  expect(trace().open).toBe(true)
})

it('取消恢复默认值后保留后端设置，重新打开时丢弃草稿', async () => {
  const {get,post} = start()
  get.mockResolvedValueOnce({data:custom})
  render(<Workspace />)
  fireEvent.click(screen.getByText('个人偏好'))
  fireEvent.click(await screen.findByText('恢复默认值'))
  expect(save().disabled).toBe(false)
  fireEvent.click(dialog().getByText(/取\s*消/))
  expect(post).not.toHaveBeenCalled()
  expect(buttons()).toEqual(wordFirst)
  fireEvent.click(screen.getByText('个人偏好'))
  expect(save().disabled).toBe(true)
})

it('异步读取不覆盖手动开合，换账号不继承历史设置',async () => {
  const {get} = start()
  let resolve!: (r: {data: Preferences}) => void
  get.mockReturnValueOnce(new Promise(r => {resolve = r}))
  render(<Workspace />)
  const summary = screen.getByText(/本次设计文字依据/)
  fireEvent.click(summary)
  fireEvent.click(summary)
  resolve({ data: custom })
  await waitFor(() => expect(buttons()).toEqual(wordFirst))
  expect(trace().open).toBe(true)
  expect(evidence().open).toBe(false)
  act(() => useAuthStore.setState({username:'bob'}))
  expect(buttons()).toEqual(pdfFirst)
  expect(trace().open).toBe(false)
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
})

it('无法读取时安全降级并禁止覆写，重试成功后按最新版本保存', async () => {
  const {get,post} = start()
  get.mockRejectedValueOnce(new Error('unavailable')).mockResolvedValueOnce({ data:custom })
  post.mockResolvedValueOnce({ data:{ ...defaults, version:8 } })
  render(<Workspace />)
  fireEvent.click(screen.getByText('个人偏好'))
  expect(await screen.findByText('暂时无法读取个人偏好')).toBeTruthy()
  expect(save().disabled).toBe(true)
  expect(buttons()).toEqual(pdfFirst)
  fireEvent.click(screen.getByText('重新加载'))
  fireEvent.click(await screen.findByText('恢复默认值'))
  fireEvent.click(save())
  await waitFor(() => expect(post).toHaveBeenCalledWith(endpoint, { ...defaults, version:7 }))
})

it('版本冲突时不覆盖，主动重新加载后使用其他设备保存的值',async () => {
  const {get,post} = start()
  post.mockRejectedValueOnce(new ApiError(409,'conflict'))
  render(<Workspace />)
  fireEvent.click(screen.getByText('个人偏好'))
  fireEvent.click(await screen.findByText('Word'))
  fireEvent.click(save())
  expect(await screen.findByText(/其他页面已更新偏好/)).toBeTruthy()
  expect(save().disabled).toBe(true)
  expect(buttons()).toEqual(pdfFirst)
  get.mockResolvedValueOnce({ data:custom })
  fireEvent.click(screen.getByText('放弃修改并重新加载'))
  await waitFor(() => expect(buttons()).toEqual(wordFirst))
  expect(post).toHaveBeenCalledTimes(1)
})

it('保存结果未确认时不更新页面，保留草稿供重试',async () => {
  const {post} = start()
  post.mockRejectedValueOnce(new Error('offline'))
  render(<Workspace />)
  fireEvent.click(screen.getByText('个人偏好'))
  fireEvent.click(await screen.findByText('Word'))
  fireEvent.click(save())
  await screen.findByText(/保存未确认/)
  expect(buttons()).toEqual(pdfFirst)
  expect(save().disabled).toBe(false)
  expect(post).toHaveBeenCalledTimes(1)
})

it('前一个账号的迟到保存结果不更新新账号',async () => {
  const {post} = start()
  let resolve!: (r: {data: Preferences}) => void
  post.mockReturnValueOnce(new Promise(r => {resolve = r}))
  render(<Workspace />)
  fireEvent.click(screen.getByText('个人偏好'))
  fireEvent.click(await screen.findByText('Word'))
  fireEvent.click(save())
  act(() => useAuthStore.setState({username:'bob'}))
  await act(async () => resolve({ data:custom }))
  expect(buttons()).toEqual(pdfFirst)
  expect(trace().open).toBe(false)
  expect(screen.queryByText('个人偏好已保存')).toBeNull()
})
