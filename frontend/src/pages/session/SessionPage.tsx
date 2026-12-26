import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { listOrigin, steps, sessionTarget } from '../../lib/workspace'
import { Evidence } from './Evidence'
import { useParams, useLocation, useNavigate, Navigate } from 'react-router-dom'
import { Alert, App as AntdApp, Badge, Button, Card, Result, Space, Spin, Typography } from 'antd'
import { PageHeader } from '../../components/PageHeader'
import { getSession, fireEvent } from '../../api/sessions'
import { ApiError, post, errText } from '../../api/client'
import { listReviews, parseIr, type Ir1, type Ir2, type Ir3, type Ir4, type Ir5 } from '../../api/workflow'
import { useSessionSnapshots } from '../../hooks/useSessionSnapshots'
import { useSessionSockets } from '../../hooks/useSessionSockets'
import { PipelineTimeline, buildTimeline } from '../../components/PipelineTimeline'
import { stageLabel, statusTag, fmtTime, normalizeStage } from '../../lib/stageLabel'
import { hasAnyRole, useAuthStore } from '../../stores/authStore'
import { OverviewTab, SessionLogs } from './OverviewTab'
import { ReviewTab } from './ReviewTab'
import { approvedParams, SaveProjectMemory } from './ProjectMemory'
import { ReportTab } from './ReportTab'
import { ModelTab } from './ModelTab'
import { recoveryCandidate, RecoverProgress } from './RecoverProgress'

/** 会话工作台：总览 / 审阅与参数 / 校验报告 / 三维与交付物（T4.3 交付）。 */
export default function SessionPage() {
  const { id, section } = useParams()
  const navigate = useNavigate()
  const location = useLocation()
  const go = (part: string) => navigate(sessionTarget('/sessions/' + id + '/' + part, location.pathname, location.search), { state: location.state })
  const queryClient = useQueryClient()
  const { message } = AntdApp.useApp()
  const roles = useAuthStore((s) => s.roles)
  const canRetry = hasAnyRole(roles, ['admin', 'designer'])
  const [retrying, setRetrying] = useState(false)


  const sessionQuery = useQuery({
    queryKey: ['session', id],
    queryFn: () => getSession(id!),
    enabled: !!id,
    refetchInterval: 10_000, // HTTP 对账兜底
  })
  const session = sessionQuery.data
  useSessionSockets(session && session.pipelineStatus !== 'completed' && session.pipelineStatus !== 'failed' ? [session.id] : [])
  // 推送只触发刷新。审批、恢复与交付操作只认服务端已提交的状态。
  const displayStage = normalizeStage(session?.currentStage)
  const displayStatus = session?.pipelineStatus

  const reviewsQuery = useQuery({
    queryKey: ['reviews', id],
    queryFn: () => listReviews(id!),
    enabled: !!id,
  })

  const { snapshots, failed, canRecover, checkedIr4, missingIr3 } = useSessionSnapshots(session, canRetry)
  const [ir0, ir1, ir2, ir3, ir4, ir5] = snapshots

  const timeline = useMemo(
    () => buildTimeline(displayStage, displayStatus ?? 'pending'),
    [displayStage, displayStatus],
  )

  // WebSocket notifications may be delayed. Refresh once the authoritative session advances.
  useEffect(() => {
    if (!session) return
    void queryClient.invalidateQueries({ queryKey: ['reviews', id] })
  }, [id, session?.updatedAt, session?.pipelineStatus, session?.currentStage, queryClient])

  if (!steps.some(([key]) => key === section)) return (
    <Navigate replace to={'/sessions/' + encodeURIComponent(id!) + '/overview' + location.search} state={location.state} />
  )
  const back = listOrigin(location.state)
  if (!session) return sessionQuery.isError
    ? <Result status="warning" title="会话暂不可用" subTitle={errText(sessionQuery.error)}
        extra={<Space><Button onClick={() => navigate(back)}>返回</Button><Button onClick={() => void sessionQuery.refetch()}>重试</Button></Space>} />
    : <Spin />
  const ir1Data = parseIr<Ir1>(ir1)
  const ir2Data = parseIr<Ir2>(ir2)
  const ir3Data = parseIr<Ir3>(ir3)
  const ir4Data = parseIr<Ir4>(ir4)
  const ir5Data = parseIr<Ir5>(ir5)
  const ir0RawText = parseIr<{ raw_text?: string }>(ir0)?.raw_text ?? null
  const versions = { IR1: ir1?.version, IR2: ir2?.version, IR3: ir3?.version,
    IR4: ir4?.version, IR5: ir5?.version }
  const gate = session.pipelineStatus === 'paused' && (session.currentStage === 'gate1' || session.currentStage === 'gate2') ? session.currentStage : null
  const pending = ir2Data?.parameter_reviews ?? []
  const conflicts = pending.filter(item => item.reason === 'conflict').length
  const needsCheck = gate === 'gate2' && ir3Data && !ir4Data && checkedIr4
  const needsModel = gate === 'gate2' && missingIr3 && ir2?.created_by === 'e1_forward' && checkedIr4 && !ir4Data
  const status = session.pipelineStatus
  const recalculating = status === 'paused' && (displayStage === 'A3' || displayStage === 'A4')
  const tag = statusTag(recalculating ? 'running' : displayStatus ?? status)
  const recovery = canRecover && displayStage === session.currentStage
    ? recoveryCandidate(session, snapshots) : null
  const refresh = async () => {
    await Promise.all(['session', 'reviews', 'ir'].map(key => queryClient.invalidateQueries({ queryKey: [key, id] })))
    void queryClient.invalidateQueries({ queryKey: ['sessions'] })
  }
  async function resume() {
    if (!id) return
    setRetrying(true)
    try {
      if (needsModel) await post('/cad-agent/sessions/' + id + '/retry-model', { expected_ir2_version: ir2?.version })
      else if (needsCheck) await post('/cad-agent/sessions/' + id + '/revalidate')
      else await fireEvent(id, status === 'pending' ? 'START' : 'RETRY')
      message.success('已提交处理，进度将在本页更新')
      await refresh()
    } catch (e) {
      message.error(errText(e))
    } finally { setRetrying(false) }
  }
  const approvalForKnowledge = status === 'paused' && !gate && (session.currentStage === 'knowledge' || ir5Data?.writeback_status === 'pending')
  const readyToDeliver = status === 'completed' || approvalForKnowledge || session.currentStage==='A5'
  const memoryParams = section === 'report' && canRetry && readyToDeliver && ir2Data && versions.IR2
    ? approvedParams(reviewsQuery.data ?? [], ir2Data, versions.IR2) : []
  const stepText = status==='completed' ? '设计已完成' : status==='pending' ? '等待启动'
    : approvalForKnowledge ? '待确认知识归档' : stageLabel(displayStage).replace(/^A\d\s+/,'')
  const onReview = async (approved:boolean) => {
    await refresh()
    go(approved && gate==='gate2' ? 'report' : 'overview')
  }
  const problem = failed || (reviewsQuery.isError && !(reviewsQuery.error instanceof ApiError && reviewsQuery.error.code === 404))
  return (
    <div className="session-view" style={{ maxWidth: 1320, margin: '0 auto' }}>
      <PageHeader title={session.title} backTo={back} extra={<Space wrap>
        {session.projectName && <Button type="link" size="small" onClick={() => navigate('/sessions?project=' + session.projectId)}>{session.projectName}</Button>}
        <Button size="small" onClick={refresh}>刷新</Button>
      </Space>}>
        <Badge status={status === 'running' || recalculating ? 'processing' : gate ? 'warning' : status === 'completed' ? 'success' : status === 'failed' ? 'error' : 'default'} text={tag.text} />
      </PageHeader>
      {(section !== 'review' || !gate || needsCheck || needsModel) && <Card size="small" className="session-strip">
        {section === 'overview' && <div style={{ overflowX: 'auto' }}><PipelineTimeline nodes={timeline} /></div>}
        <div className="stage-line">
          <Space wrap size={12}>
            <strong role="status">{stepText}</strong>
            <Button type="link" size="small" disabled={!ir2Data} onClick={() => go('evidence')}>{ir2Data ? ir2Data.parameters.length + ' 项参数' : '参数待生成'}</Button>
            <Button type="link" size="small" disabled={!ir3Data} onClick={() => go('model')}>{versions.IR3 ? '三维模型 v' + versions.IR3 : '模型待生成'}</Button>
            <Button type="link" size="small" disabled={!ir4Data} onClick={() => go('report')}>{ir4Data ? ({pass:'校验通过',fail:'校验未通过', incomplete:`${ir4Data.issues.filter(i=>i.severity==='unverified').length} 条待复核`}[ir4Data.overall]) : '校验待生成'}</Button>
          </Space>
          <Space wrap>
            {(needsModel || needsCheck || status === 'pending' || status === 'failed') && canRetry &&
              <Button type="primary" loading={retrying} onClick={resume}>{needsModel ? '按当前方案重试建模' : needsCheck ? '重新校验' : status === 'pending' ? '启动分析' : '重试当前阶段'}</Button>}
            {gate==='gate2' && ir3Data && section!=='model' && <Button onClick={() => go('model')}>查看模型</Button>}
            {gate && section !== 'review' && <Button type="primary" onClick={() => go('review')}>
              {gate==='gate1' ? '核对方案与建模策略' : '前往模型审阅'}
            </Button>}
            {readyToDeliver && section!=='report' && <Button type="primary" onClick={() => go('report')}>查看交付物</Button>}
            {recovery && <RecoverProgress key={[id, status, recovery.stage, recovery.version].join(':')}
              target={recovery} onRefresh={refresh} />}
            {(status === 'running' || recalculating) && section !== 'logs' && <Button onClick={() => go('logs')}>查看进度</Button>}
          </Space>
        </div>
      </Card>}
      {(status === 'running' || recalculating) && section==='overview' && <Alert type="info" showIcon
        message={displayStage === 'A3' || displayStage==='A4'
          ? '正在生成模型和校验结果，完成后请查看三维模型并审阅。'
          : displayStage==='A5' ? '模型已审阅，报告可以下载。候选知识整理完成后可决定是否入库。'
          : '正在解析需求并整理设计参数，可能需要几分钟。方案生成后，请核对参数和建模策略。'}
        description="可以离开此页，稍后从「设计会话」继续查看，无需再次提交。" />}
      {gate === 'gate1' && section !== 'review' && pending.length > 0 &&
        <Alert showIcon type={conflicts ? 'error' : 'warning'}
          message={'待核参数 ' + pending.length + ' 项' + (conflicts ? '，其中 ' + conflicts + ' 项取值冲突' : '')}
          description={conflicts
            ? '来源之间的取值有冲突，核对前无法批准建模。' : '部分设计条件缺失或取值依据待核实，尚未用于公式计算。'}
          action={<Button size="small" onClick={() => go('review')}>核对参数</Button>} />}
      {problem && <Alert showIcon type="warning" message="部分数据加载失败，请刷新后核对版本。" />}
      {needsCheck && <Alert showIcon type="warning" message="当前模型没有有效的校验报告。结束微调并完成校验后才能批准。" />}
      {status === 'failed' && <Alert showIcon type="error" message={'执行失败 · ' + stageLabel(session.currentStage)}
        action={section !== 'logs' && <Button onClick={() => go('logs')}>查看记录</Button>} />}
      {section === 'overview' && <OverviewTab sessionId={session.id} ir1={ir1Data} ir0RawText={ir0RawText}
        sessionKbNames={session.kbNames} versions={versions} />}
      {section === 'logs' && <SessionLogs sessionId={session.id} ir1={ir1Data} />}
      {section === 'evidence' && <Evidence ir1={ir1Data} ir2={ir2Data} ir3={ir3Data} ir4={ir4Data} />}
      {section === 'review' && <ReviewTab key={[session.id, gate, versions.IR2, versions.IR3, versions.IR4].join(':')} sessionId={session.id} gate={gate} paused={!!gate} ir1={ir1Data} ir2={ir2Data} ir3={ir3Data} ir4={ir4Data}
        ir0RawText={ir0RawText} onGoModel={() => go('model')}
        reviews={reviewsQuery.data ?? []} versions={versions} onGoReport={() => go('report')} onDecided={onReview} />}
      {section === 'report' && <ReportTab key={session.id + ':' + versions.IR5} sessionId={session.id}
        ir4={ir4Data} ir4Version={versions.IR4} ir5={ir5Data} ir5Version={versions.IR5}
        ir3={ir3Data} reviews={reviewsQuery.data ?? []} pipelineStatus={status}
        ir2Ready={!!ir2Data} ir2Empty={!!ir2Data && !ir2Data.parameters.length} onDecided={refresh} />}
      {!!memoryParams.length && versions.IR2 != null && <SaveProjectMemory key={session.id + ':' + versions.IR2}
        projectId={session.projectId} sessionId={session.id} ir2Version={versions.IR2} params={memoryParams} />}
      {section === 'model' && <ModelTab key={session.id + ':' + versions.IR3} sessionId={session.id}
        ir3={ir3Data} ir3Version={versions.IR3} ir2Version={versions.IR2} ir4Version={versions.IR4}>
        <Evidence ir1={ir1Data} ir2={ir2Data} ir3={ir3Data} ir4={ir4Data} compact />
      </ModelTab>}

      <Typography.Paragraph type="secondary" style={{ fontSize: 11, marginTop: 16 }}>
        创建 {fmtTime(session.createdAt)} · 更新 {fmtTime(session.updatedAt)} · 创建人 {session.createdByName ?? (session.createdBy ? `${session.createdBy.slice(0, 8)}…` : '—')}
      </Typography.Paragraph>
    </div>
  )
}
