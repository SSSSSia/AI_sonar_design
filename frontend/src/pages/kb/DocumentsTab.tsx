import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, App, Badge, Button, Card, Modal, Popconfirm, Select, Space, Table, Tag, Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { UploadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import {
  deleteDocument, getBuildTask, listBases, listDocuments, startBuild, startExtract,
  removeBaseDocs, addBaseDocs, chunkDocument, getTask, listCleanupJobs, retryCleanup,
  type KbBase, type KbDocument,
} from '../../api/kb'
import { errText } from '../../api/client'
import { useAuthStore } from '../../stores/authStore'
import { SourceDocument } from './SourceDocument'
import { QueryEmpty } from '../../components/QueryEmpty'

const STATUS_META: Record<string, { color: string; text: string }> = {
  parsed: { color: 'default', text: '已解析' },
  chunked: { color: 'processing', text: '已分块' },
  extracting: { color: 'processing', text: '抽取中' },
  extracted: { color: 'processing', text: '已抽取' },
  indexed: { color: 'success', text: '已入索引' },
  failed: { color: 'error', text: '失败' },
}

const cleanupLabels = { minio: '原件', vectors: '向量索引', graph: '图谱引用' }

/** 文档行「所属库」标签（多归属 Tag 列表；PHASE-006 多对多）。 */
export function BaseTags({ doc, bases }: { doc: KbDocument; bases?: KbBase[] }) {
  const tags = doc.bases ?? []
  if (tags.length === 0) return <Tag>未归库</Tag>
  return (
    <>
      {tags.map((t) => (
        <Tag key={t.base_id} color={bases?.find((b) => b.id === t.base_id)?.is_default ? 'blue' : undefined}>
          {t.base_name}
        </Tag>
      ))}
    </>
  )
}

type DocumentAction = {
  title: string
  okText: string
  files: string[]
  description: string
  warning?: string
  destructive?: boolean
  documents?: KbDocument[]
  execute: () => Promise<void>
}

/** 管理页文档表（PHASE-006）：baseId 传库 id=库内视图（可移出）；'pool'=文档池全量；undefined=旧全局视图。 */
export function DocumentsTab({ baseId, pool }: { baseId?: string; pool?: boolean }) {
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const admin = useAuthStore(s => s.roles.includes('admin'))
  const [unassigned, setUnassigned] = useState(false)
  const [showDoc, setShowDoc] = useState('')
  const [assign, setAssign] = useState<KbDocument | null>(null)
  const [target,setTarget] = useState<string>()
  const [extractId, setExtractId] = useState('')
  const [busy,setBusy] = useState(false)
  const submitting = useRef(false)
  const [confirmation, setConfirmation] = useState<DocumentAction | null>(null)
  const [buildTaskId, setBuildTaskId] = useState<string | null>(null)
  const [retrying, setRetrying] = useState('')
  const cleanupQuery = useQuery({
    queryKey: ['kb-cleanup'], queryFn: listCleanupJobs, enabled: admin && !!pool,
  })

  const docsQuery = useQuery({
    queryKey: ['kb-docs', baseId ?? (unassigned ? 'unassigned' : 'all')],
    queryFn: () => listDocuments(baseId ? { baseId } : unassigned ? { unassigned: true } : undefined),
    refetchInterval: 10_000,
  })
  const docs: KbDocument[] = docsQuery.data?.documents ?? []
  const basesQuery = useQuery({ queryKey: ['kb-bases'], queryFn: listBases })
  const bases: KbBase[] = basesQuery.data?.bases ?? []

  function refresh() {
    for (const key of ['kb-docs','kb-bases','kb-graph','kb-status','kb-ex','kb-cleanup']) {
      void queryClient.invalidateQueries({queryKey:[key]})
    }
    void queryClient.invalidateQueries({queryKey:['kb-search'],refetchType:'none'})
  }
  const buildQuery = useQuery({
    queryKey: ['kb-build', buildTaskId], queryFn: () => getBuildTask(buildTaskId!),
    enabled: !!buildTaskId, refetchInterval: 3000,
  })
  const extractQuery = useQuery({
    queryKey: ['kb-extract-task', extractId], queryFn: () => getTask(extractId),
    enabled: !!extractId, refetchInterval: 3000,
  })
  useEffect(() => {
    const r = buildQuery.data
    if (!buildTaskId || !r || !['SUCCESS','FAILURE','REVOKED'].includes(r.state)) return
    const result = r.result
    if (!result || r.state !== 'SUCCESS') message.error('构建失败，请检查任务队列和日志')
    else {
      const info = '已入索引 ' + result.indexed + ' / ' + result.total + ' 份'
      const failed = result.documents.find(d => d.status !== 'indexed')
      if (result.indexed !== result.total || !result.total) message.warning(info + ' · ' + (failed?.error || '请检查各文档处理状态'))
      else if (result.documents.some(d => Object.values(d.detail || {}).some(v => typeof v === 'string'))) message.warning(info + '，部分层已跳过或失败，请展开明细')
      else message.success(info)
    }
    setBuildTaskId(null)
    refresh()
  }, [buildTaskId,buildQuery.data])
  useEffect(() => {
    const r = extractQuery.data
    if (!extractId || !r || !['SUCCESS','FAILURE','REVOKED'].includes(r.state)) return
    if (r.state !== 'SUCCESS') message.error('抽取失败，请检查任务记录后重试')
    else if (r.result?.extractions) message.success('已抽取 ' + r.result.extractions + ' 条，进入「抽取确认」审核后再构建索引')
    else message.warning('未抽取到可审核条目，仍可构建文本索引')
    setExtractId('')
    refresh()
  }, [extractId,extractQuery.data])

  async function run(action:()=>Promise<void>) {
    if (submitting.current || extractId || buildTaskId) return
    submitting.current = true
    setBusy(true)
    try { await action() }
    catch(e) { message.error(errText(e)) }
    finally { submitting.current = false; setBusy(false); refresh() }
  }
  async function prepare(id:string) {
    const r = await chunkDocument(id)
    if (!r.chunks) throw new Error('未得到可用文本，请检查原件或 OCR')
    message.success('已完成分块，共 ' + r.chunks + ' 段')
  }
  async function uploadOne(file: File) {
    let parsed = false
    try {
      const r = await import('../../api/kb').then(m => m.uploadDocument(file, baseId))
      if (r.status !== 'parsed') message.error('解析失败 · ' + (r.error || file.name))
      else {
        parsed = true
        if (r.ocr_pending) message.warning(r.ocr_pending + ' 页尚未识别')
        await prepare(r.doc_id)
      }
    } catch (e) {
      message.error((parsed ? '文档已保存，分块失败 · ' : '上传失败 · ') + errText(e))
    }
  }

  const locked = busy || !!extractId || !!buildTaskId
  const ready = (r: KbDocument) => !!r.chunks && !['failed','parsed','uploaded','extracting'].includes(r.status)
  const pending = docs.filter(r => ready(r) && r.status !== 'indexed')
  const scope = baseId ? bases.find(b => b.id === baseId)?.name || '当前知识库' : '文档池'
  // 确认期间列表会轮询刷新。保留最初选中的文档，状态变化时要求重新核对。
  const changed = confirmation?.documents?.some(prev => {
    const now = docs.find(row => row.doc_id === prev.doc_id)
    return !now || now.status !== prev.status || now.chunks !== prev.chunks ||
      now.extractions !== prev.extractions || now.pending !== prev.pending
  })
  function beforeUpload(file: File, files: File[]) {
    // Upload 会对同一批的每个文件调用一次，整个批次只确认一次。
    if (!locked && !confirmation && file === files[0]) {
      const batch = [...files]
      setConfirmation({
        title: '上传到「' + scope + '」并自动分块？', okText: '上传并分块',
        files: batch.map(f => f.name),
        description: '系统将保存原件、解析内容并分块。扫描页可能需要文字识别。抽取和索引需另行启动。',
        execute: async () => { for (const f of batch) await uploadOne(f) },
      })
    }
    return false
  }
  function build(rows: KbDocument[], batch = false) {
    if (!rows.length || locked) return
    const ids = rows.map(r => r.doc_id)
    const rebuild = !batch && rows[0].status === 'indexed'
    const awaiting = rows.reduce((sum,r) => sum + (r.pending || 0), 0)
    setConfirmation({
      title: batch ? '为当前列表的 ' + ids.length + ' 份文档构建索引？' : rebuild ? '重建这份文档的索引？' : '为这份文档构建索引？',
      okText: rebuild ? '重建索引' : '构建索引',
      files: rows.map(r => r.filename), documents: rows,
      description: (batch ? '包含当前列表各分页中符合条件的未索引文档。' : '') +
        '文档分块将发送至向量模型，可能产生费用。系统将更新文本索引，仅将审核通过的条目合并到图谱。',
      warning: awaiting ? '还有 ' + awaiting + ' 条记录待审核。若现在构建，审核通过后需重建索引才能写入图谱。' : undefined,
      execute: async () => { setBuildTaskId((await startBuild(ids)).task_id) },
    })
  }
  function extract(r: KbDocument) {
    setConfirmation({
      title: r.extractions ? '重新抽取实体与关系？' : '抽取实体与关系？',
      okText: r.extractions ? '重新抽取' : '开始抽取', destructive: !!r.extractions,
      files: [r.filename], documents: [r],
      description: '将把 ' + r.chunks + ' 个分块发送至语言模型，可能产生费用。结果先进入「抽取确认」，审核后需构建索引才能写入图谱。',
      warning: r.extractions ? '原有 ' + r.extractions + ' 条抽取记录及审核状态将被替换，即使新结果为空也会覆盖。已写入图谱的内容保留。' : undefined,
      execute: async () => { setExtractId((await startExtract(r.doc_id)).task_id) },
    })
  }

  async function remove(doc: KbDocument) {
    try {
      const r = await deleteDocument(doc.doc_id)
      if (r.remaining?.length === 0) {
        message.success(r.cleanup.minio === 'shared' ? '文档已删除，其他文档仍在使用的原件已保留。' : '文档及关联索引已清理。')
      } else {
        modal.warning({
          title: `已移除文档，仍需核对清理结果`,
          content: `${doc.filename} 的${r.remaining?.map(step => cleanupLabels[step]).join('、') || '关联资源'}尚未确认清理完成。请前往「文档池」查看并重试。`,
        })
      }
    } catch (e) {
      message.error('删除失败：' + errText(e, 120))
    } finally {
      refresh()
    }
  }

  async function retryDocumentCleanup(docId: string) {
    setRetrying(docId)
    try {
      const result = await retryCleanup(docId)
      if (result.remaining.length === 0) message.success('已完成清理。')
      else message.warning('仍有资源待清理，请检查相关服务后重试。')
    } catch (e) {
      message.error('清理未确认：' + errText(e, 120))
    } finally {
      setRetrying('')
      refresh()
    }
  }

  async function moveOut(doc: KbDocument) {
    if (!baseId) return
    try {
      const r = await removeBaseDocs(baseId, [doc.doc_id])
      message.success(`已移出本库（${r.removed} 条）；文档与其索引保留，可在「文档池」重新归库`)
      refresh()
    } catch (e) {
      message.error('移出失败：' + errText(e, 120))
    }
  }

  const columns: ColumnsType<KbDocument> = [
    {
      title: '文档',
      dataIndex: 'filename',
      render: (v, r) => (
        <div>
          <Button type="link" style={{padding:0,height:'auto',maxWidth:'100%',whiteSpace:'normal',textAlign:'left'}} onClick={()=>setShowDoc(r.doc_id)}>{v}</Button>
          {r.pending ? <Tag color="gold">{r.pending} 条待确认</Tag> : null}
          <div style={{ fontSize: 11, color: 'var(--text-3)', fontFamily: 'monospace' }}>{r.doc_id} · {r.format}</div>
          {r.error && <div style={{ fontSize: 11, color: 'var(--err)' }}>{r.error}</div>}
        </div>
      ),
    },
    ...(pool !== undefined
      ? [{
          title: '所属库', key: 'bases', width: 200,
          render: (_: unknown, r: KbDocument) => <BaseTags doc={r} bases={bases} />,
        } as ColumnsType<KbDocument>[number]]
      : []),
    {
      title: '状态',
      dataIndex: 'status',
      width: 110,
      render: (v) => <Badge status={(STATUS_META[v]?.color as 'success') ?? 'default'} text={STATUS_META[v]?.text ?? v} />,
    },
    { title: '分块', dataIndex: 'chunks', width: 70, render: (v) => (v ? v : <span style={{ color: 'var(--text-3)' }}>—</span>) },
    {
      title: '上传时间', dataIndex: 'uploaded_at', width: 110,
      render: (v) => <span style={{ fontSize: 11.5, color: 'var(--text-3)' }}>{v ? dayjs(v).format('MM-DD HH:mm') : '—'}</span>,
    },
    {
      title: 'OCR',
      key: 'ocr',
      width: 110,
      render: (_, r) =>
        r.ocr_pending ? <Tag color="warning">待补 {r.ocr_pending}</Tag>
          : r.ocr_pages ? <Tag color="blue">识别 {r.ocr_pages} 页</Tag> : <span style={{ color: 'var(--text-3)' }}>—</span>,
    },
    {
      title: '操作', key:'act', width:admin ? 210 : 76,
      render: (_,r) => admin ? <Space wrap size={4}>
        {r.status==='parsed' && <Button size="small" disabled={locked} onClick={()=>setConfirmation({
          title: '对这份文档进行分块？', okText: '开始分块', files: [r.filename], documents: [r],
          description: '系统将按已解析的文本生成分块，供后续抽取和索引使用。', execute: () => prepare(r.doc_id),
        })}>分块</Button>}
        {ready(r) && <>
          <Button size="small" disabled={locked} onClick={()=>extract(r)}>{r.extractions?'重抽':'抽取'}</Button>
          <Button size="small" disabled={locked} onClick={()=>build([r])}>{r.status==='indexed'?'重建':'索引'}</Button>
        </>}
        {baseId ? <Popconfirm disabled={locked} title="从本库移出文档？"
          description={<div style={{maxWidth:300,overflowWrap:'anywhere'}}>「{r.filename}」将保留在文档池中，索引及其他归属不变。</div>} okText="移出本库" cancelText="取消" onConfirm={()=>moveOut(r)}>
          <Button size="small" disabled={locked}>移出</Button>
        </Popconfirm> : <Button size="small" disabled={locked} onClick={()=>{setAssign(r);setTarget(undefined)}}>归库</Button>}
        <Popconfirm disabled={locked} title="从所有知识库永久删除文档？" description={<div style={{maxWidth:300,overflowWrap:'anywhere'}}>将删除「{r.filename}」的原件、分块、抽取记录及索引，无法撤销。</div>} okButtonProps={{danger:true}} okText="永久删除" cancelText="取消" onConfirm={()=>remove(r)}>
          <Button size="small" disabled={locked} danger>删除</Button>
        </Popconfirm>
      </Space> : <Button size="small" onClick={()=>setShowDoc(r.doc_id)}>查看</Button>,
    },
  ]

  return (
    <Card size="small" styles={{body:{padding:0}}}>
      {admin && pool && cleanupQuery.isError &&
        <Alert type="warning" showIcon message="暂时无法核对待清理文档"
          action={<Button size="small" onClick={() => void cleanupQuery.refetch()}>刷新</Button>} />}
      {admin && pool && !!cleanupQuery.data?.pending.length &&
        <Alert type="warning" showIcon message="已删除的文档仍有资源待清理"
          description={cleanupQuery.data.pending.map(job => (
            <div key={job.doc_id} style={{display:'flex', gap:12, alignItems:'center', marginTop:6}}>
              <span style={{overflowWrap:'anywhere', flex:1}}>
                {job.filename} · {job.remaining.map(step => cleanupLabels[step]).join('、')} · 已尝试 {job.attempts} 次
              </span>
              <Popconfirm title="重试清理剩余资源？" description={job.filename} okText="确认重试" cancelText="取消"
                onConfirm={() => retryDocumentCleanup(job.doc_id)}>
                <Button size="small" loading={retrying === job.doc_id} disabled={!!retrying}>重试清理</Button>
              </Popconfirm>
            </div>
          ))} />}
      <div style={{ display:'flex', alignItems:'center', flexWrap:'wrap', gap:10, padding:14 }}>
        {pool && <Select style={{width:135}} value={unassigned?'new':'all'} onChange={v=>setUnassigned(v==='new')}
          options={[{label:'全部文档',value:'all'},{label:'未归库',value:'new'}]} />}
        <span>{docs.length} 份文档</span>
        <span style={{flex:1}}/>
        {admin && <>
          <Upload beforeUpload={beforeUpload} disabled={locked} showUploadList={false} multiple>
            <Button disabled={locked} icon={<UploadOutlined />}>{baseId ? '上传到本库' : '上传文档'}</Button>
          </Upload>
          <Button type="primary" disabled={locked || !pending.length} loading={!!buildTaskId}
            onClick={()=>build(pending,true)}>构建当前列表索引 · {pending.length}</Button>
        </>}
      </div>
      {admin && <div style={{ fontSize:12,color:'var(--text-2)',padding:'0 16px 12px' }}>
        {pool ? '可将文档归入多个知识库。未归库资料不参与指定库检索。' : '上传后自动分块。图谱需要先抽取并人工确认，再构建索引。已入索引的文档可单独重建。'}
      </div>}
      {(buildTaskId || extractId) && <Alert showIcon type={buildQuery.isError || extractQuery.isError?'warning':'info'}
        message={buildQuery.isError || extractQuery.isError ? '任务状态暂时不可用，正在重连' : extractId?'正在抽取实体与关系…':'正在构建索引…'} />}
      {showDoc && <SourceDocument id={showDoc} onClose={()=>setShowDoc('')} />}
      {confirmation && <Modal open title={confirmation.title} okText={confirmation.okText} cancelText="取消"
        maskClosable={false} closable={!busy} keyboard={!busy} confirmLoading={busy}
        okButtonProps={{danger:confirmation.destructive, disabled:!!changed || !admin}}
        cancelButtonProps={{disabled:busy}}
        onCancel={() => { if (!submitting.current) setConfirmation(null) }}
        onOk={async () => {
          if (locked || changed || !admin || submitting.current) return
          await run(confirmation.execute)
          setConfirmation(null)
        }}>
        <div style={{maxHeight:156,overflowY:'auto',overflowWrap:'anywhere',marginBlock:14}}>
          {confirmation.files.map((name,i) => <div key={i} style={{paddingBlock:3}}>
            <strong>{confirmation.files.length > 1 && (i+1)+'. '}{name}</strong>
            {(confirmation.documents?.[i].bases?.length ?? 0) > 1 && <Tag style={{marginLeft:6}}>多库共享</Tag>}
          </div>)}
        </div>
        <p>{confirmation.description}</p>
        {changed ? <Alert showIcon type="warning" message="文档状态已变化，请取消后重新核对。" /> :
          confirmation.warning && <Alert showIcon type="warning" message={confirmation.warning} />}
      </Modal>}
      {assign && <Modal open title="将文档加入知识库" okText="确认加入" cancelText="取消" confirmLoading={busy} okButtonProps={{disabled:!target}}
        onCancel={()=>setAssign(null)} onOk={()=>run(async()=>{
          if (!target) return
          await addBaseDocs(target,[assign.doc_id])
          message.success('已加入知识库')
          setAssign(null)
        })}>
        <p>{assign.filename}</p>
        <Select placeholder="选择目标知识库" style={{width:'100%'}} value={target} onChange={setTarget}
          options={bases.map(b=>({label:b.name,value:b.id,disabled:assign.bases?.some(t=>t.base_id===b.id)}))}/>
      </Modal>}
      {admin && docs.length === 0 && !docsQuery.isLoading && !docsQuery.isError ? (
        <Upload.Dragger
          beforeUpload={beforeUpload} disabled={locked} showUploadList={false} multiple
          style={{ margin: '0 16px 14px', padding: '18px 0', background: 'var(--bg-deep)' }}
        >
          <p style={{ marginBottom: 4, color: 'var(--text-2)', fontSize: 13 }}>暂无文档——拖拽文件到此处，或点击选择</p>
          <p style={{ marginBottom: 0, color: 'var(--text-3)', fontSize: 11.5 }}>确认上传后自动解析并分块，支持 PDF / TXT / MD</p>
        </Upload.Dragger>
      ) : (
        <Table
          rowKey="doc_id" size="small" loading={docsQuery.isLoading} dataSource={docs} columns={columns} pagination={{pageSize:12}} scroll={{x:pool ? 960 : 790}}
          expandable={{ rowExpandable:r=>!!r.build_detail, expandedRowRender:r=><Space wrap>
            {Object.entries(r.build_detail || {}).map(([k,v])=>
              <Tag key={k} color={typeof v==='string'?'orange':'green'} style={{whiteSpace:'normal'}}>
                {({graph:'图谱',vector:'向量',corpus:'语料库'} as Record<string,string>)[k] || k} · {typeof v==='string'?v:
                  k==='graph' ? (v.entities+' 个实体，'+v.relations+' 条关系') : k==='vector'?v.written+' 段':v.chunks+' 段'}
              </Tag>)}
          </Space> }}
          locale={{ emptyText: <QueryEmpty query={docsQuery} subject="文档列表" /> }}
        />
      )}
    </Card>
  )
}

/** 抽取确认页签（PHASE-006：可按库过滤文档；独立导出，KnowledgePage 内用）。 */
export function ExtractionsTab({ baseId }: { baseId?: string }) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const admin = useAuthStore(s => s.roles.includes('admin'))
  const [docId, setDocId] = useState<string | null>(null)
  useEffect(() => { setDocId(null) }, [baseId])
  const [status, setStatus] = useState<'pending' | 'confirmed' | 'rejected'>('pending')
  const docsQuery = useQuery({
    queryKey: ['kb-docs', baseId ?? 'all'],
    queryFn: () => listDocuments(baseId ? { baseId } : undefined),
  })
  const docs = docsQuery.data?.documents ?? []

  const exQuery = useQuery({
    queryKey: ['kb-ex', docId, status],
    queryFn: () => import('../../api/kb').then((m) => m.listExtractions(docId!, status)),
    enabled: !!docId,
  })
  const rows = exQuery.data?.extractions ?? []

  async function decide(id: string, decision: 'confirmed' | 'rejected') {
    try {
      const { decideExtraction } = await import('../../api/kb')
      await decideExtraction(id, decision)
      void queryClient.invalidateQueries({ queryKey: ['kb-ex'] })
      void queryClient.invalidateQueries({ queryKey: ['kb-docs'] })
    } catch (e) { message.error(String(e).slice(0, 120)) }
  }

  const columns: ColumnsType<Record<string, unknown>> = [
    { title: '类型', key: 'kind', width: 110, render: (_, r) => <Tag color="blue">{String(r.kind ?? r.type ?? '实体')}</Tag> },
    {
      title: '内容',
      key: 'content',
      render: (_, r) => <span style={{ fontSize: 12.5 }}>{String(r.name || r.label || r.text || '') + '　' + JSON.stringify(r.payload ?? r).slice(0,240)}</span>,
    },
    { title: '位置', key: 'loc', width: 150, render: (_, r) => <span style={{ fontFamily: 'monospace', fontSize: 11, color: 'var(--text-3)' }}>{String(r.location ?? (r.chunk_index != null ? '分块 ' + r.chunk_index : '—'))}</span> },
    {
      title: '操作',
      key: 'act',
      width: 150,
      render: (_, r) =>
        admin && status === 'pending' ? (
          <Space>
            <Popconfirm title="通过此条抽取记录？" description="构建索引时可将已通过的条目写入图谱。" okText="审核通过" cancelText="取消"
              onConfirm={() => decide(String(r.extraction_id ?? r.id), 'confirmed')}>
              <Button size="small" type="primary">确认</Button>
            </Popconfirm>
            <Popconfirm title="驳回此条抽取记录？" description="此条记录将不参与后续图谱构建。" okText="确认驳回" okButtonProps={{danger:true}} cancelText="取消"
              onConfirm={() => decide(String(r.extraction_id ?? r.id), 'rejected')}>
              <Button size="small" danger>驳回</Button>
            </Popconfirm>
          </Space>
        ) : <Tag>{status}</Tag>,
    },
  ]

  return (
    <Card
      title="抽取确认"
      extra={
        <Space>
          <Select
            style={{ minWidth: 260 }} placeholder="选择文档"
            value={docId ?? undefined}
            onChange={(v) => setDocId(v)}
            options={docs.map((d) => ({ value: d.doc_id, label: d.filename }))}
          />
          <Select style={{ width: 110 }} value={status} onChange={(v) => setStatus(v)} options={[
            { value: 'pending', label: '待审' }, { value: 'confirmed', label: '已确认' }, { value: 'rejected', label: '已驳回' },
          ]} />
        </Space>
      }
      styles={{ body: { padding: 0 } }}
    >
      <Alert type="info" showIcon style={{ margin: '10px 16px' }} message="请先确认关系的两端实体，再确认关系。完成后返回文档页，点击对应文档的「索引」或「重建」。" />
      {!docId ? <div style={{ padding: 32, textAlign: 'center', color: 'var(--text-3)' }}>先选择文档</div>
        : <Table
            rowKey={(r) => String(r.extraction_id ?? r.id ?? Math.random())} size="small" loading={exQuery.isLoading} dataSource={rows} columns={columns} pagination={{ pageSize: 15 }}
            locale={{ emptyText: exQuery.isError ? <QueryEmpty query={exQuery} subject="抽取记录" /> : undefined }}
          />}
    </Card>
  )
}

/** 新建库向导（PHASE-006 D6-10）：名称/描述 + 从文档池勾选（多归属，互不影响来源库）。 */
export function NewBaseWizard({ open, onClose, onCreated }: {
  open: boolean
  onClose: () => void
  onCreated: (b: KbBase) => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [selected, setSelected] = useState<React.Key[]>([])
  const [creating, setCreating] = useState(false)

  const docsQuery = useQuery({
    queryKey: ['kb-docs', 'wizard'],
    queryFn: () => listDocuments({}),
    enabled: open,
  })
  const docs = docsQuery.data?.documents ?? []

  function reset() {
    setName('')
    setDescription('')
    setSelected([])
  }

  async function create() {
    if (!name.trim()) {
      message.warning('请输入知识库名称')
      return
    }
    setCreating(true)
    try {
      const { createBase } = await import('../../api/kb')
      const r = await createBase({ name: name.trim(), description: description.trim() || undefined, initial_doc_ids: selected.map(String) })
      message.success(`知识库「${r.base.name}」已创建${r.initial_docs ? `，已归入 ${r.initial_docs} 份文档` : ''}`)
      void queryClient.invalidateQueries({ queryKey: ['kb-bases'] })
      void queryClient.invalidateQueries({ queryKey: ['kb-docs'] })
      reset()
      onCreated(r.base)
    } catch (e) {
      message.error('创建失败：' + errText(e, 120))
    } finally {
      setCreating(false)
    }
  }

  function handleClose() {
    reset()
    onClose()
  }

  return (
    <Modal
      title="新建知识库"
      open={open}
      onOk={create}
      onCancel={handleClose}
      okText="创建"
      confirmLoading={creating}
      okButtonProps={{ disabled: !name.trim() }}
      width={640}
      destroyOnClose
    >
      <div style={{ display: 'grid', gap: 12, paddingTop: 4 }}>
        <div>
          <div style={{ fontSize: 12.5, marginBottom: 4 }}>名称 <span style={{ color: 'var(--err)' }}>*</span></div>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={128}
            placeholder="如：拖曳阵总体设计资料"
            style={{ width: '100%', border: '1px solid var(--border)', borderRadius: 6, padding: '6px 10px', fontSize: 13 }}
          />
        </div>
        <div>
          <div style={{ fontSize: 12.5, marginBottom: 4 }}>描述</div>
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            maxLength={512}
            placeholder="一句话说明该库收存什么（可空）"
            style={{ width: '100%', border: '1px solid var(--border)', borderRadius: 6, padding: '6px 10px', fontSize: 13 }}
          />
        </div>
        <div>
          <div style={{ fontSize: 12.5, marginBottom: 4 }}>
            归入文档 <span style={{ color: 'var(--text-3)', fontSize: 11 }}>（可多选；同一文档可同时属于多个库，互不影响）</span>
          </div>
          <div style={{ maxHeight: 240, overflow: 'auto', border: '1px solid var(--border)', borderRadius: 6 }}>
            {docs.length === 0 ? (
              <div style={{ padding: 20, textAlign: 'center', color: 'var(--text-3)', fontSize: 12 }}>
                暂无已上传文档——创建后可在库内直接上传
              </div>
            ) : (
              docs.map((d) => (
                <label
                  key={d.doc_id}
                  style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 12px', fontSize: 12.5, borderBottom: '1px solid var(--hairline)', cursor: 'pointer' }}
                >
                  <input
                    type="checkbox"
                    checked={selected.includes(d.doc_id)}
                    onChange={(e) => setSelected((prev) => e.target.checked ? [...prev, d.doc_id] : prev.filter((k) => k !== d.doc_id))}
                  />
                  <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{d.filename}</span>
                  <span style={{ color: 'var(--text-3)', fontSize: 11 }}>{d.bases?.length ? `已属 ${d.bases.length} 个库` : '未归库'}</span>
                </label>
              ))
            )}
          </div>
        </div>
      </div>
    </Modal>
  )
}
