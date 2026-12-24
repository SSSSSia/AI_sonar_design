import type { GraphData, GraphNode } from '../../api/kb'

/** 侧栏和清空搜索回到全图。带节点的链接展示邻域，关键词链接保留结果列表。 */
export function graphMode(params: URLSearchParams) {
  const view = params.get('view')
  if (view === 'all' || view === 'focus' || view === 'list') return view
  return params.get('q') && !params.get('node') ? 'list' : 'all'
}

const types: Record<string, [string, string]> = {
  SonarSystem: ['声呐系统','#096686'], DesignCase: ['设计案例','#945213'], DesignConstraint: ['设计约束','#c44a58'],
  DesignParameter: ['设计参数','#c67519'], PerformanceIndicator: ['性能指标','#00858a'], Algorithm: ['算法','#14805d'],
  Component: ['部件','#3875ce'], StructuralModule: ['结构模块','#7455ae'], CADModelingStandard: ['建模标准','#52657c'],
  Entity: ['实体','#475569'],
}
const verbs: Record<string,string> = {
  INCLUDES:'包含', CONTAINS:'包含', USES:'使用', DEPENDS_ON:'依赖', CALCULATED_BY:'计算依据',
  CALCULATES:'计算', HAS_PARAMETER:'具有参数', HAS_COMPONENT:'具有部件', AFFECTS:'影响',
  CONSTRAINS:'约束', RELATED_TO:'关联', PART_OF:'属于', REQUIRES:'需要', APPLIES_TO:'适用于',
  HAS:'具有', HAS_REQUIREMENT:'具有需求', CONSTRAINED_BY:'受约束于', HAS_TYPICAL_VALUE:'典型值',
  RELATES_TO:'关联', CONNECTS:'连接', CONSIDER:'考虑', INVOLVES:'涉及', HAS_INDICATOR:'具有指标',
  IMPROVES:'改善', INFLUENCES:'影响', DETERMINES:'决定', IS_A:'属于', ACCOMMODATES:'容纳',
  CALCULATED_FROM:'由此计算', INCREASES:'增加', REDUCE:'降低', PROTECTS:'保护', PASSES_THROUGH:'经过',
  MOUNTED_ON:'安装于', LOCATED_AT:'位于', IS_PART_OF:'属于', AVOIDS:'避免',
  HAS_CONSTRAINT:'具有约束', CONSISTS_OF:'组成部分', BELONGS_TO:'属于', DEFINED_BY:'定义依据',
}

export function nodeId(n: GraphNode) { return n.label + ':' + n.key }
export function title(n: GraphNode) { return n.name || n.key }
export function typeName(label: string) { return types[label]?.[0] || label }
export function color(n: GraphNode) { return n.deprecated ? '#94a3b8' : types[n.label]?.[1] || '#475569' }
export function relation(raw?: string) { return raw ? verbs[raw] ?? raw : '关联' }

export interface Arc {
  from: GraphNode
  to: GraphNode
  raw?: string
  description?: string
}

/** 以标签与节点键联合定位。旧数据只给出键时，跨类型重名不猜测。 */
export function indexGraph(graph: GraphData) {
  const ids = new Map(graph.nodes.map(n => [nodeId(n), n]))
  const unique = new Map<string, GraphNode | undefined>()
  const byNode = new Map<string, Arc[]>()
  for (const n of graph.nodes) {
    unique.set(n.key, unique.has(n.key) ? undefined : n)
    byNode.set(nodeId(n), [])
  }
  const arcs: Arc[] = []
  for (const e of graph.edges) {
    const from = e.source_label ? ids.get(e.source_label + ':' + e.source) : unique.get(e.source)
    const to = e.target_label ? ids.get(e.target_label + ':' + e.target) : unique.get(e.target)
    if (!from || !to) continue
    const arc = { from, to, raw:e.rel_type, description:e.description }
    arcs.push(arc)
    byNode.get(nodeId(from))!.push(arc)
    if (from !== to) byNode.get(nodeId(to))!.push(arc)
  }
  const degree = (n: GraphNode) => byNode.get(nodeId(n))?.length ?? 0
  const hub = graph.center ? ids.get(nodeId(graph.center)) : [...graph.nodes].sort((a,b) => degree(b) - degree(a))[0]
  return { ids, arcs, byNode, degree, hub }
}

export function around(index: ReturnType<typeof indexGraph>, center: GraphNode) {
  const ids = new Set([nodeId(center)])
  for (const edge of index.byNode.get(nodeId(center)) ?? []) {
    ids.add(nodeId(edge.from))
    ids.add(nodeId(edge.to))
  }
  return {
    nodes: [...ids].map(id => index.ids.get(id)!),
    arcs: index.arcs.filter(a => ids.has(nodeId(a.from)) && ids.has(nodeId(a.to))),
  }
}
