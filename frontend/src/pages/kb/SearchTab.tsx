import { useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { SourceDocument } from './SourceDocument'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Empty, Input, Select, Space, Tag, Typography } from 'antd'
import { errText } from '../../api/client'
import { listBases, searchKb, type KbSearchHit, type KbSearchResult } from '../../api/kb'
import { formatPaths, isGraphEntity } from './refSearchView'

/**
 * U3.10 知识检索 Tab：包装三级降级检索（POST /api/v1/kb/search）。
 * 命中层级与降级轨迹如实展示（A-14/A-16）；分数仅向量级真实存在（余弦相似度/重排序分），
 * SDK 返回的索引原文不带分数，不能按数据库文档打开。范围可选库（多选）或全部（含仅已归库资料）。
 */

const LEVEL_LABEL: Record<string, { text: string; color: string }> = {
  local: { text: 'local · SDK 图谱', color: 'purple' },
  basic: { text: 'basic · SDK 向量', color: 'geekblue' },
  // T17.2/T17.3（ADR-016 §2/§3）：三路混合检索新 level（枚举只增不改；RRF 分仅排序）
  hybrid: { text: 'hybrid · 混合融合（BM25+向量 RRF）', color: 'gold' },
  bm25: { text: 'bm25 · 稀疏关键词（BM25）', color: 'volcano' },
  'hybrid+graph': { text: 'hybrid+graph · 混合融合+图谱', color: 'gold' },
  'bm25+graph': { text: 'bm25+graph · 稀疏关键词+图谱', color: 'volcano' },
  'vector+graph': { text: 'vector+graph · 向量+图谱', color: 'cyan' },
  vector: { text: 'vector · 向量（pgvector）', color: 'cyan' },
  graph: { text: 'graph · 图谱（Neo4j 实体层）', color: 'green' },
  text: { text: 'text · 文本关键词', color: 'orange' },
  unavailable: { text: 'unavailable · 范围内无可检索知识', color: 'red' },
}

function HitCard({ hit, level }: { hit: KbSearchHit; level: string }) {
  const location = useLocation()
  const [showDoc, setShowDoc] = useState(false)
  const pathsText = formatPaths(hit.paths)
  const graphEntity = isGraphEntity(hit.kind)
  // SDK 的 doc_id 是索引标题。仅凭段落名无法区分数据库文档与 SDK 命中。
  const indexed = (level === 'local' || level === 'basic') && /^text-unit-\d+$/.test(hit.location)
  return (
    <div
      style={{
        border: '1px solid var(--border)', borderRadius: 8, padding: '12px 14px',
        background: 'var(--bg-deep)',
        ...(graphEntity ? { borderLeft: '3px solid rgba(114,46,209,.65)' } : {}),
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {hit.score !== null && hit.score !== undefined ? (
          <span className="mono" style={{ fontSize: 11, color: 'var(--accent)', background: 'var(--accent-bg)', borderRadius: 4, padding: '1px 6px' }}>
            {hit.score.toFixed(3)}
          </span>
        ) : (
          <Tag style={{ fontSize: 11 }}>{indexed ? '索引原文' : '聚合'}</Tag>
        )}
        {graphEntity && <Tag color="purple" style={{ fontSize: 11 }}>图谱实体</Tag>}
        {pathsText && (
          <span className="mono" style={{ fontSize: 11, color: '#b45309', background: 'rgba(180,83,9,.09)', borderRadius: 4, padding: '1px 6px' }}>
            {pathsText}
          </span>
        )}
        {!indexed && hit.doc_id && !['?', 'kb-graph', 'knowledge-base'].includes(hit.doc_id)
          ? <><Button size="small" type="link" onClick={() => setShowDoc(true)}>{hit.doc_name}</Button>
              {showDoc && <SourceDocument id={hit.doc_id} location={graphEntity ? undefined : hit.location} onClose={() => setShowDoc(false)} />}</>
          : <Typography.Text type="secondary">{(indexed ? hit.doc_id : hit.doc_name) || '未知来源'}</Typography.Text>}
        {graphEntity && hit.key && <Link state={location.state} to={'/kb?' + new URLSearchParams({ tab: 'graph', node: hit.key, label: hit.label || '' })}>查看关联图</Link>}
        {hit.location && <span className="mono" style={{ fontSize: 11, color: 'var(--text-3)' }}>{hit.location}</span>}
      </div>
      <div
        style={{
          marginTop: 8, fontSize: 12.5, color: 'var(--text-2)', lineHeight: 1.9,
          borderLeft: '2px solid rgba(14,116,144,.35)', paddingLeft: 10,
          whiteSpace: 'pre-wrap', maxHeight: 180, overflow: 'auto',
        }}
      >
        {hit.text}
      </div>
    </div>
  )
}

export function SearchTab() {
  const [params] = useSearchParams()
  return <Search key={params.toString()} initial={params.get('q') || ''} base={params.get('base')} />
}

function Search({ initial, base }: { initial: string; base: string | null }) {
  const [query, setQuery] = useState(initial)
  const [scope, setScope] = useState<string[]>(base ? [base] : [])
  const [submitted, setSubmitted] = useState<{ q: string; kbIds: string[] | null } | null>(null)

  const bases = useQuery({ queryKey: ['kb-bases'], queryFn: listBases })

  function submit() {
    const q = query.trim()
    if (!q || !bases.data?.bases.length) return
    const kbIds = scope.length ? scope : bases.data.bases.map(b => b.id)
    if (submitted?.q === q && JSON.stringify(submitted.kbIds) === JSON.stringify(kbIds)) {
      void search.refetch()
    } else setSubmitted({ q, kbIds })
  }

  const search = useQuery({
    queryKey: ['kb-search', submitted?.q, submitted?.kbIds],
    queryFn: () => searchKb({ query: submitted!.q, kb_ids: submitted!.kbIds }),
    enabled: submitted !== null,
    retry: false,
  })

  const result: KbSearchResult | undefined = search.data
  const level = result ? (LEVEL_LABEL[result.level] ?? { text: result.level, color: 'default' }) : null

  return (
    <Card size="small" title="知识检索" styles={{ body: { padding: 16 } }}>
      <Space.Compact style={{ width: '100%', maxWidth: 720 }} block>
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onPressEnter={submit}
          placeholder="自然语言检索，如：拖曳线列阵 阵元间距 与 波束成形频率上限 的关系"
          allowClear
        />
        <Button
          type="primary"
          loading={search.isFetching}
          disabled={!query.trim() || !bases.data?.bases.length}
          onClick={submit}
        >
          检索
        </Button>
      </Space.Compact>
      <div style={{ marginTop: 8, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>范围</Typography.Text>
        <Select
          mode="multiple"
          allowClear
          style={{ minWidth: 260 }}
          placeholder="全部知识库（仅已归库资料）"
          value={scope}
          onChange={setScope}
          loading={bases.isLoading}
          options={(bases.data?.bases ?? []).map((b) => ({ value: b.id, label: b.is_default ? `${b.name}（默认）` : b.name }))}
        />
      </div>

      {bases.isError && <Alert type="error" message="无法读取知识库" action={<Button onClick={() => void bases.refetch()}>重试</Button>} />}
      {bases.data?.bases.length === 0 && <Alert type="info" message="请先创建知识库并添加资料" />}
      {search.isError && (
        <Alert type="error" showIcon style={{ marginTop: 12 }} message="检索失败" description={errText(search.error, 200)} />
      )}

      {result && (
        <div style={{ marginTop: 14 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <Tag color={level!.color}>{level!.text}</Tag>
            {result.degraded_from.length > 0 && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                降级轨迹：{result.degraded_from.join(' → ')}
              </Typography.Text>
            )}
            <span style={{ flex: 1 }} />
            <span className="mono" style={{ fontSize: 11, color: 'var(--text-3)' }}>{result.elapsed_ms} ms</span>
          </div>
          <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 10 }}>
            {result.hits.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="范围内无可检索知识" />
            ) : (
              result.hits.map((h, i) => <HitCard key={i} hit={h} level={result.level} />)
            )}
          </div>
          {result.level === 'text' && (
            <Typography.Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 10 }}>
              当前命中为文本级（关键词）；当前层级未提供逐块分数。
            </Typography.Text>
          )}
        </div>
      )}
    </Card>
  )
}
