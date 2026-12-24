import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { Ir1, RetrievalTraceItem } from '../api/workflow'
import { RetrievalTrace } from '../pages/session/RetrievalTrace'

vi.mock('../components/KbRefDrawer', () => ({
  KbRefDrawer: ({ ref }: { ref: { docId: string; location: string; snippet: string } }) =>
    <div role="dialog">{ref.docId} / {ref.location} / {ref.snippet}</div>,
}))
afterEach(cleanup)

const ir1: Ir1 = {
  objectives: [], missing_items: [], sub_queries: ['设计间距', '壳体尺寸', '供电条件', '工况'],
  retrieved_context: [
    { doc_id: 'doc', location: '尺寸:间距', kind: 'graph', snippet: '邻接实体' },
    { doc_id: 'doc', location: '第3页', snippet: '设计间距为 20 mm。' },
    { doc_id: 'knowledge-base', location: 'unknown', snippet: '无原文位置的描述' },
  ],
}
const withTrace = (): Ir1 => {
  const [a, b, c, d] = ir1.sub_queries
  const rows: RetrievalTraceItem[] = [
    {
      query: a, decision: 'candidate', status: 'document', stop_reason: 'document_found',
      attempts: [
        { query: a, level: 'graph', status: 'graph_only', elapsed_ms: 52, document_count: 0, graph_count: 1 },
        { query: '间距 取值依据', level: 'bm25', status: 'document', elapsed_ms: 9, document_count: 1, graph_count: 0 },
      ],
      evidence_indices: [1, 0],
    },
    {
      query: b, decision: 'review', status: 'summary_only', stop_reason: 'unavailable',
      attempts: [{ query: b, level: 'local', status: 'summary_only', elapsed_ms: 150, document_count: 0, graph_count: 0 }],
      evidence_indices: [2],
    },
    {
      query: c, decision: 'review', status: 'empty', stop_reason: 'no_new_evidence',
      attempts: [c, c + ' 参考值'].map(query => ({
        query, level: 'text', status: 'empty', elapsed_ms: 0, document_count: 0, graph_count: 0,
      })),
      evidence_indices: [],
    },
    { query: d, decision: 'review', status: 'error', stop_reason: 'unavailable', attempts: [], evidence_indices: [] },
  ]
  return { ...ir1, retrieval_trace: rows }
}
describe('检索轨迹', () => {
  it('默认收起，展示逐题补查和停止原因，并按当前证据下标打开对应原文', () => {
    const { container } = render(<RetrievalTrace ir1={withTrace()} />)
    const panel = container.querySelector('details')!
    expect(panel.open).toBe(false)
    fireEvent.click(screen.getByText(/检索轨迹 · 4 个问题 · 补查 2 次/))
    expect(panel.open).toBe(true)
    expect(screen.getByText('3 项待核对')).toBeTruthy()
    fireEvent.click(screen.getByText('设计间距'))
    expect(screen.getByText('间距 取值依据')).toBeTruthy()
    expect(screen.getByText(/关键词 · 9 ms/)).toBeTruthy()
    expect(screen.getByText('#2 原文片段')).toBeTruthy()
    expect(screen.getByText('#1 图谱线索')).toBeTruthy()
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '核对原文' }))
    expect(screen.getByRole('dialog').textContent).toBe('doc / 第3页 / 设计间距为 20 mm。')
  })

  it('图谱或摘要不提供直接原文入口，未取证与未调用明确区分', () => {
    render(<RetrievalTrace ir1={withTrace()} />)
    fireEvent.click(screen.getByText(/检索轨迹/))
    for (const q of ir1.sub_queries) fireEvent.click(screen.getByText(q))
    expect(screen.getAllByRole('button', { name: '核对原文' })).toHaveLength(1)
    expect(screen.getByText('摘要缺少原文位置，需人工核对')).toBeTruthy()
    expect(screen.getByText('补查未增加证据，需人工核对')).toBeTruthy()
    expect(screen.getByText('未调用检索服务')).toBeTruthy()
  })

  it('兼容历史快照和未解析会话，不伪造检索结论', () => {
    const { container, rerender } = render(<RetrievalTrace ir1={null} />)
    expect(container.firstChild).toBeNull()
    rerender(<RetrievalTrace ir1={ir1} />)
    fireEvent.click(screen.getByText('检索问题 · 4 条'))
    expect(screen.getByText('设计间距')).toBeTruthy()
    expect(screen.queryByText(/待核对/)).toBeNull()
    expect(screen.getByText(/未保存逐条检索轨迹/)).toBeTruthy()
  })
})

it('相关原文仍缺对应部件尺寸时，展示待核原因并保留原文入口', () => {
  const example = withTrace()
  const first = example.retrieval_trace![0]
  first.decision = 'review'
  first.stop_reason = 'round_limit'
  render(<RetrievalTrace ir1={example} />)
  fireEvent.click(screen.getByText(/检索轨迹/))
  fireEvent.click(screen.getByText(first.query))
  expect(screen.getByText('尺寸待核对')).toBeTruthy()
  expect(screen.getByText(/尚未定位该部件的尺寸原文/)).toBeTruthy()
  expect(screen.getAllByRole('button', {name:'核对原文'})).toHaveLength(1)
})
