import { del, delWithBody, get, http, patch, post } from './client'

// ---- 知识库（PHASE-006 多库） ----
export interface KbBase {
  id: string
  name: string
  description?: string | null
  is_default: boolean
  documents?: number
  indexed?: number
  created_at?: string
  [k: string]: unknown
}

export function listBases() {
  return get<{ bases: KbBase[] }>('/kb/bases')
}

export function createBase(body: { name: string; description?: string; initial_doc_ids?: string[] }) {
  return post<{ base: KbBase; initial_docs: number }>('/kb/bases', body)
}

export function updateBase(baseId: string, body: { name?: string; description?: string }) {
  return patch<{ base: KbBase }>(`/kb/bases/${baseId}`, body)
}

/** 删库 = 解除归属（文档保留转未归库，D6-4）；默认库后端 400。 */
export function deleteBase(baseId: string) {
  return del<{ id: string; deleted: boolean; name: string; unassigned_docs: number }>(`/kb/bases/${baseId}`)
}

export function addBaseDocs(baseId: string, docIds: string[]) {
  return post<{ base_id: string; added: number }>(`/kb/bases/${baseId}/docs`, { doc_ids: docIds })
}

export function removeBaseDocs(baseId: string, docIds: string[]) {
  return delWithBody<{ base_id: string; removed: number }>(`/kb/bases/${baseId}/docs`, { doc_ids: docIds })
}

// ---- 文档 ----
export interface KbDocument {
  doc_id: string
  filename: string
  format: string
  status: string
  units?: number
  chunks?: number
  ocr_pages?: number
  ocr_pending?: number
  error?: string
  uploaded_at?: string
  pending?: number
  extractions?: number
  build_detail?: Record<string, string | Record<string, number>>
  bases?: { base_id: string; base_name: string }[]
}

export function listDocuments(opts?: { baseId?: string; unassigned?: boolean }) {
  const params: Record<string, unknown> = {}
  if (opts?.baseId) params.base_id = opts.baseId
  if (opts?.unassigned) params.unassigned = 'true'
  return get<{ documents: KbDocument[] }>('/kb/documents', params)
}

export async function uploadDocument(file: File, baseId?: string) {
  const form = new FormData()
  form.append('file', file)
  const url = baseId ? `/kb/documents?base_id=${encodeURIComponent(baseId)}` : '/kb/documents'
  const resp = await http.post(url, form, { timeout: 300_000 })
  return resp.data
}

export type CleanupStep = 'minio' | 'vectors' | 'graph'
export interface CleanupJob {
  doc_id: string
  filename: string
  remaining: CleanupStep[]
  attempts: number
  touched_at: string
}

interface CleanupResult {
  doc_id: string
  cleanup: Partial<Record<CleanupStep, true | number | 'shared' | 'pending'>>
  remaining: CleanupStep[]
}

export function deleteDocument(docId: string) {
  return del<Omit<CleanupResult, 'remaining'> & { deleted: boolean; remaining: CleanupStep[] | null }>(
    `/kb/documents/${encodeURIComponent(docId)}`)
}

export function listCleanupJobs() {
  return get<{ pending: CleanupJob[] }>('/kb/document-cleanups')
}

export function retryCleanup(docId: string) {
  return post<CleanupResult>(`/kb/document-cleanups/${encodeURIComponent(docId)}/retry`)
}

export function chunkDocument(docId: string, size?: number, overlap?: number) {
  return post<{ doc_id: string; chunks: number }>(`/kb/documents/${docId}/chunk`, { size, overlap })
}

export function startExtract(docId: string, entityTypes?: string[]) {
  return post<{ doc_id: string; task_id: string }>(`/kb/documents/${docId}/extract`, { entity_types: entityTypes })
}

export function getTask(taskId: string) {
  return get<{ task_id: string; state: string; result?: { doc_id: string; extractions: number }; error?: string }>(`/kb/extract/${taskId}`)
}

export function listExtractions(docId: string, status?: 'pending' | 'confirmed' | 'rejected') {
  return get<{ extractions: Record<string, unknown>[] }>(`/kb/documents/${docId}/extractions`, { status })
}

export function decideExtraction(extractionId: string, decision: 'confirmed' | 'rejected') {
  return patch<{ extraction_id: string; status: string }>(`/kb/extractions/${extractionId}`, { status: decision })
}

export function startBuild(docIds?: string[]) {
  return post<{ task_id: string; state: string }>(`/kb/build`, { doc_ids: docIds })
}

export interface BuildSummary {
  total: number
  indexed: number
  documents: { doc_id: string; error?: string; status?: string; detail?: KbDocument['build_detail'] }[]
}
export function getBuildTask(taskId: string) {
  return get<{ task_id: string; state: string; result?: BuildSummary; error?: string }>(`/kb/build/${taskId}`)
}

// ---- 三库 ----
export type RegistryKind = 'formulas' | 'constraints' | 'standards'
export interface RegistryRow {
  row_id?: string
  id?: string
  key?: string
  name?: string
  enabled?: boolean
  confidence?: string
  [k: string]: unknown
}

export function listRegistry(kind: RegistryKind) {
  return get<{ rows: RegistryRow[] }>(`/kb/registry/${kind}`)
}

export function createRegistryRow(kind: RegistryKind, fields: Record<string, unknown>) {
  return post<{ row_id: string }>(`/kb/registry/${kind}`, { fields })
}

export function updateRegistryRow(kind: RegistryKind, rowId: string, fields: Record<string, unknown>) {
  return patch<RegistryRow>(`/kb/registry/${kind}/${rowId}`, { fields })
}

export function deleteRegistryRow(kind: RegistryKind, rowId: string) {
  return del<{ deleted: boolean }>(`/kb/registry/${kind}/${rowId}`)
}

// ---- LLM 供应商 ----
export interface LlmProvider {
  name: string
  base_url: string
  model?: string
  priority?: number
  timeout_s?: number
  enabled?: boolean
  api_key_masked?: string
}

export function listProviders() {
  return get<{ providers: LlmProvider[] }>('/kb/llm-providers')
}

export function createProvider(body: { name: string; base_url: string; api_key: string; model?: string; priority?: number; timeout_s?: number; enabled?: boolean }) {
  return post<{ name: string }>('/kb/llm-providers', body)
}

export function updateProvider(name: string, fields: Record<string, unknown>) {
  return patch<{ name: string }>(`/kb/llm-providers/${name}`, fields)
}

export function deleteProvider(name: string) {
  return del<{ deleted: boolean }>(`/kb/llm-providers/${name}`)
}

// ---- 图谱 ----
export interface GraphNode {
  key: string
  label: string
  name?: string
  description?: string
  source_doc?: string
  source_session?: string
  deprecated?: boolean
  expression?: string
  params_json?: string
  context?: string
  revision?: number
  edited_at?: string
  original_name?: string
}

export interface GraphData {
  nodes: GraphNode[]
  edges: { source: string; target: string; source_label?: string; target_label?: string; rel_type?: string; description?: string }[]
  center?: GraphNode | null
  truncated?: boolean
}

export function getGraph(limit = 300, q = '') {
  return get<GraphData>('/kb/graph', { limit, q: q || undefined })
}

export function getNeighborhood(key: string, depth = 2, limit = 100, label?: string) {
  return get<GraphData>('/kb/graph/neighborhood', { key, depth, limit, label })
}

export function editGraphNode(key: string, body: Pick<GraphNode, 'label'|'name'|'description'|'revision'>) {
  return http.patch<{ node: GraphNode; embedded: boolean; invalidated: boolean }>(
    '/kb/graph/nodes/' + encodeURIComponent(key), body, { timeout: 120_000 },
  ).then(r => r.data)
}

export function getSourceDocument(id: string) {
  return get<{ document: KbDocument & { parsed_units?: { location: string; text: string }[] } }>(
    '/kb/documents/' + encodeURIComponent(id),
  )
}

// ---- 引用解析（PHASE-006 T6.6 命中原文预览） ----
export interface KbRef {
  doc_id: string
  filename: string
  location: string
  text: string | null
  bases: string[]
}

export function getKbRef(docId: string, location: string) {
  return get<KbRef>('/kb/refs', { doc_id: docId, location })
}

// ---- 状态（系统管理页） ----
export interface KbStatus {
  kb_levels_enabled?: boolean
  graphrag_sdk?: boolean
  dynamic_corpus_chunks?: number
  documents?: number
  chunks?: number
  extractions_confirmed?: number
  extractions_pending?: number
  vector_available?: boolean
  neo4j_available?: boolean
  [k: string]: unknown
}

export function getKbStatus() {
  return get<KbStatus>('/kb/status')
}

// ---- U3.10 知识检索（包装三级降级检索；分数仅向量级真实存在） ----

export interface KbSearchHit {
  key?: string
  label?: string
  doc_id: string
  doc_name: string
  location: string
  text: string
  score: number | null
  /** T17.2（ADR-016 §2）：融合级命中路名（如 ["bm25","vector"]）；单路级为 null */
  paths?: string[] | null
  /** T17.3（ADR-016 §3）：融合混排中的图谱实体项 kind="graph"；chunk 项为 null */
  kind?: string | null
}

export interface KbSearchResult {
  level: string
  ok: boolean
  degraded_from: string[]
  elapsed_ms: number
  hits: KbSearchHit[]
  refs: Array<{ doc_id: string; location: string }>
}

export function searchKb(body: { query: string; kb_ids?: string[] | null }) {
  return http.post<KbSearchResult>('/kb/search', body, { timeout: 120_000 }).then(r => r.data)
}

// ---- 批量录入（T11.4 军标规模化：batch upsert + xlsx/csv 导入，admin） ----
export interface BatchResult {
  total: number
  inserted: number
  updated: number
  errors: { row: number; key?: string; error: string }[]
  dry_run?: boolean
}

export interface ImportPreview {
  rows: Record<string, unknown>[]
  problems: { row: number; error: string }[]
  dry_run: boolean
}

export function batchRegistryRows(kind: RegistryKind, rows: Record<string, unknown>[]) {
  return post<BatchResult>(`/kb/registry/${kind}/batch`, { rows })
}

export async function importRegistryFile(kind: RegistryKind, file: File, dryRun: boolean) {
  const form = new FormData()
  form.append('file', file)
  const resp = await http.post<ImportPreview & BatchResult>(
    `/kb/registry/${kind}/import`, form,
    { params: { dry_run: dryRun }, headers: { 'Content-Type': 'multipart/form-data' } })
  return resp.data
}
