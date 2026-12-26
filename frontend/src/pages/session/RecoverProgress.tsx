import { useEffect, useRef, useState } from 'react'
import { App, Button, Modal } from 'antd'
import { getSession } from '../../api/sessions'
import { getIr, type IrEnvelope } from '../../api/workflow'
import { errText, post } from '../../api/client'
import type { DesignSession } from '../../api/types'
import { IR_TYPE_CN } from '../../lib/stageLabel'

const next = { A1: '生成参数方案', A2: '等待方案审阅', A3: '校验三维模型', A4: '等待模型审阅', A5: '确认知识候选已保存并完成会话' }

type Target = {
  id: string
  status: 'running' | 'paused'
  stage: keyof typeof next
  type: IrEnvelope['ir_type']
  version: number
}

export function recoveryCandidate(
  session: Pick<DesignSession, 'id' | 'pipelineStatus' | 'currentStage'>,
  snapshots: (IrEnvelope | undefined)[],
): Target | null {
  const { id, currentStage: stage, pipelineStatus: status } = session
  if (stage !== 'A1' && stage !== 'A2' && stage !== 'A3' && stage !== 'A4' && stage !== 'A5') return null
  if (status !== 'running' && status !== 'paused') return null
  const active = snapshots.filter((s): s is IrEnvelope => !!s && !s.invalidated)
  const n = Number(stage[1])
  const output = active.find(s => s.ir_type === 'IR' + n)
  if (!output || output.created_by !== stage || !Number.isInteger(output.version) || output.version < 1) return null
  if (active.some(s => Number(s.ir_type[2]) > n)) return null
  if (!active.some(s => s.ir_type === 'IR' + (n - 1))) return null
  if (status === 'paused' && (stage === 'A1' || stage === 'A5' ||
    (stage === 'A3' && !active.some(s => s.ir_type === 'IR2' && s.created_by === 'e1_forward')))) return null
  return { id, status, stage, type: output.ir_type, version: output.version }
}

// 父组件以会话、阶段、状态和版本为 key，任一变化都重置等待期并关闭旧确认框。
export function RecoverProgress({ target, onRefresh }: { target: Target; onRefresh: () => Promise<void> }) {
  const { id, status, stage, type, version } = target
  const { message } = App.useApp()
  const [ready, setReady] = useState(false)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const submitting = useRef(false)
  useEffect(() => {
    const timer = window.setTimeout(() => setReady(true), 30_000)
    return () => window.clearTimeout(timer)
  }, [])

  async function recover() {
    if (submitting.current) return
    submitting.current = true
    setBusy(true)
    try {
      // 保持用户确认的版本，不自动改用刚刷到的新版本。最终校验由工作流加锁完成。
      const [s, output] = await Promise.all([getSession(id), getIr(id, type)])
      if (s.id !== id || s.pipelineStatus !== status || s.currentStage !== stage ||
          output.invalidated || output.ir_type !== type || output.version !== version || output.created_by !== stage) {
        message.warning('进度或版本已变化，请查看最新结果。')
        return
      }
      await post('/workflow/sessions/' + id + '/reconcile', { stage, version })
      message.success('已恢复进度，下一步将' + next[stage] + '。')
    } catch (e) {
      message.error(errText(e))
    } finally {
      setOpen(false)
      setBusy(false)
      submitting.current = false
      await onRefresh()
    }
  }

  if (!ready) return null
  return <>
    <Button onClick={() => setOpen(true)} disabled={busy}>恢复进度</Button>
    <Modal open={open} title="使用已保存的结果恢复进度？" okText="确认恢复" cancelText="取消"
      onCancel={() => !busy && setOpen(false)} onOk={recover} confirmLoading={busy} cancelButtonProps={{ disabled: busy }}>
      <p>{IR_TYPE_CN[type]} v{version} 已保存，流程仍停留在当前步骤。</p>
      <p>确认后将{next[stage]}，不会重新生成当前结果或自动批准方案。</p>
    </Modal>
  </>
}
