import { createContext, useContext, useRef, useState } from 'react'
import type { ComponentProps, ReactNode } from 'react'
import { Alert, App, Button, Modal, Radio, Spin, Switch, Typography } from 'antd'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { defaults, loadPreferences, savePreferences, type Preferences } from '../api/preferences'
import { useAuthStore } from '../stores/authStore'

const PreferencesContext = createContext(defaults)
export const usePreferences = () => useContext(PreferencesContext)

// 手动开合优先于延迟返回的偏好。嵌套条目的点击不改变父级状态。
export function PreferredDetails({ setting, ...props }: ComponentProps<'details'> & {
  setting: 'expandEvidence' | 'expandTrace'
}) {
  const preference = usePreferences()[setting]
  const [manual, setManual] = useState<boolean>()
  return <details {...props} open={manual ?? preference} onClick={e => {
    const summary = (e.target as Element).closest('summary')
    if (summary && summary.parentElement === e.currentTarget && !e.defaultPrevented) {
      e.preventDefault()
      setManual(!e.currentTarget.open)
    }
  }} />
}

// 展示偏好按登录账号隔离，子页面共享一次读取。草稿只在弹窗打开期间存在。
export function PersonalPreferences({ children, open, onClose }: {
  children: ReactNode; open: boolean; onClose: () => void
}) {
  const username = useAuthStore(s => s.username)
  const query = useQuery({
    queryKey: ['preferences', username],
    queryFn: ({ signal }) => loadPreferences(signal),
    enabled: !!username, retry: false, staleTime: 30_000, gcTime: 0,
  })
  return <PreferencesContext.Provider value={query.data ?? defaults}>
    {children}
    {open && username && <PreferenceDialog key={username} username={username}
      data={query.data} failed={query.isError} loading={query.isFetching}
      reload={() => query.refetch()} onClose={onClose} />}
  </PreferencesContext.Provider>
}

function PreferenceDialog({ username, data, failed, loading, reload, onClose }: {
  username: string; data?: Preferences; failed: boolean; loading: boolean
  reload: () => Promise<{ isSuccess: boolean }>; onClose: () => void
}) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [draft, setDraft] = useState<Preferences>()
  const [error, setError] = useState<'conflict' | 'save'>()
  const [saving, setSaving] = useState(false)
  const inFlight = useRef(false)
  const next = draft ?? data
  const conflict = error === 'conflict' || !!(draft && data && draft.version !== data.version)
  const dirty = !!(draft && data && (draft.reportFormat !== data.reportFormat ||
    draft.expandEvidence !== data.expandEvidence || draft.expandTrace !== data.expandTrace))
  const locked = saving || loading || failed || conflict
  const sameUser = () => username === useAuthStore.getState().username

  async function refresh() {
    if ((await reload()).isSuccess && sameUser()) {
      setError(undefined)
      setDraft(undefined)
    }
  }

  async function save() {
    if (!next || !dirty || locked || inFlight.current || !sameUser()) return
    inFlight.current = true
    setSaving(true)
    try {
      const saved = await savePreferences(next)
      if (!sameUser()) return
      client.setQueryData(['preferences', username], saved)
      message.success('个人偏好已保存')
      onClose()
    } catch (e) {
      if (sameUser()) setError(e instanceof ApiError && e.code === 409 ? 'conflict' : 'save')
    } finally {
      inFlight.current = false
      setSaving(false)
    }
  }

  return <Modal open title="个人偏好" width={466} onCancel={onClose} onOk={save}
    okText="保存偏好" cancelText="取消" confirmLoading={saving}
    okButtonProps={{ disabled: !dirty || locked }} cancelButtonProps={{ disabled: saving }}
    closable={!saving} maskClosable={false} keyboard={!saving}>
    <Typography.Paragraph style={{ marginBottom: 10, color: 'var(--text-2)' }}>
      仅对当前账号 {username} 生效，跨项目和会话保留。只调整页面显示，不影响模型、计算或其他成员。
    </Typography.Paragraph>
    {loading && !next && <Spin size="small" />}
    {(failed || conflict) && <Alert type="warning" showIcon
      message={failed ? '暂时无法读取个人偏好' : '其他页面已更新偏好，请重新加载后再编辑。'}
      action={<Button size="small" loading={loading} onClick={refresh}>
        {draft ? '放弃修改并重新加载' : '重新加载'}
      </Button>} />}
    {error === 'save' && !conflict && !failed && <Alert type="error" showIcon
      message="保存未确认，修改已保留，请稍后重试。" />}
    {next && <>
      <PreferenceRow title="优先报告格式" description="优先显示相应下载按钮，两种格式都可手动下载。">
        <Radio.Group size="small" aria-label="优先报告格式" value={next.reportFormat} disabled={locked}
          onChange={e => setDraft({ ...next, reportFormat: e.target.value })}>
          <Radio.Button value="pdf">PDF</Radio.Button><Radio.Button value="docx">Word</Radio.Button>
        </Radio.Group>
      </PreferenceRow>
      <PreferenceRow title="默认展开文字依据" description="在方案与审阅页查看本次设计的工况和限制原句。">
        <Switch aria-label="默认展开文字依据" checked={next.expandEvidence} disabled={locked}
          onChange={expandEvidence => setDraft({ ...next, expandEvidence })} />
      </PreferenceRow>
      <PreferenceRow title="默认展开检索轨迹" description="在运行记录中查看检索问题及补查情况。">
        <Switch aria-label="默认展开检索轨迹" checked={next.expandTrace} disabled={locked}
          onChange={expandTrace => setDraft({ ...next, expandTrace })} />
      </PreferenceRow>
      <Button type="link" size="small" style={{ paddingInline: 0 }} disabled={locked}
        onClick={() => setDraft({ ...defaults, version: next.version })}>恢复默认值</Button>
    </>}
  </Modal>
}

function PreferenceRow({ title, description, children }: {
  title: string; description: string; children: ReactNode
}) {
  return <div style={{ display: 'flex', gap: 12, alignItems: 'center', justifyContent: 'space-between',
    borderTop: '1px solid var(--border)', paddingBlock: 15 }}>
    <div>
      <Typography.Text strong>{title}</Typography.Text>
      <div style={{ color: 'var(--text-2)', fontSize: 12 }}>{description}</div>
    </div>
    <div style={{ flexShrink: 0 }}>{children}</div>
  </div>
}
