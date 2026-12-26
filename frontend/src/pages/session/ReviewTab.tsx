import { PreferredDetails } from '../../components/PersonalPreferences'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, App as AntdApp, Button, Card, Checkbox, Form, Image, Input, Modal, Radio, Select, Space, Table, Tag, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  getIrVersion, parseIr, postReview, reviseIr1,
  type Ir1, type Ir2, type Ir2Param, type Ir3, type Ir3Feature, type Ir4, type Ir3VisionCheck, type ReviewRecord,
} from '../../api/workflow'
import { getSessionVisionViewsUrl } from '../../api/sessions'
import { updateParameter, type ParamProposal } from '../../api/cadAgent'
import { get, post, errText } from '../../api/client'
import { RetrievalTrace } from './RetrievalTrace'
import { ContextUsage, MemoryReview, TaskEvidence } from './MemoryReview'
import { DeviceCheck, DesignRestrictions, ParameterChecks, editedObjectives, prepareObjectives } from './ParameterChecks'
import { CadStrategy, type Choice, type Preview } from './CadStrategy'
import { useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { confirmParamProposals, ignoreParamProposal, listParamProposals, listTunes } from '../../api/cadAgent'
import { summarizeTunes } from './tuneSummary'
import { formatReferenceUsed } from './referenceUsed'
import { findingColor, verdictText, visionCardState, visionMetaLine } from './visionView'
import { formatDisplayTransforms, formatMappedObjectParams, formatParamMapping } from './paramMapping'
import {
  aggregateUnresolved, buildVersionList, diffIr2Params, latestApprovedGate2,
  type ComboVersionRow, type ParamDiffRow,
} from './comboView'
import { latestChanges, ModelChecks, ReviewParameters } from './ReviewBoard'
import './review.css'
import { isPlaceholder, parameterUsage, parseKbRef } from '../../components/ParamTable'
import { TraceDrawer } from '../../components/TraceDrawer'
import { KbRefDrawer } from '../../components/KbRefDrawer'
import { ReviewAnnotation } from '../../components/ReviewAnnotation'
import { hasAnyRole, useAuthStore } from '../../stores/authStore'
import { ir1Degraded, normalizeMissingItems, gateLabel, stageLabel, fmtTime } from '../../lib/stageLabel'


/** E1 参数变更提案卡（T11.3）：微调定稿实测几何 vs 登记参数的偏差，人工确认后回写 IR2
 *  （value+derivation 同步）→ IR4/IR5 定向失效 → A4 重算 → 回审阅关②复审。 */
function ProposalCard({ sessionId, ir2Version, ir3Version }: { sessionId: string; ir2Version: number; ir3Version: number }) {
  const { message, modal } = AntdApp.useApp()
  const writer = hasAnyRole(useAuthStore(s => s.roles), ['admin', 'designer'])
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState(false)
  const proposalsQuery = useQuery({
    queryKey: ['e1-proposals', sessionId, ir2Version, ir3Version],
    queryFn: () => listParamProposals(sessionId),
    refetchInterval: 30_000,
  })
  const proposals = proposalsQuery.data?.proposals ?? []
  if (proposalsQuery.isError) return <Alert type="warning" showIcon message="暂时无法核对微调后的尺寸偏差"
    action={<Button size="small" onClick={() => void proposalsQuery.refetch()}>重试</Button>} />
  if (proposalsQuery.isLoading || proposals.length === 0) return null
  const pending = proposals.filter((p) => p.status === 'proposed' && p.ir3_version === ir3Version)

  const changes = latestChanges(pending)
  const newest = new Set(changes.map(p => p.id))
  function requestApply(items: ParamProposal[]) {
    if (!writer || busy || !items.length) return
    const final = latestChanges(items)
    modal.confirm({
      title: '将模型实测值写入设计方案？',
      content: <div>{final.length < items.length && <p>同一参数只应用最新一轮的实测值。</p>}
        {final.map(p => <div key={p.id}>{p.param_name || '未命名尺寸'} · {p.old_value} → {p.new_value} {p.unit}</div>)}
        <p>系统将生成新方案版本，重新校验模型并提交复审。原校验结果和报告将失效。</p></div>,
      okText: '确认并重新校验', cancelText: '返回核对',
      onOk: () => apply(items.map(p => p.id)),
    })
  }
  async function apply(ids: string[]) {
    setBusy(true)
    try {
      const r = await confirmParamProposals(sessionId, ids, {
        expected_ir2_version: ir2Version, expected_ir3_version: ir3Version,
      })
      message.success(`已更新 ${r.applied} 项参数，方案 v${r.ir2_version} 将重新校验并提交复审`)
      void queryClient.invalidateQueries({ queryKey: ['ir', sessionId] })
      void queryClient.invalidateQueries({ queryKey: ['session', sessionId] })
      void queryClient.invalidateQueries({ queryKey: ['e1-proposals', sessionId] })
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : '参数更新失败')
    } finally {
      setBusy(false)
    }
  }

  async function ignore(id: string) {
    setBusy(true)
    try {
      await ignoreParamProposal(id)
      void queryClient.invalidateQueries({ queryKey: ['e1-proposals', sessionId] })
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const columns: ColumnsType<ParamProposal> = [
    { title: '参数', dataIndex: 'param_name', render: v => v || '未命名尺寸' },
    { title: '轮次', dataIndex: 'round_no', width: 72, render: (v) => `第 ${v} 轮` },
    { title: '原登记值', width: 92, render: (_, r) => `${r.old_value} ${r.unit}` },
    { title: '实测值', width: 92, render: (_, r) => <b style={{ color: 'var(--err)' }}>{r.new_value} {r.unit}</b> },
    { title: '偏差幅度', dataIndex: 'delta_pct', width: 82, render: (v) => <Tag color={v >= 20 ? 'red' : 'orange'}>{v}%</Tag> },
    { title: '状态', dataIndex: 'status', width: 78, render: (s,r) =>
      s === 'proposed' ? newest.has(r.id) ? <Tag color="gold">待确认</Tag> : <Tag>较早轮次</Tag>
        : s === 'applied' ? <Tag color="green">已回写</Tag> : <Tag>{s === 'superseded' ? '已替代' : '已忽略'}</Tag> },
    {
      title: '操作', key: 'ops', width: 130,
      render: (_, r) => writer && r.status === 'proposed' ? (
        <Space size={4}>
          <Button size="small" type="primary" ghost loading={busy} disabled={!newest.has(r.id)}
            onClick={() => requestApply(pending.filter(p => p.param_id === r.param_id))}>应用</Button>
          <Button size="small" loading={busy} onClick={() => modal.confirm({ title: '忽略这条实测偏差？', content: '将保留原登记值。', okText: '确认忽略', cancelText: '取消', onOk: () => ignore(r.id) })}>忽略</Button>
        </Space>
      ) : r.status === 'applied' ? <Typography.Text type="secondary" style={{ fontSize: 11 }}>方案 v{r.applied_ir2_version}</Typography.Text> : null,
    },
  ]

  return (
    <Card
      size="small"
      title="微调后的尺寸偏差"
      extra={
        writer && pending.length > 0 && (
          <Button size="small" loading={busy} onClick={() => requestApply(pending)}>
            全部应用（{changes.length}）
          </Button>
        )
      }
    >
      <p style={{ margin: '0 0 10px', color: 'var(--text-2)' }}>
        {writer ? '应用后将更新方案并重新校验，忽略则保留原值。' : '实测偏差由设计人员或管理员确认。'}
      </p>
      <Table rowKey="id" size="small" className="rb-deviations" pagination={false} columns={columns}
        scroll={{ x: 640 }} dataSource={proposals} />
    </Card>
  )
}
const REWORK_OPTIONS: Record<string, { value: string; label: string }[]> = {
  gate1: [
    { value: 'A2', label: '重新生成方案（默认）' },
    { value: 'A1', label: '重新解析需求并补查' },
  ],
  gate2: [
    { value: 'A2', label: '重新生成方案' },
    { value: 'A3', label: '重新建模' },
  ],
}

// 同版本 HTTP 对账保留手动修改。会话、审批阶段、需求或方案换版后重置表单与意见。
export function ReviewTab(props: Omit<Parameters<typeof VersionReview>[0], 'clearDraft'>) {
  const { sessionId, gate, paused, versions } = props
  const scope = [sessionId, gate, paused, versions?.IR1, versions?.IR2, versions?.IR3, versions?.IR4].join(':')
  const [cleared, setCleared] = useState(false)
  return <>
    {cleared && <Alert type="warning" showIcon closable onClose={() => setCleared(false)}
      message="已离开原审阅版本，未提交的修改已清除。请按当前版本重新核对。" />}
    <VersionReview key={scope} {...props} clearDraft={setCleared} />
  </>
}

function VersionReview({
  clearDraft,
  sessionId,
  gate,
  paused,
  ir1,
  ir2,
  ir3,
  ir4,
  reviews,
  versions,
  onGoModel,
  ir0RawText,
  onGoReport,
  onDecided,
}: {
  clearDraft: (cleared: boolean) => void
  sessionId: string
  gate: 'gate1' | 'gate2' | null
  paused: boolean
  ir1: Ir1 | null
  ir2: Ir2 | null
  ir3: Ir3 | null
  ir4: Ir4 | null
  reviews: ReviewRecord[]
  /** T14.6 审阅版本条件：审阅人实际查看的各 IR 版本（缺省不携带=旧客户端行为） */
  versions?: { IR1?: number; IR2?: number; IR3?: number; IR4?: number; IR5?: number }
  onGoModel?: () => void
  ir0RawText?: string | null
  onGoReport?: () => void
  onDecided: (approved: boolean) => Promise<void>
}) {
  const { message } = AntdApp.useApp()
  const queryClient = useQueryClient()
  const roles = useAuthStore((s) => s.roles)
  const canDecide = hasAnyRole(roles, ['admin', 'reviewer'])
  // T8.5：gate2 裁决前提示活跃微调会话——确保审阅的即交付的版本（D8-3 衔接语义）
  const tunesQuery = useQuery({
    queryKey: ['cad-tune', sessionId],
    queryFn: () => listTunes(sessionId),
    enabled: gate === 'gate2',
  })
  const tuneSum = summarizeTunes(gate === 'gate2' ? tunesQuery.data?.sessions : undefined)
  const navigate = useNavigate()
  const location = useLocation()
  useEffect(() => {
    if (location.hash === '#history' && reviews.length) {
      const frame = requestAnimationFrame(() => document.getElementById('history')?.scrollIntoView())
      return () => cancelAnimationFrame(frame)
    }
  }, [location.hash, reviews.length])
  const [savingPlan, setSavingPlan] = useState(false)
  const planPath = '/kb/references/sessions/' + sessionId + '/plan'
  const plan = useQuery({
    queryKey: ['cad-plan', sessionId, versions?.IR2],
    queryFn: () => get<Preview>(planPath, { version: versions?.IR2 }),
    enabled: gate === 'gate1' && !!ir2 && !!versions?.IR2,
    retry: false,
  })
  async function changePlan(choice: Choice) {
    setSavingPlan(true)
    try {
      const body = choice.mode === 'manual' ? { mode: choice.mode, ref_id: choice.ref_id, kind: choice.kind, sha256: choice.sha256, catalog_version: choice.catalog_version } : choice
      const res = await post<{version: number}>(planPath, { ...body, version: versions?.IR2 })
      message.success('建模策略已保存至方案 v' + res.version)
    } catch (e) {
      message.error(errText(e))
    } finally {
      await queryClient.invalidateQueries({ queryKey: ['ir', sessionId] })
      await queryClient.invalidateQueries({ queryKey: ['cad-plan', sessionId] })
      setSavingPlan(false)
    }
  }
  // 驳回也需提交当前被审版本，避免按缺省版本误处理另一版方案。
  const expected = gate === 'gate1' ? versions?.IR2 : versions?.IR3
  const snapshotProblem = !expected || !(gate === 'gate1' ? ir2 : ir3)
    ? '尚未载入当前审阅版本，请刷新后再试。' : ''
  function approvalProblem() {
    if (gate === 'gate1' && ir2?.parameter_reviews?.some(r => r.reason === 'conflict'))
      return '方案中有冲突值。请由设计人员核对取值并重算，或退回补查。'
    if (!ir2?.parameters.length) return '方案缺少参数，请退回重新生成方案。'
    if (gate === 'gate1') {
      if (!ir2.parameters.some(p => ['explicit','confirmed','formula','standard'].includes(parameterUsage(p))))
        return '暂无可用取值，请核对参数并重算后再批准。'
      if (plan.isError || plan.data?.error || ['read_failed','db_unavailable'].includes(plan.data?.reason ?? ''))
        return '未能确认建模策略，请返回方案重新检查模板。'
      if (!plan.data || plan.isFetching) return '正在检查建模策略，请稍候。'
      if (plan.data.missing?.length) return '当前配方缺少必要参数，请先修订需求或更换建模策略。'
    } else if (gate === 'gate2') {
      if (!ir4 || !versions?.IR4) return '当前模型缺少有效的校验报告，请重新校验后再批准。'
      if (tunesQuery.isError) return '未能确认模型微调状态，请重新检查。'
      if (!tunesQuery.data || tunesQuery.isFetching) return '正在检查模型微调状态，请稍候。'
      if (tuneSum.active) return '模型正在微调，请先结束微调并校验最终版本。'
    }
    return ''
  }
  const [decisionOpen, setDecisionOpen] = useState(false)

  const [traceParam, setTraceParam] = useState<Ir2Param | null>(null)
  const [kbRefParam, setKbRefParam] = useState<Ir2Param | null>(null)
  const [decision, setDecision] = useState<'approved' | 'rejected'>('approved')
  const [reworkStage, setReworkStage] = useState<string>(gate === 'gate2' && ir3?.reference_used?.generation_source !== 'deterministic_recipe' ? (ir4?.issues.find((i) => i.suggestion)?.suggestion?.replace('back_to_', '') ?? 'A2') : 'A2')
  const recipe = gate === 'gate2' && ir3?.reference_used?.generation_source === 'deterministic_recipe'
  const [annotations, setAnnotations] = useState('')
  // T15.6/C-0：IR4 fail 批准的显式人工例外（后端强制校验，前端同步拦截）
  const [exceptionGranted, setExceptionGranted] = useState(false)
  const [exceptionReason, setExceptionReason] = useState('')
  const [editing, setEditing] = useState(false)
  const [editParam, setEditParam] = useState<Ir2Param | null>(null)
  const [editForm] = Form.useForm()
  const [ir1Editing, setIr1Editing] = useState(false)
  const [ir1Form] = Form.useForm()
  const [submitting, setSubmitting] = useState(false)
  const [revising, setRevising] = useState(false)
  const active = useRef(false)
  const hasDraft = useRef(false)
  useLayoutEffect(() => {
    hasDraft.current = (ir1Editing && !revising) || (!!editParam && !editing) ||
      (!submitting && !!(annotations.trim() || exceptionReason.trim() || exceptionGranted))
  })
  useLayoutEffect(() => {
    active.current = true
    return () => {
      active.current = false
      if (hasDraft.current) clearDraft(true)
    }
  }, [clearDraft])
  const [base, setBase] = useState<{ ir1: number; ir2: number; name?: string }>()
  const allowRevision = gate === 'gate1' && paused && !!versions?.IR1 && !!versions?.IR2 && hasAnyRole(roles, ['admin', 'designer'])
  function startRevision(name?: string, value = '') {
    if (!ir1 || !allowRevision || !versions?.IR1 || !versions?.IR2) return
    setBase({ ir1: versions.IR1, ir2: versions.IR2, name })
    ir1Form.setFieldsValue({
      objectives: prepareObjectives(ir1.objectives.filter(o => !isPlaceholder(o.value)), name, value),
      missingText: Array.from(new Set([...(ir1.missing_items ?? []),
        ...ir1.objectives.filter(o => isPlaceholder(o.value)).map(o => o.dimension)])).join('\n'),
    })
    setIr1Editing(true)
  }

  const approved = decision === 'approved'
  const failApproval = gate === 'gate2' && approved && ir4?.overall === 'fail'
  const blocker = snapshotProblem || (savingPlan ? '正在保存建模策略，请稍候。' : '')
    || (!approved && reworkStage==='A1' && annotations.length > 180 ? '补查意见请精简至 180 字以内。' : '')
    || (!approved && recipe && reworkStage === 'A3' ? '当前使用参数化配方，请修改参数或退回方案。' : '')
    || (approved ? approvalProblem() : !annotations.trim() ? '请填写需要修改的内容。' : '')
    || (failApproval && (!exceptionGranted || !exceptionReason.trim()) ? '例外批准前请确认复核并填写理由。' : '')
  const actionLabel = !approved ? '退回重算' : gate === 'gate1' ? '批准并开始建模'
    : failApproval ? '例外批准并查看交付' : '批准并查看交付'

  async function submit() {
    if (submitting || !canDecide || !paused || !gate || !expected || blocker) return
    setSubmitting(true)
    try {
      const effects = await postReview(sessionId, gate, {
        decision,
        annotations: annotations.trim() ? [annotations.trim()] : [],
        reworkStage: decision === 'rejected' ? reworkStage : undefined,
        expectedSnapshotVersion: expected,
        expectedIr4Version: gate === 'gate2' ? versions?.IR4 : undefined,
        exceptionGranted: failApproval ? true : undefined,
        exceptionReason: failApproval ? exceptionReason.trim() : undefined,
      })
      message.success(
        decision === 'approved'
          ? `已批准，流程进入${effects.resumed_to ? stageLabel(effects.resumed_to).replace(/^A\d+\s*/, '') : '下一阶段'}`
          : `已驳回，回退${stageLabel(effects.rework_stage).replace(/^A\d+\s*/, '')}重算（原 ${effects.invalidated?.length ?? 0} 份下游产物已作废）`,
      )
      setAnnotations('')
      setExceptionGranted(false)
      setExceptionReason('')
      try {
        await onDecided(approved)
      } catch {
        message.warning('审阅已提交，页面未能刷新。请手动刷新查看进度。')
      }
      // 成功后保持本版操作锁，等父页面的阶段或版本更新卸载本组件。
      setDecisionOpen(false)
    } catch (e) {
      message.error(errText(e))
      setSubmitting(false)
    }
  }

  const errCount = ir4?.issues.filter((i) => i.severity === 'error').length ?? 0

  const modelStage = gate === 'gate2' || (!gate && !!ir3)
  const pending = ir2?.parameter_reviews ?? []
  const conflicts = pending.filter(r => r.reason === 'conflict').length
  const canWrite = hasAnyRole(roles, ['admin', 'designer'])
  const resolve = allowRevision && ir1 ? startRevision : undefined
  const notices = [
    conflicts && `${conflicts} 项取值冲突`,
    plan.data?.missing?.length && `${plan.data.missing.length} 项模板缺项`,
  ].filter(Boolean)
  const version = modelStage ? versions?.IR3 : versions?.IR2
  const hint = !paused || !gate ? '当前没有待提交的审阅。'
    : snapshotProblem ? '当前版本未载入，请刷新后再审阅。'
    : !modelStage && notices.length ? `${notices.join('，')}。处理后才能批准建模。`
    : approvalProblem() || (ir4?.overall === 'fail' && modelStage ? '请先核对校验错误。例外批准须填写理由。'
      : modelStage && ir4?.overall === 'incomplete' ? '自动校验已结束，仍有待复核项，批准后将列入正式报告。'
      : modelStage ? '核对实测尺寸和校验报告，批准后即可交付。' : '核对设计值和建模策略，批准后开始建模。')
  const attention = !!gate && !!(snapshotProblem || approvalProblem() || (modelStage && ir4?.overall !== 'pass'))
  const missing = ir1 ? normalizeMissingItems(ir1.missing_items).dims : []
  const gaps = missing.filter(s => s.startsWith('待核对（'))
  const otherMissing = missing.filter(s => !s.startsWith('待核对（'))

  return (
    <div className="review-board">
      <header className="rb-head" data-attention={attention}>
        <div role="status">
          <h2>{modelStage ? '模型核对' : '方案核对'}{version ? <small>v{version}</small> : null}
            {ir2?.device_type && <span>{ir2.device_type}</span>}</h2>
          <p>{hint}</p>
        </div>
        <Space wrap size={8}>
          {resolve && <Button disabled={submitting || savingPlan} onClick={() => resolve()}>修订需求</Button>}
          {gate === 'gate2' && ir2 && paused && canWrite && !!versions?.IR2 && !!versions?.IR3 &&
            <Button disabled={submitting || !params(ir2).some(p => typeof p.value === 'number' && ['explicit','confirmed'].includes(parameterUsage(p)))}
              onClick={() => {
                const p = params(ir2).find(p => typeof p.value === 'number' && ['explicit','confirmed'].includes(parameterUsage(p)))
                setEditParam(p ?? null)
                editForm.resetFields()
                editForm.setFieldsValue({ pid: p?.id })
              }}>修改参数</Button>}
          {modelStage && ir3 && onGoModel && <Button onClick={onGoModel}>查看三维模型</Button>}
          {paused && gate && canDecide && <Button type="primary" loading={submitting} disabled={savingPlan}
            onClick={() => setDecisionOpen(true)}>{gate === 'gate1' ? '审阅方案' : '审阅模型'}</Button>}
        </Space>
      </header>
      {paused && gate && !canDecide &&
        <Alert type="info" showIcon message="审阅决定由审阅人或管理员提交。" />}
      <div className="rb-grid" data-plan={gate === 'gate1'}>
        <div className="rb-stack rb-main">
          {modelStage && <ModelChecks parameters={ir2?.parameters} report={ir4} model={ir3} onGoReport={onGoReport} />}
          {gate === 'gate2' && paused && !!versions?.IR2 && !!versions?.IR3 &&
            <ProposalCard sessionId={sessionId} ir2Version={versions.IR2} ir3Version={versions.IR3} />}
          {ir2 ? <ReviewParameters rows={params(ir2)} model={modelStage ? ir3 : null}
            onConfirm={submitting || savingPlan ? undefined : resolve}
            onTrace={setTraceParam} onKbRef={setKbRefParam}
            onEvidence={p => navigate('/sessions/' + sessionId + '/evidence?param=' + encodeURIComponent(p.id), { state: location.state })} />
            : <div className="rb-panel rb-empty">方案尚未生成。</div>}
          {gate === 'gate1' && ir2 && <CadStrategy data={plan.data} error={plan.error}
            busy={savingPlan || submitting} editable={paused && canWrite}
            save={changePlan} refresh={() => void plan.refetch()} />}
        </div>
        <aside className="rb-stack rb-side" aria-label="核对事项与原始材料">
          {gate === 'gate1' && <ParameterChecks items={pending} missing={plan.data?.missing} onResolve={resolve} />}
          {gate === 'gate1' && ir2 && <>
            <DeviceCheck scheme={ir2} />
            <DesignRestrictions scheme={ir2} />
          </>}
          <MemoryReview items={ir2?.memory_review} onResolve={submitting || savingPlan ? undefined : resolve} />
          {(ir1 || ir0RawText) && <section className="rb-panel rb-goals">
            <h3>设计要求</h3>
            {ir0RawText && <p>{ir0RawText}</p>}
            {ir1 && ir1Degraded(ir1) && <p className="rb-warn">需求未能完整解析，请对照原始描述。</p>}
            {!!otherMissing.length && <p className="rb-warn">待补充或核对 · {otherMissing.join('、')}</p>}
            {!!gaps.length && <details className="rb-gaps">
              <summary>检索依据待核对 · {gaps.length} 项</summary>
              <ul>{gaps.map(s => <li key={s}>{s.replace(/^待核对（([^）]+)）/, '$1 · ')}</li>)}</ul>
            </details>}
            {!!ir1?.objectives.length && <details open={!ir0RawText || ir1.objectives.length <= 5}>
              <summary>已提取的目标 · {ir1.objectives.length} 项</summary>
              <dl>{ir1.objectives.map((o,i) =>
                <div key={i}><dt>{o.dimension}</dt><dd>{String(o.value ?? '待核对')}{!o.explicit && <small>推断</small>}</dd></div>)}</dl>
            </details>}
          </section>}
          {gate !== 'gate1' && !!pending.length && <details className="sonar-detail">
            <summary>方案阶段待核记录 · {pending.length} 项</summary><ParameterChecks items={pending} />
          </details>}
          <TaskEvidence memory={ir2?.task_memory} />
        </aside>
      </div>
      {ir2?.design_document && <details className="sonar-detail"><summary>查看建模前的方案草稿</summary>
        <p>此处保留原始草稿。尺寸及单位请对照设计参数和模型实测结果。</p>
        <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.8 }}>{ir2.design_document}</div>
      </details>}
      {ir3 && <details className="sonar-detail"><summary>模型结构与视觉检查详情</summary>
        <Ir3Card ir3={ir3} params={ir2?.parameters ?? []} />
        <VisionCheckCard sessionId={sessionId} vc={ir3.vision_check} ir3Version={versions?.IR3} />
      </details>}
      {roles.includes('admin') && (!!ir1?.retrieval_trace?.length || ir2?.context_usage) &&
        <PreferredDetails setting="expandTrace" className="sonar-detail"><summary>技术详情 · 检索过程与上下文用量</summary>
          {!!ir1?.retrieval_trace?.length && <RetrievalTrace ir1={ir1} />}
          <ContextUsage usage={ir2?.context_usage} />
        </PreferredDetails>}
      <Modal
        title="核对设计目标与参数" forceRender
        confirmLoading={revising} closable={!revising} keyboard={!revising} maskClosable={false}
        cancelButtonProps={{ disabled: revising }}
        open={ir1Editing}
        onCancel={() => setIr1Editing(false)}
        okText="确认并重算方案"
        width={640}
        onOk={async () => {
          if (revising) return
          const values = await ir1Form.validateFields()
          if (!active.current) return
          if (!base || base.ir1 !== versions?.IR1 || base.ir2 !== versions?.IR2 || !allowRevision) {
            message.warning('方案已发生变化，请关闭窗口，刷新后重新核对。')
            return
          }
          const objectives = editedObjectives(values.objectives ?? [], ir1?.objectives ?? [], base.name)
          if (!objectives.length) {
            message.warning('请至少保留一个目标。')
            return
          }
          const provided = new Set(objectives.filter(o => o.explicit && !isPlaceholder(o.value)).map(o => o.dimension))
          if (objectives.some(o => isPlaceholder(o.value))) {
            message.warning('请填写实际取值。暂时未知的项目请移至缺失项。')
            return
          }
          setRevising(true)
          try {
            await reviseIr1(sessionId, {
              expected_ir1_version: base.ir1,
              expected_ir2_version: base.ir2,
              objectives,
              missing_items: String(values.missingText ?? '').split('\n').map((x: string) => x.trim())
                .filter(x => x && !provided.has(x)),
              reason: '人工核对修订',
            })
            message.success('已提交重新检索与方案重算。请在新版本中核对依据和计算结果。')
            setIr1Editing(false)
            void queryClient.invalidateQueries({ queryKey: ['ir', sessionId] })
            void queryClient.invalidateQueries({ queryKey: ['session', sessionId] })
          } catch (e) {
            message.error(e instanceof ApiError ? e.message : '修订失败，请核对当前版本。')
            void queryClient.invalidateQueries({ queryKey: ['ir', sessionId] })
            void queryClient.invalidateQueries({ queryKey: ['session', sessionId] })
          } finally {
            setRevising(false)
          }
        }}
      >
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message="确认后按修订的需求重新检索，再生成方案。请为长度、频率等数值写明单位，并核对同一参数的不同叫法。"
          description="缺少单位或含禁止、范围等约束的值需单独核对。未确认的历史值仅供参考。"
        />
        <Form form={ir1Form} layout="vertical">
          <Form.List name="objectives">
            {(fields, { add, remove }) => (
              <>
                {fields.map((field) => (
                  <div key={field.key} style={{ display: 'grid', gap: 6, gridTemplateColumns:'minmax(0,1fr) minmax(0,1fr) auto', alignItems:'baseline', marginBottom:6 }}>
                    <Form.Item name={[field.name, 'dimension']} rules={[{ required: true, whitespace: true, message: '请填写目标名称' }]}
                      style={{ marginBottom: 0, minWidth: 0 }}>
                      <Input aria-label={`第 ${field.name + 1} 项名称`} placeholder="目标名称" />
                    </Form.Item>
                    <Form.Item name={[field.name, 'value']} rules={[{ required: true, whitespace: true, message: '请填写取值及单位' }]}
                      style={{ marginBottom: 0, minWidth: 0 }}>
                      <Input aria-label={`第 ${field.name + 1} 项取值`} placeholder="取值及单位" />
                    </Form.Item>
                    <Button type="text" size="small" danger onClick={() => remove(field.name)}>删除</Button>
                  </div>
                ))}
                <Button type="dashed" size="small" onClick={() => add({ dimension: '', value: '' })} style={{ marginTop: 4 }}>
                  + 添加目标
                </Button>
              </>
            )}
          </Form.List>
          <Form.Item name="missingText" label="缺失项（每行一条）" style={{ marginTop: 12 }}>
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="更新参数并重新建模"
        open={!!editParam} confirmLoading={editing} closable={!editing} keyboard={!editing}
        cancelButtonProps={{disabled: editing}} maskClosable={false}
        onCancel={() => setEditParam(null)}
        okText="更新并重新建模"
        onOk={async () => {
          if (!editParam || editing || !versions?.IR2 || !versions?.IR3) return
          const values = await editForm.validateFields()
          if (!active.current) return
          if (values.value === undefined || !Number.isFinite(Number(values.value)) || Number(values.value) <= 0) {
            message.warning('参数值必须为正数')
            return
          }
          setEditing(true)
          try {
            const r = await updateParameter(sessionId, editParam.id, {
              value: Number(values.value), reason: values.reason,
              expected_ir2_version: versions.IR2, expected_ir3_version: versions.IR3,
            })
            const casc = r.cascaded?.length ? `，依赖重算 ${r.cascaded.length} 项下游公式参数` : ''
            message.success(`已更新方案 v${r.ir2_version}${casc}。重新建模后将提交复审。`)
            setEditParam(null)
            void queryClient.invalidateQueries({ queryKey: ['ir', sessionId] })
            void queryClient.invalidateQueries({ queryKey: ['session', sessionId] })
          } catch (e) {
            message.error(e instanceof ApiError ? e.message : '参数更新失败')
          } finally {
            setEditing(false)
          }
        }}
      >
        <Alert
          type="warning" showIcon style={{ marginBottom: 12 }}
          message={`将修改 ${editParam?.name ?? ''}（当前 ${String(editParam?.value ?? '')} ${editParam?.unit ?? ''}）`}
          description="提交后将重新建模、校验并交由人工复审。原模型、校验结果和报告将失效。"
        />
        <Form form={editForm} layout="vertical">
          <Form.Item name="pid" label="参数">
            <Select
              options={params(ir2 ?? { design_document: '', parameters: [] }).filter(p => typeof p.value === 'number' && ['explicit','confirmed'].includes(parameterUsage(p))).map((p) => ({ value: p.id, label: `${p.name} · ${String(p.value)} ${p.unit}` }))}
              onChange={v => {
                setEditParam(ir2?.parameters.find(p => p.id === v) ?? null)
                editForm.resetFields(['value', 'reason'])
              }}
            />
          </Form.Item>
          <Form.Item name="value" label={'新值（' + (editParam?.unit || '无单位') + '）'} rules={[{ required: true }]}>
            <Input type="number" />
          </Form.Item>
          <Form.Item name="reason" label="变更理由">
            <Input.TextArea rows={2} placeholder="如：任务书修订 / 评审意见" />
          </Form.Item>
        </Form>
      </Modal>

      {paused && gate && canDecide && (
        <Modal open={decisionOpen} title={gate === 'gate1' ? '方案审阅' : '模型与校验审阅'}
          width={550} okText={actionLabel} cancelText="返回核对" confirmLoading={submitting}
          okButtonProps={{ disabled: !!blocker, danger: !approved || failApproval }}
          cancelButtonProps={{ disabled: submitting }} keyboard={!submitting} closable={!submitting}
          maskClosable={false} onCancel={() => setDecisionOpen(false)} onOk={submit}>
          <Space direction="vertical" size={14} style={{width:'100%'}}>
            <Space wrap>
              {versions?.IR2 && <Tag>方案 v{versions.IR2}</Tag>}
              {gate==='gate2' && versions?.IR3 && <Tag>模型 v{versions.IR3}</Tag>}
              {gate==='gate2' && versions?.IR4 && ir4 && <Tag color={ir4.overall==='pass'?'green':ir4.overall==='fail'?'red':'orange'}>
                校验 v{versions.IR4} · {{pass:'通过',fail:'未通过',incomplete:'验证不完整'}[ir4.overall]}
              </Tag>}
              <span>{ir2?.parameters.length ?? 0} 项参数</span>
            </Space>
            <Radio.Group aria-label="审阅决定" value={decision} disabled={submitting}
              onChange={e => setDecision(e.target.value)}>
              <Radio value="approved">批准</Radio>
              <Radio value="rejected">退回修改</Radio>
            </Radio.Group>
            {!approved ? <>
              <div>
                <div style={{marginBottom:6}}>从哪个阶段重新开始？</div>
                <Radio.Group aria-label="回退目标" value={reworkStage} disabled={submitting}
                  onChange={e => setReworkStage(e.target.value)}>
                  {REWORK_OPTIONS[gate].map(o => <Radio value={o.value} key={o.value} disabled={recipe && o.value === 'A3'}>
                    {o.label.split('（')[0]}
                    {gate==='gate2' && ir4?.issues.some(i=>i.suggestion==='back_to_'+o.value)
                      && <Tag color="warning">建议</Tag>}
                  </Radio>)}
                </Radio.Group>
              </div>
              <Alert showIcon type="warning" message="该阶段及后续产物将失效，重算后需要再次审阅。"
                description={recipe ? '配方按参数生成固定几何。改尺寸请返回页面点「修改参数」，换策略请退回方案。'
                  : reworkStage === 'A1' ? '意见会用作补查方向。请勿填写密钥或无关信息。'
                  : reworkStage === 'A2' ? '意见会用于取证和方案改写。要改变明确要求，请先在方案页修订需求。'
                  : '意见会送交建模步骤。若要改变已确认尺寸，请使用「修改参数」。'} />
            </> : failApproval ? <>
              <Alert type="error" showIcon message={`校验未通过，发现 ${errCount} 项错误。建议退回修改。`}
                description="如确需例外批准，复核记录和理由将写入正式报告。" />
              <Checkbox checked={exceptionGranted} disabled={submitting} onChange={e=>setExceptionGranted(e.target.checked)}>
                我已逐项复核错误，确认本次例外批准
              </Checkbox>
              <Input.TextArea aria-label="例外理由" rows={2} value={exceptionReason} disabled={submitting}
                placeholder="填写例外理由（必填）" onChange={e=>setExceptionReason(e.target.value)} />
            </> : <Alert type={gate==='gate2' && ir4?.overall==='incomplete' ? 'warning':'info'} showIcon
              message={gate==='gate1' ? '批准后，系统将按当前方案生成三维模型并校验。'
                : ir4?.overall==='incomplete' ? '自动校验已结束，仍有待复核项。批准后，这些未决项会列入正式报告。'
                : '批准后将锁定当前版本，您可以下载正式报告及对应模型。'} />}
            <div>
              <label htmlFor="review-comment">审阅意见{approved?'（选填）':'（必填）'}</label>
              <Input.TextArea id="review-comment" rows={3} maxLength={!approved && reworkStage==='A1' ? 180 : 2000} showCount style={{marginTop:6}} value={annotations} disabled={submitting}
                placeholder={approved?'记录核对依据或备注':'说明需要修改的内容'} onChange={e=>setAnnotations(e.target.value)} />
            </div>
            {blocker && <Alert showIcon type="warning" message={blocker}
              action={approved && gate==='gate2' && tunesQuery.isError ?
                <Button size="small" onClick={()=>void tunesQuery.refetch()}>重新检查</Button> : undefined}/>}
          </Space>
        </Modal>
      )}

      {/* T15.6/C-2：组合卡在批准后（gate=null）才是关键读侧视图——组件自隐藏（无 gate2 批准凭证不渲染） */}
      <ComboCard
        sessionId={sessionId}
        reviews={reviews}
        versions={versions}
        ir1={ir1}
        ir2={ir2}
        ir4={ir4}
      />

      {reviews.length > 0 && (
        <Card id="history" title="审阅记录" size="small" style={{ scrollMarginTop: 165 }} styles={{ body: { padding: 0 } }}>
          <ReviewTable records={reviews} />
        </Card>
      )}

      <TraceDrawer param={traceParam} onClose={() => setTraceParam(null)} />
      <KbRefDrawer
        ref={(() => {
          if (!kbRefParam) return null
          const parsed = parseKbRef(kbRefParam.source_ref)
          return parsed ? { ...parsed, paramName: kbRefParam.name } : null
        })()}
        onClose={() => setKbRefParam(null)}
      />
    </div>
  )
}

function params(ir2: Ir2): Ir2Param[] {
  return ir2.parameters ?? []
}

// ---- IR3 建模产物卡（PHASE-007 T7.5，呈现实测分段与参数联动）----
function fmtMm(v: number): string {
  return v.toLocaleString('zh-CN', { maximumFractionDigits: 1 })
}

function fmtVol(v: number): string {
  if (v >= 1e6) return `${(v / 1e6).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} L`
  return `${(v / 1000).toLocaleString('zh-CN', { maximumFractionDigits: 1 })} cm³`
}

function geomSummary(f: Ir3Feature): string {
  const b = f.geometry.bbox_mm
  if (!Array.isArray(b) || b.length !== 3) return '—'
  const [dx, dy, dz] = b
  const round = typeof dx === 'number' && typeof dy === 'number'
    && Math.abs(dx - dy) / Math.max(dx, dy, 1e-9) < 0.02
  const dims = round
    ? `Ø${fmtMm(dx ?? 0)} × ${fmtMm(dz ?? 0)}`
    : `${fmtMm(dx ?? 0)} × ${fmtMm(dy ?? 0)} × ${fmtMm(dz ?? 0)}`
  const vol = f.geometry.volume_mm3
  const volStr = typeof vol === 'number' && vol > 0 ? ` · ${fmtVol(vol)}` : ''
  return `${dims} mm${volStr}`
}

function Ir3Card({ ir3, params }: { ir3: Ir3; params: Ir2Param[] }) {
  const summary = ir3.geometry_summary
  const paramMap = new Map(params.map((p) => [p.id, p]))
  const hasMeasured = (f: Ir3Feature) => Array.isArray(f.geometry.bbox_mm)
  const refLine = formatReferenceUsed(ir3.reference_used)
  const mapLine = formatParamMapping(ir3.param_mapping)
  // T15.5：verified 对象逐条明细（「对象（role）：壁厚 3 mm、…」）——摘要行只有计数，明细才见实测值
  const mapDetailLines = (ir3.param_mapping?.objects ?? [])
    .map((o) => formatMappedObjectParams(o))
    .filter((s): s is string => s !== null)
  const displayLine = formatDisplayTransforms(ir3.display_transforms)

  const columns: ColumnsType<Ir3Feature> = [
    { title: '特征', dataIndex: 'feature_id', width: 90, render: (v) => <span style={{ fontFamily: 'monospace', fontSize: 12 }}>{v}</span> },
    { title: '所属段', dataIndex: 'segment', width: 90, render: (v) => <span style={{ fontFamily: 'monospace', fontSize: 12 }}>{v}</span> },
    { title: '几何摘要', key: 'geom', render: (_, f) => <span style={{ fontSize: 12.5 }}>{geomSummary(f)}</span> },
    {
      title: '联动参数', key: 'linked',
      render: (_, f) => {
        if (!f.linked_param_id) return <Typography.Text type="secondary" style={{ fontSize: 12 }}>—（未联动）</Typography.Text>
        const p = paramMap.get(f.linked_param_id)
        return (
          <span style={{ fontSize: 12.5 }}>
            <span style={{ fontFamily: 'monospace' }}>{f.linked_param_id}</span>
            {p ? ` ${p.name}` : ''}
          </span>
        )
      },
    },
  ]

  return (
    <Card
      title="IR3 建模产物"
      size="small"
      extra={
        summary?.source === 'extraction_failed'
          ? <Tag color="warning">提取未成功</Tag>
          : summary?.source === 'extracted'
            ? <Tag color="success">实测提取</Tag>
            : undefined
      }
      styles={{ body: { padding: 0 } }}
    >
      {summary?.source === 'extraction_failed' ? (
        <div style={{ padding: '12px 16px' }}>
          <Alert
            type="info"
            showIcon
            message="几何提取未成功，无实测特征"
            description={summary.detail || '本轮 A4 仅完成引用完整性校验。'}
          />
        </div>
      ) : ir3.features.length > 0 && !hasMeasured(ir3.features[0]) ? (
        <div style={{ padding: '12px 16px' }}>
          <Alert
            type="info"
            showIcon
            message="旧版本快照：特征未携带实测几何数值"
            description="本会话生成于几何特征真实化（PHASE-007）之前，仅记录参数镜像，无数值校验物。"
          />
        </div>
      ) : (
        <>
          <Table
            rowKey="feature_id"
            size="small"
            dataSource={ir3.features}
            columns={columns}
            pagination={false}
            locale={{ emptyText: '无特征（降级产物）' }}
          />
          {summary?.source === 'extracted' && summary.bbox_mm && (
            <div style={{ padding: '10px 16px', borderTop: '1px solid var(--hairline)', fontSize: 12.5, color: 'var(--text-2)' }}>
              整体：{summary.part_count ?? '—'} 段 · 总包围盒{' '}
              {summary.bbox_mm.map((v) => fmtMm(v)).join(' × ')} mm
              {typeof summary.volume_mm3 === 'number' && summary.volume_mm3 > 0 ? ` · ${fmtVol(summary.volume_mm3)}` : ''}
            </div>
          )}
        </>
      )}
      {refLine && (
        <div style={{ padding: '8px 16px', borderTop: '1px solid var(--hairline)', fontSize: 12.5, color: 'var(--text-2)' }}>
          {refLine}
        </div>
      )}
      {mapLine && (
        <div style={{ padding: '8px 16px', borderTop: '1px solid var(--hairline)', fontSize: 12.5, color: 'var(--text-2)' }}>
          {mapLine}
          {mapDetailLines.map((line, i) => (
            <div key={i} style={{ color: 'var(--text-3)', marginTop: 2, fontFamily: 'monospace', fontSize: 12 }}>
              {line}
            </div>
          ))}
        </div>
      )}
      {displayLine && (
        <div style={{ padding: '8px 16px', borderTop: '1px solid var(--hairline)', fontSize: 12.5, color: 'var(--text-2)' }}>
          {displayLine}
        </div>
      )}
    </Card>
  )
}

// ---- 视觉校验卡（T18.6，ADR-017）：三视图 PNG+判词全文+findings——gate2 参考信号非判分依据
//      （A-07：数值判断交代码；T18.3 盲测判别上限已证，不虚增可信度）；三态诚实（A-16）。
function VisionCheckCard({ sessionId, vc, ir3Version }: {
  sessionId: string
  vc?: Ir3VisionCheck
  ir3Version?: number
}) {
  const state = visionCardState(vc)
  const viewsQuery = useQuery({
    queryKey: ['vision-views', sessionId, ir3Version],
    queryFn: () => getSessionVisionViewsUrl(sessionId, ir3Version),
    enabled: state.kind === 'checked',
    retry: false,
    staleTime: 5 * 60_000,
  })
  const meta = vc ? visionMetaLine(vc) : null
  return (
    <Card
      title="视觉校验（gate2 参考材料）"
      size="small"
      extra={<Tag color="default">参考信号 · 非判分依据</Tag>}
    >
      {state.kind === 'off' && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>{state.text}</Typography.Text>
      )}
      {state.kind === 'skipped' && (
        <Alert type="info" showIcon message={state.text} />
      )}
      {state.kind === 'checked' && vc && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {(vc.findings?.length ?? 0) > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              {vc.findings!.map((f, i) => (
                <div key={i} style={{ fontSize: 12.5 }}>
                  <Tag color={findingColor(f.severity)}>{f.severity}</Tag>
                  <span style={{ color: 'var(--text-1)' }}>{f.item}</span>
                  <span style={{ color: 'var(--text-2)' }}>——{f.detail}</span>
                </div>
              ))}
            </div>
          ) : (
            <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
              判词未见明显异常（不等于「通过」——是否采信由本关人工裁决）
            </Typography.Text>
          )}
          <div style={{
            fontSize: 12.5, color: 'var(--text-2)', background: 'var(--bg-deep)',
            border: '1px solid var(--hairline)', borderRadius: 6, padding: '8px 12px',
            whiteSpace: 'pre-wrap', wordBreak: 'break-word',
          }}>
            {verdictText(vc) ?? '判词全文缺失（如实呈现，A-16）'}
          </div>
          {viewsQuery.data === null ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>三视图留档缺位（上传失败，判词全文仍在上方可核对）</Typography.Text>
          ) : viewsQuery.data ? (
            <Image src={viewsQuery.data} width="100%" style={{ maxHeight: 320, objectFit: 'contain', border: '1px solid var(--border)', borderRadius: 6 }} />
          ) : (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>三视图加载中…</Typography.Text>
          )}
          {meta && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{meta}</Typography.Text>
          )}
        </div>
      )}
    </Card>
  )
}

// ---- 批准组合卡（T15.6/C-2 首批读侧，ADR-014 §5）：组合版本清单/未决项聚合/全参数 diff。
//      只读视图——不承担批准判定（服务端政策校验为准）；无批准凭证（历史会话）时整体隐藏。 ----
function ComboCard({ sessionId, reviews, versions, ir1, ir2, ir4 }: {
  sessionId: string
  reviews: ReviewRecord[]
  versions?: { IR1?: number; IR2?: number; IR3?: number; IR4?: number; IR5?: number }
  ir1: Ir1 | null
  ir2: Ir2 | null
  ir4: Ir4 | null
}) {
  const combo = latestApprovedGate2(reviews)
  const comboIr2Version = combo?.metadata.snapshot_combo?.IR2?.version ?? null
  const latestIr2Version = versions?.IR2 ?? null
  // 组合 IR2 ≠ 当前 latest IR2 → 按版本拉取批准时内容做 diff（getIrVersion，C-2 读侧配套端点）
  const needsHistorical = comboIr2Version != null && latestIr2Version != null && comboIr2Version !== latestIr2Version
  const historicalQuery = useQuery({
    queryKey: ['ir-version', sessionId, 'IR2', comboIr2Version],
    queryFn: () => getIrVersion(sessionId, 'IR2', comboIr2Version as number),
    enabled: needsHistorical,
  })
  if (!combo) return null
  const policy = combo.metadata.combo_policy
  const comboIr2: Ir2 | null = needsHistorical ? parseIr<Ir2>(historicalQuery.data) : ir2
  const diffRows = diffIr2Params(comboIr2?.parameters, ir2?.parameters)
  const changedRows = diffRows.filter((r) => r.state !== 'same')
  const unresolved = aggregateUnresolved(policy, ir4, ir1)
  const versionRows = buildVersionList(combo.metadata.snapshot_combo, {
    IR2: versions?.IR2, IR3: versions?.IR3, IR4: versions?.IR4,
  })
  const exception = policy?.exception
  const overallColor = policy?.ir4_overall === 'pass' ? 'success'
    : policy?.ir4_overall === 'fail' ? 'error' : 'warning'

  const versionColumns: ColumnsType<ComboVersionRow> = [
    { title: 'IR', dataIndex: 'ir_type', width: 70, render: (v) => <span style={{ fontFamily: 'monospace', fontSize: 12 }}>{v}</span> },
    { title: '组合版本', dataIndex: 'combo_version', width: 90, render: (v) => (v == null ? '—' : `v${v}`) },
    { title: '当前最新', dataIndex: 'latest_version', width: 90, render: (v) => (v == null ? '—' : `v${v}`) },
    {
      title: '钉定状态', key: 'pinned', width: 150,
      render: (_, r) => r.pinned_is_latest == null
        ? <Tag>—</Tag>
        : r.pinned_is_latest
          ? <Tag color="success">组合即最新</Tag>
          : <Tag color="warning">已有新版本（正式导出将被拒绝）</Tag>,
    },
    { title: '快照ID', dataIndex: 'snapshot_id', render: (v) => <span style={{ fontFamily: 'monospace', fontSize: 11.5 }}>{v ?? '—'}</span> },
    { title: '内容哈希', dataIndex: 'sha16', width: 160, render: (v) => <span style={{ fontFamily: 'monospace', fontSize: 11.5 }}>{v ? `${v}…` : '—'}</span> },
  ]
  const diffColumns: ColumnsType<ParamDiffRow> = [
    { title: '名称', dataIndex: 'name', width: 150, ellipsis: true },
    { title: '批准时值', dataIndex: 'combo_value', width: 130 },
    { title: '当前值', dataIndex: 'latest_value', width: 130 },
    {
      title: '状态', dataIndex: 'state', width: 100,
      render: (s) => s === 'changed' ? <Tag color="orange">已变更</Tag>
        : s === 'added' ? <Tag color="blue">批准后新增</Tag>
        : s === 'removed' ? <Tag color="red">批准后移除</Tag>
        : <Tag>一致</Tag>,
    },
  ]

  return (
    <Card
      title="已批准的交付版本"
      size="small"
      extra={
        <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
          批准于 {fmtTime(combo.record.decided_at)}
        </Typography.Text>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            批准时的模型校验结果
          </Typography.Text>{' '}
          <Tag color={overallColor}>{({pass:'通过', fail:'未通过', incomplete:'验证不完整'} as Record<string,string>)[String(policy?.ir4_overall)] ?? '未知'}</Tag>
          {exception?.granted && (
            <Typography.Text style={{ fontSize: 12.5, color: 'var(--err)' }}>
              人工例外已授予：{exception.reason}
            </Typography.Text>
          )}
          <details><summary>版本记录与技术标识</summary>
            <Table rowKey="ir_type" size="small" pagination={false} columns={versionColumns} dataSource={versionRows} />
          </details>
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            待核事项 · {unresolved.length} 项
          </Typography.Text>
          <div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {unresolved.length === 0 ? (
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>无未决项</Typography.Text>
            ) : unresolved.map((u) => (
              <Tag key={`${u.source}::${u.ref}`} color={u.source === 'IR1' ? 'blue' : 'gold'} style={{ fontSize: 11 }}>
                {u.source === 'IR1' ? '需求' : '校验'} · {u.ref}
              </Tag>
            ))}
          </div>
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            参数对照（批准方案{comboIr2Version != null ? ` v${comboIr2Version}` : ''} 与当前{latestIr2Version != null ? ` v${latestIr2Version}` : ''}）——{changedRows.length} 项差异
          </Typography.Text>
          {needsHistorical && historicalQuery.isLoading ? (
            <Typography.Text type="secondary" style={{ fontSize: 12.5, display: 'block', marginTop: 6 }}>正在读取批准方案…</Typography.Text>
          ) : comboIr2 == null ? (
            <Typography.Text type="secondary" style={{ fontSize: 12.5, display: 'block', marginTop: 6 }}>
              无法读取批准时的方案，暂时无法对照参数或导出正式报告。
            </Typography.Text>
          ) : changedRows.length === 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12.5, display: 'block', marginTop: 6 }}>
              参数与批准组合一致（批准后未发生参数变更）。
            </Typography.Text>
          ) : (
            <Table rowKey="param_id" size="small" pagination={false} columns={diffColumns} dataSource={changedRows} style={{ marginTop: 6 }} />
          )}
        </div>
      </div>
    </Card>
  )
}

function ReviewTable({ records }: { records: ReviewRecord[] }) {
  const columns: ColumnsType<ReviewRecord> = [
    { title: '阶段', dataIndex: 'gate', width: 100, render: (v) => gateLabel(v) },
    { title: '决定', dataIndex: 'decision', width: 90, render: (v) => <Tag color={v === 'approved' ? 'success' : 'error'}>{v === 'approved' ? '批准' : '驳回'}</Tag> },
    {
      title: '审阅人', key: 'reviewer', width: 110,
      render: (_, r) => <span style={{ fontSize: 12 }}>{r.reviewer_name || '未记录姓名'}</span>,
    },
    { title: '批注', key: 'annotations', render: (_, r) => <ReviewAnnotation record={r} /> },
    { title: '时间', dataIndex: 'decided_at', width: 170, render: (v) => <span style={{ fontSize: 12 }}>{fmtTime(v)}</span> },
  ]
  return <Table rowKey="id" size="small" dataSource={records} columns={columns} pagination={false} />
}
