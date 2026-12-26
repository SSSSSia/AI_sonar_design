import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { App, ConfigProvider } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DocumentsTab } from '../pages/kb/DocumentsTab'
import { ConfirmSwitch } from '../pages/kb/ConfirmSwitch'
import * as kb from '../api/kb'

vi.mock('../stores/authStore', () => ({
  useAuthStore: (select: (s: { roles: string[] }) => unknown) => select({ roles: ['admin'] }),
}))
vi.mock('../api/kb', () => ({
  listBases: async () => ({ bases: [] }),
  listDocuments: vi.fn(),
  listCleanupJobs: vi.fn(),
  retryCleanup: vi.fn(),
  uploadDocument: vi.fn(),
  chunkDocument: vi.fn(),
  startExtract: vi.fn(),
  startBuild: vi.fn(),
  getTask: async () => ({ state: 'STARTED' }),
  getBuildTask: async () => ({ state: 'STARTED' }),
}))

const doc = (id:string, status='chunked', extractions=0): kb.KbDocument => ({
  doc_id:id, filename:id + '.pdf', status, chunks:4, format:'pdf', extractions,
})
const files = [doc('A'),doc('B','extracted',7),doc('C','indexed',1),doc('D','extracting'),doc('E','parsed')]
const button = (name:RegExp) => screen.getByText(name).closest('button')!
const dialog = () => within(screen.getByRole('dialog',{hidden:true}))
const cancel = () => fireEvent.click(dialog().getByText(/取\s*消/))
const row = (name:string) => within(screen.getByText(name + '.pdf').closest('tr')!)
let client: QueryClient
async function setup() {
  client = new QueryClient({defaultOptions:{queries:{retry:false, gcTime:0}}})
  client.setQueryData(['kb-docs','all'],{documents:files})
  const result = render(<ConfigProvider theme={{token:{motion:false}}}><App>
    <QueryClientProvider client={client}><DocumentsTab pool /></QueryClientProvider>
  </App></ConfigProvider>)
  await screen.findByText('A.pdf')
  return result
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches:false, addListener() {}, removeListener() {} }))
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  // 不依赖布局尺寸，避免 jsdom 为表格每个元素解析整份组件库样式。
  vi.spyOn(window, 'getComputedStyle').mockImplementation(el => (el as HTMLElement).style)
  vi.mocked(kb.listDocuments).mockResolvedValue({documents:files})
  vi.mocked(kb.listCleanupJobs).mockResolvedValue({pending:[]})
  vi.mocked(kb.startExtract).mockResolvedValue({doc_id:'A',task_id:'x'})
  vi.mocked(kb.startBuild).mockResolvedValue({state:'PENDING',task_id:'b'})
})
afterEach(() => {
  cleanup()
  client?.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('知识库操作确认', { timeout: 30000 }, () => {
  it('已删除的文档保留清理入口，确认重试后更新待清理清单', async () => {
    vi.mocked(kb.listCleanupJobs).mockResolvedValueOnce({pending:[
      {doc_id:'old',filename:'old.pdf',remaining:['graph'],touched_at:'2026-01-01',attempts:1},
    ]})
    vi.mocked(kb.retryCleanup).mockResolvedValue({doc_id:'old',cleanup:{graph:1},remaining:[]})
    await setup()
    expect(await screen.findByText(/old.pdf · 图谱引用/)).toBeTruthy()
    fireEvent.click(button(/重试清理/))
    expect(kb.retryCleanup).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByText('确认重试'))
    await waitFor(() => expect(kb.retryCleanup).toHaveBeenCalledWith('old'))
    await waitFor(() => expect(screen.queryByText(/old.pdf · 图谱引用/)).toBeNull())
  })
  it('首次抽取可取消，重抽提示覆盖，明确提交后仅调用一次',async () => {
    await setup()
    fireEvent.click(button(/^抽\s*取$/))
    expect(dialog().getByText('A.pdf')).toBeTruthy()
    expect(dialog().getByText(/4 个分块/)).toBeTruthy()
    cancel()
    fireEvent.click(row('B').getByText(/重\s*抽/))
    expect(dialog().getByText(/7 条抽取记录及审核状态/)).toBeTruthy()
    cancel()
    expect(kb.startExtract).not.toHaveBeenCalled()
    fireEvent.click(button(/^抽\s*取$/))
    const submit = dialog().getByText('开始抽取').closest('button')!
    fireEvent.click(submit)
    fireEvent.click(submit)
    await waitFor(()=>expect(kb.startExtract).toHaveBeenCalledTimes(1))
    expect(kb.startExtract).toHaveBeenCalledWith('A')
  })
  it('分块、索引、重建关闭时不执行，批量构建仅提交确认过的未索引文档',async () => {
    await setup()
    for (const [id,name] of [['E',/分\s*块/],['A',/索\s*引/],['C',/重\s*建/]] as const) {
      fireEvent.click(row(id).getByText(name))
      expect(dialog().getByText(id+'.pdf')).toBeTruthy()
      fireEvent.click(screen.getByRole('dialog',{hidden:true}).querySelector('.ant-modal-close')!)
    }
    expect(kb.chunkDocument).not.toHaveBeenCalled()
    fireEvent.click(button(/构建当前列表索引/))
    expect(dialog().getByText(/2 份文档/)).toBeTruthy()
    expect(dialog().getByText(/A\.pdf/)).toBeTruthy()
    expect(dialog().getByText(/B\.pdf/)).toBeTruthy()
    expect(dialog().queryByText(/C\.pdf/)).toBeNull()
    expect(kb.startBuild).not.toHaveBeenCalled()
    fireEvent.click(dialog().getByText('构建索引').closest('button')!)
    await waitFor(()=>expect(kb.startBuild).toHaveBeenCalledWith(['A','B']))
  })
  it('弹窗打开期间若刷新后已有抽取记录，不能按首次抽取提交',async () => {
    await setup()
    fireEvent.click(button(/^抽\s*取$/))
    client.setQueryData(['kb-docs','all'],{documents:[doc('A','extracted',3)]})
    await screen.findByText(/文档状态已变化/)
    const submit = dialog().getByText('开始抽取').closest('button')! as HTMLButtonElement
    expect(submit.disabled).toBe(true)
    fireEvent.click(submit)
    expect(kb.startExtract).not.toHaveBeenCalled()
  })
  it('一次选择多个文件只弹一次，取消时不上传也不分块',async () => {
    const { container } = await setup()
    const batch = [new File(['a'],'one.txt'), new File(['b'],'two.txt')]
    fireEvent.change(container.querySelector('input[type=file]')!,{target:{files:batch}})
    await screen.findByRole('dialog',{hidden:true})
    expect(dialog().getByText(/one\.txt/)).toBeTruthy()
    expect(dialog().getByText(/two\.txt/)).toBeTruthy()
    cancel()
    expect(kb.uploadDocument).not.toHaveBeenCalled()
    expect(kb.chunkDocument).not.toHaveBeenCalled()
  })
  it('列表开关需二次确认，并传递目标状态',async () => {
    const save = vi.fn(async () => {})
    render(<ConfigProvider theme={{token:{motion:false}}}>
      <ConfirmSwitch name="测试条目" checked description="操作影响" onConfirm={save} />
    </ConfigProvider>)
    const toggle = screen.getByRole('switch')
    fireEvent.click(toggle)
    fireEvent.click(await screen.findByRole('button',{name:/取\s*消/}))
    expect(save).not.toHaveBeenCalled()
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(toggle)
    fireEvent.click(await screen.findByRole('button',{name:'确认停用'}))
    await waitFor(()=>expect(save).toHaveBeenCalledWith(false))
  })
})
