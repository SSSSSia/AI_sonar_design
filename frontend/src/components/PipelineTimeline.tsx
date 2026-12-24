import { Progress, Typography } from 'antd'
import { CheckCircleFilled, PauseCircleFilled, ExclamationCircleFilled } from '@ant-design/icons'

export interface PipelineNodeState {
  key: string
  label: string
  sub?: string
  gate?: boolean
  state: 'done' | 'active' | 'pending' | 'failed'
}

/**
 * 固定管线时间线（A-01）：A1→A2→gate1→A3→A4→gate2→A5。
 * currentStage 语义：运行中 = 该阶段进行中；gate1/gate2 = 暂停待裁决；completed = 全部完成。
 */
export function buildTimeline(currentStage: string | null | undefined, status: string): PipelineNodeState[] {
  const nodes: { key: string; label: string; gate?: boolean }[] = [
    { key: 'A1', label: '需求解析' },
    { key: 'A2', label: '方案生成' },
    { key: 'gate1', label: '确认方案', gate: true },
    { key: 'A3', label: 'CAD 建模' },
    { key: 'A4', label: '合规校验' },
    { key: 'gate2', label: '审阅模型', gate: true },
    { key: 'A5', label: '知识归档' },
  ]
  const idx = nodes.findIndex((n) => n.key === currentStage)
  const failed = status === 'failed'
  return nodes.map((n, i) => {
    let state: PipelineNodeState['state'] = 'pending'
    if (status === 'pending') state = 'pending'
    else if (status === 'completed') state = 'done'
    else if (currentStage === 'knowledge') state = i === nodes.length-1 ? 'active' : 'done'
    else if (failed && idx >= 0 && i <= idx) state = i === idx ? 'failed' : 'done'
    else if (idx >= 0 && i < idx) state = 'done'
    else if (i === idx) state = 'active'
    return { ...n, state }
  })
}

/** 颜色即状态语义：蓝=进行中/已通过，琥珀=待人工裁决，红=失败，灰=未到（ADR-021 浅色 token）。 */
const C = {
  track: 'var(--border)',
  progressed: 'var(--accent)',
  gate: 'var(--warn)',
  failed: 'var(--err)',
  text1: 'var(--text-1)',
  text3: 'var(--text-3)',
}

export function PipelineTimeline({ nodes, percent }: { nodes: PipelineNodeState[]; percent?: number }) {
  return (
    <div style={{ padding: '10px 4px 2px' }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', overflowX: 'auto', paddingBlock: 3 }}>
        {nodes.map((n, i) => {
          const active = n.state === 'active'
          const gateActive = active && n.gate
          const filled = n.state === 'done' || gateActive || n.state === 'failed'
          return (
            <div key={n.key} aria-current={active ? 'step' : undefined} style={{ flex: 1, minWidth: 82, textAlign: 'center', position: 'relative' }}>
              {i > 0 && (
                <span
                  style={{
                    position: 'absolute', top: 13, left: '-50%', width: '100%', height: 2, borderRadius: 1,
                    background: n.state === 'pending' ? C.track : C.progressed,
                  }}
                />
              )}
              <div
                className={gateActive ? 'gate-pulse' : undefined}
                style={{
                  width: 26, height: 26, borderRadius: '50%', margin: '0 auto', position: 'relative', zIndex: 1,
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  fontSize: n.gate ? 11 : 10.5, fontWeight: 600, fontFamily: 'var(--mono)',
                  background: n.state === 'done' ? C.progressed : gateActive ? C.gate
                    : n.state === 'failed' ? C.failed : 'var(--card)',
                  border: `2px solid ${
                    n.state === 'pending' ? C.track
                      : n.state === 'failed' ? C.failed
                      : gateActive ? C.gate : C.progressed}`,
                  color: filled ? '#ffffff' : active ? C.progressed : C.text3,
                }}
              >
                {n.state === 'done' ? <CheckCircleFilled />
                  : gateActive ? <PauseCircleFilled />
                  : n.state === 'failed' ? <ExclamationCircleFilled />
                  : i+1}
              </div>
              <div
                style={{
                  marginTop: 6, fontSize: 12,
                  color: n.state === 'pending' ? C.text3 : active ? C.text1 : 'var(--text-2)',
                  fontWeight: active ? 600 : 400,
                }}
              >
                {n.label}
              </div>
              {n.sub && <div className="mono" style={{ fontSize: 10.5, color: C.text3, marginTop: 1 }}>{n.sub}</div>}
            </div>
          )
        })}
      </div>
      {percent !== undefined && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, margin: '10px 4px 0' }}>
          <Progress percent={Math.round(percent)} size="small" style={{ flex: 1, marginBottom: 0 }} showInfo={false} />
          <Typography.Text type="secondary" className="mono" style={{ fontSize: 12 }}>
            {Math.round(percent)}%
          </Typography.Text>
        </div>
      )}
    </div>
  )
}
