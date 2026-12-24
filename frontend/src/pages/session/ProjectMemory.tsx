import { conditionSummary } from './memoryConditions'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, App, Button, Card, Checkbox, Modal, Typography } from 'antd'
import dayjs from 'dayjs'
import { errText } from '../../api/client'
import { forgetMemory, listMemory, saveMemory, type DesignMemory, type MemoryKey } from '../../api/designMemory'
import type { Ir2, Ir2Param, ReviewRecord } from '../../api/workflow'
import { hasAnyRole, useAuthStore } from '../../stores/authStore'
import { parseReviewMetadata } from './comboView'

const rowStyle = {
  display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' as const,
  borderTop: '1px solid var(--hairline)', paddingTop: 10, marginTop: 10,
}

function quantity(p: Pick<DesignMemory, 'value' | 'unit'>) {
  return p.value + (p.unit && p.unit !== '-' ? ' ' + p.unit : '')
}

function source(item: DesignMemory) {
  return (item.sessionTitle || '历史会话') + ' · 方案 v' + item.ir2Version + ' · ' + dayjs(item.updatedAt).format('YYYY-MM-DD')
}

function useProjectMemory(projectId?: string) {
  const username = useAuthStore(s => s.username)
  const roles = useAuthStore(s => s.roles)
  const allowed = !!username && !!projectId && hasAnyRole(roles, ['admin', 'designer'])
  const key = ['project-memory', username, projectId]
  const query = useQuery({
    queryKey: key, queryFn: () => listMemory(projectId!), enabled: allowed, gcTime: 0, retry: false,
  })
  return { query, allowed, scope: allowed ? JSON.stringify(key) : '', items: query.data?.items ?? [] }
}

// 勾选只留在本次页面内。换项目、换用户或清空项目时，旧选择立即失效。
export function useMemoryChoice(projectId?: string) {
  const memory = useProjectMemory(projectId)
  const [selection, setSelection] = useState<{ scope: string; ids: string[] } | null>(null)
  const ids = selection?.scope === memory.scope ? selection.ids : []
  useEffect(() => setSelection(null), [memory.scope])
  const select = (ids: string[]) => setSelection({ scope: memory.scope, ids })
  const stale = ids.some(id => !memory.items.some(item => item.id === id))
  const blocked = stale || (ids.length > 0 && memory.query.isError)
  return { ...memory, projectId, ids, select, blocked }
}

function LoadWarning({ retry }: { retry: () => void }) {
  return <Alert type="warning" showIcon style={{ marginBottom: 12 }}
    message="个人项目记忆暂时不可用"
    action={<Button size="small" onClick={retry}>重新加载</Button>} />
}

export function MemoryPicker({ choice, disabled, requirement = '' }: {
  choice: ReturnType<typeof useMemoryChoice>
  disabled: boolean
  requirement?: string
}) {
  const { query, allowed, items, select, ids, projectId, blocked } = choice
  const { message } = App.useApp()
  const [removing, setRemoving] = useState<DesignMemory | null>(null)
  const [busy, setBusy] = useState(false)

  if (!allowed || !projectId) return null
  if (blocked) return <Alert showIcon type="warning" style={{ marginBottom: 12 }}
    message={query.isError ? '无法核实已选记忆，请重试或清除选择后继续。' : '已选记忆已替换或移除，请清除选择后重新勾选。'}
    action={<>
      {query.isError && <Button size="small" onClick={() => void query.refetch()}>重试</Button>}
      <Button size="small" onClick={() => select([])}>清除选择</Button>
    </>} />
  if (query.isError) return <LoadWarning retry={() => void query.refetch()} />
  if (query.isPending) return null
  if (!items.length) return <div style={{ color: 'var(--text-2)', marginBottom: 20, fontSize: 13 }}>
    暂无可用的个人项目记忆。模型审阅通过后，可在交付物页记住需求中明确的阵元间距、阵元数、声速或拖鱼主体尺寸。
  </div>

  // 只提示可能相关的记忆，不自动勾选，更不把历史数值写回表单。
  const related = (item: DesignMemory) => {
    const input = requirement.toLowerCase()
    return aliases[item.key].some(a => input.includes(a)) ||
      (item.key.startsWith('hull_') && input.includes('拖鱼')) ||
      ((item.key === 'spacing' || item.key === 'count') && /阵元|阵列|线列阵/.test(input))
  }
  async function forget(item: DesignMemory) {
    if (busy) return
    setBusy(true)
    try {
      const result = await forgetMemory(item.projectId, item.id)
      if (!result.forgotten) throw new Error('未能移除，请核对最新记忆。')
      select(ids.filter(id => id !== item.id))
      message.success('已从个人项目记忆中移除')
    } catch (error) {
      message.error(errText(error))
    } finally {
      setRemoving(null)
      await query.refetch()
      setBusy(false)
    }
  }

  return <Card size="small" style={{ marginBottom: 20, background: 'var(--bg-deep)' }}>
    <Typography.Text strong>个人项目记忆</Typography.Text>
    <Typography.Text type="secondary" style={{ marginLeft: 8 }}>已选 {ids.length} 项</Typography.Text>
    <div style={{ marginTop: 4, fontSize: 13, color: 'var(--text-2)' }}>
      勾选的历史值及其设备与工况会随本次会话提交，有会话权限的成员可见。仅供核对，不会直接参与计算。选择不会写入草稿。审核时将核对设备和工况。
    </div>
    {[...items].sort((a,b) => Number(related(b)) - Number(related(a))).map(item =>
      <div key={item.id} style={rowStyle}>
      <Checkbox checked={ids.includes(item.id)} disabled={disabled || busy}
        onChange={e => select(e.target.checked ? [...ids, item.id] : ids.filter(id => id !== item.id))}>
        {item.name} <strong>{quantity(item)}</strong>
      </Checkbox>
      <div style={{ flex: '1 1 200px', fontSize: 12 }}>
        {related(item) && <strong style={{ color: 'var(--accent)' }}>与需求相关 · </strong>}
        <span>{conditionSummary(item.conditions) || '历史工况未记录'}</span>
        <div style={{ color: 'var(--text-2)' }}>{source(item)}</div>
      </div>
      <Button size="small" type="text" danger disabled={disabled || busy} onClick={() => setRemoving(item)}>移除</Button>
    </div>)}
    <Modal open={!!removing} title="移除这条个人记忆？" okText="确认移除" okButtonProps={{ danger: true }}
      cancelText="取消" confirmLoading={busy} onCancel={() => !busy && setRemoving(null)}
      onOk={() => removing && forget(removing)}>
      {removing && <p>{removing.name} {quantity(removing)} 将不再出现在后续会话中。已有会话的记录不受影响。</p>}
    </Modal>
  </Card>
}

const aliases: Record<MemoryKey, string[]> = {
  spacing: ['阵元间距', '间距', 'spacing', 'd_spacing'],
  count: ['阵元数', '阵元数目', '阵元总数', '总阵元数', '阵元数量', '声阵规模', 'elements', 'n_elements'],
  speed: ['声速', 'sound_speed'],
  hull_radius: ['主体半径'],
  hull_length: ['主体耐压段长度'],
}
const units: Record<MemoryKey, string[]> = { spacing: ['mm', 'cm', 'm'], count: ['', '-', '个'], speed: ['m/s'],
  hull_radius: ['mm', 'cm', 'm'], hull_length: ['mm', 'cm', 'm'] }
function memoryKey(name: string) {
  return (Object.keys(aliases) as MemoryKey[]).find(k => aliases[k].includes(name.trim().toLowerCase()))
}

export function approvedParams(reviews: ReviewRecord[], ir2: Ir2, version: number) {
  const gate = reviews.find(r => r.gate === 'gate2')
  const meta = parseReviewMetadata(gate)
  const snapshot = meta?.snapshot_combo?.IR2
  const policy = meta?.combo_policy
  // 快照 ID、来源和项目权限由写入端再次核验，客户端只显示当前版本的有效选项。
  if (gate?.decision !== 'approved' || !snapshot?.snapshot_id || snapshot.version !== version ||
      !('valid' in snapshot) || snapshot.valid !== true || !snapshot.content_sha256 ||
      policy?.exception !== null || !['pass', 'incomplete'].includes(policy.ir4_overall ?? '')) return []

  return ir2.parameters.flatMap(p => {
    const key = memoryKey(p.name)
    if (key?.startsWith('hull_') && (!ir2.device_type?.includes('拖鱼') ||
        !/^[\p{L}\p{N} ._\/·()（）-]{1,64}$/u.test(ir2.device_type.trim()))) return []
    if ('explicit' in p && p.explicit !== true) return []
    if (!key || !/^P-\d{3,10}$/.test(p.id) || p.source_type !== 'estimated' || p.source_ref !== 'IR1.objectives' ||
        !units[key].includes((p.unit || '').trim()) ||
        ir2.parameter_reviews?.some(r => memoryKey(r.name) === key) ||
        ir2.parameters.filter(other => other.id === p.id || memoryKey(other.name) === key).length !== 1) return []
    const value = String(p.value).trim()
    if (!['string', 'number'].includes(typeof p.value) || !/^\d{1,16}(?:\.\d{1,16})?$/.test(value) ||
        !Number.isFinite(Number(value)) || Number(value) <= 0 ||
        (key === 'count' && !/^\d+(?:\.0+)?$/.test(value))) return []
    return [{ key, param: p, value }]
  })
}

interface SnapshotRef { projectId: string; sessionId: string; ir2Version: number }

export function SaveProjectMemory({ params, ...snapshot }: SnapshotRef & { params: ReturnType<typeof approvedParams> }) {
  const { query, items, allowed } = useProjectMemory(snapshot.projectId)
  const { message } = App.useApp()
  const [pending, setPending] = useState<{ old: DesignMemory; next: Ir2Param } | null>(null)
  const [saving, setSaving] = useState('')
  if (!allowed || !params.length || query.isPending) return null
  if (query.isError) return <LoadWarning retry={() => void query.refetch()} />

  async function save(param: Ir2Param, old?: DesignMemory) {
    if (saving) return
    setSaving(param.id)
    try {
      await saveMemory({ ...snapshot, paramId: param.id, expectedId: old?.id })
      message.success('已记住' + param.name + '，新建同项目会话时可选择核对')
    } catch (error) {
      message.error(errText(error))
    } finally {
      setPending(null)
      await query.refetch()
      setSaving('')
    }
  }

  return <Card size="small" style={{ marginTop: 16 }}>
    <Typography.Text strong>个人项目记忆</Typography.Text>
    <Typography.Text type="secondary" style={{ marginLeft: 8 }}>仅本人可选用，保留来源和已确认的工况，不写入知识库</Typography.Text>
    {params.map(({ key, param, value }) => {
      const old = items.find(item => item.key === key)
      const saved = old && old.sessionId.replaceAll('-', '') === snapshot.sessionId.replaceAll('-', '') &&
        old.ir2Version === snapshot.ir2Version
      return <div key={key} style={rowStyle}>
        <span>{param.name} <strong>{quantity({ value, unit: param.unit })}</strong></span>
        <Typography.Text type="secondary" style={{ fontSize: 12, flex: '1 1 180px' }}>
          {old && !saved ? '原记忆 ' + quantity(old) + ' · ' + source(old) : '来自已批准的设计需求 · 方案 v' + snapshot.ir2Version}
        </Typography.Text>
        <Button size="small" loading={saving === param.id} disabled={!!saved || !!saving}
          onClick={() => old ? setPending({ old, next: param }) : void save(param)}>
          {saved ? '已记住' : old ? '替换记忆' : '记住此值'}
        </Button>
      </div>
    })}
    <Modal open={!!pending} title="替换已保存的个人记忆？" okText="确认替换" cancelText="取消"
      confirmLoading={!!saving} onCancel={() => !saving && setPending(null)}
      onOk={() => pending && save(pending.next, pending.old)}>
      {pending && <p>将{pending.next.name}从 {quantity(pending.old)} 改为 {quantity({ value: String(pending.next.value), unit: pending.next.unit })}。已有会话的记录不受影响。</p>}
    </Modal>
  </Card>
}
