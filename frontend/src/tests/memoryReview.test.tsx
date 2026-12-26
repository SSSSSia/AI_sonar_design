import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { ContextUsage, MemoryReview, TaskEvidence } from '../pages/session/MemoryReview'

afterEach(cleanup)
const item = { id: 'q', key: 'spacing' as const, name: '阵元间距', value: '25', unit: 'mm',
  source_session_id: 'aaaaaaaa', source_ir2_version: 2,
  current: { name: '间距', value: '40', unit: 'mm', source_ref: 'IR1.inferred' } }

const conditions = { device_type: '线列阵', frequency_hz: '30000' }
const matched = { state: 'matched' as const, observed: conditions, changed: [], missing: [] }

it('仅在工况相符且可修订时允许预填，沿用当前参数名和历史单位', () => {
  const f = vi.fn()
  const items = [{ ...item, conditions, scope_check: matched, status: 'suggest' as const }]
  const {rerender} = render(<MemoryReview items={items}/>)
  expect(screen.queryByRole('button')).toBeNull()
  rerender(<MemoryReview items={items} onResolve={f}/>)
  expect(screen.getByText(/来源条件 · 线列阵 · 频率 30 kHz/)).toBeTruthy()
  expect(screen.getByText(/已记录的条件一致/)).toBeTruthy()
  expect(f).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button'))
  expect(f).toHaveBeenCalledWith('间距', '25 mm')
})
it('旧快照即使曾建议沿用，缺少工况核对也不能预填', () => {
  render(<MemoryReview items={[{ ...item, status: 'suggest' }]} onResolve={vi.fn()}/>)
  expect(screen.getByText(/旧记录缺少工况核对/)).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
})

it('历史声速即使曾记录为同工况可复用也只允许对照', () => {
  render(<MemoryReview items={[{ ...item, key: 'speed', name: '声速', unit: 'm/s', value: '1500',
    current: undefined, conditions, scope_check: matched, status: 'suggest' }]} onResolve={vi.fn()}/>)
  expect(screen.getByText(/尚未同时核对介质、温度与盐度/)).toBeTruthy()
  expect(screen.getByText(/历史 1500 m\/s/)).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
})

it.each(['pending', 'suggest'] as const)('工况变化或缺失时明示差异，拦截 %s 预填', status => {
  const entry = { ...item, status, conditions }
  const {rerender} = render(<MemoryReview items={[{ ...entry, scope_check: {
    state: 'changed', observed: { ...conditions, frequency_hz: '60000' }, changed: ['frequency_hz'], missing: [],
  }}]} onResolve={vi.fn()}/>)
  expect(screen.getByText(/频率变化 · 30 kHz → 60 kHz/)).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
  rerender(<MemoryReview items={[{ ...entry, scope_check: {
    state: 'unknown', observed: { device_type: '线列阵' }, changed: [], missing: ['frequency_hz'],
  }}]} onResolve={vi.fn()}/>)
  expect(screen.getByText(/频率待核对 · 历史 30 kHz，本次 未确认/)).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
})

it.each(['current', 'pending', 'different', 'matches'] as const)('不以旧值绕过 %s', status => {
  render(<MemoryReview items={[{...item, status, conditions, scope_check: matched}]} onResolve={vi.fn()}/>)
  expect(screen.getByText(/历史 25 mm/)).toBeTruthy()
  expect(screen.getByText(/本次 40 mm/)).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
})
it('即使无文字摘录或面板收起，仍明示被预算排除的候选尺寸，不提供自动填值', () => {
  const context_gaps = [{component:'水听器', fields:['外径','长度']}, {component:'护套',fields:['壁厚']}]
  const {rerender} = render(<TaskEvidence memory={{context_gaps, notes:[]}}/>)
  const gap = '水听器的外径、长度：检索到了候选原文，受上下文限制，本次未送入取值核验。请人工核对。'
  expect(screen.getByText(gap).closest('details')).toBeNull()
  expect(screen.getByText(/护套的壁厚/)).toBeTruthy()
  expect(screen.queryByText(/本次设计文字依据/)).toBeNull()
  expect(screen.queryByRole('button')).toBeNull()
  const notes = [{topic:'工况', quote:'浅水区作业。', source_ref:'IR0.raw_text', start:0}]
  rerender(<TaskEvidence memory={{context_gaps, notes}}/>)
  expect(screen.getByText(/本次设计文字依据/).closest('details')?.open).toBe(false)
  expect(screen.getByText(gap).closest('details')).toBeNull()
  rerender(<TaskEvidence memory={{notes}}/>)
  expect(screen.queryByText(gap)).toBeNull()
})

it('明示被排除和截断的片段', () => {
  render(<ContextUsage usage={{used_chars: 90, budget_chars: 100, entries: [
    {index: 0, kind: 'document', source_chars: 113, sent_chars: 75, truncated_at_source: true},
    {index: 1, kind: 'summary', source_chars: 19, sent_chars: 0, truncated_at_source: false},
  ]}}/>)
  expect(screen.getByText(/选用 1\/2 条/)).toBeTruthy()
  expect(screen.getByText(/75 \/ 113 字符/)).toBeTruthy()
  expect(screen.getByText(/摘要 · 未选用/)).toBeTruthy()
})
