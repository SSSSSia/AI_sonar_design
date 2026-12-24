import { useLayoutEffect, useRef, useState } from 'react'
import { AimOutlined, MinusOutlined, PlusOutlined, UndoOutlined } from '@ant-design/icons'
import { Button, Space } from 'antd'
import * as d3 from 'd3'
import type { GraphNode } from '../../api/kb'
import { color, nodeId, relation, title, typeName, type Arc } from './graphView'

interface Dot extends d3.SimulationNodeDatum, GraphNode { x:number; y:number; radius:number }
interface Segment { source:Dot; target:Dot; arc:Arc; bend:number }
type Drawing = { nodes: GraphNode[]; arcs: Arc[] }

const symbols: Record<string,string> = {
  DesignParameter:'x', Algorithm:'∑', SonarSystem:'◎', Component:'⬡', PerformanceIndicator:'↗',
  StructuralModule:'▦', DesignConstraint:'≤', CADModelingStandard:'≡', DesignCase:'◇',
}

function layout(data:Drawing, width:number, height:number, radial:boolean) {
  const dots:Dot[] = data.nodes.map((n,i) => {
    const a = 2 * Math.PI * (i-1) / Math.max(1,data.nodes.length-1)
    const radius = radial ? (i ? 16 : 25) : data.nodes.length > 250 ? 16 : data.nodes.length > 50 ? 11 : 15
    return { ...n, radius, x:width/2 + (i ? Math.cos(a)*Math.max(138,width/2-79) : 0),
      y:height/2 - 8 + (i ? Math.sin(a)*Math.max(142,height/2-68) : 0) }
  })
  const refs = new Map(dots.map(d => [nodeId(d),d]))
  const edges:Segment[] = data.arcs.map(arc => ({
    source:refs.get(nodeId(arc.from))!, target:refs.get(nodeId(arc.to))!, arc, bend:0,
  }))
  // 同一节点对的多条关系分开画，保留每条真实方向。
  for (const group of d3.group(edges,e => JSON.stringify([nodeId(e.source),nodeId(e.target)].sort())).values()) {
    group.forEach((e,i) => {
      e.bend = (i - (group.length - 1)/2) * 46 * (nodeId(e.source) < nodeId(e.target) ? 1 : -1)
    })
  }
  if (!radial && dots.length > 1) {
    // 只在拓扑变化时进行布局，停止模拟后拖动不会使其它节点漂移。
    d3.forceSimulation<Dot>(dots).stop()
      .force('link',d3.forceLink<Dot,Segment>(edges).distance(148))
      .force('repel',d3.forceManyBody().strength(-245))
      .force('collide',d3.forceCollide<Dot>(51))
      .force('x',d3.forceX<Dot>(width/2).strength(0.075))
      .force('y',d3.forceY<Dot>(height/2).strength(0.14)).tick(dots.length > 250 ? 58 : 94)
  }
  return { dots, edges }
}

function geometry({source:a,target:b,bend}:Segment) {
  if (a === b) return { path:'M'+(a.x-10)+','+(a.y-12)+' c-62,-70 62,-70 20,-4', x:a.x,y:a.y-60 }
  const dx=b.x-a.x, dy=b.y-a.y
  const r = Math.hypot(dx,dy) || 1
  const cx=(a.x+b.x)/2-dy*bend/r, cy=(a.y+b.y)/2+dx*bend/r
  const len=Math.hypot(cx-b.x,cy-b.y) || 1
  const tx=b.x+(cx-b.x)*(b.radius+4)/len, ty=b.y+(cy-b.y)*(b.radius+4)/len
  return {path:'M'+a.x+','+a.y+' Q'+cx+','+cy+' '+tx+','+ty,
    x:(a.x+b.x+2*cx)/4,y:(a.y+b.y+2*cy)/4}
}

export function GraphCanvas({ data, anchor, selected, pick, expand }: {
  data: Drawing; anchor:string; selected:string
  pick:(node:GraphNode)=>void; expand:(node:GraphNode)=>void
}) {
  const ref=useRef<SVGSVGElement>(null)
  const [size,setSize]=useState({width:0,height:0})
  const [scale,setScale]=useState(1)
  const [moved,setMoved]=useState(false)
  const actions=useRef({zoom: (_factor:number)=>{}, reset:()=>{}, select:(_id:string)=>{}})
  const callbacks=useRef({pick,expand,selected})
  useLayoutEffect(() => { callbacks.current={pick,expand,selected} })
  useLayoutEffect(() => {
    const observer=new ResizeObserver(([entry]) => {
      const width=Math.round(entry.contentRect.width), height=Math.round(entry.contentRect.height)
      if (width && height) setSize(old => old.width===width && old.height===height ? old : {width,height})
    })
    observer.observe(ref.current!)
    return () => observer.disconnect()
  },[])
  useLayoutEffect(() => {
    const {width,height}=size
    if (!width || !height) return
    const svg=d3.select(ref.current!)
    svg.selectAll('*').remove()
    const radial=!!anchor && data.nodes.length <= 15
    const center = radial && data.nodes.find(n=>nodeId(n)===anchor)
    const ordered = center ? { ...data, nodes:[center,...data.nodes.filter(n=>n!==center)] } : data
    const {dots,edges}=layout(ordered,width,height,!!center)
    const original = new Map(dots.map(n => [nodeId(n), {x:n.x,y:n.y}]))
    setMoved(false)
    const g=svg.append('g')
    const zoom=d3.zoom<SVGSVGElement,unknown>().scaleExtent([0.08,6])
      .on('zoom', ev => {
        g.attr('transform', ev.transform)
        const compact = dots.length > 50 && ev.transform.k < 0.6
        g.classed('kg-compact',compact)
          .style('--kg-caption', 12 / ev.transform.k + 'px')
        setScale(ev.transform.k)
      })
    svg.call(zoom).on('dblclick.zoom',null)
    const defs=svg.append('defs')
    for (const [id,fill] of [['tip','#8298ac'],['focus-tip','#127d91']]) {
      defs.append('marker').attr('id','kb-'+id).attr('refX',7).attr('refY',4)
        .attr('markerWidth',9).attr('markerHeight',9).attr('markerUnits','userSpaceOnUse').attr('orient','auto')
        .append('path').attr('d','M0,0 L8,4 L0,8 L2,4Z').attr('fill',fill)
    }
    const lines=g.append('g').attr('class','kg-edges').selectAll<SVGPathElement,Segment>('path').data(edges).join('path')
      .attr('fill','none').attr('stroke-width',1.5)
    lines.append('title').text(e => [title(e.source),e.arc.raw,title(e.target),e.arc.description].filter(Boolean).join(' '))
    const verbs=g.append('g').selectAll<SVGTextElement,Segment>('text').data(edges).join('text')
      .attr('class','kg-label kg-verb').text(e=>relation(e.arc.raw))
    const nodes=g.append('g').selectAll<SVGGElement,Dot>('g').data(dots).join('g')
      .attr('class','kg-dot').attr('tabindex',0).attr('role','button')
      .attr('aria-label',n=>title(n)+'，'+typeName(n.label))
      .on('click',(_,d) => callbacks.current.pick(d))
      .on('dblclick',(_,d) => callbacks.current.expand(d))
      .on('keydown',(ev,d) => {
        if (ev.key==='Enter' || ev.key===' ') {ev.preventDefault();callbacks.current.pick(d)}
      })
    nodes.append('title').text(d => typeName(d.label)+' · '+title(d))
    nodes.append('circle').attr('class','kg-halo').attr('r',d=>d.radius+5).attr('stroke',color).attr('fill',color)
    nodes.append('circle').attr('r',d=>d.radius).attr('fill',color).attr('stroke','white').attr('stroke-width',1.8)
    nodes.append('text').attr('class','kg-symbol').attr('font-size',d=>d.radius).text(d=>symbols[d.label] || '·')
    const counts = d3.rollup(dots, list=>list.length, title)
    function caption(n:Dot) {
      const name = title(n)
      const short = name.length > 12 ? name.slice(0,11)+'…' : name
      return counts.get(name)! > 1 && radial ? short+' · '+typeName(n.label) : short
    }
    nodes.append('text').attr('class','kg-label kg-name').attr('y', d=>d.radius+15)
      .text(caption)
    // 优先标注当前节点的关系。空间不足时在详情栏保留完整名称与方向。
    function placeLabels(id:string) {
      const occupied = dots.flatMap(d=>[
        { x:d.x, y:d.y, w:d.radius+4, h:d.radius+4 },
        { x:d.x, y:d.y+d.radius+15, w:caption(d).length*6.5+3, h:9 },
      ])
      verbs.each(function(e) {
        const incident = nodeId(e.source)===id || nodeId(e.target)===id
        this.style.display = 'none'
        if (!incident) return
        const pos = geometry(e)
        const w = relation(e.arc.raw).length*6+4, h = 9
        for (const t of [0, .12, -.12]) {
          const x=pos.x+t*(e.target.x-e.source.x), y=pos.y+t*(e.target.y-e.source.y)
          if (occupied.some(b=>Math.abs(x-b.x)<w+b.w && Math.abs(y-b.y)<h+b.h)) continue
          occupied.push({x,y,w,h})
          this.setAttribute('x', String(x))
          this.setAttribute('y', String(y))
          this.style.display = ''
          break
        }
      })
    }
    function draw() {
      lines.attr('d',d => geometry(d).path)
      placeLabels(callbacks.current.selected)
      nodes.attr('transform',d=>'translate('+d.x+','+d.y+')')
    }
    function select(id:string) {
      const incident=(e:Segment) => nodeId(e.source)===id || nodeId(e.target)===id
      const adjacent=new Set(edges.filter(incident).flatMap(e=>[nodeId(e.source),nodeId(e.target)]))
      lines.attr('stroke',e=>incident(e)?'#398b9b':'#adbdcb')
        .attr('marker-end',e=>incident(e)?'url(#kb-focus-tip)':'url(#kb-tip)')
        .attr('opacity',e=>!anchor && !incident(e) ? 0.48 : 1)
      verbs.attr('fill','#215a68')
      placeLabels(id)
      nodes.attr('aria-pressed',d=>String(nodeId(d)===id))
        .classed('is-linked',d=>adjacent.has(nodeId(d)))
    }
    nodes.call(d3.drag<SVGGElement,Dot>().clickDistance(3)
      .on('start',function(){d3.select(this).raise()})
      .on('drag', (ev,d) => {
        d.x=ev.x; d.y=ev.y
        draw()
        setMoved(true)
      }))
    const fit=()=>{
      const b=g.node()!.getBBox()
      const k=Math.max(.08,Math.min((width-50)/Math.max(1,b.width),(height-84)/Math.max(1,b.height),1.12))
      svg.call(zoom.transform,d3.zoomIdentity.translate(width/2,height/2+6).scale(k).translate(-b.x-b.width/2,-b.y-b.height/2))
    }
    actions.current={
      select,
      zoom:factor=>{ if(factor) svg.call(zoom.scaleBy,factor); else fit() },
      reset:()=>{
        dots.forEach(d => Object.assign(d,original.get(nodeId(d))))
        setMoved(false)
        draw()
        fit()
      },
    }
    draw()
    select(callbacks.current.selected)
    fit()
    return () => {svg.on('.zoom',null);svg.selectAll('*').remove()}
  },[data,size,anchor])
  useLayoutEffect(()=>actions.current.select(selected),[selected])
  return <div className="kg-canvas">
    <svg ref={ref} aria-label="知识图谱，可拖动节点和缩放视图" />
    <Space.Compact className="kg-controls">
      <Button aria-label="缩小" title="缩小" icon={<MinusOutlined/>} onClick={()=>actions.current.zoom(1/1.3)}/>
      <Button title="适应画布" onClick={()=>actions.current.zoom(0)}>{Math.round(scale*100)}%</Button>
      <Button aria-label="放大" title="放大" icon={<PlusOutlined/>} onClick={()=>actions.current.zoom(1.3)}/>
      <Button aria-label="适应画布" title="适应画布" icon={<AimOutlined/>} onClick={()=>actions.current.zoom(0)}/>
      <Button aria-label="恢复布局" title="恢复布局" icon={<UndoOutlined/>} disabled={!moved} onClick={()=>actions.current.reset()}/>
    </Space.Compact>
    <div className="kg-hint">拖动节点调整位置　双击展开邻域　滚轮缩放</div>
  </div>
}
