import { PersonalPreferences } from './PersonalPreferences'
import { menuKey, steps, sessionTarget } from '../lib/workspace'
import { useEffect, useRef, useState } from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import {
  App as AntdApp, Avatar, Badge, Button, Drawer, Dropdown, Empty, Grid, Layout, List, Menu, Popover, Space, Tag, Tooltip, Typography,
} from 'antd'
import {
  ApartmentOutlined, SearchOutlined, NodeIndexOutlined, FileSearchOutlined, PlusCircleOutlined,
  BuildOutlined, AuditOutlined, ReadOutlined, HistoryOutlined, ControlOutlined, FileDoneOutlined,
  CodeOutlined, UnorderedListOutlined, PartitionOutlined, FormOutlined, BellOutlined, CloudServerOutlined, DashboardOutlined, DatabaseOutlined, DeleteOutlined, FolderOutlined, LogoutOutlined,
  MenuFoldOutlined, MenuOutlined, MenuUnfoldOutlined, ReloadOutlined, SettingOutlined, UserOutlined,
} from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import dayjs from 'dayjs'
import relativeTime from 'dayjs/plugin/relativeTime'
import { useAuthStore } from '../stores/authStore'
import { checkNavGuard } from '../lib/navGuard'
import { useNotifyStore, type AppNotification } from '../stores/notifyStore'
import { gateLabel } from '../lib/stageLabel'
import { getEngineHealth, getLlmProvider, reloadLlmProvider } from '../api/llm'
import { getKbStatus } from '../api/kb'
import {
  clearNotifications, deleteNotification, listNotifications, markAllNotificationsRead, markNotificationRead,
} from '../api/notifications'
import type { ServerNotification } from '../api/notifications'

dayjs.extend(relativeTime)

const { Sider, Header, Content } = Layout

const ROLE_LABEL: Record<string, string> = {
  admin: '管理员', designer: '设计', reviewer: '审阅', viewer: '只读',
}

/** 菜单按角色过滤（审查 P1-5）+ 分组标题（审查 P2-2：工作台/知识/系统）。 */
function menuGroupsFor(roles: string[], sid?: string) {
  const admin = roles.includes('admin')
  const groups = [{
    key: 'design', label: '设计工作台', type: 'group' as const,
    children: [
      { key: '/', icon: <DashboardOutlined />, label: '工作概览' },
      { key: '/projects', icon: <FolderOutlined />, label: '项目管理' },
      { key: '/sessions', icon: <UnorderedListOutlined />, label: '设计会话' },
      { key: '/sessions?status=paused', icon: <AuditOutlined />, label: '待审阅' },
      ...(admin || roles.includes('designer') ? [{ key: '/sessions/new', icon: <PlusCircleOutlined />, label: '新建设计' }] : []),
    ],
  }]
  if (sid) {
    const icons = [ReadOutlined, FormOutlined, NodeIndexOutlined, BuildOutlined, FileDoneOutlined, HistoryOutlined]
    groups.push({ key: 'context', label: '当前会话', type: 'group', children: steps.map(([key, label], index) => {
      const Icon = icons[index]
      return { key: '/sessions/' + sid + '/' + key, icon: <Icon />, label }
    }) })
  }
  groups.push({ key: 'knowledge', label: '知识与建模', type: 'group', children: [
    { key: '/kb?tab=bases', icon: <DatabaseOutlined />, label: '知识库与文档' },
    { key: '/kb?tab=search', icon: <SearchOutlined />, label: '知识检索' },
    { key: '/kb?tab=graph', icon: <ApartmentOutlined />, label: '图谱浏览' },
    { key: '/kb?tab=references', icon: <CodeOutlined />, label: 'CAD 模板库' },
    ...(admin ? [
      { key: '/kb?tab=registry', icon: <PartitionOutlined />, label: '三库管理' },
      { key: '/kb?tab=metadata', icon: <FileSearchOutlined />, label: '元数据管理' },
    ] : []),
  ] })
  if (admin) groups.push({ key: 'settings', label: '系统', type: 'group', children: [
    { key: '/kb?tab=providers', icon: <ControlOutlined />, label: '模型供应商' },
    { key: '/admin', icon: <SettingOutlined />, label: '系统管理' },
  ] })
  return groups
}

/** 品牌标记：浅色底 + 声呐同心环（青-蓝，ADR-021 装饰克制）。
 *  导出供项目卡片等处复用（2026-09-20 项目页视觉重塑；2026-12-18 浅色化）。 */
export function SonarMark({ size = 24 }: { size?: number }) {
  return (
    <span
      aria-hidden
      style={{
        width: size, height: size, borderRadius: Math.max(5, size * 0.22), background: 'var(--panel, #ffffff)',
        border: '1px solid rgba(14,116,144,.40)',
        display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none',
      }}
    >
      <span
        style={{
          width: size * 0.6, height: size * 0.6, borderRadius: '50%',
          border: '1.5px solid rgba(14,116,144,.75)',
          display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        }}
      >
        <span
          style={{
            width: size * 0.16, height: size * 0.16, borderRadius: '50%', background: 'var(--accent, #0e7490)',
          }}
        />
      </span>
    </span>
  )
}

function Brand({ collapsed = false }: { collapsed?: boolean }) {
  return (
    <div
      style={{
        padding: collapsed ? '16px 0 12px' : '13px 16px 11px',
        borderBottom: '1px solid var(--hairline)',
        display: 'flex', alignItems: 'center', justifyContent: collapsed ? 'center' : 'flex-start', gap: 9,
      }}
    >
      <SonarMark />
      {!collapsed && (
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 600, fontSize: 13.5, display: 'flex', alignItems: 'center', gap: 6 }}>
            Sonar-CAD
            <span
              className="mono"
              style={{ fontSize: 10, color: 'var(--text-2)', background: 'var(--hairline)', padding: '0 5px', borderRadius: 4, lineHeight: '16px' }}
            >
              v2
            </span>
          </div>
          <div style={{ color: 'var(--text-3)', fontSize: 11, marginTop: 1 }}>智能辅助声呐装备设计系统</div>
        </div>
      )}
    </div>
  )
}

/** 服务端通知行 → 本地展示模型（T11.1）；review_request 无服务端标题时沿用 gate 派生。 */
function toAppNotification(row: ServerNotification): AppNotification {
  const p = (row.payload ?? {}) as Record<string, unknown>
  let title = row.title ?? ''
  let meta: string | undefined
  if (row.type === 'review_request') {
    title = title || `${gateLabel(String(p.gate ?? ''))} 待裁决`
    meta = typeof p.summary === 'string' ? p.summary : undefined
  } else if (row.type === 'alert') {
    title = title || `系统告警 ${String(p.status ?? '')}`.trim()
    meta = Array.isArray(p.summaries) ? p.summaries.join('；') : undefined
  }
  return {
    id: row.id,
    key: row.client_key,
    kind: (row.type as AppNotification['kind']) ?? 'info',
    title,
    meta,
    sessionId: row.session_id || undefined,
    time: Date.parse(row.created_at ?? '') || 0,
    read: row.read,
  }
}

function NotificationBell() {
  const navigate = useNavigate()
  const token = useAuthStore((s) => s.token)
  const items = useNotifyStore((s) => s.items)
  const markRead = useNotifyStore((s) => s.markRead)
  const markAllRead = useNotifyStore((s) => s.markAllRead)
  const remove = useNotifyStore((s) => s.remove)
  const clearRead = useNotifyStore((s) => s.clearRead)
  const clearAll = useNotifyStore((s) => s.clearAll)
  const [allOpen, setAllOpen] = useState(false)
  const unread = items.filter((i) => !i.read).length

  // T11.1：登录后拉取服务端通知（事实源），与 WS 实时项按 key 合并；失败静默（WS 仍在）
  useEffect(() => {
    if (!token) return
    let alive = true
    listNotifications(50)
      .then((resp) => {
        if (alive) useNotifyStore.getState().hydrate(resp.items.map(toAppNotification))
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [token])

  // 列表项（通知中心与「全部通知」抽屉共用）：点击直达会话，悬停显示删除
  const renderItem = (item: (typeof items)[number], inDrawer: boolean) => (
    <List.Item
      style={{
        background: item.read ? undefined : 'var(--accent-bg)', padding: '8px 10px', borderRadius: 6,
        cursor: item.sessionId ? 'pointer' : undefined,
      }}
      actions={[
        <Button
          key="del" type="text" size="small" aria-label="删除该通知"
          icon={<DeleteOutlined style={{ color: 'var(--err)' }} />}
          onClick={(e) => {
            e.stopPropagation()
            remove(item.id)
            void deleteNotification(item.id).catch(() => {})
          }}
        />,
      ]}
      onClick={() => {
        if (!item.sessionId) return
        markRead(item.id)
        void markNotificationRead(item.id).catch(() => {})
        if (inDrawer) setAllOpen(false)
        const target = '/sessions/' + item.sessionId + (item.kind === 'review_request' ? '/review' : item.kind === 'alert' ? '/logs' : '/overview')
        if (checkNavGuard(target)) navigate(target)
      }}
    >
      <List.Item.Meta
        title={
          <span style={{ fontSize: inDrawer ? 13.5 : 13, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            {!item.read && (
              <span aria-hidden style={{
                width: 6, height: 6, borderRadius: 3, flex: 'none',
                background: item.kind === 'alert' ? 'var(--err)' : 'var(--accent)',
              }} />
            )}
            {item.title}
          </span>
        }
        description={
          <span style={{ fontSize: 12 }}>
            {item.meta ? `${item.meta} · ` : ''}{dayjs(item.time).fromNow()}
            {item.sessionId ? ' · 点击直达' : ''}
          </span>
        }
      />
    </List.Item>
  )

  // 管理动作条（popover 头部与抽屉 extra 共用）：状态更新与持久化并行，失败不影响本地视图
  const manageBar = (inDrawer: boolean) => (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
      {unread > 0 && (
        <Button type="link" size="small" onClick={() => {
          markAllRead()
          void markAllNotificationsRead().catch(() => {})
        }}>全部已读</Button>
      )}
      {items.some((i) => i.read) && (
        <Button type="link" size="small" onClick={() => {
          clearRead()
          void clearNotifications('read').catch(() => {})
        }}>清除已读</Button>
      )}
      {items.length > 0 && (
        <Button type="link" size="small" danger onClick={() => {
          clearAll()
          void clearNotifications('all').catch(() => {})
          if (inDrawer) setAllOpen(false)
        }}>清空</Button>
      )}
    </span>
  )

  const popoverContent = (
    <div style={{ width: 330 }}>
      <div className="row" style={{ padding: '4px 4px 8px' }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>通知</Typography.Text>
        <span style={{ flex: 1 }} />
        {manageBar(false)}
      </div>
      {items.length === 0 ? (
        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', textAlign: 'center', padding: 16 }}>
          暂无通知
        </Typography.Text>
      ) : (
        <>
          <List size="small" dataSource={items.slice(0, 8)} renderItem={(item) => renderItem(item, false)} />
          {items.length > 8 && (
            <Button type="link" size="small" block onClick={() => setAllOpen(true)}>
              查看全部 {items.length} 条
            </Button>
          )}
        </>
      )}
    </div>
  )

  return (
    <>
      <Popover content={popoverContent} trigger="click" placement="bottomRight">
        <Badge count={unread} size="small">
          <Button type="text" icon={<BellOutlined />} aria-label="通知中心" />
        </Badge>
      </Popover>
      <Drawer
        title={`全部通知（${items.length} 条${unread > 0 ? ` · 未读 ${unread}` : ''}）`}
        width={420}
        open={allOpen}
        onClose={() => setAllOpen(false)}
        extra={manageBar(true)}
      >
        {items.length === 0 ? (
          <Empty description="暂无通知" image={Empty.PRESENTED_IMAGE_SIMPLE} />
        ) : (
          <List size="small" dataSource={items} renderItem={(item) => renderItem(item, true)} />
        )}
        <Typography.Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 12 }}>
          通知已持久化到服务端（T11.1，按用户隔离）：刷新/换设备登录后仍在；待裁决类仅推送给审阅角色；删除/清空同步生效。历史裁决记录不受影响，可在各会话「审阅与参数」页签查看。
        </Typography.Text>
      </Drawer>
    </>
  )
}

/** 顶栏 LLM 供应商状态胶囊（ADR-011）：当前生效供应商 + 最近健康态，60s 轮询；
 *  503（未配置可用供应商）如实转灰提示；admin 可热重载配置（同时清 L1 缓存）。 */
function LlmStatusPill() {
  const { message } = AntdApp.useApp()
  const queryClient = useQueryClient()
  const isAdmin = useAuthStore((s) => s.roles.includes('admin'))
  const [reloading, setReloading] = useState(false)
  const query = useQuery({
    queryKey: ['llm-provider'],
    queryFn: getLlmProvider,
    retry: false,
    refetchInterval: 60_000,
  })
  const data = query.data
  const healthOk = !Array.isArray(data?.health) || data.health.length === 0
    ? true
    : data.health.some((h) => h?.ok !== false)
  // 未配置（503/加载失败）→ 灰态；已配置 → 按最近健康态着色（状态点无光晕，ADR-021）
  const unavailable = query.isError || !data?.name
  const dotColor = unavailable ? 'var(--text-3)' : healthOk ? 'var(--ok)' : 'var(--warn)'
  const label = unavailable
    ? 'LLM 未配置'
    : `${data.name}${data.model ? ` · ${data.model}` : ''}${healthOk ? '' : ' · 近期异常'}`

  const onReload = async () => {
    setReloading(true)
    try {
      await reloadLlmProvider()
      void queryClient.invalidateQueries({ queryKey: ['llm-provider'] })
      message.success('LLM 供应商配置已重载')
    } catch {
      message.error('重载失败，请查看服务日志')
    } finally {
      setReloading(false)
    }
  }

  return (
    <Tooltip title={unavailable ? '算力侧未配置可用 LLM 供应商' : '当前生效 LLM 供应商（60s 轮询）'}>
      <Space
        size={6}
        style={{
          height: 26, padding: '0 10px', borderRadius: 13, cursor: 'default',
          border: '1px solid var(--border)', background: 'var(--bg-deep)', fontSize: 11.5,
          color: unavailable ? 'var(--text-3)' : 'var(--text-2)', whiteSpace: 'nowrap',
        }}
      >
        <CloudServerOutlined style={{ color: unavailable ? 'var(--text-3)' : 'var(--accent)' }} />
        <span
          aria-hidden
          className={unavailable ? undefined : 'status-pulse'}
          style={{ width: 6, height: 6, borderRadius: 3, background: dotColor, flex: 'none' }}
        />
        <span className="mono" style={{ maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis' }}>{label}</span>
        {isAdmin && (
          <Button
            type="text" size="small" loading={reloading}
            aria-label="重载 LLM 供应商配置"
            icon={<ReloadOutlined style={{ fontSize: 11, color: 'var(--text-3)' }} />}
            style={{ height: 18, width: 18, minWidth: 18, padding: 0 }}
            onClick={(e) => {
              e.stopPropagation()
              void onReload()
            }}
          />
        )}
      </Space>
    </Tooltip>
  )
}

/** 侧栏系统状态盒（UI-3 sonar-ai 校准，mockup 08 侧栏）：三行真实健康态，60s 轮询。
 *  Agent 集群 = /api/v1/healthz（broker 连通 + 事件循环心跳，T9.1）；知识库 = /api/v1/kb/status
 *  （pgvector/Neo4j 可用性）；LLM = /api/v1/llm/provider（生效供应商 + 失败转移链）。
 *  A-16：不夸大——探测失败/未配置一律如实灰/红态，不显示假「运行中」。 */
function SysStatusBox() {
  const engine = useQuery({ queryKey: ['sys-engine-health'], queryFn: getEngineHealth, retry: false, refetchInterval: 60_000 })
  const kb = useQuery({ queryKey: ['kb-status'], queryFn: getKbStatus, retry: 1, refetchInterval: 60_000 })
  const llm = useQuery({ queryKey: ['llm-provider-sysbox'], queryFn: getLlmProvider, retry: false, refetchInterval: 60_000 })

  type Row = { label: string; state: 'up' | 'warn' | 'down' | 'na'; val: string }
  const rows: Row[] = []

  if (engine.isError) rows.push({ label: 'Agent 集群', state: 'down', val: '不可达' })
  else if (!engine.data) rows.push({ label: 'Agent 集群', state: 'na', val: '探测中' })
  else {
    const brokerOk = engine.data.broker === 'ok'
    if (engine.data.status === 'ok' && brokerOk) rows.push({ label: 'Agent 集群', state: 'up', val: '运行中' })
    else if (engine.data.status === 'degraded' || !brokerOk) rows.push({ label: 'Agent 集群', state: 'warn', val: brokerOk ? '降级' : '队列异常' })
    else rows.push({ label: 'Agent 集群', state: 'down', val: '异常' })
  }

  if (kb.isError) rows.push({ label: '知识库', state: 'warn', val: '状态查询失败' })
  else if (!kb.data) rows.push({ label: '知识库', state: 'na', val: '探测中' })
  // 网关侧 /kb/status 为粗粒度服务状态（不含 pgvector/neo4j 明细）；存储级现状在系统管理页如实展示
  else rows.push({ label: '知识库', state: 'up', val: '在线' })

  if (llm.isError || !llm.data?.name) rows.push({ label: 'LLM 供应商', state: 'down', val: '未配置' })
  else {
    const anyBad = (llm.data.health ?? []).some((h) => h.ok === false)
    rows.push({ label: 'LLM 供应商', state: anyBad ? 'warn' : 'up', val: anyBad ? `${String(llm.data.name)} · 近期异常` : String(llm.data.name) })
  }

  const color: Record<Row['state'], string> = { up: 'var(--ok)', warn: 'var(--warn)', down: 'var(--err)', na: 'var(--text-3)' }
  return (
    <div className="sidebar-status" style={{ margin: '4px 10px 8px', padding: '8px 12px', border: '1px solid var(--hairline)', borderRadius: 8, background: 'var(--bg-deep)' }}>
      <div style={{ fontSize: 10.5, color: 'var(--text-3)', letterSpacing: '.5px', marginBottom: 5 }}>系统状态</div>
      {rows.map((r) => (
        <div key={r.label} title={r.label+' · '+r.val} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, color: 'var(--text-2)', padding: '2px 0' }}>
          <span
            aria-hidden
            className={r.state === 'up' ? 'status-pulse' : undefined}
            style={{ width: 6, height: 6, borderRadius: 3, flex: 'none', background: color[r.state] }}
          />
          <span className="status-full">{r.label}</span>
          <span className="status-short">{r.label.split(' ')[0]}</span>
          <span className="status-full" style={{ marginLeft: 'auto', color: 'var(--text-3)', fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 108 }}>{r.val}</span>
        </div>
      ))}
    </div>
  )
}

export default function AppLayout() {
  const navigate = useNavigate()
  const location = useLocation()
  const screens = Grid.useBreakpoint()
  const [collapsed, setCollapsed] = useState<boolean>()
  const [mobileNav, setMobileNav] = useState(false)
  const [editingUser, setEditingUser] = useState<string | null>(null)
  const username = useAuthStore((s) => s.username)
  const displayName = useAuthStore((s) => s.displayName)
  const roles = useAuthStore((s) => s.roles)
  const clear = useAuthStore((s) => s.clear)

  // 响应式（PHASE-004 §2.5）：<768 侧栏收进抽屉；<1200 自动折叠为图标栏
  const hideSider = screens.md === false
  const autoCollapse = screens.xl === false
  const effectiveCollapsed = collapsed ?? autoCollapse

  const sid = location.pathname.match(/^\/sessions\/(?!new$)([^/]+)/)?.[1]
  const MENU_ITEMS = menuGroupsFor(roles, sid)
  const selectedKey = menuKey(location.pathname, location.search)
  const queryClient = useQueryClient()
  const main = useRef<HTMLDivElement>(null)
  useEffect(() => { main.current?.scrollTo?.(0, 0) }, [location.pathname, selectedKey])
  function go(key: string) {
    const currentSession = sid && key.startsWith('/sessions/' + sid + '/')
    const intoKb = key.startsWith('/kb?')
    if (key === location.pathname + location.search) return
    const state = key === '/sessions/new' ? { from: location.pathname + location.search }
      : intoKb && sid ? { ...location.state, sessionBack: location.pathname + location.search }
      : currentSession || (intoKb && location.pathname === '/kb') ? location.state : null
    navigate(sessionTarget(key, location.pathname, location.search), { state })
  }

  // 收缩态把分组平铺为纯图标（分组标题在窄栏里会以文字夹在图标间，观感差），
  // 组间插分隔线保留层级；antd 收缩态对平铺项自动出悬浮提示。
  const siderMenuItems = effectiveCollapsed
    ? MENU_ITEMS.flatMap((g, gi) => {
        const kids = ('children' in g ? g.children.map((m) => ({ ...m })) : [])
        return gi === MENU_ITEMS.length - 1 ? kids : [...kids, { type: 'divider' as const, key: `${g.key}-div` }]
      })
    : MENU_ITEMS

  return (
    <Layout style={{ height: '100vh', overflow: 'hidden' }}>
      {!hideSider && (
        <Sider
          theme="dark"
          width={216}
          collapsedWidth={72}
          collapsed={effectiveCollapsed}
          trigger={null}
          className="app-sider"
          style={{ borderRight: '1px solid var(--hairline)', background: 'var(--panel-grad)' }}
        >
          <Brand collapsed={effectiveCollapsed} />
          <Menu
            mode="inline"
            style={{ borderInlineEnd: 'none', paddingTop: 8, flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden' }}
            selectedKeys={[selectedKey]}
            items={siderMenuItems}
            onClick={({ key }) => {
              // 草稿守卫（新会话页注册）：返回 false 表示确认框待处理，取消本次跳转
              if (!checkNavGuard(key)) return
              go(key)
            }}
          />
          {/* 系统状态盒（UI-3）：仅展开态显示；收缩态以顶栏 LLM 胶囊兜底 */}
          {!sid && !effectiveCollapsed && <SysStatusBox />}
          {/* 窄屏默认收起，始终允许恢复文字导航。 */}
            <div style={{ borderTop: '1px solid var(--hairline)', padding: '6px 8px 8px' }}>
              <Tooltip title={effectiveCollapsed ? '展开侧栏' : undefined}>
                <Button
                  type="text" block
                  aria-label={effectiveCollapsed ? '展开侧栏' : '收起侧栏'}
                  icon={effectiveCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                  onClick={() => setCollapsed(!effectiveCollapsed)}
                >
                  {!effectiveCollapsed && '收起侧栏'}
                </Button>
              </Tooltip>
            </div>
        </Sider>
      )}
      <Drawer
        placement="left"
        width={264}
        open={mobileNav}
        onClose={() => setMobileNav(false)}
        title={<Brand />}
        styles={{ body: { padding: '8px 0' }, header: { padding: 0, border: 'none' } }}
      >
        <Menu
          mode="inline"
          style={{ borderInlineEnd: 'none' }}
          selectedKeys={[selectedKey]}
          items={MENU_ITEMS}
          onClick={({ key }) => {
            if (!checkNavGuard(key)) return
            go(key)
            setMobileNav(false)
          }}
        />
      </Drawer>
      <Layout ref={main} style={{ overflowY: 'auto' }}>
        <Header
          style={{
            background: 'rgba(255, 255, 255, .92)', backdropFilter: 'blur(10px)', borderBottom: '1px solid var(--border)',
            padding: screens.md ? '0 24px' : '0 12px',
            display: 'flex', alignItems: 'center', gap: 12, lineHeight: '52px',
            position: 'sticky', top: 0, zIndex: 20,
          }}
        >
          {hideSider && (
            <>
              <Button type="text" icon={<MenuOutlined />} onClick={() => setMobileNav(true)} aria-label="打开导航" />
              <SonarMark size={22} />
            </>
          )}
          <span className="workspace-title">
            {screens.md && <span>{MENU_ITEMS.find(g => g.children.some(m => m.key === selectedKey))?.label}　/　</span>}
            {MENU_ITEMS.flatMap(g => g.children).find(m => m.key === selectedKey)?.label}
          </span>
          <span style={{ flex: 1 }} />
          {screens.md && <LlmStatusPill />}
          <NotificationBell />
          <Dropdown trigger={['click']} placement="bottomRight"
            menu={{
              items: [
                {
                  key: 'preferences',
                  icon: <SettingOutlined />,
                  label: '个人偏好',
                  onClick: () => setEditingUser(username),
                },
                { type: 'divider' },
                {
                  key: 'logout',
                  icon: <LogoutOutlined />,
                  label: '退出登录',
                  onClick: () => {
                    queryClient.clear()
                    useNotifyStore.getState().clearAll()
                    clear()
                    navigate('/login')
                  },
                },
              ],
            }}
          >
            <Button type="text" aria-label="账号菜单" style={{ paddingInline: 4, height: 36 }}>
              <Avatar
                size={26} icon={<UserOutlined />}
                style={{ background: 'var(--grad-primary)', color: '#ffffff' }}
              />
              <span style={{ fontSize: 13 }}>{displayName || username}</span>
              <Space size={2}>
                {roles.slice(0, 2).map((r) => (
                  <Tag key={r} style={{ fontSize: 11, lineHeight: '16px', marginInlineEnd: 0 }}>
                    {ROLE_LABEL[r] ?? r}
                  </Tag>
                ))}
              </Space>
            </Button>
          </Dropdown>
        </Header>
        <Content style={{ padding: screens.md ? '20px 24px 48px' : '12px 12px 32px' }}>
          <div style={{ maxWidth: 1320, margin: '0 auto' }}>
            <PersonalPreferences key={username} open={!!username && editingUser === username}
              onClose={() => setEditingUser(null)}>
              <Outlet />
            </PersonalPreferences>
          </div>
        </Content>
      </Layout>
    </Layout>
  )
}
