import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import type { Ir2Param, Ir3, Ir3MappedObject } from '../api/workflow'
import type { ParamProposal } from '../api/cadAgent'
import { latestChanges, ModelChecks, ReviewParameters, reviewIssue } from '../pages/session/ReviewBoard'

afterEach(cleanup)
const base: Ir2Param = {
  id:'param_raw', name:'外壳长度', value:430, unit:'mm', source_type:'estimated',
  source_ref:'E1/manual', confidence:'high', trace_id:'debugId', derivation:'',
}
const obj: Ir3MappedObject = {
  status:'verified', object_id:'obj1', role:'shell',
  params:[{param_id:base.id, dim_type:'length', measured_mm:427}],
}
function panel(objects: Ir3MappedObject[]) {
  const trace = vi.fn(), doc = vi.fn()
  const model: Ir3 = {
    features:[], cadquery_script:'', step_file:{bucket:'',object_key:''},
    param_mapping:{version:'1',identity_basis:'declared_objects',objects},
  }
  const other = {...base,id:'b',name:'安全间隙',value:null,source_type:'retrieved' as const,source_ref:'手册#p2'}
  render(<ReviewParameters model={model} rows={[base,other]} onTrace={trace} onKbRef={doc} onEvidence={vi.fn()}/>)
  return {trace,doc,other}
}

it('参数按工程来源筛选，不显示内部编号。空值不显示孤立的单位', () => {
  const {trace,doc,other} = panel([obj])
  expect(screen.queryByText(/param_raw|debugId|E1\/manual/)).toBeNull()
  expect(screen.getByText('430 mm')).toBeTruthy()
  expect(screen.getByText('427 mm')).toBeTruthy()
  expect(screen.getByText('待核对')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'外壳长度取值依据'}))
  expect(trace).toHaveBeenCalledWith(base)
  fireEvent.click(screen.getByRole('button',{name:/文献取值 1/}))
  expect(screen.queryByText('外壳长度')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'安全间隙文献原文'}))
  expect(doc).toHaveBeenCalledWith(other)
  fireEvent.change(screen.getByLabelText('搜索参数'),{target:{value:'430'}})
  fireEvent.click(screen.getByText('清除筛选'))
  expect(screen.getByText('外壳长度')).toBeTruthy()
})

it('多对象匹配或匹配未核实均不展示单一实测值', () => {
  panel([obj,{...obj,object_id:'obj2'}])
  expect(screen.getByText('多处匹配')).toBeTruthy()
  expect(screen.queryByText('427 mm')).toBeNull()
  cleanup()
  panel([{...obj,status:'ambiguous'}])
  expect(screen.queryByText('427 mm')).toBeNull()
})

it('校验错误优先显示，测量失败时不绘制尺寸', () => {
  const report = { overall:'fail' as const, issues: (['info','error'] as const).map(severity => ({
    severity, constraint_id:'CHK-TEST', related_features:[], related_params:[], message:'检查项目'
  })) }
  const model: Ir3 = {features:[], cadquery_script:'', step_file:{bucket:'',object_key:''},
    geometry_summary:{source:'extraction_failed',bbox_mm:[10,20,30]} }
  render(<ModelChecks report={report} model={model} />)
  expect(within(screen.getAllByRole('listitem')[0]).getByText('错误')).toBeTruthy()
  expect(screen.queryByRole('figure')).toBeNull()
  expect(report.issues[0].severity).toBe('info')
})

it('同一参数的批量确认只预览最新轮次，时间相同时按记录排序', () => {
  const make = (id: string, n: number, pid = 'length') => ({
    id, round_no:n, param_id:pid, created_at:'2026-12-23T08:00:00'
  } as ParamProposal)
  const rows = [make('b',2),make('a',2),make('c',1),make('d',1,'height')]
  expect(latestChanges(rows).map(r => r.id).sort()).toEqual(['b','d'])
  expect(rows.map(r => r.id)).toEqual(['b','a','c','d'])
})

it('校验摘要保留数值与偏差，去掉内部对象编号和算法名', () => {
  const issue = {severity:'error' as const, related_params:['P-9'], related_features:[], constraint_id:'CHK-SEM-LENGTH',
    message:'P-9「长度」= 430mm（期望 430 mm），但对象 box1（role=case）实测 427 mm（bbox_axis），偏差 0.7%——建议回 A3 修正建模'}
  const text = reviewIssue(issue, [])
  expect(text).toContain('实测 427 mm，偏差 0.7%')
  expect(text).not.toMatch(/P-9|box1|role=|bbox_axis|A3/)
  expect(issue.message).toContain('P-9')
})

it('无取值的模型占位项不可与估算值混同，环宽缺测提示仅显示一次名称', () => {
  const row: Ir2Param = {...base,id:'P-020',name:'拖曳环宽度',usage_state:'missing',source_ref:'A2/llm-proposal',value:null}
  render(<ReviewParameters rows={[row]} onTrace={vi.fn()} onKbRef={vi.fn()} onEvidence={vi.fn()}/>)
  expect(screen.getByRole('button',{name:/待补充或核实 1/})).toBeTruthy()
  expect(screen.queryByText('估算')).toBeNull()
  const issue = {severity:'unverified' as const, related_params:['P-020'], related_features:[],
    constraint_id:'CHK-SEM-MAPPING', message:'拖曳环宽度（P-020）未能自动核对。'}
  expect(reviewIssue(issue,[row])).toBe('拖曳环宽度未能自动核对。')
})
