import { usePreferences } from '../../components/PersonalPreferences'
import { Link, useLocation } from 'react-router-dom'
import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { App, Alert, Button, Card, Drawer, Grid, Input, Modal, Select, Space, Table, Tag, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { postReview, type Ir3, type Ir4, type Ir4Issue, type Ir5, type ReviewRecord } from '../../api/workflow'
import { ApiError, getBlob, errText } from '../../api/client'
import { downloadStep } from '../../api/downloadStep'
import { listBases, type KbBase } from '../../api/kb'
import { hasAnyRole, useAuthStore } from '../../stores/authStore'
import { CandidateContent, CandidateDedupTag, CandidateKindTag, writebackToastText } from '../../components/CandidateContent'
import { WRITEBACK_LABEL, checkLabel } from '../../lib/stageLabel'
import { latestApprovedGate2 } from './comboView'
import EChart, { CHART_COLORS } from '../../components/EChart'
import type { EChartsCoreOption } from 'echarts/core'

const SEVERITY_META: Record<string, { label: string; color: string }> = {
  error: { label: '错误', color: 'error' },
  warning: { label: '警告', color: 'warning' },
  unverified: { label: '未验证', color: 'default' },
  info: { label: '提示', color: 'default' },
}

/** CSR 口径（T9.2，与 PHASE-009 §2.2 及 A4 agent 注释同文案） */
const CSR_TOOLTIP =
  'CSR（约束满足率）= 通过的约束检查数 ÷（通过 + 违反）× 100。' +
  '计数对象为 A4 确定性检查：公式复算 / 军标核对 / 几何数值复核；' +
  'warning（存疑）与 info（提示）不计入分母；' +
  '无任何有效检查时显示「—」（不显示 0% 或 100%）。'

/** 覆盖率口径（T14.4，与 A4 agent coverage 注释同文案） */
const COVERAGE_TOOLTIP =
  '验证覆盖率 = 已产出确定性判定的必检项数 ÷ 适用必检项总数 × 100。' +
  '必检项 = 公式参数复算 + 适用标准表达式条目 + 应检几何尺寸；' +
  '跳过/未验证项计入本指标分母（与 CSR 分母口径不同，两者并列互补）。'

/** overall 三态徽标（T14.4）：incomplete=应检未检，不得显示为绿色通过 */
function OVERALL_TAG({ overall }: { overall: Ir4['overall'] }) {
  if (overall === 'fail') return <Tag color="error">校验未通过</Tag>
  if (overall === 'incomplete') return <Tag color="warning">验证不完整</Tag>
  return <Tag color="success">校验通过</Tag>
}

/** 四级风险横条分布（ADR-011）：IR4 真实 issues 聚合；四级全列出，0 值如实显示为 0 */
function severityChartOption(issues: Ir4Issue[]): EChartsCoreOption {
  // y 轴类目自下而上渲染：错误置于顶部
  const order: [keyof typeof SEV_COLOR, string][] = [
    ['info', '提示'],
    ['unverified', '未验证'],
    ['warning', '警告'],
    ['error', '错误'],
  ]
  const count = (sev: string) => issues.filter((i) => i.severity === sev).length
  return {
    // 报告为静态快照展示：关动画杜绝重复 setOption 时的重绘瞬态
    animation: false,
    grid: { left: 56, right: 34, top: 10, bottom: 24 },
    xAxis: {
      type: 'value', minInterval: 1,
      splitLine: { lineStyle: { color: CHART_COLORS.split } }, axisLabel: { color: CHART_COLORS.text3 },
    },
    yAxis: {
      type: 'category', data: order.map(([, label]) => label),
      axisLabel: { color: CHART_COLORS.text2 }, axisLine: { lineStyle: { color: CHART_COLORS.split } },
    },
    series: [{
      type: 'bar', barWidth: 14,
      data: order.map(([sev]) => ({
        value: count(sev),
        itemStyle: { color: SEV_COLOR[sev], borderRadius: [0, 4, 4, 0] },
      })),
      label: { show: true, position: 'right', color: CHART_COLORS.text2 },
    }],
  }
}

const SEV_COLOR = {
  error: CHART_COLORS.err,
  warning: CHART_COLORS.warn,
  unverified: CHART_COLORS.text3,
  info: CHART_COLORS.info,
} as const

export function ReportTab({
  sessionId,
  ir4,
  ir4Version,
  ir5,
  ir5Version,
  ir3,
  reviews,
  pipelineStatus,
  ir2Ready,
  ir2Empty,
  onDecided,
}: {
  sessionId: string
  ir4: Ir4 | null
  ir4Version?: number
  ir5: Ir5 | null
  ir5Version?: number
  ir3: Ir3 | null
  reviews: ReviewRecord[]
  pipelineStatus?: string
  /** IR2 为 0 参数（降级生成）——A4 的 pass 是空转，需要显式提示避免误导 */
  ir2Ready: boolean
  ir2Empty?: boolean
  onDecided: () => void
}) {
  const location = useLocation()
  const { reportFormat } = usePreferences()
  const { message } = App.useApp()
  const screens = Grid.useBreakpoint()
  const roles = useAuthStore((s) => s.roles)
  const canDecide = hasAnyRole(roles, ['admin', 'reviewer'])
  const [annotations, setAnnotations] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [targetKbId, setTargetKbId] = useState<string | undefined>(undefined)

  const basesQuery = useQuery({
    queryKey: ['kb-bases'],
    queryFn: listBases,
    enabled: canDecide && (ir5?.writeback_status === 'pending' || ir5?.writeback_status === 'skipped'),
  })
  const bases: KbBase[] = basesQuery.data?.bases ?? []

  const wbStatus = ir5?.writeback_status
  const knowledgePending = wbStatus === 'pending'
  const knowledgeSkipped = wbStatus === 'skipped'
  const newCandidates = ir5?.candidates.filter((c) => c.dedup_status === 'new') ?? []
  const dupCount = ir5 ? ir5.candidates.length - newCandidates.length : 0
  const allDuplicates = !!ir5 && ir5.candidates.length > 0 && newCandidates.length === 0

  function confirmWrite() {
    const target = bases.find((b) => b.id === targetKbId)
    Modal.confirm({
      title: allDuplicates
        ? `确认本会话无新增知识（${dupCount} 条重复）？`
        : `确认写入 ${newCandidates.length} 条知识候选${target ? `到「${target.name}」` : ''}？`,
      content: allDuplicates
        ? '候选均与库内已有知识重复，批准后不会写入任何内容，仅记录本次确认归档。也可选「全部跳过」直接关闭。'
        : `写入知识图谱后成为共享知识（${target ? `归属「${target.name}」` : '归属会话首选知识库'}），后续新会话即可复用；${dupCount > 0 ? `${dupCount} 条重复项自动放弃（不会重复写入）。` : ''}驳回则本会话候选不入图。`,
      okText: allDuplicates ? '确认归档' : '批准写入',
      cancelText: '再想想',
      onOk: () => decideKnowledge('approved'),
    })
  }

  async function decideKnowledge(decision: 'approved' | 'rejected') {
    if (!ir5Version || submitting || pipelineStatus !== 'completed') return
    setSubmitting(true)
    try {
      const effects = await postReview(sessionId, 'knowledge', {
        decision, expectedSnapshotVersion: ir5Version,
        annotations: annotations.trim() ? [annotations.trim()] : [],
        ...(decision === 'approved' && targetKbId ? { kbId: targetKbId } : {}),
      })
      if (decision === 'rejected') message.success('本次知识沉淀已跳过，候选内容未写入知识库')
      else if (effects.writeback === 'failed') message.warning(writebackToastText(effects.writeback))
      else message.success(effects.writeback ? writebackToastText(effects.writeback) : '知识归档完成')
      onDecided()
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : '裁决提交失败')
    } finally {
      setSubmitting(false)
    }
  }

  // 工作稿使用当前有效版本，批准版使用审阅时锁定的版本，服务端复核批准凭证。
  const combo = latestApprovedGate2(reviews)
  const approvedVersion = combo?.metadata.snapshot_combo?.IR3?.version
  const busy = useRef(false)
  const [exporting, setExporting] = useState('')
  const [downloadError, setDownloadError] = useState('')
  const formalReady = !!(combo?.metadata.snapshot_combo?.IR2?.version && approvedVersion &&
    combo.metadata.snapshot_combo.IR4?.version)

  async function download(kind: 'docx' | 'pdf' | 'step', approved: boolean) {
    if (busy.current || (kind === 'step' ? !approvedVersion : approved ? !formalReady : !ir2Ready)) return
    const format = kind === 'docx' ? 'Word' : kind.toUpperCase()
    const label = approved ? '批准版' : '工作稿'
    busy.current = true
    setExporting(label + format)
    setDownloadError('')
    try {
      const base = '/cad/sessions/' + sessionId
      if (kind === 'step') {
        await downloadStep(sessionId, approvedVersion)
      } else {
        const a = document.createElement('a')
        const record = approved && combo ? '?record_id=' + encodeURIComponent(combo.record.id) : ''
        const { blob, disposition } = await getBlob(base + '/export/' + kind + record)
        const signature = await blob.slice(0, 4).text()
        if (kind === 'pdf' ? signature !== '%PDF' : !signature.startsWith('PK')) {
          throw new Error('收到的文件格式不正确，请刷新后重试。')
        }
        const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition ?? '')?.[1]
        let filename = label + '_设计方案_' + sessionId + '.' + kind
        if (encoded) {
          try { filename = decodeURIComponent(encoded) } catch { /* 保留会话名 */ }
        }
        a.download = filename.replace(/[\\/:*?"<>|]/g, '_')
        const url = URL.createObjectURL(blob)
        a.href = url
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
        document.body.appendChild(a)
        try { a.click() } finally { a.remove() }
      }
      message.success('已请求下载' + label + ' ' + format)
    } catch (e) {
      const reason = errText(e)
      const unavailable = kind === 'pdf' && /DOCGEN_PDF_ENDPOINT|gotenberg|PDF 转换未配置/i.test(reason)
      setDownloadError(unavailable
        ? 'PDF 转换服务暂不可用，可先下载同一版本的 Word 文件。'
        : label + ' ' + format + ' 下载失败。' + reason)
    } finally {
      busy.current = false
      setExporting('')
    }
  }

  function downloadButtons(approved: boolean) {
    const label = approved ? '批准版' : '工作稿'
    const disabled = approved ? !formalReady : !ir2Ready
    return (
      <Space wrap size={8}>
        {([reportFormat, reportFormat === 'pdf' ? 'docx' : 'pdf'] as const).map(kind => {
          const format = kind === 'pdf' ? 'PDF' : 'Word'
          return <Button key={kind} type={approved && kind === reportFormat ? 'primary' : 'default'}
            disabled={disabled || !!exporting} loading={exporting === label + format}
            onClick={() => void download(kind, approved)}>{label} {format}</Button>
        })}
        {approved && approvedVersion && (
          <Button disabled={!!exporting} loading={exporting === label + 'STEP'}
            onClick={() => void download('step', true)}>批准时 STEP v{approvedVersion}</Button>
        )}
      </Space>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card title="设计报告与交付物" size="small"
        extra={ir3 && <Link to="../model" relative="path" state={location.state}>查看三维模型 →</Link>}>
        <div style={{ display: 'grid', gap: 12 }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center', justifyContent: 'space-between' }}>
            <div>
              <Typography.Text strong>当前工作稿</Typography.Text>
              <div style={{ fontSize: 12, color: 'var(--text-2)' }}>
                {!ir2Ready ? '参数方案生成后可下载。' : !ir4 ? '可导出当前方案，暂不含校验结论。' : '包含当前有效的参数方案、溯源依据与校验结论。'}
              </div>
            </div>
            {downloadButtons(false)}
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center', justifyContent: 'space-between',
            paddingTop: 12, borderTop: '1px solid var(--hairline)' }}>
            <div>
              <Typography.Text strong>正式批准版</Typography.Text>
              <div style={{ fontSize: 12, color: 'var(--text-2)' }}>
                {formalReady ? '使用审阅批准时的方案、模型与校验记录，保留未决项。'
                  : combo ? '历史批准记录缺少版本信息，无法导出批准版报告。' : '完成模型与校验审阅并批准后可下载。'}
              </div>
            </div>
            {downloadButtons(true)}
          </div>
          {downloadError && <Alert type="error" showIcon message={downloadError} />}
        </div>
      </Card>

      <Card
        title={<>校验报告 {ir4Version ? <Typography.Text code style={{ fontSize: 12 }}>v{ir4Version}</Typography.Text> : null}</>}
        extra={ir4 ? <OVERALL_TAG overall={ir4.overall} /> : null}
      >
        {!ir4 ? (
          <Typography.Text type="secondary">{ir3 ? '当前模型尚无校验结论，可在运行记录中查看进度。' : '三维模型生成后，系统会检查参数和几何尺寸。'}</Typography.Text>
        ) : (
          <>
            {ir2Empty && (
              <Alert
                type="warning" showIcon style={{ marginBottom: 12 }}
                message="本次校验基于空参数方案"
                description={<>当前方案没有可检查的参数，请在<Link to="../review" relative="path" state={location.state}>方案与审阅</Link>中核对后重新生成。</>}
              />
            )}
            <div style={{ marginBottom: 12, display: 'flex', alignItems: 'baseline', gap: 16, flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                <Typography.Text type="secondary">已检约束满足率</Typography.Text>
                <Tooltip title={CSR_TOOLTIP}>
                  <Typography.Text strong style={{ fontSize: 22, cursor: 'help' }}>
                    {ir4.csr == null ? '—' : `${ir4.csr.toFixed(2)}%`}
                  </Typography.Text>
                </Tooltip>
                {ir4.csr == null && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    （无有效检查项）
                  </Typography.Text>
                )}
              </div>
              {ir4.coverage != null && (
                <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                  <Typography.Text type="secondary">验证覆盖率</Typography.Text>
                  <Tooltip title={COVERAGE_TOOLTIP}>
                    <Typography.Text strong style={{ fontSize: 22, cursor: 'help' }}>
                      {ir4.coverage.ratio == null ? '—' : `${ir4.coverage.ratio.toFixed(2)}%`}
                    </Typography.Text>
                  </Tooltip>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    （{ir4.coverage.checked}/{ir4.coverage.applicable} 必检项）
                  </Typography.Text>
                </div>
              )}
            </div>
            {ir4.overall === 'incomplete' && <Alert style={{marginBottom:12}} showIcon type="warning"
              message={ir4.issues.some(i => i.constraint_id === 'CHK-RECIPE-COVERAGE')
                ? '拖鱼配方的必需尺寸均计入覆盖率。满足率只统计已判定项，仍需复核未测尺寸和未决条件。'
                : '满足率只统计已判定的约束。请一并检查未验证记录，勿将满足率理解为整机通过。'} />}
            {ir4.issues.length > 0 ? (
              <div style={{ display: 'grid', gridTemplateColumns: screens.lg ? 'minmax(230px, 28%) minmax(0, 1fr)' : '1fr', gap: 16, alignItems: 'start' }}>
                <Card
                  type="inner" size="small" title="校验记录分布"
                  styles={{ body: { paddingTop: 4 } }}
                >
                  <EChart option={severityChartOption(ir4.issues)} height={164} />
                </Card>
                <div style={{ minWidth: 0 }}>
                  <IssueExplorer issues={ir4.issues} />
                </div>
              </div>
            ) : (
              <IssueExplorer issues={ir4.issues} />
            )}
          </>
        )}
      </Card>

      {ir5 && (
        <Card
          title={<>知识入库候选 {ir5Version ? <Typography.Text code style={{ fontSize: 12 }}>v{ir5Version}</Typography.Text> : null}</>}
          extra={<Tag color={wbStatus === 'written' ? 'success' : wbStatus === 'skipped' ? 'default' : 'warning'}>{WRITEBACK_LABEL[wbStatus ?? ''] ?? wbStatus}</Tag>}
          styles={{ body: { padding: 0 } }}
        >
          <CandidateTable candidates={ir5.candidates} ir3={ir3} />
          <div style={{ padding: '10px 16px', borderTop: '1px solid var(--hairline)' }}>
            <Alert
              type="info"
              showIcon
              message={
                knowledgeSkipped
                  ? '本次已跳过，未写入知识库。'
                  : pipelineStatus === 'completed' && knowledgePending
                    ? '设计已完成，知识入库可稍后确认。'
                    : wbStatus === 'written' ? '已将批准的知识写入图谱。' : wbStatus === 'confirmed' ? '已确认知识候选，请查看入库状态。' : '候选知识需经审阅批准后方可入库。'
              }
              description="入库后，其他设计会话可检索这些知识。是否入库不影响当前报告下载。"
              style={{ marginBottom: 10 }}
            />
            {knowledgePending && allDuplicates && (
              <Alert
                type="info" showIcon style={{ marginBottom: 10 }}
                message={`本会话 ${dupCount} 条候选均与知识库已有内容重复`}
                description="可以全部跳过，也可确认归档。两种操作都不会重复写入知识。"
              />
            )}
            {canDecide && !!ir5Version && pipelineStatus === 'completed' && (knowledgePending || knowledgeSkipped) && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(280px, 100%), 1fr))', gap: 12, alignItems: 'start' }}>
                <div>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>拟入库内容</Typography.Text>
                  <div style={{ marginTop: 6 }}>
                    <Typography.Text>
                      {allDuplicates
                        ? `无新增知识（${dupCount} 条候选均与库内重复）`
                        : `确认 ${newCandidates.length} 条新增知识入图${dupCount > 0 ? `（另 ${dupCount} 条重复自动放弃）` : ''}`}
                    </Typography.Text>
                  </div>
                </div>
                <div>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    写入的知识归属哪个库
                    <span style={{ fontSize: 11, marginLeft: 6 }}>（默认会话首选库；后续可被选该库的会话复用）</span>
                  </Typography.Text>
                  <Select
                    style={{ marginTop: 6, width: '100%' }}
                    allowClear
                    placeholder="不选 = 会话首选知识库（未选库则默认库）"
                    loading={basesQuery.isLoading}
                    value={targetKbId}
                    onChange={(v) => setTargetKbId(v)}
                    options={bases.map((b) => ({ value: b.id, label: b.is_default ? `${b.name}（默认）` : b.name }))}
                  />
                  <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 10 }}>入库说明（选填）</Typography.Text>
                  <Input.TextArea style={{ marginTop: 6 }} rows={2} value={annotations} onChange={(e) => setAnnotations(e.target.value)} placeholder="填写确认或跳过的理由" />
                  <SpaceForButtons>
                    <Button size="small" type="primary" disabled={!canDecide} loading={submitting} onClick={confirmWrite}>
                      {allDuplicates ? '确认归档' : '批准写入'}
                    </Button>
                    {knowledgePending && (
                      <Button size="small" disabled={!canDecide} loading={submitting} onClick={() => decideKnowledge('rejected')}>全部跳过</Button>
                    )}
                  </SpaceForButtons>
                </div>
              </div>
            )}
          </div>
        </Card>
      )}

      {reviews.length > 0 && (
        <Link to="../review#history" relative="path" state={location.state}>
          查看裁决历史（{reviews.length} 条） →
        </Link>
      )}
    </div>
  )
}

function SpaceForButtons({ children }: { children: React.ReactNode }) {
  return <div style={{ marginTop: 8, display: 'flex', gap: 8 }}>{children}</div>
}

/** U3.12 一致性检查交互化：风险汇总卡（可点筛选）+ 问题卡片 + 详情抽屉。
 *  分布图与分组列表保留（真实数据）；无「AI 修复建议」——无对应能力不放假按钮（A-16）。 */
function IssueExplorer({ issues }: { issues: Ir4Issue[] }) {
  const loc = useLocation()
  const [filter, setFilter] = useState<Ir4Issue['severity'] | null>(null)
  const [picked, setPicked] = useState<Ir4Issue | null>(null)
  const order: Ir4Issue['severity'][] = ['error', 'warning', 'unverified', 'info']
  const counts = Object.fromEntries(order.map((s) => [s, issues.filter((i) => i.severity === s).length])) as Record<string, number>
  const chipColor: Record<string, string> = { error: 'var(--err)', warning: 'var(--warn)', unverified: 'var(--text-2)', info: 'var(--text-3)' }
  const filtered = filter ? issues.filter((i) => i.severity === filter) : issues
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <div
          onClick={() => setFilter(null)}
          style={{ cursor: 'pointer', border: `1px solid ${filter === null ? 'rgba(14,116,144,.5)' : 'var(--border)'}`, background: filter === null ? 'var(--accent-bg)' : 'transparent', borderRadius: 8, padding: '8px 14px', minWidth: 96 }}
        >
          <div style={{ fontSize: 18, fontWeight: 700, fontVariantNumeric: 'tabular-nums' }}>{issues.length}</div>
          <div style={{ fontSize: 11.5, color: 'var(--text-2)' }}>全部记录</div>
        </div>
        {order.map((sev) => (
          <div
            key={sev}
            onClick={() => setFilter(filter === sev ? null : sev)}
            style={{ cursor: 'pointer', border: `1px solid ${filter === sev ? 'rgba(14,116,144,.5)' : 'var(--border)'}`, background: filter === sev ? 'var(--accent-bg)' : 'transparent', borderRadius: 8, padding: '8px 14px', minWidth: 96 }}
          >
            <div style={{ fontSize: 18, fontWeight: 700, color: counts[sev] > 0 ? chipColor[sev] : 'var(--text-3)', fontVariantNumeric: 'tabular-nums' }}>{counts[sev]}</div>
            <div style={{ fontSize: 11.5, color: 'var(--text-2)' }}>{SEVERITY_META[sev].label}</div>
          </div>
        ))}
      </div>
      <IssueGroups issues={filtered} onPick={setPicked} />
      <Drawer
        title={picked ? <span>{checkLabel(picked.constraint_id)} <span className="mono" style={{ fontSize: 11, color: 'var(--text-3)' }}>{picked.constraint_id}</span></span> : '问题详情'}
        width={440}
        open={!!picked}
        onClose={() => setPicked(null)}
      >
        {picked && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div><Tag color={SEVERITY_META[picked.severity]?.color ?? 'default'}>{SEVERITY_META[picked.severity]?.label ?? picked.severity}</Tag>
              {picked.suggestion && <Tag color="warning">建议 {picked.suggestion.replace('back_to_', '回退 ')}</Tag>}</div>
            {picked.message && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>说明</Typography.Text>
                <div style={{ fontSize: 12.5, lineHeight: 1.8, color: 'var(--text-2)' }}>{picked.message}</div>
              </div>
            )}
            {(() => {
              const params = [...new Set((picked.related_params ?? []).filter(Boolean))]
              const feats = [...new Set((picked.related_features ?? []).filter(Boolean))]
              if (!params.length && !feats.length) return null
              return (
                <div>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>关联对象</Typography.Text>
                  <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-3)', lineHeight: 2 }}>
                    {params.length > 0 && <div>参数：{params.map(id => <Link relative="path" state={loc.state} key={id} style={{marginRight:6}} to={"../evidence?param=" + encodeURIComponent(id)}>{id}</Link>)}</div>}
                    {feats.length > 0 && <div>特征：{feats.join('、')}</div>}
                  </div>
                </div>
              )
            })()}
            <Typography.Text type="secondary" style={{ fontSize: 11 }}>
              请在「方案与审阅」中核对参数，必要时驳回并重新生成。
            </Typography.Text>
          </div>
        )}
      </Drawer>
    </div>
  )
}

function IssueGroups({ issues, onPick }: { issues: Ir4Issue[]; onPick?: (i: Ir4Issue) => void }) {
  const order: Ir4Issue['severity'][] = ['error', 'warning', 'unverified', 'info']
  const groups = order
    .map((sev) => ({ sev, items: issues.filter((i) => i.severity === sev) }))
    .filter((g) => g.items.length > 0)
  if (issues.length === 0) {
    return <Typography.Text type="secondary">当前列表无问题项，请以完整报告的校验结论为准。</Typography.Text>
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {groups.map((g) => (
        <div key={g.sev}>
          <Typography.Text strong style={{ fontSize: 12.5 }}>
            {SEVERITY_META[g.sev].label}（{g.items.length}）
          </Typography.Text>
          <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 8 }}>
            {g.items.map((i, index) => (
              <div
                key={i.constraint_id + ':' + index}
                role={onPick ? 'button' : undefined} tabIndex={onPick ? 0 : undefined}
                onKeyDown={e=>{if(onPick && (e.key==='Enter' || e.key===' ')){ e.preventDefault(); onPick(i) }}}
                onClick={onPick ? () => onPick(i) : undefined}
                style={{ cursor: onPick ? 'pointer' : undefined, border: '1px solid var(--border)', borderLeft: `3px solid ${g.sev === 'error' ? 'var(--err)' : g.sev === 'warning' ? 'var(--warn)' : g.sev === 'unverified' ? 'var(--text-3)' : 'var(--text-2)'}`, borderRadius: 6, padding: '8px 12px' }}
              >
                <div style={{ fontSize: 12.5 }}>
                  <Tag color={SEVERITY_META[g.sev].color} style={{ marginInlineEnd: 6 }}>{checkLabel(i.constraint_id)}</Tag>
                  {i.suggestion && <Tag color="warning">建议 {i.suggestion.replace('back_to_', '回退 ')}</Tag>}
                </div>
                {i.message && <div style={{ fontSize: 12, color: 'var(--text-2)', marginTop: 4, lineHeight: 1.7 }}>{i.message}</div>}
                {(() => {
                  // 关联参数/特征去重 + 超量截断（审查 P2-16：避免同名重复列举占行）
                  const cap = (arr: string[]) => {
                    const uniq = [...new Set(arr.filter(Boolean))]
                    return uniq.length > 6 ? `${uniq.slice(0, 6).join('、')} 等 ${uniq.length} 项` : uniq.join('、')
                  }
                  const params = cap(i.related_params ?? [])
                  const feats = cap(i.related_features ?? [])
                  if (!params && !feats) return null
                  return (
                    <div style={{ fontSize: 11, color: 'var(--text-3)', marginTop: 4, fontFamily: 'monospace' }}>
                      {[params && `参数 ${params}`, feats && `特征 ${feats}`].filter(Boolean).join(' · ')}
                    </div>
                  )
                })()}
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

function CandidateTable({ candidates, ir3 }: { candidates: Ir5['candidates']; ir3: Ir3 | null }) {
  const columns: ColumnsType<Ir5['candidates'][number]> = [
    { title: '类型', dataIndex: 'type', width: 80, render: (v) => <CandidateKindTag type={v} /> },
    {
      title: '内容',
      key: 'payload',
      render: (_, r) => <CandidateContent candidate={r} />,
    },
    {
      title: '去重',
      dataIndex: 'dedup_status',
      width: 90,
      render: (v) => <CandidateDedupTag status={v} />,
    },
  ]
  return (
    <Table
      rowKey={r => String(candidates.indexOf(r))}
      size="small"
      dataSource={candidates}
      columns={columns}
      pagination={false}
      locale={{ emptyText: ir3 ? '本会话无候选知识' : '尚未提取候选知识' }}
    />
  )
}
