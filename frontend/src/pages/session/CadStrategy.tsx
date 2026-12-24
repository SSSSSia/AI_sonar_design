import { Alert, Button, Card, Select, Space, Tag, Typography } from 'antd'
import { useLocation, useNavigate } from 'react-router-dom'
import { errText } from '../../api/client'

interface Template {
  ref_id: string
  kind: 'recipe' | 'script'
  catalog_version: string
  sha256: string
  title?: string
  description?: string
  compatible?: boolean
  file: string
  grade?: string
}
export type Choice = { mode: 'none' | 'auto' } | ({ mode: 'manual' } & Template)
export type Preview = {
  options: Template[]
  plan?: Choice
  match?: Template
  source: string
  reason?: string
  error?: string
  required?: { id: string; name: string; unit: string }[]
  bound?: Record<string, unknown>
  missing?: string[]
}

export function CadStrategy({ data, error, busy, editable, save, refresh }: {
  data?: Preview; error: unknown; busy: boolean; editable: boolean; save: (v: Choice) => void; refresh: () => void
}) {
  const nav = useNavigate()
  const loc = useLocation()
  const hit = data?.match
  const mode = data?.plan?.mode || 'auto'
  const option = data?.options.find(o => o.ref_id === hit?.ref_id && o.sha256 === hit?.sha256 && o.catalog_version === hit.catalog_version)
  const key = (o: Template) => JSON.stringify([o.ref_id,o.kind,o.catalog_version,o.sha256])
  const allowed = (o: Template) => o.kind === 'script' || !!o.compatible
  const required = data?.required ?? []
  const readyCount = required.filter(r => data?.bound?.[r.id] != null).length
  const readableTitle = (o: Template) => o.title && o.title !== o.ref_id && o.title !== o.file
    ? o.title : o.file?.split(/[\\/]/).pop()?.replace(/\.[^.]+$/, '') || (o.kind === 'recipe' ? '参数化模板' : '参考脚本')
  const grade = hit?.grade === 'manual' ? '已锁定版本' : hit?.grade === 'exact_type' ? '设备类型匹配' : hit?.grade === 'type_matched' ? '方案标题匹配' : '关键词匹配'
  return <Card size="small" title="CAD 建模策略" extra={<Button type="link" size="small" onClick={() =>
    nav('/kb?tab=references' + (hit && data?.source === 'db' ? '&ref=' + encodeURIComponent(hit.ref_id) : ''),
      { state: { ...loc.state, sessionBack: loc.pathname + loc.search } })}>查看模板库 →</Button>}>
    {error ? <Alert type="error" message={'预检失败，暂不能批准。' + errText(error)}
      action={<Button onClick={refresh}>重试</Button>} /> : !data ? '正在检查模板…' :
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <Space wrap>
          <Select style={{ width: 'min(330px, 63vw)' }} aria-label="选择建模策略" disabled={!editable || busy}
            value={mode === 'manual' ? hit ? key(hit) : '原模板不可用' : mode}
            options={[
              { value: 'auto', label: '自动匹配可用模板' },
              ...data.options.map(o => ({ value: key(o), label: (o.kind === 'recipe' ? '固定结构 · ' : '脚本参考 · ') + readableTitle(o)
                + (!allowed(o) ? '（类型不符）' : ''), disabled: !allowed(o) })),
              { value: 'none', label: '不使用模板，直接生成' },
            ]}
            onChange={id => {
              const item = data.options.find(o => key(o) === id)
              if (item) save({ ...item, mode: 'manual' })
              else if (id === 'none' || id === 'auto') save({ mode: id })
            }} />
          <Typography.Text type="secondary">{data.source === 'db' ? '模板库' : '本地目录'} · 共 {data.options.length} 个模板，可选 {data.options.filter(allowed).length} 个</Typography.Text>
        </Space>
        {data.error ? <Alert type="error" message={data.error} /> : hit ? <>
          <div><Tag color={hit.kind === 'recipe' ? 'cyan' : 'blue'}>{grade}</Tag>
            <b>{readableTitle(option ?? hit)}</b></div>
          <div>{hit.kind === 'recipe'
            ? '使用方案中的尺寸建模，保留模板结构。执行失败时会停止，便于核对。'
            : '以脚本为参考重新生成模型，最终结构可能与范例不同。'}
            {mode === 'auto' && ' 建模时会重新匹配。要固定当前版本，请在上方选择该模板。'}</div>
          {required.length > 0 && <details open={readyCount < required.length}>
            <summary style={{cursor:'pointer'}}><b>已匹配 {readyCount} / {required.length} 项必需参数</b> · 查看尺寸和单位</summary>
            <div style={{marginTop:8}}>{required.map(r =>
              <Tag style={{marginBottom:6, whiteSpace:'normal'}} key={r.id} color={data.bound?.[r.id] != null ? 'green' : 'orange'}>
                {r.name || r.id} · {String(data.bound?.[r.id] ?? '待核对')}{data.bound?.[r.id] != null ? ' ' + (r.unit || '') : ''}
              </Tag>)}</div>
          </details>}
          {!!data.missing?.length && <Alert type="warning" message="部分模板参数待核对，暂不能批准" description={data.missing.join('、') + '。请修订需求或更换建模策略。'} />}
          <details style={{color:'var(--text-2)',fontSize:12,overflowWrap:'anywhere'}}>
            <summary style={{cursor:'pointer'}}>模板来源与版本详情</summary>
            <div>模板标识　{hit.ref_id}</div>
            <div>文件　{hit.file}</div>
            <div>版本　{hit.catalog_version}</div>
            <div>SHA-256　{hit.sha256}</div>
            {option?.description && <div>原始说明　{option.description}</div>}
          </details>
        </> : <Alert type={mode === 'none' ? 'info' : 'warning'} message={mode === 'none' ? '已选择不使用模板，代码由模型生成。'
          : data.reason === 'db_unavailable' || data.reason === 'read_failed' ? '模板读取失败，请刷新或明确选择不使用模板。' : '没有匹配模板，批准后由模型直接生成代码。'} />}
      </Space>}
  </Card>
}
