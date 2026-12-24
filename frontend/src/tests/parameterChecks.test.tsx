import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { DeviceCheck, DesignRestrictions, ParameterChecks, editedObjectives, prepareObjectives } from '../pages/session/ParameterChecks'

afterEach(cleanup)
const inferred = { dimension: '工作深度', value: 100, explicit: false }
const c = { name: '阵元间距', value: '20 mm', unit: 'mm', source_ref: 'A#p1', quote: '相邻阵元间距为20 mm。' }

describe('参数核对', () => {
  it('展示引文和候选，只在点击时请求打开核对，不重复附加单位', () => {
    const resolve = vi.fn()
    render(<ParameterChecks onResolve={resolve} items={[{name:c.name, reason:'conflict',
      candidates:[c, {...c, value:'30', source_ref:'B#p2', quote:'阵元间距为30 mm。'}]}]}/>)
    expect(screen.getByText(c.quote)).toBeTruthy()
    expect(screen.getByText('B#p2')).toBeTruthy()
    expect(resolve).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button',{name:'核对 阵元间距 20 mm'}))
    expect(resolve).toHaveBeenCalledWith(c.name,'20 mm')
    fireEvent.click(screen.getByRole('button',{name:'核对 阵元间距 30 mm'}))
    expect(resolve).toHaveBeenCalledWith(c.name,'30 mm')
  })
  it('未核实值不提供一键采用', () => {
    const resolve = vi.fn()
    render(<ParameterChecks onResolve={resolve} items={[{name:c.name,reason:'unverified',candidates:[c]}]}/>)
    expect(screen.queryByText('核对此值')).toBeNull()
    fireEvent.click(screen.getByText('手动填写'))
    expect(resolve).toHaveBeenCalledWith(c.name)
  })
  it('旧版以及只读审阅人不显示操作', () => {
    const view = render(<ParameterChecks/>)
    expect(view.container.childElementCount).toBe(0)
    view.rerender(<ParameterChecks items={[{name:c.name,reason:'conflict',candidates:[c]}]}/>)
    expect(screen.queryByRole('button')).toBeNull()
  })
  it('冲突和关键输入在前，旧快照仍展开，其余待核项折叠后仍可核对', () => {
    const resolve = vi.fn()
    const row = (name: string, is_formula_input?: boolean) => ({
      name, reason: 'unverified' as const, is_formula_input, candidates: [{ ...c, name }],
    })
    const items = [
      row('外径', false), row('旧版厚度'), row('罩壳外径', false), row('阵元间距', true),
      { ...row('声速', true), reason: 'conflict' as const }, row('阵板宽度', false),
    ]
    const view = render(<ParameterChecks items={items} missing={['罩壳外径（mm）', '阵板宽度', '外径上限（mm）', '声速']}
      onResolve={resolve} />)
    const sections = [...view.container.querySelectorAll('details')]
    expect(sections.map(el => el.querySelector('summary')?.textContent)).toEqual([
      '取值冲突 · 1 项', '优先核对 · 3 项', '未分类的待核参数 · 1 项', '其他待核参数 · 1 项',
    ])
    expect(sections.map(el => el.open)).toEqual([true, true, true, false])
    expect(within(sections[1]).getByText('罩壳外径 · 建模配方缺项')).toBeTruthy()
    expect(within(sections[1]).getByText('阵元间距 · 公式输入待核实')).toBeTruthy()
    expect(within(sections[2]).getByText('旧版厚度 · 尚未核实')).toBeTruthy()
    fireEvent.click(screen.getByText('其他待核参数 · 1 项'))
    expect(sections[3].open).toBe(true)
    expect(within(sections[3]).getByText(c.quote)).toBeTruthy()
    expect(within(sections[3]).queryByText('核对此值')).toBeNull()
    fireEvent.click(within(sections[3]).getByText('手动填写'))
    expect(resolve).toHaveBeenCalledWith('外径')
    expect(resolve).toHaveBeenCalledTimes(1)
  })
  it('切换配方更新优先级，条目不重复、不丢失', () => {
    const items = [{name: c.name, reason:'unverified' as const, is_formula_input:false, candidates:[c]}]
    const view = render(<ParameterChecks items={items}/>)
    expect(screen.getByText(c.quote).closest('details')?.open).toBe(false)
    view.rerender(<ParameterChecks items={items} missing={['阵元间距（值不可数值化: None）']} />)
    expect(screen.getByText(c.quote).closest('details')?.open).toBe(true)
    expect(screen.queryByText(/其他待核参数/)).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
  })
  it('确认同名冲突后只提交一条，其他推断和数值类型不变', () => {
    const old = [inferred, {...inferred,dimension:c.name,value:20}, {...inferred,dimension:c.name,value:30}]
    expect(editedObjectives(prepareObjectives(old, c.name, '25 mm'),old,c.name))
      .toEqual([{ dimension:c.name,value:'25 mm',explicit:true }, inferred])
    expect(editedObjectives(prepareObjectives(old,inferred.dimension,'100'),old,inferred.dimension)[0])
      .toEqual({...inferred,explicit:true})
    expect(prepareObjectives([{...inferred,value:null}])[0].value).toBe('')
  })
})


describe('文档禁止性表述对照', () => {
  const scheme = {
    design_document: '# 方案\n**禁止沿长度方向首尾串接**。禁止使用金属外壳，禁止使用金属外壳。',
    parameters: [],
    task_memory: { notes: [
      { topic: '装配', quote: '两侧独立。禁止沿长度方向首尾串接。', start: 0, source_ref: 'IR0.raw_text' },
      { topic: '资料', quote: '禁止使用金属外壳。', start: 0, source_ref: 'K#1' },
    ] },
  }
  it('不把文献当成用户要求，重复只提醒一次', () => {
    render(<DesignRestrictions scheme={scheme} />)
    expect(screen.getByText('有 1 条禁止性表述需核对来源')).toBeTruthy()
    expect(screen.getByRole('listitem').textContent).toBe('禁止使用金属外壳')
    expect(screen.getByText('两侧独立。禁止沿长度方向首尾串接。')).toBeTruthy()
  })
  it('明确要求、无原句、降级附录不产生误提醒', () => {
    for (const item of [{ ...scheme, design_document: '禁止沿长度方向首尾串接。' },
      { ...scheme, task_memory: undefined },
      { ...scheme, design_document: '> ⚠ 降级模式：\n禁止使用金属外壳' }]) {
      expect(render(<DesignRestrictions scheme={item} />).container.childElementCount).toBe(0)
    }
  })
})

it('标题与设备不一致时对照两者，忽略 Markdown 包装行', () => {
  const data = { device_type: '侧扫声呐', parameters: [], design_document: '# 拖曳线列阵声呐 CAD 设计文档' }
  const view = render(<DeviceCheck scheme={data} />)
  expect(screen.getByText(/需求解析为「侧扫声呐」.*拖曳线列阵/)).toBeTruthy()
  view.rerender(<DeviceCheck scheme={{...data, design_document: '```markdown\n# 侧扫声呐 CAD 设计文档\n```'}} />)
  expect(view.container.childElementCount).toBe(0)
})
