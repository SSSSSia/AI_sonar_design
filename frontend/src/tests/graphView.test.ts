import { describe, expect, it } from 'vitest'
import { graphMode, indexGraph, around, nodeId, relation } from '../pages/kb/graphView'

const a = { key:'a', label:'Algorithm' }
const b = { key:'b', label:'DesignParameter' }
const c = { key:'c', label:'Component' }
const d = { key:'d', label:'Component' }
const graph = { nodes:[d,a,b,c], edges:[
  {source:'b',target:'a',rel_type:'USES'}, {source:'a', target:'c'}, {source:'unknown',target:'a'},
] }
describe('知识图谱浏览', () => {
  it('侧栏默认全图，搜索、邻域和手动视图各自保留', () => {
    const mode = (query:string) => graphMode(new URLSearchParams('tab=graph&' + query))
    expect(mode('')).toBe('all')
    expect(mode('view=unknown')).toBe('all')
    expect(mode('view=focus')).toBe('focus')
    expect(mode('view=list')).toBe('list')
    expect(mode('q=阵列')).toBe('list')
    expect(mode('q=阵列&view=all')).toBe('all')
    expect(mode('node=b&depth=2')).toBe('all')
  })
  it('聚焦时选真实关系最多的节点，不误连孤点和缺失端点', () => {
    const g = indexGraph(graph)
    expect(g.hub).toEqual(a)
    expect(around(g,a).nodes).toEqual([a,b,c])
    expect(g.degree(d)).toBe(0)
    expect(around(g,d).nodes).toEqual([d])
    expect(g.arcs[0]).toMatchObject({ from:b, to:a })
    expect(relation(g.arcs[0].raw)).toBe('使用')
    expect(relation('X')).toBe('X')
  })
  it('相同键的跨类型节点必须按标签区分', () => {
    const alt = { key:'a', label:'Component' }
    const g = indexGraph({ ...graph, nodes:[...graph.nodes,alt], edges:[...graph.edges,
      {source:'a', source_label:alt.label,target:'b'}] })
    expect(g.degree(a)).toBe(0)
    expect(g.degree(alt)).toBe(1)
    expect(nodeId(a)).not.toEqual(nodeId(alt))
  })
  it('尊重邻域查询中心，空集合可渲染', () => {
    expect(indexGraph({...graph,center:c}).hub).toEqual(c)
    expect(indexGraph({nodes:[],edges:[]}).hub).toBeUndefined()
  })
})
