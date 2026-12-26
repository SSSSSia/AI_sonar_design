import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { App, ConfigProvider } from 'antd'
import { RecoverProgress, recoveryCandidate } from '../pages/session/RecoverProgress'
import { getSession } from '../api/sessions'
import { post } from '../api/client'
import { getIr, type IrEnvelope } from '../api/workflow'

vi.mock('../api/sessions', () => ({ getSession: vi.fn() }))
vi.mock('../api/workflow', () => ({ getIr: vi.fn() }))
vi.mock('../api/client', () => ({ post: vi.fn(), errText: String }))

const session = { id: 's', currentStage: 'A3', pipelineStatus: 'running' as const }
const scheme: IrEnvelope = { ir_type:'IR2', created_by:'A2', version:2, invalidated:false, content:{}, schema_version:'1' }
const model: IrEnvelope = { ...scheme, ir_type:'IR3', created_by:'A3', version:7 }
const target = recoveryCandidate(session, [scheme, model])!
const refresh = vi.fn().mockResolvedValue(undefined)

beforeEach(() => {
  vi.useFakeTimers()
  vi.spyOn(window, 'getComputedStyle').mockImplementation(el => (el as HTMLElement).style)
  vi.mocked(getSession).mockResolvedValue({ ...session, title:'demo', projectId:'p', createdAt:'', updatedAt:'' })
  vi.mocked(getIr).mockResolvedValue(model)
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

it('只允许版本有效、来源匹配、未交付下游的进行中阶段', () => {
  expect(target).toMatchObject({ stage: 'A3', type: 'IR3', version: 7 })
  expect(recoveryCandidate(session, [model])).toBeNull()
  for (const patch of [{invalidated:true}, {created_by:'tune'}, {version:0}]) {
    expect(recoveryCandidate(session, [scheme, {...model, ...patch}])).toBeNull()
  }
  expect(recoveryCandidate(session, [scheme, model, {...model, ir_type:'IR4'}])).toBeNull()
  for (const currentStage of ['A5', 'gate1', 'gate2', 'knowledge']) {
    expect(recoveryCandidate({...session, currentStage}, [scheme, model])).toBeNull()
  }
  for (const pipelineStatus of ['completed','pending','failed','paused'] as const) {
    expect(recoveryCandidate({...session, pipelineStatus}, [scheme, model])).toBeNull()
  }
  expect(recoveryCandidate({...session, pipelineStatus:'paused'}, [{...scheme, created_by:'e1_forward'}, model])).toBeTruthy()
})

it('A5 仅在有效校验及知识候选已保存后允许恢复', () => {
  const s = {...session, currentStage:'A5'}
  const check: IrEnvelope = {...scheme, ir_type:'IR4', created_by:'A4'}
  const candidate: IrEnvelope = {...scheme, ir_type:'IR5', created_by:'A5'}
  expect(recoveryCandidate(s,[check,candidate])).toMatchObject({stage:'A5',version:2})
  expect(recoveryCandidate(s,[candidate])).toBeNull()
  expect(recoveryCandidate({...s,pipelineStatus:'paused'},[check,candidate])).toBeNull()
})

function open() {
  render(<ConfigProvider theme={{token:{motion:false}}}><App>
    <RecoverProgress target={target} onRefresh={refresh}/>
  </App></ConfigProvider>)
  act(() => { vi.advanceTimersByTime(29999) })
  expect(screen.queryByText('恢复进度')).toBeNull()
  act(() => { vi.advanceTimersByTime(1) })
  fireEvent.click(screen.getByText('恢复进度'))
  expect(screen.getByText(/v7 已保存/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
}

it('等待、确认、主动重读会话和产物后只按已确认版本续派一次', async () => {
  open()
  const confirm = screen.getByText('确认恢复')
  await act(async () => { fireEvent.click(confirm); fireEvent.click(confirm) })
  expect(getSession).toHaveBeenCalledWith('s')
  expect(getIr).toHaveBeenCalledWith('s', 'IR3')
  expect(post).toHaveBeenCalledOnce()
  expect(post).toHaveBeenCalledWith('/workflow/sessions/s/reconcile', {stage:'A3',version:7})
  expect(refresh).toHaveBeenCalledOnce()
})

it('等待期间版本变化，只刷新，不提交恢复', async () => {
  open()
  vi.mocked(getIr).mockResolvedValue({...model, version:8})
  await act(async () => { fireEvent.click(screen.getByText('确认恢复')) })
  expect(post).not.toHaveBeenCalled()
  expect(refresh).toHaveBeenCalledOnce()
})
