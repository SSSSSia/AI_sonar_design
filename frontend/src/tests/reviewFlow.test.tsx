import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { App, ConfigProvider } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ReviewTab } from '../pages/session/ReviewTab'
import { reviseIr1, postReview, type Ir2 } from '../api/workflow'

vi.mock('../stores/authStore', () => ({
  useAuthStore: (select: (s: { roles: string[] }) => unknown) => select({ roles:['admin'] }),
  hasAnyRole: (roles:string[], expected:string[]) => roles.some(r => expected.includes(r)),
}))
vi.mock('../api/workflow', async original => ({
  ...await original<typeof import('../api/workflow')>(),
  reviseIr1: vi.fn().mockResolvedValue({ir1_version:4}),
  postReview: vi.fn(),
}))
vi.mock('../pages/session/CadStrategy', () => ({CadStrategy: () => null}))

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches:false, addListener() {}, removeListener() {} }))
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(window, 'getComputedStyle').mockImplementation(el => (el as HTMLElement).style)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})
const inferred = {dimension:'阵列类型',value:'线列阵',explicit:false}
function open(taskMemory?: Ir2['task_memory'], missing: string[] = [], parameters: Ir2['parameters'] = [], gaps: string[] = [], memory_review?: Ir2['memory_review']) {
  const client = new QueryClient({defaultOptions:{queries:{retry:false,staleTime:Infinity,gcTime:0}}})
  client.setQueryData(['cad-plan','s',5], {missing})
  const candidates = ['20','30'].map(value => ({name:'阵元间距',value,unit:'mm',quote:'间距为'+value+' mm',source_ref:'p'+value}))
  const tree = (version: number, sid = 's') => <ConfigProvider theme={{token:{motion:false}}}><App>
    <MemoryRouter><QueryClientProvider client={client}>
      <ReviewTab sessionId={sid} gate="gate1" paused versions={{ IR1:version, IR2:5 }} reviews={[]}
        ir1={{objectives:[inferred],sub_queries:[],missing_items:gaps,retrieved_context:[]}}
        ir2={{design_document:'',parameters,memory_review,task_memory:taskMemory,parameter_reviews:[
          {name:'阵元间距',reason:'conflict',candidates},
          {name:'护套厚度',reason:'unverified',is_formula_input:false,candidates:[{...candidates[0],name:'护套厚度'}]},
        ]}}
        ir3={null} ir4={null} onDecided={async () => {}}/>
    </QueryClientProvider></MemoryRouter>
  </App></ConfigProvider>
  const view = render(tree(3))
  return (version: number, sid = 's') => view.rerender(tree(version, sid))
}

it('同版对账保留历史预填后的手改，单独更新需求时清除并提示，不提交旧修订', async () => {
  const conditions = {device_type:'侧扫声呐拖鱼'}
  const refresh = open(undefined, [], [], ['主体半径'], [{
    id:'memory', name:'主体半径', key:'hull_radius', value:'100', unit:'mm',
    source_session_id:'old', source_ir2_version:1, status:'suggest', conditions,
    scope_check:{state:'matched', observed:conditions, changed:[], missing:[]},
  }])
  fireEvent.click(screen.getByRole('button',{name:'预填修订'}))
  fireEvent.change(await screen.findByDisplayValue('100 mm'), {target:{value:'120 mm'}})
  refresh(3)
  expect(screen.getByDisplayValue('120 mm')).toBeTruthy()
  refresh(4)
  expect(await screen.findByText(/未提交的修改已清除/)).toBeTruthy()
  expect(screen.queryByDisplayValue('120 mm')).toBeNull()
  expect(reviseIr1).not.toHaveBeenCalled()
})

it('换会话时即使版本号相同也不会带入原审阅意见', async () => {
  const refresh = open()
  fireEvent.click(screen.getByText('审阅方案'))
  const comment = await screen.findByPlaceholderText('记录核对依据或备注')
  fireEvent.change(comment, {target:{value:'旧会话需补查'}})
  refresh(3, 'another')
  expect(await screen.findByText(/未提交的修改已清除/)).toBeTruthy()
  expect(screen.queryByDisplayValue('旧会话需补查')).toBeNull()
  expect(postReview).not.toHaveBeenCalled()
})

it('本次文字依据默认折叠，按出处显示工况与限制原句，不触发修订或审批', () => {
  const notes = [
    { topic: '工作环境', quote: '在浅水区作业。', source_ref: 'IR0.raw_text', start: 0 },
    { topic: '安装限制', quote: '不允许遮挡阵面。\n需保留  5 mm 间隙。', source_ref: '安装手册#第3页', start: 12 },
  ]
  open({ notes })
  const summary = screen.getByText('本次设计文字依据 · 2 条')
  const panel = summary.closest('details')
  expect(panel?.open).toBe(false)
  fireEvent.click(summary)
  expect(panel?.open).toBe(true)
  expect(screen.getByText(/不计入已核参数或跨会话偏好/)).toBeTruthy()
  const rows = screen.getAllByRole('figure')
  expect(rows[0].textContent).toContain('本次用户描述 · 第 1 个字符起')
  expect(rows[1].textContent).toContain('安装手册#第3页 · 片段内第 13 个字符起')
  notes.forEach((note, index) => {
    expect(rows[index].textContent).toContain(note.topic)
    expect(rows[index].querySelector('blockquote')?.textContent).toBe(note.quote)
  })
  expect(reviseIr1).not.toHaveBeenCalled()
  expect(postReview).not.toHaveBeenCalled()
})

it.each([undefined, { notes: [] }])('旧快照及空摘录隐藏文字依据（%j）', memory => {
  open(memory)
  expect(screen.queryByText(/本次设计文字依据/)).toBeNull()
})

it('多值冲突禁批，说明应退回补查或人工重算',async () => {
  open()
  fireEvent.click(screen.getByText('审阅方案'))
  const approve = await screen.findByText('批准并开始建模')
  expect(approve.closest('button')?.disabled).toBe(true)
  expect(screen.getByText(/方案中有冲突值/)).toBeTruthy()
  expect(postReview).not.toHaveBeenCalled()
})

it('配方缺项自动展开，冲突项仍然禁止批准', async () => {
  open(undefined, ['护套厚度（mm）'])
  expect(screen.getByText(/1 项取值冲突，1 项模板缺项/)).toBeTruthy()
  expect(screen.getByText('护套厚度 · 建模配方缺项').closest('details')?.open).toBe(true)
  fireEvent.click(screen.getByText('审阅方案'))
  expect((await screen.findByText('批准并开始建模')).closest('button')?.disabled).toBe(true)
  expect(screen.getByText(/方案中有冲突值/)).toBeTruthy()
  expect(postReview).not.toHaveBeenCalled()
})

it('人工核对带上两个版本与新单位，确认前没有写入，既有推断不提升',async () => {
  open()
  fireEvent.click(screen.getByRole('button',{name:'核对 阵元间距 20 mm'}))
  const input = await screen.findByDisplayValue('20 mm')
  fireEvent.change(input, {target:{value:'25 mm'}})
  expect(reviseIr1).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('确认并重算方案'))
  await waitFor(() => expect(reviseIr1).toHaveBeenCalledTimes(1))
  expect(reviseIr1).toHaveBeenCalledWith('s',{
    expected_ir1_version:3, expected_ir2_version:5,
    objectives:[{dimension:'阵元间距',value:'25 mm',explicit:true},inferred],
    missing_items:[],reason:'人工核对修订',
  })
  expect(postReview).not.toHaveBeenCalled()
})

it('单一文献参考值需人工选择，确认前不写入，不提升其他推断', async () => {
  open(undefined, [], [{id:'P-001', name:'主体外径', value:200, unit:'mm', source_type:'case',
    source_ref:'手册#第3页', derivation:'原文', confidence:'high', trace_id:'t'}], ['主体外径','主体外径的取值范围'])
  expect(screen.getByText(/待确认值不参与计算和建模/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', {name:'核对取值 主体外径'}))
  expect(await screen.findByDisplayValue('200 mm')).toBeTruthy()
  expect(reviseIr1).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('确认并重算方案'))
  await waitFor(() => expect(reviseIr1).toHaveBeenCalledWith('s', expect.objectContaining({
    expected_ir1_version:3, expected_ir2_version:5,
    missing_items:['主体外径的取值范围'],
    objectives:[{dimension:'主体外径',value:'200 mm',explicit:true}, inferred],
  })))
  expect(postReview).not.toHaveBeenCalled()
})


it('历史值只预填可编辑的修订，本人确认后才按当前版本重算，不自动通过审批', async () => {
  const conditions = {device_type:'侧扫声呐拖鱼'}
  open(undefined, [], [], ['主体半径'], [{
    id:'memory', name:'主体半径', key:'hull_radius', value:'100', unit:'mm',
    source_session_id:'old', source_ir2_version:1, status:'suggest', conditions,
    scope_check:{state:'matched', observed:conditions, changed:[], missing:[]},
  }])
  fireEvent.click(screen.getByRole('button',{name:'预填修订'}))
  const value = await screen.findByDisplayValue('100 mm')
  expect(reviseIr1).not.toHaveBeenCalled()
  fireEvent.change(value, {target:{value:'120 mm'}})
  fireEvent.click(screen.getByText('确认并重算方案'))
  await waitFor(() => expect(reviseIr1).toHaveBeenCalledWith('s', expect.objectContaining({
    expected_ir1_version:3, expected_ir2_version:5, missing_items:[],
    objectives:[{dimension:'主体半径',value:'120 mm',explicit:true},inferred],
  })))
  expect(postReview).not.toHaveBeenCalled()
})
