import { get, getBlob, http, patch, post } from './client'

// ---- 参考代码范例库（T16.1 B1，ADR-015：ref_scripts 表 V21 + MinIO ref-scripts 桶）----
// 状态机 pending|active|disabled：检索只读 active；pending 激活走 confirm；无删除（撤回走状态）。

export type RefScriptStatus = 'pending' | 'active' | 'disabled'
export type RefScriptKind = 'script' | 'recipe'

/** T19.5 上传自动验证报告（validation jsonb；结构由验证器定义，status 恒在） */
export interface RefValidation {
  status?: 'running' | 'passed' | 'failed'
  kind?: RefScriptKind
  error?: string
  [k: string]: unknown
}

export interface RefScriptRow {
  id: string
  ref_id: string
  version: number
  file_name: string
  title?: string | null
  description?: string | null
  domain?: string | null
  domain_rules?: string | null
  sonar_types: string[]
  keywords: string[]
  bucket: string
  object_key: string
  content_sha256: string
  status: RefScriptStatus
  source_type: 'catalog_import' | 'manual_upload' | 'deposit'
  source_note?: string | null
  created_by?: string | null
  created_at: string
  updated_at: string
  /** 条目类型（T19.5，ADR-019 决策 1）：script=成品脚本 | recipe=参数化配方（旧行缺省 script） */
  kind?: RefScriptKind
  /** 上传自动验证报告（T19.5）：running→passed/failed；旧行/文件源导入为 null */
  validation?: RefValidation | null
  [k: string]: unknown
}

export interface RefImportItem {
  ref_id: string
  file: string
  action: 'created' | 'unchanged' | 'error'
  row_id?: string
  version?: number
  status?: string
  content_sha256?: string
  error?: string
}

export function listRefScripts(refId?: string) {
  const params: Record<string, unknown> = {}
  if (refId) params.ref_id = refId
  return get<{ rows: RefScriptRow[] }>('/kb/references', params)
}

export function getRefContent(rowId: string) {
  return get<{ row_id: string; ref_id: string; version: number; file_name: string; content: string; content_sha256: string; sha256_match: boolean }>(
    `/kb/references/${rowId}/content`,
  )
}

// ---- T17.5/T17.6（ADR-016 §5）：图片检索 + 范例三视图 ----

export interface RefImageMatch {
  ref_id: string
  score: number
  /** 入库 caption 全文（人工核对入口，A-16 可读） */
  caption: string
  active: boolean
}

/** 图片检索范例：装备图/草图 → VLM caption → 视觉向量同空间检索（视觉通道关闭时 409）。 */
export async function searchRefByImage(file: File, topK = 5) {
  const form = new FormData()
  form.append('image', file)
  const resp = await http.post(`/kb/references/search-by-image?top_k=${topK}`, form, {
    timeout: 180_000,
  })
  return resp.data as { matches: RefImageMatch[]; caption: string; detail: string }
}

/** 范例三视图 PNG（blob URL；404=暂无三视图，调用方如实呈现）。 */
export async function getRefViewsUrl(rowId: string): Promise<string | null> {
  try {
    const { blob } = await getBlob(`/kb/references/${rowId}/views`)
    return URL.createObjectURL(blob)
  } catch {
    return null
  }
}

/** 上传登记新脚本/新版本（multipart）→ pending + 异步自动验证（T19.5）。 */
export async function uploadRefScript(
  file: File,
  meta: {
    ref_id?: string
    title?: string
    description?: string
    domain?: string
    domain_rules?: string
    sonar_types?: string[]
    keywords?: string[]
    kind?: RefScriptKind
  },
) {
  const form = new FormData()
  form.append('file', file)
  if (meta.ref_id) form.append('ref_id', meta.ref_id)
  if (meta.title) form.append('title', meta.title)
  if (meta.description) form.append('description', meta.description)
  if (meta.domain) form.append('domain', meta.domain)
  if (meta.domain_rules) form.append('domain_rules', meta.domain_rules)
  for (const t of meta.sonar_types ?? []) form.append('sonar_types', t)
  for (const k of meta.keywords ?? []) form.append('keywords', k)
  if (meta.kind) form.append('kind', meta.kind)
  const resp = await http.post('/kb/references', form)
  return resp.data as { row: RefScriptRow; validation_dispatched: boolean }
}

/** 元数据编辑 + 启停（active↔disabled；pending 激活须走 confirm）。 */
export function patchRefScript(
  rowId: string,
  body: {
    title?: string
    description?: string
    domain?: string
    domain_rules?: string
    sonar_types?: string[]
    keywords?: string[]
    status?: 'active' | 'disabled'
  },
) {
  return patch<{ row: RefScriptRow }>(`/kb/references/${rowId}`, body)
}

/** 人工确认入库（pending→active；同 ref_id 其余 active 自动停用，单活互斥）。 */
export function confirmRefScript(rowId: string) {
  return post<{ row: RefScriptRow }>(`/kb/references/${rowId}/confirm`)
}

/** 文件源幂等导入（hash/内容/状态对照报告；导入不自动确认）。 */
export function importRefCatalog(dir?: string) {
  return post<{
    source_dir: string
    catalog_version: string
    items: RefImportItem[]
    created: number
    unchanged: number
  }>('/kb/references/import-catalog', dir ? { dir } : {})
}

// ---- B3 候选沉淀（T16.3，ADR-015 v1.1 §9）：真实 gate2 批准 → pending 范例候选 ----

/** 沉淀候选（扫描结果条目）：depositable=false 时 reason 如实（A-16）。 */
export interface DepositCandidate {
  session_id: string
  record_id: string
  session_title?: string | null
  decided_at?: string | null
  reviewer_id?: string | null
  depositable: boolean
  ir3_version?: number
  ir4_overall?: string
  script_sha256?: string
  ref_id?: string
  already_deposited?: boolean
  existing_row?: RefScriptRow | null
}

export interface DepositBlocked {
  session_id: string
  record_id: string
  session_title?: string | null
  decided_at?: string | null
  reason: string
  detail?: unknown
}

/** 扫描可沉淀的 gate2 批准会话（判定链+组合校验+质量门+幂等对照；不含重放）。 */
export function listDepositCandidates(limit = 50) {
  return get<{ candidates: DepositCandidate[]; blocked: DepositBlocked[] }>(
    '/kb/references/deposit-candidates',
    { limit },
  )
}

/** 执行沉淀：真沙箱重放（失败 409 不落行）→ pending 行 + 凭证；同内容幂等返回既有行。 */
export function depositFromRecord(sessionId: string, recordId: string) {
  return post<{ already: boolean; row: RefScriptRow; ref_id: string; script_sha256: string }>(
    '/kb/references/deposit',
    { session_id: sessionId, record_id: recordId },
  )
}

/** T19.3（ADR-019 决策 2）：gate1 配方覆盖预览——device_type 元数据匹配 active recipe 条目，
 *  返回参数需求与覆盖状态（审阅页显示：类型跑偏与缺参 gate1 确定性可见）。 */
export interface RecipeCoverage {
  matched: boolean
  device_type: string
  ref_id?: string
  title?: string
  required?: Array<{ id?: string; name?: string; unit?: string }>
  bound?: Record<string, number>
  missing?: string[]
  covered?: boolean
  reason?: string
  error?: string
}

export function previewRecipeCoverage(body: {
  device_type: string
  ir2_parameters: object[]
}) {
  return post<RecipeCoverage>('/kb/references/recipe-coverage', body)
}
