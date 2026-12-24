import { Alert, Button, Space, Typography } from 'antd'
import type { Ir1, Ir2, ParameterReview } from '../../api/workflow'

type Row = { dimension: string; value: string }
const asText = (v: unknown) => v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v)

export function prepareObjectives(list: Ir1['objectives'], name?: string, value = ''): Row[] {
  const rows = list.map(o => ({ dimension: o.dimension, value: asText(o.value) }))
  if (!name) return rows
  // 同名冲突只预填一条，不在界面自行合并可能指代不同对象的别名。
  return [{ dimension: name, value }, ...rows.filter(o => o.dimension.trim() !== name)]
}

export function editedObjectives(rows: Row[], original: Ir1['objectives'], confirmed?: string) {
  return rows.map(row => {
    const dimension = row.dimension.trim()
    const value = row.value.trim()
    const saved = original.find(o => o.dimension.trim() === dimension && asText(o.value).trim() === value)
    return {
      dimension,
      value: saved ? saved.value : value,
      explicit: dimension === confirmed || !saved || saved.explicit,
    }
  })
}

function withUnit(value: string, unit: string) {
  return !unit || ['-', '—', '无量纲', '无'].includes(unit) || value.trim().endsWith(unit)
    ? value : value + ' ' + unit
}

type ChecksProps = {
  items?: ParameterReview[]
  missing?: string[]
  onResolve?: (name: string, value?: string) => void
}

// 配方预览按「名称（单位或诊断）」报告缺项，不能按部分名称匹配，也不据此替用户改值。
function requiredByPlan(row: ParameterReview, missing: string[]) {
  const names = [row.name, ...row.candidates.map(c => c.name)].map(name => name.trim()).filter(Boolean)
  return missing.some(message => names.some(name => message.trim() === name || message.trim().startsWith(name + '（')))
}

function ParameterRow({ item, note, onResolve }: {
  item: ParameterReview
  note: string
  onResolve: ChecksProps['onResolve']
}) {
  const { name, reason, candidates } = item
  const conflict = reason === 'conflict'
  return <article className="rb-check">
    <strong>{name} · {note}</strong>
    {candidates.map((c,k) => {
      const label = withUnit(c.value, c.unit)
      const source = c.source_ref?.startsWith('IR1.objectives') ? '本次需求'
        : c.source_ref === 'IR1.inferred' ? '需求推断'
        : c.source_ref === 'A2/llm-proposal' ? '模型估算' : c.source_ref || '缺少对应原文'
      return <div key={k} className="rb-choice">
        <div><b>{label || '待核对'}</b>
          {conflict && label && onResolve && <Button size="small" onClick={() => onResolve(name, label)}
            aria-label={'核对 ' + name + ' ' + label}>核对此值</Button>}</div>
        <small>{c.name !== name && c.name + ' · '}<span>{source}</span></small>
        {c.quote && <blockquote>{c.quote}</blockquote>}
      </div>
    })}
    {onResolve ? <Button type="link" size="small" onClick={() => onResolve(name)}>手动填写</Button>
      : <small>如需更改，请由设计人员修订方案。</small>}
  </article>
}

export function ParameterChecks({ items, missing = [], onResolve }: ChecksProps) {
  if (!items?.length) return null
  const groups = {
    conflict: { title: '取值冲突', hint: '请对照工况和单位明确取值，重新计算后再批准建模。' },
    priority: { title: '优先核对', hint: '这些候选涉及配方缺项或公式输入，尚未作为取值使用。' },
    legacy: { title: '未分类的待核参数', hint: '此版本未标记公式用途，请逐项对照原文。' },
    other: { title: '其他待核参数', hint: '候选值未核实。设计中如需使用，请先核对原文、单位和适用条件。' },
  }
  type Group = keyof typeof groups
  const rows: Record<Group, { item: ParameterReview; note: string }[]> = {
    conflict: [], priority: [], legacy: [], other: [],
  }
  for (const item of items) {
    if (item.reason === 'conflict') rows.conflict.push({ item, note: '取值冲突，需核对后建模' })
    else if (requiredByPlan(item, missing)) rows.priority.push({ item, note: '建模配方缺项' })
    else if (item.is_formula_input === true) rows.priority.push({ item, note: '公式输入待核实' })
    else if (item.is_formula_input === false) rows.other.push({ item, note: '尚未核实' })
    else rows.legacy.push({ item, note: '尚未核实' })
  }

  return <Space direction="vertical" style={{ width: '100%' }}>
    {(Object.keys(groups) as Group[]).map(group => rows[group].length > 0 &&
      <details key={group} data-check={group} className="sonar-detail" open={group !== 'other'}>
        <summary>{groups[group].title} · {rows[group].length} 项</summary>
        <Space direction="vertical" style={{ width: '100%' }}>
          <Typography.Text type="secondary">{groups[group].hint}</Typography.Text>
          {rows[group].map(({ item, note }, index) =>
            <ParameterRow key={index} item={item} note={note} onResolve={onResolve} />)}
        </Space>
      </details>)}
  </Space>
}


// 只做原句对照。可能是同义改写、工况限制或设计建议，需要人核对，不能据此判错。
function restrictions(text: string): string[] {
  return text.split(/[\n。！？，；;|]/u)
    .map(x => x.replace(/^[\s>*#•-]+|[\s*]+$/gu, ''))
    .filter(x => /禁止(?!事项)|不得|不可(?!能)|严禁|不应|不允许|切勿|务必避免|不采用/u.test(x))
}

export function DeviceCheck({ scheme }: { scheme: Ir2 }) {
  const device = scheme.device_type?.trim()
  const doc = scheme.design_document
  if (!device || !doc || doc.startsWith('> ⚠ 降级模式')) return null
  const title = doc.match(/^#\s+(.+)$/m)?.[1]?.trim()
  if (!title || title.includes(device)) return null
  return <Alert type="warning" showIcon message="请核对方案的设计对象"
    description={`需求解析为「${device}」，文档标题为「${title}」。请确认构型匹配，再决定是否退回方案。`} />
}

export function DesignRestrictions({ scheme }: { scheme: Ir2 }) {
  const notes = scheme.task_memory?.notes.filter(n => n.source_ref === 'IR0.raw_text') ?? []
  if (!notes.length || !scheme.design_document || scheme.design_document.startsWith('> ⚠ 降级模式')) return null
  const normalize = (s: string) => s.normalize('NFKC').replace(/[\s*]+/gu, '')
  const original = notes.map(n => normalize(n.quote))
  const unmatched = [...new Set(restrictions(scheme.design_document))].filter(
    item => !original.some(line => line.includes(normalize(item))))
  if (!unmatched.length) return null
  return <Alert type="warning" showIcon message={`有 ${unmatched.length} 条禁止性表述需核对来源`}
    description={<div style={{ overflowWrap: 'anywhere' }}>
      以下表述未在保留的用户原句中逐字找到。请对照修订要求和文献，确认适用范围。改写也可能触发提醒。
      <ul>{unmatched.map(item => <li key={item}>{item}</li>)}</ul>
      <details><summary>对照用户原句</summary>
        {notes.map((note, i) => <p key={i}>{note.quote}</p>)}
      </details>
    </div>} />
}
