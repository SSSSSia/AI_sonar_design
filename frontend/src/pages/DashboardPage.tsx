import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { Alert, App, Badge, Button, Card, Empty, Grid, List, Popconfirm, Progress, Select, Space, Statistic, Table, Tabs, Tag, Tooltip, Typography } from 'antd'
import type { TableProps } from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import relativeTime from 'dayjs/plugin/relativeTime'
import { deleteSession, deleteSessions, listSessions, listProjects } from '../api/sessions'
import { errText } from '../api/client'
import { getKbStatus } from '../api/kb'
import type { DesignSession } from '../api/types'
import { useSessionSockets } from '../hooks/useSessionSockets'
import { useProgressStore, useWsStatusStore, type SessionProgress } from '../stores/progressStore'
import { useAuthStore } from '../stores/authStore'
import { searchLogs, type LogRow } from '../api/logs'
import { normalizeStage, stageLabel } from '../lib/stageLabel'
import EChart, { CHART_COLORS } from '../components/EChart'
import type { EChartsCoreOption } from 'echarts/core'

dayjs.extend(relativeTime)

const { useBreakpoint } = Grid

interface Row extends DesignSession {
  displayStatus: string
  live?: SessionProgress
}

const BADGE_STATUS: Record<string, 'default' | 'processing' | 'warning' | 'success' | 'error'> = {
  pending: 'default',
  running: 'processing',
  paused: 'warning',
  completed: 'success',
  failed: 'error',
  degraded: 'warning',
}

const STATUS_TEXT: Record<string, string> = {
  pending: '待启动',
  running: '运行中',
  paused: '待审阅',
  completed: '已完成',
  failed: '失败',
  degraded: '降级完成',
}

function StatusTag({ row }: { row: Row }) {
  return (
    <Badge
      status={BADGE_STATUS[row.displayStatus] ?? 'default'}
      text={STATUS_TEXT[row.displayStatus] ?? row.displayStatus}
    />
  )
}

/** 统计卡（ADR-021）：白卡扁平 + 细投影；标签/数值/单位按阅读尺寸成组（taste ledger-room）。 */
function StatCard({ title, value, suffix, valueStyle, to }: {
  to: string
  title: string
  value: string | number
  suffix?: React.ReactNode
  valueStyle?: React.CSSProperties
}) {
  return (
    <Link to={to}>
      <Card hoverable styles={{ body: { padding: '14px 16px' } }} style={{ background: 'var(--card)', borderColor: 'var(--border)', boxShadow: 'var(--shadow-card)' }}>
        <Statistic
          title={<span style={{ fontSize: 12, color: 'var(--text-2)' }}>{title}</span>}
          value={value} suffix={suffix} valueStyle={valueStyle}
        />
      </Card>
    </Link>
  )
}

/** U3.11 Agent 执行日志面板（admin）：跨会话最近运行日志（T12.5 /logs/search 为
 *  admin-only 跨会话遥测，非 admin 不渲染本面板——A-16 不展示无权内容）。
 *  30s 轮询（mockup 原设想 WS 为会话级通道，跨会话聚合走 API 轮询，如实说明）。 */
const LOG_LEVEL_COLOR: Record<string, string> = {
  ok: 'green', info: 'default', warn: 'orange', error: 'red',
}

function AgentLogPanel({ from }: { from: string }) {
  const navigate = useNavigate()
  const q = useQuery({
    queryKey: ['dash-agent-logs'],
    queryFn: () => searchLogs({ limit: 15, hours: 24 * 7 }),
    refetchInterval: 30_000,
    retry: false,
  })
  const rows: LogRow[] = q.data?.logs ?? []
  return (
    <Card
      title="Agent 执行日志"
      extra={
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          跨会话最近执行 · 30s 刷新 · 点击查看运行记录
        </Typography.Text>
      }
      styles={{ body: { padding: '4px 0' } }}
      style={{ marginBottom: 16 }}
    >
      {q.isError ? (
        <Typography.Text type="secondary" style={{ display: 'block', padding: 16, fontSize: 12 }}>
          日志服务暂不可达（跨会话日志为 admin 遥测能力，故障不影响其他功能）
        </Typography.Text>
      ) : rows.length === 0 ? (
        <Typography.Text type="secondary" style={{ display: 'block', padding: 16, fontSize: 12 }}>
          近 7 天无 Agent 运行日志（日志留存功能上线前的历史会话无记录，如实为空）
        </Typography.Text>
      ) : (
        rows.map((r) => (
          <div
            key={r.id}
            onClick={() => navigate(`/sessions/${encodeURIComponent(r.session_id)}/logs`, { state: { from } })}
            style={{
              display: 'flex', alignItems: 'baseline', gap: 8, padding: '7px 16px',
              borderBottom: '1px solid var(--hairline)', cursor: 'pointer', fontSize: 12.5,
            }}
          >
            <Tag color={LOG_LEVEL_COLOR[r.level] ?? 'default'} style={{ marginInlineEnd: 0, flex: 'none', fontSize: 11 }}>
              {r.kind || r.level}
            </Tag>
            <span style={{ color: 'var(--text-2)', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {r.text}
            </span>
            <span className="mono" style={{ marginLeft: 'auto', flex: 'none', color: 'var(--text-3)', fontSize: 11 }}>
              {r.created_at ? dayjs(r.created_at).format('MM-DD HH:mm:ss') : ''}
            </span>
          </div>
        ))
      )}
    </Card>
  )
}

export default function DashboardPage({ listOnly = false }: { listOnly?: boolean }) {
  const navigate = useNavigate()
  const screens = useBreakpoint()
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const isAdmin = useAuthStore((s) => s.roles.includes('admin'))
  const displayName = useAuthStore((s) => s.displayName)
  const username = useAuthStore((s) => s.username)
  const [refreshKey, setRefreshKey] = useState(0)
  const canCreate = useAuthStore(s => s.roles.some(r => r === 'designer' || r === 'admin'))
  const [selectedKeys, setSelectedKeys] = useState<React.Key[]>([])
  const [batching, setBatching] = useState(false)
  const [searchParams, setSearchParams] = useSearchParams()
  const projectFilter = searchParams.get('project') || 'all'
  const location = useLocation()
  const from = location.pathname + location.search
  const projectQuery = projectFilter === 'all' ? '' : '?project=' + encodeURIComponent(projectFilter)
  const listPath = '/sessions' + projectQuery
  const statusPath = (status: string) => listPath + (projectQuery ? '&' : '?') + 'status=' + status
  const newSession = () => navigate('/sessions/new' + projectQuery, { state: { from } })
  const statusFilter = listOnly ? searchParams.get('status') || 'all' : 'all'
  const page = Number(searchParams.get('page')) || 1
  useEffect(() => { setSelectedKeys([]) }, [projectFilter, statusFilter, listOnly])
  function filter(key: string, value: string) {
    const next = new URLSearchParams(searchParams)
    if (key !== 'page') next.delete('page')
    if (value === 'all' || (key === 'page' && value === '1')) next.delete(key)
    else next.set(key, value)
    setSearchParams(next)
  }
  const changeProject = (v: string) => filter('project', v)
  const setStatusFilter = (v: string) => filter('status', v)
  function openSession(r: Row) {
    const section = r.displayStatus === 'paused' ? 'review' : r.displayStatus === 'failed' ? 'logs' : r.displayStatus === 'completed' ? 'report' : 'overview'
    navigate('/sessions/' + r.id + '/' + section, { state: { from } })
  }

  const projectsQuery = useQuery({ queryKey: ['projects'], queryFn: () => listProjects({ page: 1, size: 100 }) })
  const projects = projectsQuery.data?.records ?? []

  async function removeSession(r: Row) {
    const force = r.displayStatus === 'running' || r.displayStatus === 'paused'
    try {
      const res = await deleteSession(r.id, force)
      message.success(`已删除「${r.title}」：阶段产物 ${res.ir_snapshots} 份 · 审阅记录 ${res.review_records} 条 · 溯源记录 ${res.trace_chain_rows} 条；沉淀入库的知识已保留`)
      void queryClient.invalidateQueries({ queryKey: ['sessions'] })
      // U3.13：会话数/待审阅统计也显示在项目页卡片上——同步失效，避免 staleTime 5s 内旧值误导删除判断
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
      setRefreshKey((k) => k + 1)
    } catch (e) {
      message.error(errText(e, 160))
    }
  }

  async function removeSelected() {
    if (selectedKeys.length === 0) return
    const selected = rows.filter((r) => selectedKeys.includes(r.id))
    const force = selected.some((r) => r.displayStatus === 'running' || r.displayStatus === 'paused')
    setBatching(true)
    try {
      const res = await deleteSessions(selectedKeys.map(String), force)
      const parts = [`成功 ${res.deleted_count} 项`]
      if (res.failed_count > 0) {
        const firstErr = res.results.find((r) => !r.deleted)?.error
        parts.push(`失败 ${res.failed_count} 项${firstErr ? `（如：${String(firstErr).slice(0, 60)}）` : ''}`)
      }
      if (res.deleted_count > 0) parts.push('已沉淀知识保留')
      if (res.failed_count === 0) message.success(`批量删除完成：${parts.join(' · ')}`)
      else message.warning(`批量删除部分完成：${parts.join(' · ')}`)
      setSelectedKeys([])
      void queryClient.invalidateQueries({ queryKey: ['sessions'] })
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
      setRefreshKey((k) => k + 1)
    } catch (e) {
      message.error(errText(e, 160))
    } finally {
      setBatching(false)
    }
  }

  const sessionsQuery = useQuery({
    queryKey: ['sessions', refreshKey, projectFilter],
    queryFn: () => listSessions({ page: 1, size: 100, projectId: projectFilter === 'all' ? undefined : projectFilter }),
    refetchInterval: 20_000, // HTTP 对账兜底：WS 不可用时进度仍能收敛
  })

  const sessions = sessionsQuery.data?.records ?? []
  const activeSids = useMemo(
    () => sessions.filter((s) => s.pipelineStatus === 'running' || s.pipelineStatus === 'paused').map((s) => s.id),
    [sessions],
  )
  useSessionSockets(activeSids)

  const liveProgress = useProgressStore((s) => s.bySession)
  const wsStatus = useWsStatusStore((s) => s.bySession)

  // 知识文档现状（审查 P2-1：mockup 02 第 4/5 卡）；py-engine 不可达时如实 '—'
  const kbQuery = useQuery({ queryKey: ['kb-status'], queryFn: getKbStatus, retry: 1, refetchInterval: 60_000 })

  const wsSummary = useMemo(() => {
    const states = activeSids.map((sid) => wsStatus[sid]?.status).filter(Boolean)
    if (states.length === 0) return null
    if (states.some((s) => s === 'reconnecting')) {
      const attempt = Math.max(...activeSids.map((sid) => wsStatus[sid]?.attempt ?? 0))
      return { tone: 'warning' as const, text: `WS 重连中（第 ${attempt} 次）` }
    }
    if (states.every((s) => s === 'connected')) return { tone: 'success' as const, text: 'WS 已连接' }
    return { tone: 'default' as const, text: 'WS 未连接 · 轮询对账中' }
  }, [activeSids, wsStatus])

  // 当前阶段以已提交的会话为准，WS 只补充同阶段进度。
  // useMemo 必须稳定（rows 是图表 option 的依赖）：否则每次渲染都新建 option，
  // EChart 的 notMerge setOption 会反复重启饼图入场动画（实测弧段停在起始小扇区）。
  const rows: Row[] = useMemo(() => sessions.map((s) => {
    const stage = normalizeStage(s.currentStage)
    const latest = liveProgress[s.id]
    const live = latest && latest.status === s.pipelineStatus && normalizeStage(latest.stage) === stage
      ? latest : undefined
    // 参数变更触发的重建和复核尚未进入审批关卡。
    const recalculating = s.pipelineStatus === 'paused' && (stage === 'A3' || stage === 'A4')
    return { ...s, displayStatus: recalculating ? 'running' : s.pipelineStatus, live }
  }), [sessions, liveProgress])

  const stats = {
    total: sessionsQuery.data?.total ?? rows.length,
    running: rows.filter(r => r.displayStatus === 'running').length,
    paused: rows.filter(r => r.displayStatus === 'paused').length,
    completed: rows.filter(r => r.displayStatus === 'completed').length,
  }
  // 状态筛选（审查 P1-3）：全部/进行中/待审阅/已完成/失败
  const filtered: Row[] = statusFilter === 'all' ? rows : rows.filter((r) => r.displayStatus === statusFilter)
  const visibleRows = listOnly ? filtered : [...rows].sort((a, b) => dayjs(b.updatedAt).valueOf() - dayjs(a.updatedAt).valueOf()).slice(0, 5)
  // 运行中但长时间无进展：如实标注，不臆断失败（审查 P1-3）
  const staleHour = 1
  const isStale = (r: Row) => r.displayStatus === 'running' && !r.live && dayjs().diff(dayjs(r.updatedAt), 'hour') >= staleHour

  // ---- ADR-011 图表（全部由真实会话记录聚合，无 mock 数据；A-16） ----
  // 近 7 天活动趋势：按 updatedAt 逐日聚合并同时统计其中完成数（客户端口径，如实展示）
  const trend = useMemo(() => {
    const days: { day: string; updates: number; completed: number }[] = []
    for (let i = 6; i >= 0; i--) {
      const d = dayjs().subtract(i, 'day')
      const key = d.format('YYYY-MM-DD')
      days.push({
        day: d.format('MM-DD'),
        updates: sessions.filter((s) => dayjs(s.updatedAt).format('YYYY-MM-DD') === key).length,
        completed: sessions.filter((s) => s.pipelineStatus === 'completed' && dayjs(s.updatedAt).format('YYYY-MM-DD') === key).length,
      })
    }
    return days
  }, [sessions])

  const trendOption: EChartsCoreOption = {
    // 20s 轮询会触发 setOption：关动画避免折线反复重画（仪器面板求稳）
    animation: false,
    tooltip: { trigger: 'axis' },
    legend: { data: ['会话更新', '其中完成'], textStyle: { color: CHART_COLORS.text2 }, top: 0, itemWidth: 14, itemHeight: 8 },
    grid: { left: 36, right: 16, top: 34, bottom: 26 },
    xAxis: {
      type: 'category', data: trend.map((d) => d.day), boundaryGap: false,
      axisLine: { lineStyle: { color: CHART_COLORS.split } }, axisLabel: { color: CHART_COLORS.text3 },
    },
    yAxis: {
      type: 'value', minInterval: 1,
      splitLine: { lineStyle: { color: CHART_COLORS.split } }, axisLabel: { color: CHART_COLORS.text3 },
    },
    series: [
      {
        name: '会话更新', type: 'line', smooth: true, symbolSize: 6,
        data: trend.map((d) => d.updates), itemStyle: { color: CHART_COLORS.accent },
        areaStyle: { color: 'rgba(14, 116, 144, .10)' },
      },
      {
        name: '其中完成', type: 'line', smooth: true, symbolSize: 6,
        data: trend.map((d) => d.completed), itemStyle: { color: CHART_COLORS.ok },
      },
    ],
  }

  // 状态分布（环形）：会话五态 + 降级，0 值项不显示
  const statusDist = useMemo(() => {
    const order: [string, string, string][] = [
      ['pending', '待启动', CHART_COLORS.text3],
      ['running', '运行中', CHART_COLORS.accent],
      ['paused', '待审阅', CHART_COLORS.warn],
      ['completed', '已完成', CHART_COLORS.ok],
      ['failed', '失败', CHART_COLORS.err],
      ['degraded', '降级完成', CHART_COLORS.info],
    ]
    return order
      .map(([k, name, color]) => ({
        name,
        value: rows.filter((r) => r.displayStatus === k).length,
        itemStyle: { color },
      }))
      .filter((d) => d.value > 0)
  }, [rows])

  const distOption: EChartsCoreOption = {
    // 静态状态卡：关入场动画（配合 option 引用稳定，杜绝动画重启导致的空弧/小扇区瞬态）
    animation: false,
    tooltip: { trigger: 'item' },
    legend: { bottom: 0, textStyle: { color: CHART_COLORS.text2 }, itemWidth: 10, itemHeight: 10, icon: 'circle' },
    series: [{
      type: 'pie',
      // 像素半径（相对容器 230px 高定值），不随容器量测时序漂移
      radius: [52, 78],
      center: ['50%', '45%'],
      label: { color: CHART_COLORS.text2, formatter: '{b} {c}' },
      labelLine: { lineStyle: { color: CHART_COLORS.split } },
      itemStyle: { borderColor: '#ffffff', borderWidth: 2 },
      data: statusDist,
    }],
  }

  const columns: TableProps<Row>['columns'] = [
    {
      title: '会话',
      key: 'title',
      render: (_, r) => (
        <a onClick={(e) => { e.stopPropagation(); openSession(r) }} style={{ fontWeight: 500 }}>{r.title}</a>
      ),
    },
    {
      title: '所属项目',
      key: 'project',
      width: 130,
      render: (_, r) => {
        const name = r.projectName ?? projects.find((p) => p.id === r.projectId)?.name
        const label = name ?? (r.projectId ? r.projectId.slice(0, 8) : '—')
        if (projectFilter === r.projectId) return <Tag style={{ marginInlineEnd: 0 }}>{label}</Tag>
        return (
          <a
            onClick={(e) => { e.stopPropagation(); changeProject(r.projectId) }}
            title="筛选该项目的会话"
          >{label}</a>
        )
      },
    },
    { title: '状态', key: 'status', width: 110, render: (_, r) => <StatusTag row={r} /> },
    {
      title: '当前阶段',
      key: 'stage',
      width: 240,
      render: (_, r) => (
        <div>
          <div>{stageLabel(r.currentStage)}{r.live ? ` · ${Math.round(r.live.progress)}%` : ''}</div>
          {r.displayStatus === 'running' && (
            <Progress
              percent={Math.round(r.live?.progress ?? 0)}
              size="small"
              showInfo={false}
              style={{ maxWidth: 180, marginTop: 2, marginBottom: 0 }}
            />
          )}
          {isStale(r) && (
            <div style={{ fontSize: 11, color: 'var(--text-3)', marginTop: 2 }}>长时间无进展 · 最近更新 {dayjs(r.updatedAt).fromNow()}</div>
          )}
        </div>
      ),
    },
    {
      title: '更新时间',
      key: 'updatedAt',
      width: 120,
      render: (_, r) => (
        <Tooltip title={dayjs(r.updatedAt).format('YYYY-MM-DD HH:mm:ss')}>
          {dayjs(r.updatedAt).fromNow()}
        </Tooltip>
      ),
    },
    {
      title: '操作',
      key: 'act',
      width: 130,
      render: (_, r) => {
        const label = r.displayStatus === 'paused' ? '去审阅' : r.displayStatus === 'completed' ? '交付物' : r.displayStatus === 'failed' ? '查看日志' : '查看'
        const force = r.displayStatus === 'running' || r.displayStatus === 'paused'
        return (
          <span onClick={(e) => e.stopPropagation()}>
            <a onClick={() => openSession(r)} style={{ marginRight: 10 }}>{label}</a>
            {isAdmin && (
              <Popconfirm
                title={force ? `强制删除「${r.title}」？` : `删除「${r.title}」？`}
                description={force
                  ? '会话尚未结束，在途任务的后续写入会失败；快照/裁决/溯源/MinIO 产物将一并清除（已沉淀知识保留）。'
                  : '将一并清除快照、裁决记录、溯源链与 MinIO 产物；已沉淀入图谱的知识保留。不可恢复。'}
                okText={force ? '强制删除' : '删除'}
                okButtonProps={{ danger: true }}
                onConfirm={() => removeSession(r)}
              >
                <a style={{ color: 'var(--err)' }}>删除</a>
              </Popconfirm>
            )}
          </span>
        )
      },
    },
  ]

  return (
    <div style={{ maxWidth: 1320, margin: '0 auto' }}>
      <div className="row" style={{ marginBottom: 16, flexWrap: 'wrap' }}>
        <div className="page-head">{listOnly ? statusFilter === 'paused' ? '待审阅' : '设计会话' : '工作概览'}</div>
        {listOnly && canCreate && <Button type="primary" icon={<PlusOutlined />} onClick={newSession}>新建设计</Button>}
        {listOnly && projectFilter !== 'all' && <Link to="/projects">项目管理</Link>}
        <span style={{ flex: 1 }} />
        {wsSummary && (
          <Tag color={wsSummary.tone === 'default' ? undefined : wsSummary.tone}>{wsSummary.text}</Tag>
        )}
        <Select
          style={{ minWidth: 150 }}
          value={projectFilter}
          onChange={changeProject}
          popupMatchSelectWidth={false}
          options={[
            { value: 'all', label: '全部项目' },
            ...projects.map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
        <Button icon={<ReloadOutlined />} onClick={() => setRefreshKey((k) => k + 1)}>刷新</Button>
      </div>

      {!listOnly && <>
      <div
        className="grid-texture"
        style={{
          position: 'relative', overflow: 'hidden', borderRadius: 10, border: '1px solid var(--border)',
          background: 'var(--panel)',
          padding: screens.md ? '20px 24px' : '16px',
          marginBottom: 16, display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap',
        }}
      >
        <div style={{ flex: 1, minWidth: 240 }}>
          <div style={{ fontSize: 19, fontWeight: 650, letterSpacing: '-.01em' }}>
            欢迎回来，{displayName || username}
          </div>
          <div style={{ color: 'var(--text-2)', fontSize: 12.5, marginTop: 4 }}>
            把一页需求，变成可审阅、可溯源的声呐装备设计。
          </div>
        </div>
        <Space wrap>
          <Button onClick={() => navigate('/projects')}>管理项目</Button>
          {canCreate && <Button
            type="primary" icon={<PlusOutlined />}
            onClick={newSession}
          >
            新建设计会话
          </Button>}
        </Space>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: screens.md ? 'repeat(5, 1fr)' : '1fr', gap: 16, marginBottom: 16 }}>
        <StatCard to={listPath} title="设计会话" value={stats.total} />
        <StatCard to={statusPath('running')} title="进行中" value={stats.running} />
        <StatCard
          to={statusPath('paused')} title="待审阅" value={stats.paused}
          valueStyle={stats.paused > 0 ? { color: 'var(--warn)' } : undefined}
        />
        <StatCard to={statusPath('completed')} title="已完成" value={stats.completed} />
        <StatCard
          to="/kb?tab=bases" title="知识文档" value={kbQuery.data?.documents ?? '—'}
          suffix={kbQuery.data?.documents != null ? <span style={{ fontSize: 12, color: 'var(--text-3)' }}>· {kbQuery.data.chunks ?? '—'} 块</span> : undefined}
        />
      </div>

      </>}

      <Card
        title={listOnly ? '设计会话' : '近期会话'}
        extra={listOnly
          ? <Typography.Text type="secondary" style={{ fontSize: 12 }}>状态经 WebSocket 实时推送</Typography.Text>
          : <Link to={listPath}>查看全部会话 →</Link>}
        styles={{ body: { padding: screens.md ? undefined : 0 } }}
      >
        {listOnly && <Tabs
          size="small"
          activeKey={statusFilter}
          onChange={setStatusFilter}
          style={{ marginBottom: 0 }}
          items={[
            // U3.13：「全部」用服务端总数（本页行数恒为分页 size，删除后后页补位会造成“总数没变”错觉）；
            // 其余状态计数为当前页口径（服务端无按状态聚合计数），悬停提示如实说明
            { key: 'all', label: <Tooltip title="服务端会话总数；其余状态计数为当前页口径">全部（{stats.total}）</Tooltip> },
            { key: 'running', label: `进行中（${stats.running}）` },
            { key: 'paused', label: `待审阅（${stats.paused}）` },
            { key: 'completed', label: `已完成（${stats.completed}）` },
            { key: 'failed', label: `失败（${rows.filter((r) => r.displayStatus === 'failed').length}）` },
          ]}
        />}
        {sessionsQuery.isError && !sessionsQuery.data ? (
          <Alert type="warning" showIcon message="会话列表加载失败" description={errText(sessionsQuery.error)}
            action={<Button size="small" onClick={() => void sessionsQuery.refetch()}>重试</Button>} />
        ) : filtered.length === 0 && !sessionsQuery.isLoading ? (
          <Empty
            description={statusFilter !== 'all' ? '该状态下暂无会话'
              : canCreate ? <Button type="link" onClick={newSession}>新建首个设计会话</Button> : '暂无可查看的会话'}
            style={{ padding: 32 }}
          />
        ) : listOnly && screens.md ? (
          <>
            {isAdmin && selectedKeys.length > 0 && (
              <div className="row" style={{ padding: '8px 4px', background: 'var(--accent-bg)', borderRadius: 6, margin: '8px 0' }}>
                <Typography.Text style={{ fontSize: 12.5 }}>已选 <b>{selectedKeys.length}</b> 项会话</Typography.Text>
                <span style={{ flex: 1 }} />
                <Button size="small" onClick={() => setSelectedKeys([])}>取消选择</Button>
                <Popconfirm
                  title={(() => {
                    const sel = rows.filter((r) => selectedKeys.includes(r.id))
                    const anyLive = sel.some((r) => r.displayStatus === 'running' || r.displayStatus === 'paused')
                    return anyLive ? `强制删除所选 ${selectedKeys.length} 项？` : `删除所选 ${selectedKeys.length} 项？`
                  })()}
                  description={(() => {
                    const sel = rows.filter((r) => selectedKeys.includes(r.id))
                    const anyLive = sel.some((r) => r.displayStatus === 'running' || r.displayStatus === 'paused')
                    return anyLive
                      ? '所选含未结束会话：在途任务的后续写入会失败；快照/裁决/溯源/MinIO 产物将一并清除（已沉淀知识保留）。'
                      : '将一并清除快照、裁决记录、溯源链与 MinIO 产物；已沉淀入图谱的知识保留。不可恢复。'
                  })()}
                  okText="删除"
                  okButtonProps={{ danger: true }}
                  onConfirm={removeSelected}
                >
                  <Button size="small" danger type="primary" loading={batching}>批量删除</Button>
                </Popconfirm>
              </div>
            )}
            <Table
              rowKey="id"
              dataSource={filtered}
              columns={columns}
              rowSelection={isAdmin ? { selectedRowKeys: selectedKeys, onChange: setSelectedKeys } : undefined}
              pagination={{
                pageSize: 10, hideOnSinglePage: true, showSizeChanger: false,
                current: Math.max(1, Math.min(Math.floor(page), Math.ceil(filtered.length / 10))),
                onChange: pg => filter('page', String(pg)),
              }}
              loading={sessionsQuery.isLoading}
              onRow={(r) => ({
                onClick: (e) => {
                  // 复选框/弹层内点击不触发行导航
                  if ((e.target as HTMLElement).closest('.ant-table-selection-column, .ant-checkbox-wrapper, .ant-popover, .ant-btn')) return
                  openSession(r)
                },
                style: { cursor: 'pointer' },
              })}
            />
          </>
        ) : (
          <List
            loading={sessionsQuery.isLoading}
            dataSource={visibleRows}
            renderItem={(r) => (
              <List.Item
                style={{ cursor: 'pointer' }}
                onClick={() => openSession(r)}
                actions={[<StatusTag key="st" row={r} />]}
              >
                <List.Item.Meta
                  title={r.title}
                  description={
                    <span style={{ fontSize: 12 }}>
                      {r.projectName ? `${r.projectName} · ` : ''}{stageLabel(r.currentStage)}
                      {r.live ? ` · ${Math.round(r.live.progress)}%` : ''} · {dayjs(r.updatedAt).fromNow()}
                    </span>
                  }
                />
              </List.Item>
            )}
          />
        )}
      </Card>
      {!listOnly && <div style={{ marginTop: 16 }}>
      {/* 活动趋势 + 状态分布（会话为空时如实给空态，不画空图） */}
      {sessions.length === 0 ? null : (
        <div style={{ display: 'grid', gridTemplateColumns: screens.md ? '2fr 1fr' : '1fr', gap: 16, marginBottom: 16 }}>
          <Card title="近 7 天会话活动" styles={{ body: { paddingTop: 8 } }}>
            <EChart option={trendOption} height={230} />
          </Card>
          <Card title="会话状态分布" styles={{ body: { paddingTop: 8 } }}>
            <EChart option={distOption} height={230} />
          </Card>
        </div>
      )}

      {isAdmin && <AgentLogPanel from={from} />}
      </div>}
    </div>
  )
}
