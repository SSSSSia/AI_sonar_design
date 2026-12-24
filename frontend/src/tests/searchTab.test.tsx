import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { SearchTab } from '../pages/kb/SearchTab'

const state = vi.hoisted(() => ({ level: 'local', location: 'text-unit-0' }))
vi.mock('@tanstack/react-query', () => ({
  useQuery: ({ queryKey }: { queryKey: string[] }) => queryKey[0] === 'kb-bases'
    ? { data: { bases: [] } }
    : { data: { level: state.level, degraded_from: [], hits: [{
        doc_id: '手册.txt', doc_name: '手册.txt', text: '长度为 80 mm。', location: state.location, score: null,
      }] } },
}))
vi.mock('../pages/kb/SourceDocument', () => ({
  SourceDocument: ({ id, location }: { id: string; location: string }) => <div>{id}#{location}</div>,
}))

afterEach(cleanup)

function renderHit(level: string, location = 'text-unit-0') {
  Object.assign(state, { level, location })
  render(<MemoryRouter><SearchTab /></MemoryRouter>)
}

it.each(['local', 'basic'])('SDK %s 显示索引标题和原文，避免用标题查询数据库', level => {
  renderHit(level)
  for (const text of ['索引原文', '手册.txt', 'text-unit-0', '长度为 80 mm。']) {
    expect(screen.getByText(text)).toBeTruthy()
  }
  expect(screen.queryByText('聚合')).toBeNull()
  expect(screen.queryByRole('button', { name: '手册.txt' })).toBeNull()
})

it('数据库命中即使与索引段同名，也保留打开原文的入口', () => {
  renderHit('hybrid')
  fireEvent.click(screen.getByRole('button', { name: '手册.txt' }))
  expect(screen.getByText('手册.txt#text-unit-0')).toBeTruthy()
})

it('SDK 缺少索引原文时保留聚合标签', () => {
  renderHit('local', '')
  expect(screen.getByText('聚合')).toBeTruthy()
  expect(screen.queryByText('索引原文')).toBeNull()
})
