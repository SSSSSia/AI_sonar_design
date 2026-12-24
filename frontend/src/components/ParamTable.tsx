import { useState } from 'react'
import { Button, Table, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { FileTextOutlined } from '@ant-design/icons'
import { ConfidenceBadge, SourceBadge } from './sourceMeta'
import type { Ir2Param } from '../api/workflow'

export function parameterUsage(p: Ir2Param) {
  if (isPlaceholder(p.value)) return 'missing'
  if (p.source_type === 'case' || p.source_type === 'retrieved') return 'reference'
  if (p.source_ref === 'IR1.inferred') return 'inferred'
  if (p.usage_state) return p.usage_state
  if (p.source_type !== 'estimated') return p.source_type
  if (['IR1.objectives', 'IR1'].includes(p.source_ref)) return 'explicit'
  if (['E1/manual', 'E1/geometry'].includes(p.source_ref)) return 'confirmed'
  return 'estimate'
}

export function isPlaceholder(v: unknown) {
  return ['', '未明确','未指定','未给出','未提供','待定','待确认','未知','不详','—','-'].includes(String(v ?? '').trim())
}

export function isCandidate(p: Ir2Param) {
  return ['reference','inferred','estimate'].includes(parameterUsage(p))
}

export function ParameterState({p}: {p: Ir2Param}) {
  const state = parameterUsage(p)
  const label = { reference:'待确认', inferred:'推断待确认', estimate:'估值待确认', blocked:'上游待确认',
    confirmed:'已确认', explicit:'需求指定', formula:'已计算', standard:'标准约束', missing:'未核实' }[state]
  const pending = isCandidate(p) || state === 'blocked' || state === 'missing'
  return <small style={{display:'block', color:pending ? '#98500a' : '#186a63', fontSize:12}}>{label}</small>
}

/** 取值 + 单位智能拼接：单位空/占位不显示，值内已含单位不重复（审查 P1-1）。 */
export function joinValueUnit(value: unknown, unit?: string): string {
  const v = String(value ?? '').trim()
  const u = (unit ?? '').trim()
  if (!u || u === '-') return v
  if (v.endsWith(u)) return v
  return `${v} ${u}`
}

/** 解析 source_ref 的 doc#location（"towed_array_cad_knowledge.txt#第3页" 形态；KB 检索引用）。 */
export function parseKbRef(sourceRef: string | undefined): { docId: string; location: string } | null {
  const s = String(sourceRef ?? '')
  const hash = s.indexOf('#')
  if (hash <= 0 || hash >= s.length - 1) return null
  const docId = s.slice(0, hash).trim()
  const location = s.slice(hash + 1).trim()
  // kb_id 式引用或纯公式键不算知识文档引用（无 doc 段）
  if (!docId || docId.includes('kb_formulas:')) return null
  return { docId, location }
}

/**
 * IR2 参数表：source_type 四色徽标 + 置信度 + 行点击溯源（A-06 四件套齐全）。
 * 出处列两行制 + 截断展开（审查 P1-1）：全文进溯源抽屉，表格保持可扫读。
 * onKbRef（PHASE-006）：retrieved 出处参数显示「原文」按钮，弹知识库原文预览。
 */
export function ParamTable({ params, onTrace, onKbRef, onEvidence }: {
  params: Ir2Param[]
  onTrace: (p: Ir2Param) => void
  onEvidence?: (p: Ir2Param) => void
  onKbRef?: (p: Ir2Param, ref: { docId: string; location: string }) => void
}) {
  const [hover, setHover] = useState<string | null>(null)
  const columns: ColumnsType<Ir2Param> = [
    {
      title: '参数',
      dataIndex: 'name',
      width: 160,
      render: (v, r) => (
        <Button type="link" size="small" style={{padding:0,textAlign:'left',whiteSpace:'normal',height:'auto',fontWeight:500}}
          title={r.id} onClick={e=>{e.stopPropagation(); onTrace(r)}}>{v}</Button>
      ),
    },
    {
      title: '取值',
      key: 'value',
      width: 130,
      render: (_, r) => <span><b>{String(r.value ?? '').trim() ? joinValueUnit(r.value, r.unit) : '—'}</b><ParameterState p={r} /></span>,
    },
    { title: '来源', dataIndex: 'source_type', width: 96, render: (v, p) => p.source_ref?.startsWith('IR1.objectives') ? '需求输入'
      : p.source_ref === 'IR1.inferred' ? '需求推断' : <SourceBadge type={v} /> },
    {
      title: '出处 / 推导',
      key: 'ref',
      render: (_, r) => {
        const ref = ['case','retrieved'].includes(r.source_type) ? parseKbRef(r.source_ref) : null
        const source = r.source_ref || ''
        const description = source.startsWith('IR1.objectives') ? '设计需求中的明确取值'
          : source==='IR1.inferred' ? '根据需求推断，请复核'
          : source==='A2/llm-proposal' ? '系统建议值，请复核'
          : ref ? '知识库文档 · '+ref.location
          : source.startsWith('kb_formulas:') ? '知识库公式' : source
        const reason = (r.derivation || '').trim()
        const showReason = reason && !['IR1.objectives','IR1.inferred'].includes(source)
        return (
          <div style={{ maxWidth: 400 }}>
            <Typography.Paragraph ellipsis={{ rows: 1, tooltip: description }} style={{ fontSize: 12, marginBottom: 0 }}>
              {description || '查看来源详情'}
            </Typography.Paragraph>
            {showReason && <Typography.Paragraph ellipsis={{ rows: 1, tooltip: reason }}
              style={{ fontSize: 12, color: 'var(--text-2)', marginBottom: 0 }}>
              {reason}
            </Typography.Paragraph>}
            {onEvidence && <Button size="small" type="link" style={{ paddingLeft: 0 }} onClick={e => {e.stopPropagation(); onEvidence(r)}}>查看关联</Button>}
            {onKbRef && ref && (
              <Button
                size="small"
                type="link"
                icon={<FileTextOutlined />}
                style={{ padding: 0, fontSize: 11.5, height: 18 }}
                onClick={(e) => { e.stopPropagation(); onKbRef(r, ref) }}
              >
                查看知识原文
              </Button>
            )}
          </div>
        )
      },
    },
    { title: '置信度', dataIndex: 'confidence', width: 90, render: (v) => <ConfidenceBadge value={v} /> },
  ]
  return (
    <Table<Ir2Param>
      rowKey="id"
      size="small"
      dataSource={params}
      columns={columns}
      pagination={false}
      scroll={{ x: 720 }}
      onRow={(r) => ({
        onClick: () => onTrace(r),
        style: { cursor: 'pointer', background: hover === r.id ? 'var(--accent-bg)' : undefined },
        onMouseEnter: () => setHover(r.id),
        onMouseLeave: () => setHover(null),
      })}
    />
  )
}
