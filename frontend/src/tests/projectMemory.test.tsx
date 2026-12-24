import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { App, ConfigProvider } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import * as api from '../api/designMemory'
import type { Ir2, Ir2Param, ReviewRecord } from '../api/workflow'
import { createSession } from '../api/sessions'
import { useAuthStore } from '../stores/authStore'
import { loadDraft } from '../lib/sessionDraft'
import NewSessionPage from '../pages/session/NewSessionPage'
import { approvedParams, MemoryPicker, SaveProjectMemory, useMemoryChoice } from '../pages/session/ProjectMemory'

vi.mock('../api/designMemory', () => ({ listMemory: vi.fn(), saveMemory: vi.fn(), forgetMemory: vi.fn() }))
vi.mock('../api/sessions', () => ({
  listProjects: async () => ({ records: [{ id: 'p', name: '测试项目' }] }),
  createSession: vi.fn(async () => ({id: 'new'})),
  fireEvent: vi.fn(),
}))
vi.mock('../api/kb', () => ({ listBases: async () => ({ bases: [] }) }))
vi.mock('../api/llm', () => ({
  getEngineHealth: async () => ({ broker: 'ok', status: 'ok' }),
  getLlmProvider: async () => ({ name: 'test' }),
}))

const previous: api.DesignMemory = {
  id: 'old-id', key: 'spacing', name: '阵元间距', value: '25', unit: 'mm', projectId: 'p', sessionId: 'old',
  sessionTitle: '上次方案', updatedAt: '2026-12-12T14:00:00Z', ir2Version: 1,
}
const param: Ir2Param = {
  id: 'P-001', name: '间距', value: '30', unit: 'mm', source_type: 'estimated', source_ref: 'IR1.objectives',
  derivation: '', confidence: 'high', trace_id: '1',
}
const ir2: Ir2 = { design_document: '', parameters: [param] }
const review: ReviewRecord = {
  id: 'r', gate: 'gate2', decision: 'approved', decided_at: '', annotations: [],
  metadata: JSON.stringify({ snapshot_combo: { IR2: { snapshot_id: 'ok', version: 2, valid: true, content_sha256: 'a'.repeat(64) } }, combo_policy: { ir4_overall: 'pass', exception: null } }),
}

let client: QueryClient
function Wrapper({ children }: { children: ReactNode }) {
  return <ConfigProvider theme={{ token: { motion: false } }}><App>
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  </App></ConfigProvider>
}
function Picker({ project }: { project: string }) {
  const choice = useMemoryChoice(project)
  return <>
    <MemoryPicker key={choice.scope} choice={choice} disabled={false} />
    <button disabled={choice.blocked}>提交</button>
  </>
}
function NewPage() {
  return <MemoryRouter initialEntries={['/sessions/new?project=p']}><NewSessionPage /></MemoryRouter>
}
const dialog = () => within(screen.getByRole('dialog', {hidden: true}))
const checkbox = () => screen.getByRole('checkbox', {hidden: true}) as HTMLInputElement
const submit = () => screen.getByText('提交并启动分析').closest('button')!

beforeEach(() => {
  client = new QueryClient({ defaultOptions: {queries: {retry: false, gcTime: 0}} })
  useAuthStore.setState({ username: 'alice', roles: ['designer'] })
  vi.stubGlobal('matchMedia', () => ({ matches:false, addListener() {}, removeListener() {} }))
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(window, 'getComputedStyle').mockImplementation(el => (el as HTMLElement).style)
  vi.mocked(api.listMemory).mockResolvedValue({items: [previous]})
  vi.mocked(api.forgetMemory).mockResolvedValue({forgotten: true})
})
afterEach(() => {
  cleanup()
  client.clear()
  localStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('个人项目记忆', { timeout: 25000 }, () => {
  it('仅展示最终批准版本中无冲突、唯一、明确来自需求的合法值', () => {
    const eligible = (p: Partial<Ir2Param>) => approvedParams([review], { ...ir2, parameters: [{...param, ...p}] }, 2)
    expect(eligible({})).toHaveLength(1)
    expect(eligible({name: '声速', value: 1500, unit: 'm/s'})).toHaveLength(1)
    expect(eligible({name: '声阵规模', value: 32, unit: ''})).toHaveLength(1)
    expect(eligible({name: '阵元数量', value: 2.5, unit: '个'})).toEqual([])
    expect(eligible({id: 'bad'})).toEqual([])
    expect(eligible({source_type: 'retrieved'})).toEqual([])
    expect(eligible({source_ref: 'unknown'})).toEqual([])
    expect(eligible({unit: 'Hz'})).toEqual([])
    for (const value of [0, -3, '25 mm', '12-15', [25], '1e3']) expect(eligible({value})).toEqual([])
    expect(approvedParams([{...review,metadata:review.metadata!.replace('"valid":true', '"valid":false')}], ir2, 2)).toEqual([])
    expect(approvedParams([review], ir2, 3)).toEqual([])
    expect(approvedParams([{...review, decision:'rejected'}, review], ir2, 2)).toEqual([])
    expect(approvedParams([{...review,metadata:review.metadata!.replace('"pass"', '"fail"')}], ir2, 2)).toEqual([])
    expect(approvedParams([review], { ...ir2, parameters:[param, {...param,name:'阵元间距'}] }, 2)).toEqual([])
    expect(approvedParams([review], { ...ir2, parameter_reviews:[{name:'阵元间距',reason:'conflict',candidates:[]}] }, 2)).toEqual([])
  })

  it('仅拖鱼项目的已批准主体半径与主体耐压段长度可保存，提交时交由服务端回查快照', async () => {
    const parameters = [
      {...param, name: '主体半径', value: 100},
      {...param, id: 'P-002', name: '主体耐压段长度', value: 1200},
      {...param, id: 'P-003', name: '首端小端半径', value: 10},
    ]
    const options = (device_type?: string) => approvedParams([review], { ...ir2, device_type, parameters }, 2)
    expect(options()).toEqual([])
    expect(options('线列阵')).toEqual([])
    expect(options('拖鱼<错误>')).toEqual([])
    const params = options('侧扫声呐拖鱼')
    expect(params.map(row => row.key)).toEqual(['hull_radius', 'hull_length'])
    render(<SaveProjectMemory projectId="p" sessionId="s" ir2Version={2} params={params} />, {wrapper: Wrapper})
    const save = await screen.findAllByText('记住此值')
    expect(save).toHaveLength(2)
    fireEvent.click(save[1])
    await waitFor(() => expect(api.saveMemory).toHaveBeenCalledWith({
      projectId: 'p', sessionId: 's', ir2Version: 2, paramId: 'P-002', expectedId: undefined,
    }))
  })

  it('按需求优先列出相关记忆，展示来源工况，不自动勾选或填写历史数值', async () => {
    vi.mocked(api.listMemory).mockResolvedValue({ items: [previous, {
      ...previous, key: 'hull_radius', id: 'hull-id', name: '主体半径', value: '100',
      conditions: {device_type: '侧扫声呐拖鱼', frequency_hz: '30000', depth_m: '50', sound_speed_mps: '1500'},
    }] })
    render(<NewPage />, { wrapper: Wrapper })
    await screen.findByText('100 mm')
    expect(screen.getByText(/侧扫声呐拖鱼 · 频率 30 kHz · 声速 1500 m\/s · 深度 50 m/)).toBeTruthy()
    expect(screen.getByText('历史工况未记录')).toBeTruthy()
    const choices = () => screen.getAllByRole('checkbox', {hidden: true}) as HTMLInputElement[]
    expect(choices()[0].closest('label')?.textContent).toContain('阵元间距')
    const input = screen.getByLabelText('设计需求') as HTMLTextAreaElement
    fireEvent.change(input, {target: {value: '设计侧扫声呐拖鱼'}})
    await screen.findByText(/与需求相关/)
    expect(choices()[0].closest('label')?.textContent).toContain('主体半径')
    expect(choices().every(option => !option.checked)).toBe(true)
    fireEvent.click(choices()[0])
    expect(input.value).toBe('设计侧扫声呐拖鱼')
    fireEvent.change(input, {target: {value: '设计线列阵'}})
    await waitFor(() => expect(choices()[0].closest('label')?.textContent).toContain('阵元间距'))
    expect(choices().map(option => option.checked)).toEqual([false, true])
  })

  it('无记忆时说明如何保存，不伪造历史参考', async () => {
    vi.mocked(api.listMemory).mockResolvedValue({items: []})
    render(<Picker project="p" />, {wrapper: Wrapper})
    await screen.findByText(/暂无可用的个人项目记忆/)
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(api.saveMemory).not.toHaveBeenCalled()
  })

  it('选定项目后默认不勾选，提交只发送版本 ID，草稿不保存记忆', async () => {
    render(<NewPage />, { wrapper: Wrapper })
    await screen.findByText('25 mm')
    expect(checkbox().checked).toBe(false)
    fireEvent.click(checkbox())
    fireEvent.change(screen.getByLabelText('设计需求'), {target: {value:'设计一组阵元'}})
    fireEvent.change(screen.getByPlaceholderText(/如：某型/), {target: {value:'试验'}})
    const draft = loadDraft(':alice:p')
    expect(draft?.title).toBe('试验')
    expect(draft).not.toHaveProperty('memoryIds')
    await waitFor(() => expect(submit().disabled).toBe(false))
    fireEvent.click(submit())
    await waitFor(() => expect(createSession).toHaveBeenCalledWith(expect.objectContaining({
      projectId:'p', requirement:'设计一组阵元', memoryIds:['old-id'],
    })))
  })

  it('换项目后清空，原版本被他处替换时须显式清除，不能自动带入新值', async () => {
    vi.mocked(api.listMemory).mockImplementation(async p => ({ items: [{...previous, projectId: p, value: p==='p' ? '25' : '40'}] }))
    const view = render(<Picker project="p" />, {wrapper: Wrapper})
    await screen.findByText('25 mm')
    fireEvent.click(checkbox())
    view.rerender(<Picker project="b" />)
    await screen.findByText('40 mm')
    expect(checkbox().checked).toBe(false)
    view.rerender(<Picker project="p" />)
    await screen.findByText('25 mm')
    expect(checkbox().checked).toBe(false)
    fireEvent.click(checkbox())
    client.setQueryData(['project-memory','alice','p'], {items:[{...previous, id:'new-id', value:'30'}]})
    await screen.findByText(/已选记忆已替换/)
    expect((screen.getByText('提交') as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByText('清除选择'))
    expect(checkbox().checked).toBe(false)
  })

  it('记忆不可用且未选择时不影响新建会话', async () => {
    vi.mocked(api.listMemory).mockRejectedValueOnce(new Error('offline'))
    render(<NewPage />, {wrapper: Wrapper})
    await screen.findByText('个人项目记忆暂时不可用')
    await waitFor(() => expect(submit().disabled).toBe(false))
    fireEvent.click(screen.getByText('填入拖鱼示例'))
    fireEvent.click(submit())
    await waitFor(() => expect(createSession).toHaveBeenCalledTimes(1))
    expect(vi.mocked(createSession).mock.calls[0][0]).not.toHaveProperty('memoryIds')
  })

  it('取消移除无副作用，确认时按已展示的记忆 ID 移除', async () => {
    render(<Picker project="p" />, {wrapper: Wrapper})
    await screen.findByText('25 mm')
    fireEvent.click(screen.getByText(/^移\s*除$/))
    fireEvent.click(dialog().getByText(/取\s*消/))
    expect(api.forgetMemory).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText(/^移\s*除$/))
    vi.mocked(api.listMemory).mockResolvedValue({items:[]})
    fireEvent.click(dialog().getByText('确认移除'))
    await waitFor(() => expect(api.forgetMemory).toHaveBeenCalledWith('p','old-id'))
    await waitFor(() => expect(screen.queryByText('25 mm')).toBeNull())
  })

  it('替换须确认，携带原条目 ID，保存后禁用重复操作', async () => {
    render(<SaveProjectMemory projectId="p" sessionId="s" ir2Version={2} params={approvedParams([review],ir2,2)} />, {wrapper: Wrapper})
    fireEvent.click(await screen.findByText('替换记忆'))
    expect(api.saveMemory).not.toHaveBeenCalled()
    vi.mocked(api.listMemory).mockResolvedValue({items:[{...previous,id:'new-id',sessionId:'s',ir2Version:2,value:'30'}]})
    fireEvent.click(dialog().getByText('确认替换'))
    await waitFor(() => expect(api.saveMemory).toHaveBeenCalledWith({projectId:'p',sessionId:'s',ir2Version:2,paramId:'P-001',expectedId:'old-id'}))
    expect((await screen.findByText('已记住')).closest('button')!.disabled).toBe(true)
  })

  it('非设计人员不请求个人项目记忆', () => {
    useAuthStore.setState({roles:['viewer']})
    render(<Picker project="p" />, {wrapper: Wrapper})
    expect(api.listMemory).not.toHaveBeenCalled()
  })
})
