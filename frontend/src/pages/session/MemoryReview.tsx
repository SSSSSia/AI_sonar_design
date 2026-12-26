import { PreferredDetails } from '../../components/PersonalPreferences'
import { conditionSummary, conditionValue, labels } from './memoryConditions'
import { Alert, Button, Space } from 'antd'
import type { Ir2, MemoryReviewItem } from '../../api/workflow'

const verdict: Record<MemoryReviewItem['status'], string> = {
  current: '以本次明确的设计值为准',
  different: '两次取值不同，保留本次有依据的参数',
  matches: '换算后与本次取值一致',
  pending: '本次证据或单位待核实，暂不沿用',
  suggest: '尚无明确依据，核对工况后可修订需求',
}
function quantity(value: string, unit: string) {
  return [value, unit && unit !== '-' && !value.endsWith(unit) ? unit : ''].join(' ').trim()
}

export function MemoryReview({ items, onResolve }: {
  items?: MemoryReviewItem[]
  onResolve?: (name: string, value: string) => void
}) {
  if (!items?.length) return null
  return <Alert type={items.some(r => ['different', 'pending'].includes(r.status) || r.scope_check?.state === 'changed') ? 'warning' : 'info'}
    message="历史参数核对 · 仅供参考，不自动代入" showIcon
    description={items.map(item => {
      const c = item.current, old = quantity(item.value, item.unit)
      const scope = item.scope_check
      // Historical snapshots can still contain a "suggest" decision from before
      // sound speed was restricted to an advisory comparison.
      const soundSpeed = item.key === 'speed'
      const canPrefill = !soundSpeed && item.status === 'suggest' && scope?.state === 'matched'
      const needsCheck = scope?.state !== 'matched' && ['suggest','pending'].includes(item.status)
      return <div key={item.id} style={{ paddingBlock: 6, overflowWrap: 'anywhere' }}>
        <Space wrap>
          <strong>{item.name}</strong>
          <span title={'来源会话 ' + item.source_session_id}>历史 {old}（方案 v{item.source_ir2_version}）</span>
          {c?.value && <span title={c.source_ref}>本次 {quantity(c.value, c.unit)}</span>}
          <span>{needsCheck || (soundSpeed && item.status === 'suggest') ? '仅供对照，暂不预填' : verdict[item.status]}</span>
          {canPrefill && onResolve &&
            <Button size="small" onClick={() => onResolve(c?.name || item.name, old)}>预填修订</Button>}
        </Space>
        {conditionSummary(item.conditions) && <div>来源条件 · {conditionSummary(item.conditions)}</div>}
        {!scope && <div>旧记录缺少工况核对，请手动确认。</div>}
        {soundSpeed && <div>尚未同时核对介质、温度与盐度。历史声速仅供对照，请按本次工况确定。</div>}
        {!soundSpeed && scope?.state === 'matched' && <div>已记录的条件一致，仍需确认参数适用性。</div>}
        {scope?.changed.map(k => <div key={k}>
          {labels[k]}变化 · {conditionValue(k, item.conditions?.[k])} → {conditionValue(k, scope.observed[k])}，请重新查证。
        </div>)}
        {scope?.missing.map(k => <div key={k}>
          {labels[k]}待核对 · 历史 {conditionValue(k, item.conditions?.[k])}，本次 {conditionValue(k, scope.observed[k])}
        </div>)}
      </div>
    })} />
}

export function TaskEvidence({ memory }: { memory?: Ir2['task_memory'] }) {
  const gaps = memory?.context_gaps ?? []
  if (!memory || (!memory.notes?.length && !gaps.length)) return null
  return <>
    {!!gaps.length && <Alert showIcon type="warning" message="部分尺寸需要人工核对"
      description={gaps.map(({component, fields}, i) =>
        <div key={i} style={{overflowWrap:'anywhere'}}>
          {component && component + '的'}{fields.join('、')}：检索到了候选原文，受上下文限制，本次未送入取值核验。请人工核对。
        </div>
      )} />}
    {!!memory.notes?.length && <EvidenceNotes notes={memory.notes}/>}
  </>
}

function EvidenceNotes({ notes }: Pick<NonNullable<Ir2['task_memory']>, 'notes'>) {
  return <PreferredDetails setting="expandEvidence" className="sonar-detail" style={{ overflowWrap: 'anywhere', lineHeight: 1.65 }}>
    <summary>本次设计文字依据 · {notes.length} 条</summary>
    <p style={{ margin: '0 0 6px', fontSize: 13, color: 'var(--text-2)' }}>
      原句摘录仅供核对本次设计的工况与限制，不计入已核参数或跨会话偏好。
    </p>
    {notes.map(({ topic, quote, source_ref, start }, index) => {
      const fromUser = source_ref === 'IR0.raw_text'
      return <figure key={`${source_ref}:${start}:${topic}:${index}`}
        style={{ margin: 0, paddingBlock: 8, borderTop: '1px solid var(--hairline)' }}>
        <figcaption style={{ display: 'flex', alignItems: 'baseline', flexWrap: 'wrap', columnGap: 10 }}>
          <strong>{topic}</strong>
          <span style={{ color: 'var(--text-2)', fontSize: 13 }}>
            <span>{fromUser ? '本次用户描述' : source_ref}</span>
            {' · '}{fromUser ? '' : '片段内'}第 {start + 1} 个字符起
          </span>
        </figcaption>
        <blockquote style={{ margin: '2px 0 0', whiteSpace: 'pre-wrap' }}>{quote}</blockquote>
      </figure>
    })}
  </PreferredDetails>
}

const kinds = { document: '原文', graph: '图谱线索', summary: '摘要' }

export function ContextUsage({ usage }: { usage?: Ir2['context_usage'] }) {
  if (!usage?.entries.length) return null
  const n = usage.entries.filter(r => r.sent_chars > 0).length
  return <details className="sonar-detail">
    <summary>方案检索上下文 · 选用 {n}/{usage.entries.length} 条 · {usage.used_chars}/{usage.budget_chars} 字符</summary>
    <p>参数提取与方案整理共用这些检索片段。计数包含出处与分隔符，不含单列的文字依据。仅以选用的原文核对取值。</p>
    {usage.entries.map(e =>
      <div key={e.index}>片段 {e.index + 1} · {kinds[e.kind]} · {e.sent_chars
        ? '选用前 ' + e.sent_chars + ' / ' + e.source_chars + ' 字符' : '未选用'}
        {e.truncated_at_source ? ' · 原片段可能已截断' : ''}
      </div>)}
  </details>
}
