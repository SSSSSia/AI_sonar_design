import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { Alert, App, Button, Card, Empty, Form, Input, Modal, Segmented, Select, Space, Spin, Tag, Typography, Table } from 'antd'
import { ArrowLeftOutlined, EditOutlined, FullscreenExitOutlined, FullscreenOutlined, ReloadOutlined, UnorderedListOutlined, ApartmentOutlined } from '@ant-design/icons'
import { GraphCanvas } from './GraphCanvas'
import { around, color, graphMode, indexGraph, nodeId, relation, title, typeName } from './graphView'
import './graph.css'
import { editGraphNode, getGraph, getNeighborhood, type GraphData, type GraphNode } from '../../api/kb'
import { errText } from '../../api/client'
import { useAuthStore } from '../../stores/authStore'
import { SourceDocument } from './SourceDocument'

const emptyGraph: GraphData = { nodes:[], edges:[] }
export function GraphTab() {
  const admin = useAuthStore(s => s.roles.includes('admin'))
  const { message } = App.useApp()
  const client = useQueryClient()
  const location = useLocation()
  const [params,setParams] = useSearchParams()
  const key = params.get('node') || ''
  const label = params.get('label') || ''
  const q = params.get('q') || ''
  const depth = [1,2,3].includes(Number(params.get('depth'))) ? Number(params.get('depth')) : 1
  const [query,setQuery] = useState(q)
  const [doc,setDoc] = useState('')
  const [edit,setEdit] = useState<GraphNode | null>(null)
  const [saving,setSaving] = useState(false)
  const [fullscreen,setFullscreen] = useState(false)
  const mode = graphMode(params)
  const kind = params.get('type') || ''
  useEffect(() => { setQuery(q) },[q,key])
  useEffect(() => {
    if (!fullscreen || edit || doc) return
    function exit(ev:KeyboardEvent) { if (ev.key === 'Escape' && !ev.defaultPrevented) setFullscreen(false) }
    window.addEventListener('keydown',exit)
    return () => window.removeEventListener('keydown',exit)
  },[fullscreen,edit,doc])
  const view = useQuery({
    queryKey:['kb-graph',key,label,depth,q],
    queryFn:() => key ? getNeighborhood(key,depth,120,label || undefined) : getGraph(q ? 160 : 1000,q),
    retry:false, enabled:params.get('tab') === 'graph',
  })
  const graph = view.data ?? emptyGraph
  const index = useMemo(()=>indexGraph(graph),[graph])
  const options = useMemo(()=>Array.from(new Set(graph.nodes.map(n=>n.label))).map(t=>({
    value:t,label:typeName(t)+' ('+graph.nodes.filter(n=>n.label===t).length+')',
  })),[graph])
  const anchor = index.ids.get(params.get('anchor') || '') ?? (q ? graph.nodes[0] : index.hub)
  const subset = useMemo(()=>anchor && mode==='focus' ? around(index,anchor) :
    {nodes:graph.nodes,arcs:index.arcs},[anchor,mode,graph,index])
  const display = useMemo(()=>{
    if (!kind) return subset
    const nodes = subset.nodes.filter(n=>n.label===kind || (mode==='focus' && n===anchor))
    const ids = new Set(nodes.map(nodeId))
    return {nodes,arcs:subset.arcs.filter(e=>ids.has(nodeId(e.from)) && ids.has(nodeId(e.to)))}
  },[kind,mode,subset,anchor])
  const selected = display.nodes.find(n=>nodeId(n)===params.get('selected'))
    ?? (anchor && display.nodes.includes(anchor) ? anchor : display.nodes[0])
  const atCenter = !!key && mode==='all' && !kind && selected===index.hub
  const linked = selected ? index.byNode.get(nodeId(selected)) ?? [] : []
  function route(opts:Record<string,string>, replace=false) {
    const next = new URLSearchParams({ tab:'graph', ...opts })
    for (const [k,v] of Array.from(next)) if (!v) next.delete(k)
    if (next.toString()!==params.toString()) setParams(next, { replace, state:location.state })
  }
  function update(opts:Record<string,string>, replace=false) {
    route({...Object.fromEntries(params),...opts}, replace)
  }
  function pick(n:GraphNode) {
    const outside = !display.nodes.some(d => nodeId(d)===nodeId(n))
    update({selected:nodeId(n),...(outside ? {anchor:nodeId(n),type:''} : {})},true)
  }
  function focus(n:GraphNode, hops = 1) {
    const next={ node:n.key,label:n.label,depth:String(hops) }
    if (key === n.key && n.label === label && hops===depth && mode==='all' && !kind) {
      pick(n)
      return
    }
    route(next)
  }
  function changeMode(view:string) {
    update({view, anchor:view==='focus' && selected ? nodeId(selected) : '',type:''})
  }
  async function save(values:{ name:string; description?:string }) {
    if (!edit || saving) return
    setSaving(true)
    try {
      const r = await editGraphNode(edit.key,{label:edit.label, revision:edit.revision ?? 0,
        name:values.name.trim(),description:(values.description || '').trim()})
      setEdit(null)
      if (q && title(r.node)!==title(edit)) focus(r.node)
      else pick(r.node)
      await Promise.all(['kb-graph','kb-search'].map(k => client.invalidateQueries({queryKey:[k],refetchType:k==='kb-search'?'none':'active'})))
      if (!r.embedded || !r.invalidated) message.warning('节点已保存。' + (!r.embedded ? '向量待更新。' : '') + (!r.invalidated ? '检索缓存未清理。' : ''))
      else message.success('节点已更新')
    } catch (e) { message.error(errText(e)) }
    finally {setSaving(false)}
  }
  return <Card className={'kg-panel'+(fullscreen ? ' kg-full' : '')} size="small" styles={{body:{padding:0}}}>
    <div className="kg-bar">
      {(key || q) && <Button title="清除定位与筛选，返回全图" icon={<ArrowLeftOutlined/>} onClick={()=>route({})}>返回全图</Button>}
      <Input.Search value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索全库节点名称或键"
        aria-label="搜索全库节点" allowClear onSearch={text => {
          const term=text.trim()
          if (term && term===q) {changeMode('list');void view.refetch()}
          else route(term ? {q:term} : {})
        }} className="kg-search" />
      <Segmented value={mode} onChange={changeMode} options={[
        {value:'all',label:key?'邻域图':q?'结果图':'全图',icon:<ApartmentOutlined/>},
        {value:'focus',label:'聚焦'},
        {value:'list',label:'列表',icon:<UnorderedListOutlined/>},
      ]}/>
      {key && <Select aria-label="探索深度" value={depth} options={[1,2,3].map(d=>({label:d+' 跳邻域',value:d}))}
        onChange={d => route({node:key,label,depth:String(d)})}/>}
      <Select aria-label="筛选节点类型" placeholder="全部类型" allowClear options={options} value={kind || undefined}
        style={{minWidth:122}} onChange={v=>update({type:v || '',selected:''})}/>
      <Space style={{marginLeft:'auto'}} size={4}>
        <Button type="text" title="刷新" aria-label="刷新" icon={<ReloadOutlined/>} loading={view.isFetching} onClick={() => void view.refetch()}/>
        <Button type="text" title={fullscreen?'退出全屏':'全屏查看'} aria-label={fullscreen?'退出全屏':'全屏查看'}
          icon={fullscreen?<FullscreenExitOutlined/>:<FullscreenOutlined/>} onClick={()=>setFullscreen(f=>!f)}/>
      </Space>
    </div>
    {view.isError && <Alert type="error" showIcon message="图谱读取失败" description={errText(view.error)} />}
    <Spin spinning={view.isFetching}>
      {selected ? <div className="kg-body">
        <section className="kg-main">
          <div className="kg-scope">
            <b>{mode==='focus' ? '聚焦 '+title(anchor!) : key ? title(graph.center || selected)+' 的邻域' : q ? '匹配结果' : '全图概览'}</b>
            <span>{display.nodes.length} 个节点　{display.arcs.length} 条关系</span>
            {graph.truncated ? <span>仅显示部分数据，可按名称搜索全库</span> :
              (kind || mode === 'focus') && <span>筛选前共 {graph.nodes.length} 个节点</span>}
          </div>
          {mode==='list' ? <Table<GraphNode> size="small" className="kg-table" rowKey={nodeId}
            rowClassName={n=>n===selected?'is-current':''} dataSource={display.nodes} pagination={{pageSize:9,showSizeChanger:false}}
            columns={[
              {title:'名称',render:(_,n)=><button className="kg-link" onClick={()=>pick(n)}>{title(n)}{n.deprecated && ' · 已停用'}</button>},
              {title:'类型',width:112,render:(_,n)=><span><span style={{color:color(n)}}>● </span>{typeName(n.label)}</span>},
              {title:'关联',width:78,render:(_,n)=>index.degree(n),sorter:(a,b)=>index.degree(a)-index.degree(b)},
              {title:'',width:62,render:(_,n)=><Button type="link" size="small" onClick={()=>focus(n)}>展开</Button>},
            ]} scroll={{x:400}}/> :
            <GraphCanvas data={display} anchor={mode==='focus' ? nodeId(anchor!) : key && depth===1 && !kind && graph.center ? nodeId(graph.center) : ''} selected={nodeId(selected)} pick={pick} expand={focus} />}
          {mode!=='list' && <div className="kg-key">
            {Array.from(new Set(display.nodes.map(n=>n.label))).map(t=>
              <span key={t}><i style={{background:color(display.nodes.find(n=>n.label===t)!)}}/>{typeName(t)}</span>)}
            {kind && mode==='focus' && <span>保留中心节点</span>}
          </div>}
        </section>
        <aside className="kg-details" key={nodeId(selected)} aria-label="节点详情">
          <div className="kg-row">
            <Tag color={color(selected)}>{typeName(selected.label)}</Tag>{selected.deprecated && <Tag>已停用</Tag>}
            {admin && !selected.deprecated && <Button size="small" icon={<EditOutlined/>} onClick={()=>setEdit(selected)}>编辑节点</Button>}
          </div>
          <h3>{title(selected)}</h3>
          <Typography.Paragraph ellipsis={{rows:4,expandable:true,symbol:'展开说明'}}>{selected.description || '暂无节点说明'}</Typography.Paragraph>
          <Space wrap size={6}>
            <Button type="primary" size="small" disabled={atCenter && depth===3}
              onClick={()=>focus(selected,atCenter ? depth+1 : 1)}>
              {atCenter ? depth===3 ? '已展开 3 跳' : '展开至 '+(depth+1)+' 跳' : '展开邻域'}
            </Button>
            {mode==='focus' && anchor!==selected && <Button size="small" onClick={()=>changeMode('focus')}>设为中心</Button>}
            {selected.source_doc && <Button size="small" onClick={()=>setDoc(selected.source_doc!)}>查看来源文档</Button>}
            {selected.source_session && <Link to={'/sessions/'+encodeURIComponent(selected.source_session)+'/overview'} state={{from:location.pathname+location.search}}>回到来源会话</Link>}
          </Space>
          <details className="kg-attrs">
            <summary>节点属性与修订信息</summary>
            <p>节点键　{selected.key}</p>
            <p>类型　{selected.label}</p>
            {[selected.expression,selected.params_json,selected.context].filter(Boolean).map((t,i)=><p key={i}>{t}</p>)}
            {selected.edited_at && <p>修订 {selected.revision} · 原名 {selected.original_name}</p>}
          </details>
          <h4>载入范围内的关联 <span>{linked.length}</span></h4>
          {!linked.length && <Typography.Text type="secondary">当前范围暂无关系，可展开邻域查看。</Typography.Text>}
          {linked.map((e,i)=>{
            const out=e.from===selected
            const other=out ? e.to : e.from
            return <button key={i} className="kg-link kg-edge" onClick={()=>pick(other)} title={[e.raw,e.description].filter(Boolean).join(' · ')}>
              <span>{out ? '→' : '←'} {relation(e.raw)}</span><b>{title(other)} <small>{typeName(other.label)}{other.deprecated && ' · 已停用'}</small></b>
            </button>
          })}
        </aside>
      </div> : <div style={{minHeight:320,padding:36}}>{!view.isFetching && !view.isError && <>
        <Empty description={kind?'当前视图没有该类型，可清除筛选。':q || key?'未找到节点，请尝试其他名称。':'暂无节点，先确认抽取结果并构建索引。'}/>
        <div style={{textAlign:'center'}}><Button onClick={()=>kind?update({type:''}):route({})}>返回未筛选视图</Button></div>
      </>}</div>}
    </Spin>
    {doc && <SourceDocument id={doc} onClose={()=>setDoc('')} />}
    {edit && <Modal open title="编辑图谱节点" confirmLoading={saving} closable={!saving} maskClosable={!saving}
      onCancel={()=>!saving && setEdit(null)} okText="保存修改" okButtonProps={{ htmlType:'submit',form:'node-edit' }}>
      <Form id="node-edit" layout="vertical" initialValues={edit} onFinish={save}>
        <Typography.Paragraph type="secondary">{typeName(edit.label)} · {edit.key}　保留节点键、关系和来源，保存后更新检索向量。</Typography.Paragraph>
        <Form.Item name="name" label="显示名称" rules={[{required:true,whitespace:true,max:128}]}><Input maxLength={128}/></Form.Item>
        <Form.Item name="description" label="说明" rules={[{max:4000}]}><Input.TextArea autoSize={{minRows:4,maxRows:12}} maxLength={4000} showCount /></Form.Item>
      </Form>
    </Modal>}
  </Card>
}
