import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useAuthStore } from '../../stores/authStore'
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Card, Input, Modal, Popconfirm, Space, Tabs, Tag, Tooltip, Typography } from 'antd'
import { DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons'
import { deleteBase, listBases, type KbBase } from '../../api/kb'
import { errText } from '../../api/client'
import { DocumentsTab, ExtractionsTab, NewBaseWizard } from './DocumentsTab'
import { ReferencesTab } from './ReferencesTab'
import { RegistryTab } from './RegistryTab'
import { ProvidersTab } from './ProvidersTab'
import { GraphTab } from './GraphTab'
import { SearchTab } from './SearchTab'
import MetadataTab from './MetadataTab'

/**
 * 知识库管理（PHASE-006 多库重构）：左侧库列表（含「文档池」）+ 右侧库内管线。
 * 顶层页面统一由侧栏切换，知识库内部保留文档与抽取确认。
 */

function BaseListPane({ bases, activeKey, onPick, loading, onCreate }: {
  bases: KbBase[]
  activeKey: string
  onPick: (key: string) => void
  loading: boolean
  onCreate: () => void
}) {
  const admin = useAuthStore(s => s.roles.includes('admin'))
  return (
    <Card
      title="知识库"
      size="small"
      styles={{ body: { padding: 4 } }}
      extra={admin &&
        <Button type="link" size="small" icon={<PlusOutlined />} style={{ padding: 0 }} onClick={onCreate}>
          新建
        </Button>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        <div
          onClick={() => onPick('pool')}
          style={{
            padding: '8px 10px', borderRadius: 6, cursor: 'pointer', fontSize: 13,
            background: activeKey === 'pool' ? 'var(--accent-bg)' : 'transparent',
          }}
        >
          <div style={{ fontWeight: activeKey === 'pool' ? 600 : 400 }}>文档池</div>
          <div style={{ fontSize: 11, color: 'var(--text-3)' }}>全部文档与未归库</div>
        </div>
        {loading && <div style={{ padding: 10, fontSize: 12, color: 'var(--text-3)' }}>加载中…</div>}
        {bases.map((b) => (
          <div
            key={b.id}
            onClick={() => onPick(b.id)}
            style={{
              padding: '8px 10px', borderRadius: 6, cursor: 'pointer',
              background: activeKey === b.id ? 'var(--accent-bg)' : 'transparent',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: 13, fontWeight: activeKey === b.id ? 600 : 400, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {b.name}
              </span>
              {b.is_default && <Tag style={{ fontSize: 10, lineHeight: '14px', marginInlineEnd: 0 }}>默认</Tag>}
            </div>
            <div style={{ fontSize: 11, color: 'var(--text-3)' }}>
              {b.documents ?? 0} 份文档 · {(b.indexed ?? 0) === (b.documents ?? 0) && (b.documents ?? 0) > 0 ? '全部入索引' : `已入索引 ${b.indexed ?? 0}`}
            </div>
          </div>
        ))}
      </div>
    </Card>
  )
}

function BaseDetail({ base, onEdit, onDelete }: { onDelete: (id: string) => void; base: KbBase | null; onEdit: (b: KbBase) => void }) {
  const admin = useAuthStore(s => s.roles.includes('admin'))
  const navigate = useNavigate()
  const location = useLocation()
  if (!base) {
    return (
      <Card size="small">
        <div style={{ padding: 40, textAlign: 'center', color: 'var(--text-3)', fontSize: 13 }}>
          未归库文档不参与检索——左侧选择知识库查看其内容，或把文档归入知识库以恢复检索。
        </div>
      </Card>
    )
  }
  return (
    <Card
      size="small"
      title={
        <Space size={8}>
          <span style={{ fontSize: 14.5 }}>{base.name}</span>
          {base.is_default && <Tag color="blue" style={{ marginInlineEnd: 0 }}>默认库</Tag>}
        </Space>
      }
      extra={
        <Space wrap>
          <Button size="small" onClick={() => navigate('/kb?tab=search&base=' + encodeURIComponent(base.id), { state: location.state })}>检索本库</Button>
          {admin && <><Button size="small" icon={<EditOutlined />} onClick={() => onEdit(base)}>重命名</Button>
          <Tooltip title={base.is_default ? '默认库不可删除（系统保底库）' : '删除后文档转未归库（内容保留，不参与检索）'}>
          <Popconfirm
            title={`删除知识库「${base.name}」？`}
            description={(base.documents ?? 0) > 0
              ? `将解除 ${base.documents} 份文档的本库归属，文档与索引保留；无其他归属的文档转入未归库，可随时重新归库。`
              : '该库暂无文档。'}
            disabled={base.is_default}
            onConfirm={() => onDelete(base.id)}
            okText="删除"
            okButtonProps={{ danger: true }}
          >
            <Button size="small" danger disabled={base.is_default} icon={<DeleteOutlined />}>删除</Button>
            </Popconfirm>
          </Tooltip></>}
        </Space>
      }
    >
      {base.description && (
        <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 12 }}>
          {base.description}
        </Typography.Paragraph>
      )}
      <Tabs
        size="small"
        items={[
          { key: 'docs', label: '文档', children: <DocumentsTab baseId={base.id} /> },
          ...(admin ? [{ key: 'ext', label: '抽取确认', children: <ExtractionsTab baseId={base.id} /> }] : []),
        ]}
      />
    </Card>
  )
}

function PoolDetail() {
  return (
    <Card size="small" title="文档池">
      <div style={{ marginBottom: 8 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          上传文档先进文档池（未归库不参与检索），再归入知识库；也可在库视图内直接上传。
        </Typography.Text>
      </div>
      <DocumentsTab pool />
    </Card>
  )
}

export default function KnowledgePage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const admin = useAuthStore(s => s.roles.includes('admin'))
  const location = useLocation()
  const navigate = useNavigate()
  const activeKey = params.get('base') || 'pool'
  const setActiveKey = (base: string) => setParams({ tab: 'bases', base }, { state: location.state })
  const tab = params.get('tab') || 'bases'
  const origin = location.state?.sessionBack as string | undefined
  const [wizard, setWizard] = useState(false)
  const [editing, setEditing] = useState<KbBase | null>(null)
  const [editName, setEditName] = useState('')
  const [editDesc, setEditDesc] = useState('')

  const basesQuery = useQuery({ queryKey: ['kb-bases'], queryFn: listBases, enabled: tab === 'bases' })
  const bases: KbBase[] = basesQuery.data?.bases ?? []
  const activeBase = bases.find((b) => b.id === activeKey) ?? null

  async function doDelete(id: string) {
    try {
      const r = await deleteBase(id)
      message.success(`已删除「${r.name}」，${r.unassigned_docs} 份文档转为未归库（内容保留）`)
      if (activeKey === id) setActiveKey('pool')
      void queryClient.invalidateQueries({ queryKey: ['kb-bases'] })
      void queryClient.invalidateQueries({ queryKey: ['kb-docs'] })
    } catch (e) {
      message.error('删除失败：' + errText(e, 120))
    }
  }



  return (
    <div style={{ maxWidth: 1320, margin: '0 auto' }}>
      {origin && /^\/sessions\/[^/]+\//.test(origin) && <Button style={{ marginBottom: 8 }} onClick={() => navigate(origin, { state: { from: location.state?.from } })}>← 返回设计会话</Button>}
      {tab === 'graph' ? <GraphTab /> :
       tab === 'search' ? <SearchTab /> :
       tab === 'references' ? <ReferencesTab /> :
       admin && tab === 'registry' ? <RegistryTab /> :
       admin && tab === 'metadata' ? <MetadataTab /> :
       admin && tab === 'providers' ? <ProvidersTab /> :
       tab === 'bases' ? (
          <div className="sonar-split">
            <BaseListPane bases={bases} activeKey={activeKey} onPick={setActiveKey}
              loading={basesQuery.isLoading} onCreate={() => setWizard(true)} />
            {activeKey === 'pool' ? <PoolDetail /> : (
              <BaseDetail key={activeKey} onDelete={doDelete} base={activeBase}
                onEdit={(b) => { setEditing(b); setEditName(b.name); setEditDesc(b.description ?? '') }} />
            )}
          </div>
       ) : <Navigate replace to="/kb?tab=bases" state={location.state} />}
      <NewBaseWizard open={wizard} onClose={() => setWizard(false)} onCreated={(b) => setActiveKey(b.id)} />
      <Modal
        title="编辑知识库信息"
        open={!!editing}
        okText="保存"
        onOk={async () => {
          if (!editing) return
          if (!editName.trim()) {
            message.warning('名称不能为空')
            return
          }
          try {
            const { updateBase } = await import('../../api/kb')
            await updateBase(editing.id, { name: editName.trim(), description: editDesc.trim() || undefined })
            message.success('已保存')
            setEditing(null)
            void queryClient.invalidateQueries({ queryKey: ['kb-bases'] })
          } catch (e) {
            message.error(errText(e, 120))
          }
        }}
        onCancel={() => setEditing(null)}
        destroyOnHidden
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>名称</Typography.Text>
            <Input value={editName} onChange={(e) => setEditName(e.target.value)} maxLength={128} placeholder="知识库显示名" />
          </div>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>描述（一句话说明该库收存什么，可空）</Typography.Text>
            <Input.TextArea
              value={editDesc}
              onChange={(e) => setEditDesc(e.target.value)}
              maxLength={512}
              autoSize={{ minRows: 2, maxRows: 4 }}
              placeholder="如：拖曳阵总体设计资料（供人读；Agent 选库按需求内容逐库探测，与此描述无关）"
            />
          </div>
        </div>
      </Modal>
    </div>
  )
}
