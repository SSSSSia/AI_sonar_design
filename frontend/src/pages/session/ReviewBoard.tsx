import { useState } from 'react'
import { Button, Input } from 'antd'
import { SearchOutlined, CheckCircleOutlined, ExclamationCircleOutlined } from '@ant-design/icons'
import { checkLabel } from '../../lib/stageLabel'
import type { ParamProposal } from '../../api/cadAgent'
import type { Ir2Param, Ir3, Ir4, Ir4Issue } from '../../api/workflow'
import { isCandidate, joinValueUnit, ParameterState, parseKbRef } from '../../components/ParamTable'

const sources = {
  edited: '人工修订', measured: '几何实测', user: '需求输入', inferred: '需求推断', formula: '公式计算', retrieved: '文献取值',
  standard: '标准规范', case: '案例参考', estimated: '估算', pending: '待补充或核实', unknown: '待核对',
}
type Source = keyof typeof sources
const colors: Record<Source, string> = {
  edited:'#32657a', measured:'#06765b', user:'#087f82', inferred:'#b7791f', formula:'#4268a3', retrieved:'#6855a6',
  standard:'#406679', case:'#507645', estimated:'#c06522', pending:'#8b6324', unknown:'#64748b',
}
function sourceOf(p: Ir2Param): Source {
  if (p.usage_state === 'missing' && p.source_ref === 'A2/llm-proposal') return 'pending'
  if (p.usage_state === 'confirmed' && p.source_ref !== 'E1/geometry') return 'edited'
  if (p.source_ref?.startsWith('IR1.objectives')) return 'user'
  if (p.source_ref === 'E1/manual') return 'edited'
  if (p.source_ref === 'E1/geometry') return 'measured'
  if (p.source_ref === 'IR1.inferred') return 'inferred'
  return Object.hasOwn(sources, p.source_type) ? p.source_type : 'unknown'
}
export function ReviewParameters({ rows, model, onTrace, onKbRef, onEvidence, onConfirm }: {
  onConfirm?: (name:string, value:string) => void
  rows: Ir2Param[]
  model?: Ir3 | null
  onTrace: (p: Ir2Param) => void
  onKbRef: (p: Ir2Param) => void
  onEvidence: (p: Ir2Param) => void
}) {
  const [filter, setFilter] = useState<Source | null>(null)
  const [keyword, setKeyword] = useState('')
  const counts = new Map<Source, number>()
  for (const p of rows) {
    const s = sourceOf(p)
    counts.set(s, (counts.get(s) ?? 0) + 1)
  }
  const visible = rows.filter(p => (!filter || sourceOf(p) === filter)
    && [p.name, p.unit, String(p.value ?? '')].some(s => s?.toLowerCase().includes(keyword.trim().toLowerCase())))
  // 只展示已核对到模型对象的实测尺寸。未绑定、存在多个匹配时不代填。
  const measurements = new Map<string, number[]>()
  for (const o of model?.param_mapping?.objects ?? []) {
    if (o.status !== 'verified') continue
    for (const p of o.params) {
      if (typeof p.measured_mm !== 'number' || !Number.isFinite(p.measured_mm) || p.measurement === 'none') continue
      const values = measurements.get(p.param_id) ?? []
      values.push(p.measured_mm)
      measurements.set(p.param_id, values)
    }
  }
  return <section className="rb-panel" aria-label="设计参数">
    <div className="rb-toolbar">
      <h3>设计参数 <small>{rows.length} 项</small></h3>
      {rows.length > 0 && <Input allowClear aria-label="搜索参数" prefix={<SearchOutlined />}
        placeholder="搜索名称、数值或单位" value={keyword} onChange={e => setKeyword(e.target.value)} />}
    </div>
    {!rows.length ? <p className="rb-empty">暂无可用于建模的参数。请核对取值并重新计算，或退回方案补查。</p> : <>
      {rows.some(isCandidate) && <p className="rb-confirm-note">
        {rows.filter(isCandidate).length} 项参考取值待确认。待确认值不参与计算和建模，批准方案也不会自动采用。
        {onConfirm && '点击“核对取值”，可修改后确认并重算。'}
      </p>}
      <div className="rb-sources">
        <div className="rb-meter" aria-hidden="true">{[...counts].map(([key,count]) =>
          <span key={key} style={{ flex: count, background: colors[key], opacity: filter && filter !== key ? .2 : 1 }} />)}</div>
        <div role="group" aria-label="按取值来源筛选">
          <button type="button" aria-pressed={!filter} onClick={() => setFilter(null)}>全部</button>
          {[...counts].map(([key,count]) =>
            <button type="button" key={key} aria-pressed={filter === key} onClick={() => setFilter(filter === key ? null : key)}>
              <i style={{ background: colors[key] }} />{sources[key]} {count}
            </button>)}
        </div>
      </div>
      {visible.length === 0 ? <p className="rb-empty">没有匹配参数。<Button type="link" onClick={() => {
        setFilter(null)
        setKeyword('')
      }}>清除筛选</Button></p> :
      <div className="rb-scroll" tabIndex={0} role="region" aria-label="参数及取值来源">
        <table className="rb-table">
          <thead><tr><th>参数名称</th><th>取值与状态</th>{model && <th>模型实测</th>}<th>来源</th><th>核对</th></tr></thead>
          <tbody>{visible.map(p => {
            const kind = sourceOf(p)
            const values = measurements.get(p.id) ?? []
            return <tr key={p.id}>
              <td>{p.name}</td>
              <td><strong>{String(p.value ?? '').trim() ? joinValueUnit(p.value, p.unit) : '待核对'}</strong><ParameterState p={p} /></td>
              {model && <td>{values.length === 1 ? values[0].toLocaleString('zh-CN', {maximumFractionDigits: 4}) + ' mm'
                : values.length > 1 ? '多处匹配' : '—'}</td>}
              <td><span className="rb-origin"><i style={{background:colors[kind]}} />{sources[kind]}</span></td>
              <td><div className="rb-links">
                {onConfirm && isCandidate(p) && <Button size="small" aria-label={'核对取值 ' + p.name}
                  onClick={() => onConfirm(p.name, joinValueUnit(p.value, p.unit))}>核对取值</Button>}
                <Button type="link" size="small" aria-label={p.name + '取值依据'} onClick={() => onTrace(p)}>依据</Button>
                {parseKbRef(p.source_ref) && <Button type="link" size="small" aria-label={p.name + '文献原文'}
                  onClick={() => onKbRef(p)}>原文</Button>}
                <Button type="link" size="small" aria-label={p.name + '关联证据'} onClick={() => onEvidence(p)}>详情</Button>
              </div></td>
            </tr>
          })}</tbody>
        </table>
      </div>}
      {model && <footer>实测仅列出唯一匹配的尺寸，统一以毫米显示。横线表示缺少可用实测值。</footer>}
    </>}
  </section>
}

// Match merge_by_param in the proposal service. Submit every selected ID so
// the service can retire older proposals in the same operation.
export function latestChanges(items: ParamProposal[]) {
  const sorted = [...items].sort((a,b) => {
    if (a.round_no !== b.round_no) return a.round_no - b.round_no
    const l = a.created_at ?? '', r = b.created_at ?? ''
    if (l !== r) return l < r ? -1 : 1
    return a.id === b.id ? 0 : a.id < b.id ? -1 : 1
  })
  return [...new Map(sorted.map(row => [row.param_id, row])).values()]
}

// Keep dimensions, units and limits. The original check remains in the report.
export function reviewIssue(i: Ir4Issue, parameters: Ir2Param[]) {
  const label = checkLabel(i.constraint_id)
  if (!i.message) return (label === i.constraint_id ? '' : label + ' · ') + '请打开校验报告查看此项检查。'
  const names = new Map(parameters.map(p => [p.id, p.name]))
  const text = i.message
    .replace(/对象\s+[^（，。]+（role=[^）]*）/g, '部件')
    .replace(/（(?:radius_derived|bbox_axis(?:_longest)?|wall_derived|none)）/g, '')
    .replace(/（source_ref=[^）]*）/g, '')
    .replace(/（design_document 缺失）/g, '')
    .replace(/（A2 降级产物残留）/g, '')
    .replace(/（依据 kb_formulas:[^）]+）/g, '')
    .replace(/source_ref/g, '取值出处')
    .replace(/formula 参数/g, '公式参数')
    .replace(/formula 类参数/g, '公式参数')
    .replace(/standard 类参数/g, '标准参数')
    .replace(/映射状态为 ambiguous/g, '有多个可能匹配')
    .replace(/映射状态为 unmatched/g, '未匹配')
    .replace(/回 A3/g, '返回建模阶段')
    .replace(/回 A2/g, '返回方案阶段')
    .replace(/IR2/g, '参数表')
    .replace(/（(P-\d+)）/g, (full, id, at, raw) =>
      names.has(id) && raw.slice(0,at).endsWith(names.get(id)) ? '' : full)
    .replace(/P-\d+(?=「)/g, '')
    .replace(/P-\d+/g, id => names.get(id) ?? id)
  return text
}

const checks = {error:'错误', warning:'提醒', unverified:'待复核', info:'提示'}
export function ModelChecks({ report, model, onGoReport, parameters = [] }: {
  parameters?: Ir2Param[]
  report: Ir4 | null
  model: Ir3 | null
  onGoReport?: () => void
}) {
  const geometry = model?.geometry_summary
  const box = geometry?.source === 'extracted' ? geometry.bbox_mm : null
  const priority = {error:0, unverified:1, warning:2, info:3}
  const issues = [...report?.issues ?? []].sort((a,b) => priority[a.severity] - priority[b.severity])
  const pass = report?.overall === 'pass'
  return <section className="rb-panel rb-model" aria-label="模型检查">
    <div className="rb-toolbar">
      <h3 className={pass ? 'rb-pass' : 'rb-warn'}>
        {pass ? <CheckCircleOutlined /> : <ExclamationCircleOutlined />}{' '}
        {report ? {pass:'模型校验通过',fail:'模型校验未通过',incomplete:'自动校验结束，仍有待复核项'}[report.overall] : '等待模型校验'}
      </h3>
      {report && onGoReport && <Button size="small" onClick={onGoReport}>查看校验报告</Button>}
    </div>
    {report?.coverage && <p style={{margin:'4px 0',fontSize:13}}>
      已判定 {report.coverage.checked} / {report.coverage.applicable} 项必检内容
      {issues.some(i => i.severity === 'unverified') && '。请核对以下未决项，再决定是否交付。'}
    </p>}
    {issues.length > 0 && <ol>{issues.map((i,j) =>
      <li key={j}><b className={i.severity === 'error' ? 'rb-danger' : ''}>{checks[i.severity]}</b>
        <span>{reviewIssue(i, parameters)}</span></li>)}</ol>}
    {box?.length === 3 && box.every(x => x > 0 && Number.isFinite(x)) &&
      <figure><figcaption>模型外包尺寸 <small>毫米 · 按最长轴等比例显示</small></figcaption>
        {box.map((x,i) => <div key={i}><span>{'XYZ'[i]} 轴</span>
          <span><i style={{width:(x / Math.max(...box) * 100) + '%'}} /></span>
          <strong>{x.toLocaleString('zh-CN',{maximumFractionDigits: 3})}</strong></div>)}
      </figure>}
  </section>
}
