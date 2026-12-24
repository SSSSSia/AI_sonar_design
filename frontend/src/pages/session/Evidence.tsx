import { useState } from 'react'
import { Button, Card, Empty, Select, Space, Tag, Typography } from 'antd'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import type { Ir1, Ir2, Ir3, Ir4 } from '../../api/workflow'
import { parseKbRef, joinValueUnit, isPlaceholder, ParameterState } from '../../components/ParamTable'
import { KbRefDrawer } from '../../components/KbRefDrawer'
import { checkLabel } from '../../lib/stageLabel'
import { SourceBadge } from '../../components/sourceMeta'
import { TraceDrawer } from '../../components/TraceDrawer'

export function Evidence({ ir1, ir2, ir3, ir4, compact }: {
  ir1: Ir1 | null; ir2: Ir2 | null; ir3: Ir3 | null; ir4: Ir4 | null; compact?: boolean
}) {
  const [params, setParams] = useSearchParams()
  const loc = useLocation()
  const [showRef, setShowRef] = useState(false)
  const [showTrace, setShowTrace] = useState(false)
  const all = ir2?.parameters ?? []
  const selected = params.get('param')
  // 模型页首选本版可实测的几何参数。保留从依据页点选的参数。
  const measured = new Set(ir3?.param_mapping?.objects.filter(o => o.status === 'verified')
    .flatMap(o => o.params.filter(m => Number.isFinite(m.measured_mm) && m.measurement !== 'none').map(m => m.param_id)))
  const preferred = compact ? all.find(item => measured.has(item.id) && !isPlaceholder(item.value)) : undefined
  const p = selected ? all.find(item => item.id === selected) : (preferred ?? all[0])
  const pick = (param: string) => {
    setShowRef(false)
    setShowTrace(false)
    setParams({ param }, { replace: true, state: loc.state })
  }
  if (!all.length) return <Card size="small"><Empty description="生成参数方案后，可查看取值依据与模型关联。" /></Card>
  if (!p) return <Card size="small">当前版本没有此参数。<Button type="link" onClick={() => pick(all[0].id)}>查看可用参数</Button></Card>
  const links = ir3?.param_mapping?.objects.flatMap(o => o.params.filter(m => m.param_id === p.id).map(m => ({ o, m }))) ?? []
  const features = ir3?.features.filter(f => f.linked_param_id === p.id) ?? []
  const featureIds = [...features.map(f => f.feature_id), ...links.map(l => l.o.feature_id).filter(Boolean)]
  const issues = ir4?.issues.filter(i => i.related_params?.length ? i.related_params.includes(p.id) : i.related_features?.some(f => featureIds.includes(f))) ?? []
  const ref = ['case','retrieved'].includes(p.source_type) ? parseKbRef(p.source_ref) : null
  const label = (item: typeof p) => item.name + ' · ' + (isPlaceholder(item.value) ? '待补充或核实' : joinValueUnit(item.value, item.unit))
  const record = ref && ir1?.retrieved_context?.find(x => x.doc_id === ref.docId && x.location === ref.location)
  const scope = record?.kb_id
  const search = new URLSearchParams({ tab: 'search', q: p.name })
  if (scope) search.set('base', scope)
  const selector = <Select aria-label="选择参数" showSearch optionFilterProp="label" style={{width:'100%'}}
    value={p.id} onChange={pick} options={all.map(item => ({ value:item.id, label:label(item) }))} />
  const detail = <Card size="small" title={compact ? '参数与模型' : p.name} extra={!compact && <b>{joinValueUnit(p.value,p.unit)}</b>}>
    {compact && selector}
    <div className="link-section">
      <strong>取值依据</strong>
      {p.source_ref === 'A2/llm-proposal' && isPlaceholder(p.value)
        ? <Tag>待补充或核实</Tag> : <SourceBadge type={p.source_type} sourceRef={p.source_ref} />}
      <ParameterState p={p} />
      {!compact && <><div>{p.derivation || '无推导记录'}</div>
        <Typography.Text type="secondary">{p.source_ref || '无来源标识'}</Typography.Text></>}
      <Space wrap>
        {ref && <Button size="small" onClick={() => setShowRef(true)}>查看原文</Button>}
        {!compact && p.trace_id && <Button size="small" onClick={() => setShowTrace(true)}>推导记录</Button>}
        {!compact && <Link to={'/kb?' + search} state={{...loc.state, sessionBack:loc.pathname + loc.search}}>检索相关知识</Link>}
      </Space>
    </div>
    <div className="link-section">
      <strong>模型映射</strong>
      {links.map(({o,m},i) => <div key={i}>
        <Tag color={o.status === 'verified' ? 'cyan' : 'orange'}>{o.status === 'verified' ? o.basis === 'geometry_candidate' ? '几何候选' : '已关联' : o.status === 'ambiguous' ? '存在歧义' : '未匹配'}</Tag>
        {o.role === 'legacy_param' ? '几何匹配' : o.role}{!compact && <> · {o.object_id}{o.feature_id ? ' / ' + o.feature_id : ''}</>}
        {m.measured_mm != null && <div>实测 {m.measured_mm} mm</div>}
      </div>)}
      {(!compact || !links.length) && features.map(f => <div key={f.feature_id}>{f.segment} · {f.feature_id}</div>)}
      {!links.length && !features.length && <Typography.Text type="secondary">{ir3 ? '当前模型未记录此参数的几何映射。' : '等待生成模型'}</Typography.Text>}
      {ir3 && !compact && <Link to={'../model?param=' + encodeURIComponent(p.id)} relative="path" state={loc.state}>在三维模型页查看 →</Link>}
    </div>
    <div className="link-section">
      <strong>关联校验</strong>
      {issues.map((issue,i) => {
        const tag = <Tag color={issue.severity === 'error' ? 'red' : issue.severity === 'info' ? 'blue' : 'orange'}>{checkLabel(issue.constraint_id)}</Tag>
        return compact && issue.severity === 'info'
          ? <details key={p.id + i}><summary style={{cursor:'pointer'}}>{tag}</summary>{issue.message}</details>
          : <div key={i}>{tag}{issue.message}</div>
      })}
      {!issues.length && <Typography.Text type="secondary">{ir4 ? '没有直接关联的问题记录' : '等待有效校验报告'}</Typography.Text>}
      <Space wrap>
        {compact && <Link state={loc.state} to={'../evidence?param=' + encodeURIComponent(p.id)} relative="path">查看完整依据</Link>}
        {ir4 && <Link state={loc.state} to="../report" relative="path">校验与交付 →</Link>}
      </Space>
    </div>
    <KbRefDrawer ref={showRef && ref ? {...ref, paramName:p.name, snippet:record?.kind === 'graph' ? undefined : record?.snippet} : null} onClose={() => setShowRef(false)} />
    {showTrace && <TraceDrawer param={p} onClose={() => setShowTrace(false)} />}
  </Card>
  if (compact) return detail
  return <div className="sonar-split evidence-view">
    <Card size="small" title={'设计参数 · ' + all.length}>
      {selector}
      <div className="param-list">{all.map(item =>
        <button key={item.id} aria-pressed={p.id===item.id} onClick={() => pick(item.id)}>
          <span>{item.name}</span><b>{joinValueUnit(item.value,item.unit)}</b>
        </button>)}</div>
    </Card>
    {detail}
  </div>
}
