import type { MemoryKey, DesignConditions, ConditionKey } from './designMemory'
import { get, post } from './client'

/** IR 快照接口（contracts/ir/*.schema.json 对齐）。content 为 JSON 字符串，用 parseIr 解。 */
export interface IrEnvelope {
  ir_type: 'IR0' | 'IR1' | 'IR2' | 'IR3' | 'IR4' | 'IR5'
  version: number
  schema_version: string
  created_by: string
  invalidated: boolean
  content: string | unknown
}

// ---- IR1 ----
/** 检索引用（contracts/ir/ir1.schema.json knowledge_ref）。kind：doc=文档片段，graph=知识图谱实体（旧快照无 kind）。 */
export interface KnowledgeRef {
  doc_id: string
  location: string
  snippet?: string
  kb_id?: string
  kind?: 'doc' | 'graph'
}
export interface KbSelectionBase {
  kb_id: string
  kb_name: string
  /** Agent 路由探测命中数（manual 模式为 -1，无依据可展示） */
  hits: number
  selected: boolean
}
export interface KbSelection {
  mode: 'manual' | 'auto'
  bases: KbSelectionBase[]
  /** auto 模式全部零命中时回退全部库（如实标注，A-16） */
  fallback_all?: boolean
}
export type RetrievalStatus = 'document' | 'graph_only' | 'summary_only' | 'empty' | 'error'
export interface RetrievalTraceItem {
  query: string
  status: RetrievalStatus
  decision: 'candidate' | 'review'
  stop_reason: 'document_found' | 'no_new_evidence' | 'round_limit' | 'budget_limit' | 'unavailable'
  /** 从零开始，索引本次快照实际保留的 retrieved_context。 */
  evidence_indices: number[]
  attempts: {
    query: string
    level: string
    status: RetrievalStatus
    elapsed_ms: number
    document_count: number
    graph_count: number
  }[]
}
export interface Ir1 {
  objectives: { dimension: string; value: unknown; explicit: boolean }[]
  missing_items: string[]
  sub_queries: string[]
  retrieved_context: KnowledgeRef[]
  retrieval_trace?: RetrievalTraceItem[]

  /** 知识库选择留痕（PHASE-006 D6-3/D6-7；旧快照无此字段） */
  kb_selection?: KbSelection
}

// ---- IR2 ----
export type SourceType = 'formula' | 'case' | 'standard' | 'estimated' | 'retrieved'
export interface Ir2Param {
  usage_state?: 'missing' | 'reference' | 'inferred' | 'estimate' | 'blocked' | 'explicit' | 'confirmed' | 'formula' | 'standard'
  id: string
  name: string
  value: unknown
  unit: string
  source_type: SourceType
  source_ref: string
  derivation: string
  confidence: 'high' | 'medium'
  trace_id: string
}
export interface ParameterReview {
  is_formula_input?: boolean
  name: string
  reason: 'conflict' | 'unverified'
  candidates: {name: string; value: string; unit: string; source_ref: string; quote: string}[]
}
export interface MemoryReviewItem {
  id: string
  key: MemoryKey
  conditions?: DesignConditions
  scope_check?: {
    state: 'matched' | 'unknown' | 'changed'
    observed: DesignConditions
    changed: ConditionKey[]
    missing: ConditionKey[]
  }
  name: string
  value: string
  unit: string
  source_session_id: string
  source_ir2_version: number
  status: 'current' | 'matches' | 'different' | 'pending' | 'suggest'
  current?: { name: string; value: string; unit: string; source_ref: string }
}
export interface Ir2 {
  task_memory?: {
    context_gaps?: { component: string; fields: string[] }[]
    notes: { topic: string; quote: string; source_ref: string; start: number }[]
  }
  memory_review?: MemoryReviewItem[]
  context_usage?: {
    budget_chars: number
    used_chars: number
    entries: {
      index: number
      kind: 'document' | 'graph' | 'summary'
      source_chars: number
      sent_chars: number
      truncated_at_source: boolean
    }[]
  }
  parameter_reviews?: ParameterReview[]
  design_document: string
  /** 设备类型（T19.3，ADR-019 决策 2）：A1 初判/A2 权威继承；未识别省略（旧快照无字段） */
  device_type?: string
  parameters: Ir2Param[]
}

// ---- IR3 ----
/** 几何摘要（PHASE-007 T7.1；旧快照无此字段） */
export interface Ir3GeometrySummary {
  source: 'extracted' | 'extraction_failed'
  bbox_mm?: number[]
  volume_mm3?: number
  part_count?: number
  detail?: string
}
export interface Ir3Feature {
  feature_id: string
  segment: string
  geometry: {
    bbox_mm?: number[]
    volume_mm3?: number
    center_mm?: number[]
    linked_dim?: 0 | 1 | 2
    [key: string]: unknown
  }
  /** null=实测未联动（PHASE-007 放宽，A-16）；旧快照为非空字符串 */
  linked_param_id: string | null
}
/** T16.0 A0-4：建模参考来源（加法演进，旧快照无此字段）；语义见 contracts/ir/ir3.schema.json */
export interface Ir3ReferenceUsed {
  used: boolean
  ref_id?: string
  file?: string
  sha256?: string
  catalog_version?: string
  match_grade?: 'exact_type' | 'manual' | 'type_matched' | 'weak_keyword'
  score?: number
  generation_source?: 'deterministic_recipe' | 'fresh_llm' | 'cache_hit'
  prompt_version?: string
  rules_version?: string
  reason?: 'db_unavailable' | 'manual_none' | 'no_catalog' | 'no_match' | 'weak_filtered' | 'read_failed'
}
/** T18.2/T18.6：视觉校验旁路判词（ADR-017，加法演进旧快照无此字段）；warning 级参考信号非判分依据 */
export interface Ir3VisionCheck {
  status: 'checked' | 'skipped'
  /** skipped 原因（render_failed/vlm_failed） */
  detail?: string
  findings?: { item: string; severity: 'warning' | 'info'; detail: string }[]
  /** VLM 判词全文（人工可核对，A-16） */
  verdict_text?: string
  views_png?: { bucket: string; object_key: string; sha256?: string }
  model?: string
  checked_at?: string
}
export interface Ir3 {
  cadquery_script: string
  step_file: { bucket: string; object_key: string }
  features: Ir3Feature[]
  geometry_summary?: Ir3GeometrySummary
  reference_used?: Ir3ReferenceUsed
  /** T15.1：显示变换声明（ADR-014 §3，旧快照无此字段） */
  display_transforms?: Ir3DisplayTransform[]
  /** T15.2：声明制参数→对象映射（ADR-014 §2，旧快照无此字段） */
  param_mapping?: Ir3ParamMapping
  /** T18.2：视觉校验旁路判词（ADR-017，旧快照无此字段） */
  vision_check?: Ir3VisionCheck
}
/** T15.1：显示变换声明（ADR-014 §3，加法演进旧快照无此字段） */
export interface Ir3DisplayTransform {
  param_id?: string | null
  physical_mm: number
  visual_mm: number
  rule?: string
  reason?: string
}
/** T15.2：声明制参数→对象映射（ADR-014 §2，加法演进旧快照无此字段） */
export interface Ir3MappedParam {
  param_id: string
  dim_type: 'length' | 'diameter' | 'width' | 'height' | 'thickness' | 'other'
  measured_mm?: number | null
  /** T15.5：+wall_derived=壁厚环形推导+内孔面互证（ADR-014 §7） */
  measurement?: 'radius_derived' | 'bbox_axis' | 'bbox_axis_longest' | 'wall_derived' | 'none'
}
export interface Ir3MappedObject {
  object_id: string
  role: string
  feature_id?: string | null
  status: 'verified' | 'ambiguous' | 'unmatched'
  /** T15.4：+geometry_candidate=无声明路径唯一最优几何候选绑定（ADR-014 §6） */
  basis?: 'declared_tag' | 'geometry_unique' | 'symmetric_class' | 'geometry_candidate'
  symmetric_size?: number
  params: Ir3MappedParam[]
}
export interface Ir3ParamMapping {
  version: string
  /** T15.4：+geometry_candidates=无声明模型（旧 STEP）legacy 几何候选身份（ADR-014 §6） */
  identity_basis: 'declared_objects' | 'geometry_candidates'
  objects: Ir3MappedObject[]
}

// ---- IR4 ----
export type Severity = 'error' | 'warning' | 'info' | 'unverified'
export interface Ir4Issue {
  constraint_id: string
  severity: Severity
  message?: string
  related_params: string[]
  related_features: string[]
  suggestion?: 'back_to_A2' | 'back_to_A3'
}
export interface Ir4 {
  /** T14.4 三态：pass / fail / incomplete（应检未检）；旧快照两态仍合法 */
  overall: 'pass' | 'fail' | 'incomplete'
  issues: Ir4Issue[]
  /** CSR 约束满足率（T9.2）：旧快照无此字段；无有效检查时为 null（显示「—」） */
  csr?: number | null
  /** 验证覆盖率（T14.4）：旧快照无此字段；无必检项时为 null */
  coverage?: { checked: number; applicable: number; ratio: number | null } | null
}

// ---- IR5 ----
export interface Ir5Candidate {
  type: 'relation' | 'case' | 'constraint'
  payload: Record<string, unknown>
  dedup_status: 'new' | 'duplicate'
}
export interface Ir5 {
  candidates: Ir5Candidate[]
  writeback_status: 'pending' | 'confirmed' | 'written' | 'skipped'
}

// ---- 溯源链 ----
export interface TraceStep {
  step_no: number
  actor: string
  action: string
  ir_snapshot_id?: string
  payload?: Record<string, unknown>
  created_at: string
}
export interface TraceChain {
  trace_id: string
  steps: TraceStep[]
  context: {
    session_id?: string
    ir0_raw_text?: string
    ir1_objectives?: unknown
    ir1_retrieved_refs?: unknown
    ir2_param?: Record<string, unknown>
  }
}

// ---- 评审 ----
export interface ReviewRecord {
  id: string
  gate: string
  decision: string
  ir_snapshot_id?: string
  annotations: unknown[]
  /** T15.6/C-0 批准组合凭证（jsonb 字符串，'' = 组合契约前历史记录） */
  metadata?: string
  reviewer_id?: string
  /** 实际操作者用户名（后端 join users；历史缺失时前端回退短 id） */
  reviewer_name?: string
  decided_at: string
}

/** T15.6/C-0 批准版本组合（ADR-014 §5，review_records.metadata jsonb）——只读视图类型 */
export interface IrComboEntry {
  snapshot_id: string
  version: number
  content_sha256: string
  valid_at_decision?: string
}

export interface IrComboPolicy {
  ir4_overall?: string
  exception?: { granted: boolean; reason: string } | null
  unresolved?: { source: string; ref: string }[]
}

export interface IrReviewMetadata {
  contract?: string
  policy_version?: string
  snapshot_combo?: Partial<Record<'IR2' | 'IR3' | 'IR4', IrComboEntry>>
  combo_policy?: IrComboPolicy
}

export interface ReviewEffects {
  gate: string
  decision: string
  record_id: string
  resumed_to?: string
  rework_stage?: string
  invalidated?: string[]
  /** py-engine 回写响应对象；失败时为状态字符串 'failed'（决策已落库、IR5 保持 pending）。 */
  writeback?: unknown
}

/** content 可能是 JSON 字符串或对象（契约实现差异收敛处）。 */
export function parseIr<T>(env: IrEnvelope | undefined | null): T | null {
  if (!env) return null
  if (typeof env.content === 'string') {
    try {
      return JSON.parse(env.content) as T
    } catch {
      return null
    }
  }
  return (env.content as T) ?? null
}

/** 版本列表按版本降序，尚未生成时返回空数组。头版本失效后不能回退至旧版。 */
export async function getIrHead(sid: string, type: IrEnvelope['ir_type']) {
  const [head] = await get<Pick<IrEnvelope, 'version' | 'invalidated'>[]>(
    `/workflow/sessions/${sid}/irs/${type}/versions`,
  )
  return head && !head.invalidated ? head : null
}

export function getIr(sid: string, type: 'IR0' | 'IR1' | 'IR2' | 'IR3' | 'IR4' | 'IR5') {
  return get<IrEnvelope>(`/workflow/sessions/${sid}/irs/${type}`)
}

/** T15.6/C-2 读侧配套：按精确版本取快照（批准组合卡全参数 diff 用；历史/失效版本均可读）。 */
export function getIrVersion(sid: string, type: 'IR0' | 'IR1' | 'IR2' | 'IR3' | 'IR4' | 'IR5', version: number) {
  return get<IrEnvelope>(`/workflow/sessions/${sid}/irs/${type}/versions/${version}`)
}

export function getTrace(traceId: string) {
  return get<TraceChain>(`/trace/${traceId}`)
}

/** IR1 人工核对修订（T12.3，P2-10）：追加 IR1 新版本并重跑 A2（局部回环）。 */
export function reviseIr1(sid: string, body: {
  expected_ir1_version: number
  expected_ir2_version: number
  objectives: { dimension: string; value: unknown; explicit?: boolean }[]
  missing_items: string[]
  reason?: string
}) {
  return post<{ ir1_version: number; invalidated: string[]; objectives: number; a2_redispatched: boolean }>(
    `/cad/sessions/${sid}/irs/IR1/revisions`, body)
}

export function listReviews(sid: string) {
  return get<ReviewRecord[]>(`/workflow/sessions/${sid}/reviews`)
}

export function postReview(
  sid: string,
  gate: 'gate1' | 'gate2' | 'knowledge',
  body: {
    decision: 'approved' | 'rejected'
    annotations: unknown[]
    reworkStage?: string
    kbId?: string
    /** T14.6 审阅版本条件（外部审查问题 4c）：审阅人实际查看的快照版本——
     * 与裁决时刻最新不符时后端 409 SNAPSHOT_STALE（旧页面不能批准新模型）。 */
    expectedSnapshotVersion?: number
    /** T15.6/C-0（ADR-014 §5）：IR4 overall=fail 批准的显式人工例外（granted+reason 必填，
     * 仅 fail 可携带；缺失时后端 409 不得静默放行）。 */
    exceptionGranted?: boolean
    exceptionReason?: string
    /** T15.6/C-0 并发条件扩展：审阅人查看的 IR4 版本（gate2 批准校验，防冻结进过期校验报告）。 */
    expectedIr4Version?: number
  },
) {
  return post<ReviewEffects>(`/workflow/sessions/${sid}/reviews/${gate}`, body)
}

// ---- 会话运行日志（V11 session_logs 留存回放；实时 WS 流之外的持久层，A-12：权威记录仍是 IR 快照/溯源链） ----
export interface SessionLogRow {
  id: number
  level: 'debug' | 'info' | 'ok' | 'warn' | 'error'
  text: string
  /** 行类型（T10.3，V13）：log=普通运行日志；stage_duration=阶段耗时结构化行 */
  kind?: 'log' | 'stage_duration' | string
  created_at: string
}

export function getSessionLogs(sid: string) {
  return get<{ logs: SessionLogRow[] }>(`/logs/sessions/${sid}`)
}
