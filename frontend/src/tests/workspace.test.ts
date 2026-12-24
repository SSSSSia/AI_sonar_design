import { describe, expect, it } from 'vitest'
import { listOrigin, menuKey, sessionTarget } from '../lib/workspace'
import { loadDraft, saveDraft, clearDraft } from '../lib/sessionDraft'

describe('workspace routes and drafts', () => {
  it('keeps list state on return, ignores unrelated destinations', () => {
    expect(listOrigin({ from: '/sessions?status=paused&project=abc' })).toBe('/sessions?status=paused&project=abc')
    expect(listOrigin({ from: '/kb?tab=graph&node=abc' })).toBe('/kb?tab=graph&node=abc')
    expect(listOrigin({ from: '/kb-other?tab=graph' })).toBe('/sessions')
    expect(listOrigin({ from: '//example.org/sessions' })).toBe('/sessions')
    expect(listOrigin({ from: '/sessions/a/logs' })).toBe('/sessions')
  })
  it('selects only the current group and preserves deep links', () => {
    expect(menuKey('/sessions/new','?project=x')).toBe('/sessions/new')
    expect(menuKey('/sessions/xyz','')).toBe('/sessions/xyz/overview')
    expect(menuKey('/sessions','?project=x&status=paused')).toBe('/sessions?status=paused')
    expect(menuKey('/kb','?tab=graph&node=123')).toBe('/kb?tab=graph')
  })
  it('keeps a parameter within one design only', () => {
    const target = (path: string) => sessionTarget(path, '/sessions/a/model', '?param=length%2F1&old=1')
    expect(target('/sessions/a/evidence')).toBe('/sessions/a/evidence?param=length%2F1')
    expect(target('/sessions/b/evidence')).toBe('/sessions/b/evidence')
    expect(target('/sessions/a/logs')).toBe('/sessions/a/logs')
  })
  it('isolates project drafts by scope', () => {
    saveDraft({ title: 'one', projectId:'a', requirement:'hello' }, ':demo:a')
    expect(loadDraft(':demo:b')).toBeNull()
    expect(loadDraft(':other:a')).toBeNull()
    expect(loadDraft(':demo:a')?.title).toBe('one')
    clearDraft(':demo:a')
  })
})
