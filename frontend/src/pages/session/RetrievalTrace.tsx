import { PreferredDetails } from '../../components/PersonalPreferences'
import { useState } from 'react'
import { Button, Tag, Typography } from 'antd'
import type { Ir1, KnowledgeRef, RetrievalStatus, RetrievalTraceItem } from '../../api/workflow'
import { KbRefDrawer } from '../../components/KbRefDrawer'

const statusLabels: Record<RetrievalStatus, string> = {
  document: '原文候选', graph_only: '仅图谱线索', summary_only: '仅摘要',
  empty: '未命中', error: '检索异常',
}

const stopLabels: Record<RetrievalTraceItem['stop_reason'], string> = {
  document_found: '已定位原文候选，仍需核对适用条件',
  no_new_evidence: '补查未增加证据，需人工核对',
  round_limit: '已完成一轮补查，仍缺原文',
  budget_limit: '本轮补查次数已用完，需人工核对',
  unavailable: '检索不可用或无法继续，需人工核对',
}

const levels: Record<string, string> = {
  vector: '向量', bm25: '关键词', graph: '图谱', hybrid: '混合检索',
  'hybrid+graph': '混合检索与图谱', 'vector+graph': '向量与图谱', 'bm25+graph': '关键词与图谱',
  local: '图谱摘要', basic: '语义摘要', text: '文本检索', unknown: '未记录检索方式',
  unavailable: '服务不可用', timeout: '超时', connection_error: '连接失败', failed: '执行失败',
}

/** 显示快照中的原始片段，按需比对现存知识库。图实体与 SDK 摘要不能作为原文打开。 */
function EvidenceRow({ index, item }: { index: number; item?: KnowledgeRef }) {
  const [open, setOpen] = useState(false)
  if (!item) return <div>#{index + 1} 对应材料未保留</div>
  const graph = item.kind === 'graph' || item.doc_id === 'kb-graph'
  const summary = item.doc_id === 'knowledge-base' || item.location === 'unknown'
  const kind = graph ? '图谱线索' : summary ? '无定位摘要' : '原文片段'
  return (
    <div style={{ background: 'var(--bg-deep)', padding: '7px 10px', borderRadius: 5 }}>
      <span><b>#{index + 1} {kind}</b>{' · '}{item.doc_id} · {item.location}</span>
      {!graph && !summary && <>
        <Button size="small" type="link" onClick={() => setOpen(true)}>核对原文</Button>
        {open && <KbRefDrawer ref={{ docId: item.doc_id, location: item.location, snippet: item.snippet }}
          onClose={() => setOpen(false)} />}
      </>}
      {item.snippet && <div style={{ whiteSpace: 'pre-wrap', maxHeight: 144, overflow: 'auto', marginTop: 3 }}>
        {item.snippet}
      </div>}
    </div>
  )
}

function QueryDetails({ entry, evidence }: { entry: RetrievalTraceItem; evidence: KnowledgeRef[] }) {
  const { attempts, decision, query, status, stop_reason: reason } = entry
  const dimensionGap = status === 'document' && decision === 'review'
  const explanation = dimensionGap
    ? '找到了相关段落，尚未定位该部件的尺寸原文。' + (reason === 'round_limit' ? '已完成一轮补查。' : stopLabels[reason])
    : reason === 'unavailable' && status === 'summary_only'
    ? '摘要缺少原文位置，需人工核对'
    : stopLabels[reason]
  return (
    <details style={{ padding: '8px 0', borderTop: '1px solid var(--hairline)' }}>
      <summary style={{ cursor: 'pointer', fontSize: 13, margin: 0, fontWeight: 500 }}>
        <Tag color={decision === 'review' ? 'orange' : undefined}>{dimensionGap ? '尺寸待核对' : statusLabels[status]}</Tag>
        {query}
        {attempts.length > 1 && <span style={{ marginLeft: 8, color: 'var(--text-2)' }}>已补查</span>}
      </summary>
      <div style={{ display: 'grid', gap: 6, margin: '8px 0 0 15px', color: 'var(--text-2)' }}>
        {attempts.length === 0 && <span>未调用检索服务</span>}
        {attempts.map((a, i) => (
          <div key={i}>
            <b>{i ? '补查' : '初查'}</b> · {levels[a.level] ?? a.level} · {a.elapsed_ms} ms
            {' · '}{statusLabels[a.status]} · 原文 {a.document_count} 条 · 图谱 {a.graph_count} 条
            {i > 0 && <div>{a.query === query ? '原查询重试' : a.query}</div>}
          </div>
        ))}
        <div>{explanation}</div>
        {entry.evidence_indices.length > 0 && <>
          <b>本次保留的材料</b>
          {entry.evidence_indices.map(i => <EvidenceRow key={i} index={i} item={evidence[i]} />)}
        </>}
      </div>
    </details>
  )
}

export function RetrievalTrace({ ir1 }: { ir1: Ir1 | null }) {
  if (!ir1) return null
  const entries = ir1.retrieval_trace
  if (!entries?.length) return (
    <PreferredDetails setting="expandTrace" className="sonar-detail">
      <summary>检索问题 · {ir1.sub_queries.length} 条</summary>
      <LegacyQueries subQueries={ir1.sub_queries} />
    </PreferredDetails>
  )
  const retries = entries.reduce((sum, r) => sum + Math.max(0, r.attempts.length - 1), 0)
  const pending = entries.filter(r => r.decision === 'review').length
  return (
    <PreferredDetails setting="expandTrace" className="sonar-detail" style={{ fontSize: 12, overflowWrap: 'anywhere', lineHeight: 1.7 }}>
      <summary>
        检索轨迹 · {entries.length} 个问题 · 补查 {retries} 次
        {pending > 0 && <Tag color="orange" style={{ marginLeft: 10 }}>{pending} 项待核对</Tag>}
      </summary>
      <div style={{ marginBottom: 6, color: 'var(--text-2)' }}>
        展开问题查看当次检索记录。原文候选仍需核对取值和适用条件，图谱线索与摘要仅作参考。
      </div>
      {entries.map((entry, i) => (
        <QueryDetails key={i + ':' + entry.query} entry={entry} evidence={ir1.retrieved_context} />
      ))}
    </PreferredDetails>
  )
}

/** 检索子查询展示（审查 P1-9）：降级模板的每条=全文需求+目标后缀——归一为「目标清单 + 原文一行折叠」。 */
function LegacyQueries({ subQueries }: { subQueries: string[] }) {
  // 各条目的最长公共前缀即需求原文（模板形如「<原文> <目标>」）；LLM 版无公共前缀时列表原样展示
  let prefix = subQueries[0] ?? ''
  for (const q of subQueries) {
    let i = 0
    while (i < prefix.length && i < q.length && prefix[i] === q[i]) i++
    prefix = prefix.slice(0, i)
  }
  const raw = prefix.length > 30 ? prefix.trimEnd() : ''
  const goals = subQueries.map((q) => (raw && q.startsWith(raw) ? q.slice(raw.length) : q).replace(/^[：:，,\s]+/, ''))
  return (
    <div>
      <Typography.Text type="secondary">此版本未保存逐条检索轨迹。</Typography.Text>
      {raw && (
        <Typography.Paragraph
          ellipsis={{ rows: 1, expandable: true, symbol: '展开' }}
          type="secondary" style={{ fontSize: 11, margin: '4px 0 0' }}
        >
          原始需求　{raw}
        </Typography.Paragraph>
      )}
      <ol style={{ fontSize: 12, color: 'var(--text-2)', paddingLeft: 18, margin: '6px 0 0' }}>
        {goals.map((g, i) => <li key={`${i}-${g.slice(0, 12)}`}>{g || subQueries[i]}</li>)}
      </ol>
    </div>
  )
}
