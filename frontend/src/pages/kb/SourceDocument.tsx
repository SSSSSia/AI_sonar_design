import { useState } from 'react'
import { Alert, Button, Drawer, Empty, Input, Spin, Tag } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { getSourceDocument } from '../../api/kb'
import { errText } from '../../api/client'

/** 只展示实际解析原文。图节点有时仅能定位文档，不推测具体页段。 */
export function SourceDocument({ id, location, onClose }: {
  id: string; location?: string; onClose: () => void
}) {
  const [filter, setFilter] = useState('')
  const [limit, setLimit] = useState(30)
  const [all, setAll] = useState(!location)
  const doc = useQuery({ queryKey: ['kb-source', id], queryFn: () => getSourceDocument(id), retry: false })
  const units = doc.data?.document.parsed_units ?? []
  const rows = units.filter(u => (all || u.location === location) &&
    (!filter.trim() || u.text.toLowerCase().includes(filter.trim().toLowerCase())))
  return (
    <Drawer open width={580} title={doc.data?.document.filename || '查看来源文档'} onClose={onClose}>
      <Spin spinning={doc.isLoading}>
        {doc.isError ? <Alert type="warning" message="来源文档无法打开" description={errText(doc.error)} /> : doc.data && (
          <>
            <div style={{ display:'flex', gap: 10, marginBottom: 16 }}>
              <Input.Search placeholder="查找原文" allowClear onSearch={setFilter} onChange={e => setFilter(e.target.value)} />
              {location && <Button onClick={() => setAll(!all)}>{all ? '定位引用' : '全文'}</Button>}
            </div>
            {!rows.length && <Empty description={all ? '未找到匹配的原文' : '引用页段未精确匹配，可在全文中查找'} />}
            {rows.slice(0,limit).map((u,i) => <section key={i} style={{ marginBottom: 20 }}>
              <Tag color={u.location===location?'cyan':undefined}>{u.location || '未标注位置'}</Tag>
              <p style={{ whiteSpace:'pre-wrap', lineHeight:1.8, overflowWrap:'anywhere' }}>{u.text}</p>
            </section>)}
            {rows.length>limit && <Button block onClick={() => setLimit(limit+30)}>继续阅读</Button>}
          </>
        )}
      </Spin>
    </Drawer>
  )
}
