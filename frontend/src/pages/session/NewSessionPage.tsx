import { MemoryPicker, useMemoryChoice } from './ProjectMemory'
import { useAuthStore } from '../../stores/authStore'
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { Alert, App, Button, Card, Form, Image, Input, Modal, Select, Typography, Upload } from 'antd'
import { UploadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { listProjects, createSession, fireEvent, uploadSessionAttachment, type AttachmentRef } from '../../api/sessions'
import { getEngineHealth, getLlmProvider } from '../../api/llm'
import { listBases } from '../../api/kb'
import { errText } from '../../api/client'
import type { Project } from '../../api/types'
import { PageHeader } from '../../components/PageHeader'
import { NewProjectModal } from '../../components/ProjectModals'
import { listOrigin, steps } from '../../lib/workspace'
import { checkNavGuard, setNavGuard } from '../../lib/navGuard'
import { clearDraft, isDraftMeaningful, loadDraft, saveDraft, type SessionDraft } from '../../lib/sessionDraft'

interface FormValues {
  projectId: string
  title: string
  requirement: string
  kbIds?: string[]
}

/**
 * 新建设计会话独立页（2026-09-24 用户反馈：侧边抽屉不够正式；替代原 NewSessionDrawer）。
 * 预选项目走 /sessions/new?project=<id>（项目卡片入口）。标题限 20 字（前后端同校验）。
 * 草稿：打字即存 localStorage（防刷新/误退），提交成功即清；站内跳转时二次确认
 * （保存并离开/放弃/取消，2026-09-24 用户要求）。浏览器前进/后退拦不住——兜底是草稿已落盘。
 */
export default function NewSessionPage() {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const [form] = Form.useForm<FormValues>()
  const requirement = Form.useWatch('requirement', form)
  const choice = useMemoryChoice(Form.useWatch('projectId', form))
  const [submitting, setSubmitting] = useState(false)
  const [projectModal, setProjectModal] = useState(false)
  const [restored, setRestored] = useState<SessionDraft | null>(null)
  const [confirmNav, setConfirmNav] = useState<string | null>(null)
  const [images, setImages] = useState<{ file: File; preview: string }[]>([])
  const presetProjectId = params.get('project') ?? undefined
  const scope = ':' + useAuthStore(s => s.username) + ':' + (presetProjectId || 'general')
  const from: unknown = useLocation().state?.from
  const fallback = presetProjectId ? '/sessions?project=' + encodeURIComponent(presetProjectId) : '/sessions'
  const detail = typeof from === 'string' && from.match(/^\/sessions\/(?!new\/)[\w-]+\/([a-z]+)(?:\?.*)?$/)
  const back = typeof from === 'string' && (
    listOrigin({ from }) === from || (detail && steps.some(([key]) => key === detail[1]))
  ) ? from : fallback
  function example() {
    const load = () => {
      form.setFieldsValue({
        title: '侧扫声呐拖鱼概念设计',
        requirement: '请设计一款侧扫声呐拖鱼，按以下样例尺寸建立三维外形，全部以 mm 为单位。主体半径 100，主体耐压段长度 1200，首锥长度 150，首端小端半径 10，尾锥长度 100，尾端小端半径 15。翼弦长 400，单侧翼展 150，翼厚 10。拖曳环外半径 40、内半径 25、宽度 15、嵌入段长 20。请标明设计参数的来源和需要核查的条件。',
      })
      saveDraft(form.getFieldsValue(), scope)
    }
    if (form.getFieldValue('requirement') || form.getFieldValue('title')) {
      modal.confirm({ title: '用示例替换当前标题和需求？', onOk: load })
    } else load()
  }

  const projectsQuery = useQuery({
    queryKey: ['projects'],
    queryFn: () => listProjects({ page: 1, size: 100 }),
  })
  const projects: Project[] = projectsQuery.data?.records ?? []

  const basesQuery = useQuery({
    queryKey: ['kb-bases'],
    queryFn: listBases,
  })
  const bases = basesQuery.data?.bases ?? []

  useEffect(() => {
    form.resetFields()
    const d = loadDraft(scope)
    if (d) {
      form.setFieldsValue({ projectId: d.projectId, title: d.title, kbIds: d.kbIds, requirement: d.requirement })
      if (isDraftMeaningful(d)) setRestored(d)
    }
    // 显式入口的项目预选优先于草稿里的项目
    if (presetProjectId) {
      form.setFieldValue('projectId', presetProjectId)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [presetProjectId, scope])

  // 站内跳转守卫：表单有实质内容时弹确认，取消本次跳转
  useEffect(() => {
    setNavGuard((target) => {
      const v = form.getFieldsValue()
      if (!isDraftMeaningful({ projectId: v.projectId, title: v.title, kbIds: v.kbIds, requirement: v.requirement })) return true
      setConfirmNav(target)
      return false
    })
    return () => setNavGuard(null)
  }, [form])

  function tryLeave(target: string) {
    if (checkNavGuard(target)) navigate(target)
  }

  function leaveWith(mode: 'save' | 'discard') {
    if (mode === 'save') {
      const v = form.getFieldsValue()
      saveDraft({ projectId: v.projectId, title: v.title, kbIds: v.kbIds, requirement: v.requirement }, scope)
    } else {
      clearDraft(scope)
    }
    setConfirmNav(null)
    setNavGuard(null)
    navigate(confirmNav ?? '/')
  }

  function addImage(file: File) {
    if (images.length >= 3) {
      message.warning('参考图片最多 3 张')
      return
    }
    setImages((prev) => [...prev, { file, preview: URL.createObjectURL(file) }])
  }

  function removeImage(idx: number) {
    setImages((prev) => {
      URL.revokeObjectURL(prev[idx].preview)
      return prev.filter((_, i) => i !== idx)
    })
  }

  const ready = useQuery({
    queryKey: ['new-design-ready'], retry: false, refetchInterval: 30000,
    queryFn: async () => {
      const [engine, model] = await Promise.all([getEngineHealth(), getLlmProvider()])
      if (engine.broker !== 'ok' || engine.status !== 'ok') throw new Error('任务队列或执行服务异常')
      if (!model?.name || model.enabled === false) throw new Error('请先配置可用的模型供应商')
      return model.name
    },
  })
  async function submit(values: FormValues) {
    if (!ready.isSuccess || submitting || choice.blocked) return
    if (choice.ids.length && choice.projectId !== values.projectId) {
      message.warning('所属项目已变化，请重新核对记忆选择。')
      return
    }
    setSubmitting(true)
    try {
      const kbIds = values.kbIds?.length ? values.kbIds : undefined
      // T18.5：附图先逐张上传拿 IR 引用（失败如实提示并中止——不建会话），再随创建请求进 IR0 快照
      const attachments: AttachmentRef[] = []
      for (const img of images) {
        try {
          attachments.push(await uploadSessionAttachment(img.file))
        } catch (e) {
          message.error(`参考图片上传失败：${errText(e)}`)
          return
        }
      }
      const session = await createSession({
        ...values, kbIds, attachments: attachments.length ? attachments : undefined,
        ...(choice.ids.length ? { memoryIds: choice.ids } : {}),
      })
      try {
        await fireEvent(session.id, 'START')
        message.success('已启动需求解析')
      } catch (error) {
        message.warning('会话已保存，请在总览确认启动状态。' + errText(error))
      }
      clearDraft(scope)
      setImages([])
      void queryClient.invalidateQueries({ queryKey: ['sessions'] })
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
      setNavGuard(null)
      navigate(`/sessions/${session.id}/overview`, { replace: true, state: { from: back } })
    } catch (e) {
      message.error(errText(e))
      if (choice.ids.length) void choice.query.refetch()
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div style={{ maxWidth: 860, margin: '0 auto' }}>
      <PageHeader title="新建设计会话" backTo={back} onBack={() => tryLeave(back)} />
      {ready.isError && <Alert showIcon type="warning" style={{marginBottom:12}}
        message="可继续编辑草稿，服务恢复后再提交" description={errText(ready.error)}
        action={<Button onClick={() => void ready.refetch()}>重新检查</Button>} />}
      {restored && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message={`已恢复上次未提交的草稿（保存于 ${dayjs(restored.savedAt).format('HH:mm')}）`}
          action={
            <Button size="small" danger onClick={() => { clearDraft(scope); form.resetFields(); setRestored(null) }}>
              清除
            </Button>
          }
        />
      )}
      <Card>
        <Typography.Paragraph type="secondary" style={{ fontSize: 13, marginTop: 0 }}>
          提交后系统会保存原始需求并生成参数方案。你可以先核对尺寸、选择建模方式，再开始三维建模。
        </Typography.Paragraph>
        <Form<FormValues>
          disabled={submitting}
          form={form}
          layout="vertical"
          onFinish={submit}
          onValuesChange={(_, allValues) => saveDraft(allValues, scope)}
        >
          <Form.Item name="projectId" label="所属项目" rules={[{ required: true, message: '请选择项目' }]}>
            <Select
              placeholder="选择项目"
              options={projects.map((p) => ({ value: p.id, label: `${p.name}（${p.code ?? p.id.slice(0, 6)}）` }))}
              notFoundContent={projectsQuery.isLoading ? '项目加载中…' : '暂无项目——点击下方「＋ 新建项目」创建'}
              dropdownRender={(menu) => (
                <>
                  {menu}
                  <Button type="link" size="small" style={{ width: '100%' }} onClick={() => setProjectModal(true)}>
                    ＋ 新建项目
                  </Button>
                </>
              )}
            />
          </Form.Item>
          <Form.Item name="title" label="会话标题" rules={[{ required: true, whitespace: true, message: '请输入标题' }]}
            extra="不超过 20 字，用于会话列表与总览展示">
            <Input placeholder="如：某型拖曳线列阵声呐方案设计" maxLength={20} showCount />
          </Form.Item>
          <div style={{ display:'flex',alignItems:'center',justifyContent:'space-between',gap:8,marginBottom:6 }}>
            <label htmlFor="requirement"><span style={{color:'var(--err)'}}>* </span>设计需求</label>
            <Button type="link" size="small" onClick={example}>填入拖鱼示例</Button>
          </div>
          <Form.Item
            name="requirement"
            rules={[{ required: true, whitespace: true, message: '请输入设计需求' }]}
            extra="请写明设备类型、尺寸、单位和工况，生成后可审阅并选择 CAD 模板。"
          >
            <Input.TextArea aria-label="设计需求" autoSize={{minRows:5,maxRows:12}} placeholder={'设计一套拖曳线列阵声呐，主要要求如下：\n1. 工作深度…'} />
          </Form.Item>
          <MemoryPicker requirement={requirement} key={choice.scope} choice={choice} disabled={submitting} />
          <Form.Item
            name="kbIds"
            label="知识库（可多选）"
            extra={bases.length === 0 ? undefined : '可指定所需的资料库，或在需求总览查看系统自动选库的依据。'}
          >
            <Select
              mode="multiple"
              allowClear
              maxTagCount="responsive"
              placeholder="自动选择相关知识库"
              loading={basesQuery.isLoading}
              options={bases.map((b) => ({ value: b.id, label: b.is_default ? `${b.name}（默认）` : b.name }))}
            />
          </Form.Item>
          <Form.Item label="参考图片（可选，≤3 张）" extra="系统将参考图片解析需求。提交后图片与原始需求一同存档，无法单独撤回。">
            <div>
              <Upload.Dragger
                accept="image/*"
                multiple
                showUploadList={false}
                beforeUpload={(file) => { addImage(file); return false }}
                style={{ background: 'var(--bg-deep)' }}
              >
                <Button icon={<UploadOutlined />}>选择图片</Button>
                <Typography.Text type="secondary" style={{ marginLeft: 8, fontSize: 12 }}>
                  支持拖拽，单张 ≤5MB
                </Typography.Text>
              </Upload.Dragger>
              {images.length > 0 && (
                <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
                  {images.map((img, idx) => (
                    <div key={idx} style={{ position: 'relative' }}>
                      <Image src={img.preview} width={72} height={72} style={{ objectFit: 'cover', borderRadius: 6 }} />
                      <Button
                        size="small" danger
                        onClick={() => removeImage(idx)}
                        style={{ position: 'absolute', top: 0, right: 0, width: 18, height: 18, padding: 0, minWidth: 0, fontSize: 11, lineHeight: '16px' }}
                      >
                        ×
                      </Button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </Form.Item>

          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Button style={{ marginRight: 8 }} onClick={() => tryLeave(back)}>取消</Button>
            <Button type="primary" htmlType="submit" disabled={!ready.isSuccess || choice.blocked} loading={submitting}>提交并启动分析</Button>
          </div>
        </Form>
      </Card>
      <NewProjectModal
        open={projectModal}
        onClose={() => setProjectModal(false)}
        onCreated={(p) => form.setFieldValue('projectId', p.id)}
      />
      <Modal
        open={!!confirmNav}
        title="草稿尚未提交"
        onCancel={() => setConfirmNav(null)}
        footer={[
          <Button key="discard" onClick={() => leaveWith('discard')}>放弃草稿</Button>,
          <Button key="cancel" onClick={() => setConfirmNav(null)}>取消</Button>,
          <Button key="save" type="primary" onClick={() => leaveWith('save')}>保存草稿并离开</Button>,
        ]}
      >
        是否保存当前草稿？保存后下次进入本页可继续填写；放弃则清空。
      </Modal>
    </div>
  )
}
