import type {
  AnnotationRecord,
  BlocksPayload,
  FigureAnnotation,
  FigureCreatePayload,
  FigureDraftPayload,
  FileSearchPayload,
} from '../types'

/**
 * 混合标注 API 客户端。
 *
 * 约定：
 * - 所有请求使用相对路径（`/api/...`），由 Vite dev server 或同源后端代理；
 *   严禁在此处硬编码主机名或端口。
 * - `apiFetch` 统一处理 JSON、空响应与非 2xx 错误；
 *   面向用户的错误信息放在 `Error.message`，原始 detail 同时保留在 `detail`。
 * - FormData 请求不手动设置 Content-Type，交由浏览器生成 boundary。
 */

export class ApiError extends Error {
  /** HTTP 状态码；网络层失败时为 0。 */
  readonly status: number
  /** 后端返回的 detail / message 原文。 */
  readonly detail?: string

  constructor(message: string, status = 0, detail?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

/** 混合标注模块的独立网关前缀；Vite 去前缀后后端仍收到 /api/...。 */
const API_BASE = '/mix-api'

/** 把业务路径规范化为 `/mix-api/api/...` 形式。 */
export function apiUrl(path: string): string {
  const normalized = path.startsWith('/') ? path : `/${path}`
  const withApi =
    normalized === '/api' || normalized.startsWith('/api/')
      ? normalized
      : `/api${normalized}`
  return `${API_BASE}${withApi}`
}

/**
 * 判断请求是否被 AbortSignal 中止。
 * 浏览器抛出的可能是 DOMException（不是所有环境都继承 Error），
 * 也可能是普通 Error，因此按 `name` 判定而非 `instanceof`。
 */
function isAbortError(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { name?: unknown }).name === 'AbortError'
  )
}

function describeDetail(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (typeof item === 'string') return item
        if (item && typeof item === 'object' && 'msg' in item) {
          return String((item as { msg: unknown }).msg)
        }
        return JSON.stringify(item)
      })
      .filter(Boolean)
      .join('；')
  }
  if (value && typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return ''
    }
  }
  return ''
}

async function toApiError(response: Response): Promise<ApiError> {
  let detail = ''
  try {
    const raw = await response.text()
    if (raw.trim()) {
      try {
        const data = JSON.parse(raw) as { detail?: unknown; message?: unknown }
        detail = describeDetail(data?.detail ?? data?.message) || raw.trim()
      } catch {
        detail = raw.trim()
      }
    }
  } catch {
    // 响应体不可读时退化为状态码描述。
  }

  const message = detail || `请求失败（HTTP ${response.status}）`
  return new ApiError(message, response.status, detail || undefined)
}

/**
 * 发起请求并解析 JSON。
 * - 非 2xx：抛出 ApiError（message 为可直接展示的中文文案）。
 * - 204/205 或空响应：返回 undefined。
 * - 非 JSON 但可解析：尽力解析；否则按文本返回。
 */
export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')

  const body = init.body
  if (body != null && !(body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  let response: Response
  try {
    response = await fetch(apiUrl(path), { ...init, headers })
  } catch (error) {
    if (isAbortError(error)) {
      throw new ApiError(
        '请求超时，请稍后重试。',
        0,
        error instanceof Error ? error.message : undefined,
      )
    }
    throw new ApiError(
      '无法连接本地服务，请确认后端已启动。',
      0,
      error instanceof Error ? error.message : undefined,
    )
  }

  if (!response.ok) throw await toApiError(response)
  if (response.status === 204 || response.status === 205) return undefined as T

  const raw = await response.text()
  if (!raw.trim()) return undefined as T

  const contentType = response.headers.get('content-type') ?? ''
  if (contentType.includes('application/json')) {
    try {
      return JSON.parse(raw) as T
    } catch {
      throw new ApiError('服务端返回了无法解析的 JSON。', response.status)
    }
  }

  try {
    return JSON.parse(raw) as T
  } catch {
    return raw as unknown as T
  }
}

/**
 * 读取文件的块切分结果。
 * 后端在 blocks.json 缺失或 Markdown 哈希不匹配时会懒重建，因此这里直接使用结果。
 */
export async function fetchBlocks(fileId: string): Promise<BlocksPayload> {
  return apiFetch<BlocksPayload>(`/api/files/${encodeURIComponent(fileId)}/blocks`)
}

/**
 * 跨项目按文件名搜索（顶栏即时搜索）。
 *
 * 返回结构由后端契约固定：`total` 是全部命中数，`items` 最多 `limit` 条。
 * 错误语义与其它接口一致：非 2xx 抛 ApiError，message 可直接展示；
 * 调用方负责防抖与丢弃过期响应，这里不做缓存。
 */
export async function searchFiles(query: string, limit = 20): Promise<FileSearchPayload> {
  const params = new URLSearchParams({
    q: query,
    limit: String(limit),
  })
  return apiFetch<FileSearchPayload>(`/search/files?${params.toString()}`)
}

/* ============================================================
   AI 辅助标注（分析当前 canonical 文本，返回待复核的建议区间）
   ============================================================ */

/**
 * 单条 AI 建议。
 *
 * 偏移量以 canonical text（画布渲染后测得的纯文本）为基准，与手动标注一致，
 * 因此前端可以直接交给 `addAiSpans` 写入标注，不需要再做坐标换算。
 */
export interface AiAnnotationSuggestion {
  start: number
  end: number
  /** 建议片段原文；用于弹窗展示，画布上的 text 仍由 canonical text 截取。 */
  text: string
  label: string
  /** 该片段所属块 ID；后端未给出时省略。 */
  blockId?: string
}

/** 后端统计信息（仅用于展示，字段缺失时按 0 处理）。 */
export interface AiAnnotateStats {
  /** 本次分析携带的标签数量。 */
  labels: number
  /** 参与分析的文本块数量。 */
  blocks: number
  /** 调用模型的批次数。 */
  batches: number
  /** 模型返回的原始建议数。 */
  raw: number
  /** 通过校验的建议数。 */
  accepted: number
  /** 因与已有标注重叠被丢弃的数量。 */
  skipped_overlap: number
}

/** `POST /api/files/{file_id}/ai-annotate` 的响应。 */
export interface AiAnnotateResponse {
  suggestions: AiAnnotationSuggestion[]
  stats?: AiAnnotateStats
  /** 服务端耗时（毫秒）。 */
  elapsed_ms?: number
  /** 本次使用的模型名。 */
  model?: string
}

function toAiCount(value: unknown): number {
  const num = Number(value)
  return Number.isFinite(num) && num > 0 ? Math.floor(num) : 0
}

/**
 * 归一化单条建议。
 *
 * 前端再做一次校验的原因：该接口由后端并行开发，字段类型或取值范围仍可能漂移；
 * 建议属于“可丢弃”的数据（丢弃后用户手动标注即可），绝不能因为一条脏数据打崩弹窗。
 */
function normalizeAiSuggestion(value: unknown): AiAnnotationSuggestion | null {
  if (!value || typeof value !== 'object') return null
  const record = value as Record<string, unknown>
  const start = Math.floor(Number(record.start))
  const end = Math.floor(Number(record.end))
  const label = typeof record.label === 'string' ? record.label.trim() : ''
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null
  if (start < 0 || end <= start || !label) return null

  const suggestion: AiAnnotationSuggestion = {
    start,
    end,
    text: typeof record.text === 'string' ? record.text : '',
    label,
  }
  const blockId = typeof record.blockId === 'string' ? record.blockId.trim() : ''
  if (blockId) suggestion.blockId = blockId
  return suggestion
}

function normalizeAiStats(value: unknown): AiAnnotateStats | undefined {
  if (!value || typeof value !== 'object') return undefined
  const record = value as Record<string, unknown>
  return {
    labels: toAiCount(record.labels),
    blocks: toAiCount(record.blocks),
    batches: toAiCount(record.batches),
    raw: toAiCount(record.raw),
    accepted: toAiCount(record.accepted),
    skipped_overlap: toAiCount(record.skipped_overlap),
  }
}

/**
 * 让后端分析当前文本，返回待人工复核的建议区间。
 *
 * 该请求可能耗时数十秒，调用方必须自行维护 loading 态；
 * 失败时抛出 ApiError，`message` 已是可展示的中文文案（后端 detail 原文）。
 */
export async function aiAnnotate(
  fileId: string,
  text: string,
): Promise<AiAnnotateResponse> {
  const payload = await apiFetch<Record<string, unknown>>(
    `/api/files/${encodeURIComponent(fileId)}/ai-annotate`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    },
  )

  const rawSuggestions = Array.isArray(payload?.suggestions) ? payload.suggestions : []
  const suggestions = rawSuggestions
    .map(normalizeAiSuggestion)
    .filter((item): item is AiAnnotationSuggestion => item !== null)

  const elapsed = Number(payload?.elapsed_ms)
  return {
    suggestions,
    stats: normalizeAiStats(payload?.stats),
    elapsed_ms: Number.isFinite(elapsed) && elapsed >= 0 ? Math.round(elapsed) : undefined,
    model: typeof payload?.model === 'string' ? payload.model.trim() : undefined,
  }
}

/* ============================================================
   全局标注统计（左上角信息条）
   ============================================================ */

/**
 * 单个全局文件分类标签的统计。
 *
 * 后端会把目录中所有标签（含使用数为 0 的）一并返回：
 * - `documents`：带该标签的文件数（不要求已标注）；
 * - `knowledge / figures / formulas / entries`：这些文件的标注统计，
 *   其中 `formulas` 是 `figures` 中 kind=formula 的数量，
 *   `entries = knowledge + figures`（公式已包含在 figures 内）。
 */
export interface FileTagSummary {
  name: string
  documents: number
  knowledge: number
  figures: number
  formulas: number
  entries: number
}

/**
 * `GET /api/stats/annotation-summary` 的响应。
 * `entries` 是「文本实体 + 图表/公式」的合计，由后端给出；缺失时前端按分项求和兜底。
 */
export interface AnnotationSummary {
  /** 覆盖的项目数。 */
  projects: number
  /** 已标注文档数。 */
  documents: number
  /** 文本实体条数。 */
  knowledge: number
  /** 图表 / 公式份数（含公式）。 */
  figures: number
  /** 图表 / 公式中 kind=formula 的数量，已包含在 figures 与 entries 内。 */
  formulas: number
  /** 多模态知识总量（= knowledge + figures）。 */
  entries: number
  /** 按全局文件分类标签拆分的统计；老后端缺失时按空数组处理。 */
  file_tags: FileTagSummary[]
}

/** 统计字段归一化：只接受有限的正数，非法值按 0 处理，避免把 NaN 渲染到界面。 */
function toStatCount(value: unknown): number {
  const num = Number(value)
  return Number.isFinite(num) && num > 0 ? Math.floor(num) : 0
}

/**
 * 归一化单个标签统计：名称为空或非字符串的条目直接丢弃，
 * 数字字段缺失/非法一律按 0 处理。
 */
function normalizeFileTagSummary(value: unknown): FileTagSummary | null {
  if (!value || typeof value !== 'object') return null
  const record = value as Record<string, unknown>
  const name = typeof record.name === 'string' ? record.name.trim() : ''
  if (!name) return null
  const knowledge = toStatCount(record.knowledge)
  const figures = toStatCount(record.figures)
  return {
    name,
    documents: toStatCount(record.documents),
    knowledge,
    figures,
    formulas: toStatCount(record.formulas),
    entries: toStatCount(record.entries) || knowledge + figures,
  }
}

/**
 * 把响应整理成固定结构的统计对象。
 *
 * 之所以前端再做一层归一化：该接口是后加的可选能力（旧后端返回 404），
 * 且未来字段可能增减；统计条属于装饰性信息，绝不能因为字段缺失把页面打崩。
 */
function normalizeAnnotationSummary(payload: unknown): AnnotationSummary {
  const record =
    payload !== null && typeof payload === 'object'
      ? (payload as Record<string, unknown>)
      : {}
  const knowledge = toStatCount(record.knowledge)
  const figures = toStatCount(record.figures)
  const fileTags: FileTagSummary[] = []
  const seen = new Set<string>()
  if (Array.isArray(record.file_tags)) {
    for (const item of record.file_tags) {
      const tag = normalizeFileTagSummary(item)
      if (!tag || seen.has(tag.name)) continue
      seen.add(tag.name)
      fileTags.push(tag)
    }
  }
  return {
    projects: toStatCount(record.projects),
    documents: toStatCount(record.documents),
    knowledge,
    figures,
    formulas: toStatCount(record.formulas),
    entries: toStatCount(record.entries) || knowledge + figures,
    file_tags: fileTags,
  }
}

/**
 * 读取全局标注统计。
 *
 * 失败语义交给调用方：旧后端没有该接口时会抛 404 的 ApiError，
 * 调用方应静默隐藏统计条，不要把它当成页面级错误展示。
 */
export async function fetchAnnotationSummary(): Promise<AnnotationSummary> {
  const payload = await apiFetch<Partial<AnnotationSummary>>(
    '/api/stats/annotation-summary',
  )
  return normalizeAnnotationSummary(payload)
}

/* ============================================================
   全局文件分类标签目录
   ============================================================ */

/**
 * 归一化标签字符串数组：只接受非空字符串并去重，保留后端给出的顺序。
 *
 * 标签目录与文件标签都属于外围能力（旧后端没有对应接口），
 * 返回值即使混入脏数据也只应被丢弃，不能把列表渲染打崩。
 */
function toStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of value) {
    if (typeof item !== 'string') continue
    const name = item.trim()
    if (!name || seen.has(name)) continue
    seen.add(name)
    result.push(name)
  }
  return result
}

/** 统一从 `{ tags }` / `{ file_tags }` 响应里取字符串数组。 */
function tagsFromPayload(payload: unknown, key: 'tags' | 'file_tags'): string[] {
  if (!payload || typeof payload !== 'object') return []
  return toStringArray((payload as Record<string, unknown>)[key])
}

/** 读取全局文件分类标签目录；旧后端没有该接口时会抛 404 的 ApiError。 */
export async function fetchFileTags(): Promise<string[]> {
  const payload = await apiFetch<{ tags?: unknown }>('/api/file-tags')
  return tagsFromPayload(payload, 'tags')
}

/** 新建标签并返回最新目录；重名 409、名称非法 400 时抛 ApiError。 */
export async function createFileTag(name: string): Promise<string[]> {
  const payload = await apiFetch<{ tags?: unknown }>('/api/file-tags', {
    method: 'POST',
    body: JSON.stringify({ name }),
  })
  return tagsFromPayload(payload, 'tags')
}

/** 删除标签并返回最新目录；仍被文件使用 409（detail 为后端说明）。 */
export async function deleteFileTag(name: string): Promise<string[]> {
  const payload = await apiFetch<{ tags?: unknown }>(
    `/api/file-tags/${encodeURIComponent(name)}`,
    { method: 'DELETE' },
  )
  return tagsFromPayload(payload, 'tags')
}

/** 覆盖设置某个文件的分类标签，返回服务端归一化后的 `file_tags`。 */
export async function setFileTags(fileId: string, tags: string[]): Promise<string[]> {
  const payload = await apiFetch<{ file_tags?: unknown }>(
    `/api/files/${encodeURIComponent(fileId)}/file-tags`,
    {
      method: 'PATCH',
      body: JSON.stringify({ tags }),
    },
  )
  return tagsFromPayload(payload, 'file_tags')
}

/* ============================================================
   跨项目标签目录
   ============================================================ */

export interface LabelCatalogEntry {
  label: string
  /** 有多少个项目的字典包含该标签。 */
  project_count: number
  /** 跨项目被标注引用的总条数。 */
  usage_count: number
}

/**
 * 汇总所有项目的实体标签（可按当前项目排除）。
 * 打开「导入标签」弹窗时调用一次。
 */
export async function fetchLabelCatalog(
  excludeProjectId?: string,
): Promise<LabelCatalogEntry[]> {
  const query = excludeProjectId
    ? `?exclude=${encodeURIComponent(excludeProjectId)}`
    : ''
  const payload = await apiFetch<{ labels?: LabelCatalogEntry[] }>(
    `/api/labels/catalog${query}`,
  )
  return Array.isArray(payload?.labels) ? payload.labels : []
}

/* ============================================================
   图表（拖框截图）
   ============================================================ */

/**
 * 截图的访问地址。
 * 后端记录里存的是 `assets/figures/<name>`，路由只接受单层文件名，
 * 因此这里只取最后一段并编码，避免把目录结构带进 URL。
 */
export function figureAssetUrl(fileId: string, assetPath: string): string | null {
  const name = String(assetPath || '')
    .replace(/\\/g, '/')
    .split('/')
    .pop()
    ?.trim()
  if (!fileId || !name) return null
  return apiUrl(
    `/api/files/${encodeURIComponent(fileId)}/figure-assets/${encodeURIComponent(name)}`,
  )
}

export interface CaptionOcrLine {
  text: string
  score: number
}

export interface CaptionOcrResult {
  /** 建议标题（图 3 XXXX / 表 2 XXXX）；未识别到时为空串。 */
  caption: string
  /** 整张截图的 OCR 文本，便于用户核对。 */
  text: string
  lines: CaptionOcrLine[]
}

/**
 * 对刚框选的截图做小图 OCR，自动建议图表标题。
 *
 * 属于“锦上添花”：失败时调用方只需降级为手动填写，不能阻塞创建流程。
 */
export async function recognizeFigureCaption(
  fileId: string,
  blob: Blob,
): Promise<CaptionOcrResult> {
  const form = new FormData()
  form.append('file', blob, 'figure-region.png')
  return apiFetch<CaptionOcrResult>(
    `/api/files/${encodeURIComponent(fileId)}/figure-caption-ocr`,
    { method: 'POST', body: form },
  )
}

/** 创建图表：multipart 上传 PNG + JSON 元数据，返回服务端生成的完整记录。 */
export async function createFigure(
  fileId: string,
  blob: Blob,
  meta: FigureCreatePayload,
): Promise<FigureAnnotation> {
  // 显式构造白名单，避免调用方透传多余字段（后端 FigureCreate 只接受这些键）。
  const payload: FigureCreatePayload = {
    kind: meta.kind,
    caption: meta.caption,
    note: meta.note,
    page: meta.page,
    bbox: meta.bbox,
  }
  const form = new FormData()
  // 上传文件名只是给服务端的提示，真正的资产名由后端按 kind 前缀生成；
  // 这里按类型给出可读名字，便于排查 multipart 日志。
  const fileName =
    payload.kind === 'table' ? 'table.png' : payload.kind === 'formula' ? 'formula.png' : 'figure.png'
  form.append('file', blob, fileName)
  form.append('meta', JSON.stringify(payload))
  return apiFetch<FigureAnnotation>(`/api/files/${encodeURIComponent(fileId)}/figures`, {
    method: 'POST',
    body: form,
  })
}

/** 修改图表元数据；后端不接受 kind/page/bbox 变更。 */
export async function updateFigure(
  fileId: string,
  figureId: string,
  changes: FigureDraftPayload,
): Promise<FigureAnnotation> {
  // PATCH 只接受 caption/note；kind 属于创建期属性，page/bbox 是定位信息，
  // 这里显式构造请求体，避免未来类型扩展时把不可变字段误发给后端。
  const body = {
    caption: changes.caption,
    note: changes.note,
  }
  return apiFetch<FigureAnnotation>(
    `/api/files/${encodeURIComponent(fileId)}/figures/${encodeURIComponent(figureId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  )
}

/** 删除图表记录与截图资产（后端返回 204）。 */
export async function deleteFigure(fileId: string, figureId: string): Promise<void> {
  await apiFetch<void>(
    `/api/files/${encodeURIComponent(fileId)}/figures/${encodeURIComponent(figureId)}`,
    { method: 'DELETE' },
  )
}

/**
 * 只读取图表列表。
 * 图表记录随 annotations 一起返回，这里不替换整个标注对象，
 * 避免触发 MarkdownAnnotator 的“标注重新加载”而丢失未保存的编辑。
 */
export async function fetchFigures(fileId: string): Promise<FigureAnnotation[]> {
  const record = await apiFetch<AnnotationRecord>(
    `/api/files/${encodeURIComponent(fileId)}/annotations`,
  )
  return Array.isArray(record?.figures) ? record.figures : []
}

function sanitizeFileName(name: string, fallback = 'project'): string {
  const cleaned = name
    .replace(/[\\/:*?"<>|]/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/, '')
  return cleaned || fallback
}

/**
 * 把 Blob 作为附件触发浏览器下载。
 *
 * 三种导出（项目 ZIP / 标注 Excel / 标注版 PDF）共用同一套
 * blob → objectURL → 临时 `<a>` → 延迟 revoke 流程，
 * 新增导出时只需准备 Blob 与文件名，避免复制容易写错的 DOM 操作。
 */
function triggerBlobDownload(blob: Blob, fileName: string): void {
  const objectUrl = URL.createObjectURL(blob)
  try {
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = fileName
    link.rel = 'noopener'
    document.body.appendChild(link)
    link.click()
    link.remove()
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
  }
}

/** 下载项目 ZIP，文件名使用项目名。 */
export async function downloadProjectZip(projectId: string, projectName: string): Promise<void> {
  let response: Response
  try {
    response = await fetch(apiUrl(`/projects/${encodeURIComponent(projectId)}/export-zip`), {
      headers: { Accept: 'application/zip, application/octet-stream' },
    })
  } catch (error) {
    throw new ApiError(
      '无法连接本地服务，导出失败。',
      0,
      error instanceof Error ? error.message : undefined,
    )
  }

  if (!response.ok) throw await toApiError(response)

  triggerBlobDownload(await response.blob(), `${sanitizeFileName(projectName)}.zip`)
}

/** 两位补零，仅用于文件名时间戳。 */
function pad2(value: number): string {
  return value < 10 ? `0${value}` : String(value)
}

/**
 * 生成本地时间戳 `yyyyMMdd_HHmmss`。
 * 刻意不引入日期库：这里只需要一个稳定、可排序、无时区歧义的文件名片段。
 */
function timestampForFileName(date = new Date()): string {
  const ymd = `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}`
  const hms = `${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}`
  return `${ymd}_${hms}`
}

/**
 * 从 Content-Disposition 中解析文件名（可选增强）。
 * 后端可能返回 `filename*=UTF-8''%E6%B7%B7...xlsx` 或 `filename="..."`；
 * 解析失败时返回 null，由调用方回退到本地生成的文件名。
 */
function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null

  // RFC 5987 编码形式优先：它能正确表达中文文件名。
  const extended = /filename\*=UTF-8''([^;]+)/i.exec(header)
  if (extended) {
    try {
      const decoded = decodeURIComponent(extended[1].trim())
      return decoded || null
    } catch {
      // 非法百分号编码：继续尝试普通 filename。
    }
  }

  const plain = /filename="?([^";]+)"?/i.exec(header)
  if (!plain) return null
  const name = plain[1].trim()
  return name || null
}

/**
 * 下载所选项目的标注明细 Excel；文件名带时间戳，避免多次导出互相覆盖。
 *
 * 下载动作复用 `triggerBlobDownload`（与 ZIP / 标注版 PDF 导出共用同一套清理方式）。
 * 不使用 `apiFetch`，因为它按 JSON 解析响应体。
 */
export async function downloadProjectExcel(projectIds: string[]): Promise<void> {
  // UI 会在未选项目时禁用提交，这里再兜一层，避免发出必然 422 的请求。
  const ids = Array.from(new Set(projectIds.filter((id) => Boolean(id))))
  if (ids.length === 0) return

  let response: Response
  try {
    response = await fetch(apiUrl('/projects/export-excel'), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept:
          'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/octet-stream',
      },
      body: JSON.stringify({ project_ids: ids }),
    })
  } catch (error) {
    throw new ApiError(
      '无法连接本地服务，导出失败。',
      0,
      error instanceof Error ? error.message : undefined,
    )
  }

  if (!response.ok) throw await toApiError(response)

  const fileName =
    filenameFromDisposition(response.headers.get('content-disposition')) ??
    `混合标注标注明细_${timestampForFileName()}.xlsx`
  triggerBlobDownload(await response.blob(), fileName)
}

/**
 * 去掉末尾的 `.pdf` 后缀（大小写不敏感）。
 * 只删除最后一个后缀，其余 `.` 保留在文件名里，便于保留标准号等原始信息。
 */
function stripPdfExtension(fileName: string): string {
  return fileName.replace(/\.pdf\s*$/i, '')
}

/**
 * 仅解析 Content-Disposition 中 RFC 5987 的 `filename*=UTF-8''...`。
 *
 * 普通 `filename` 里的中文在部分后端/代理组合下会按 Latin-1 透传成乱码，
 * 因此标注版 PDF 只在能正确解码时采用响应头文件名，否则回退到本地推导名，
 * 保证中文文件名稳定可读。
 */
function filenameStarFromDisposition(header: string | null): string | null {
  if (!header) return null
  const extended = /filename\*=UTF-8''([^;]+)/i.exec(header)
  if (!extended) return null
  try {
    return decodeURIComponent(extended[1].trim()) || null
  } catch {
    return null
  }
}

/**
 * 下载当前文件的「标注版 PDF」（原 PDF + 标注叠加）。
 *
 * 首次请求时后端需要先对当前文件做 OCR，可能耗时 30–90 秒：
 * 这里刻意不设置 fetch 超时（也没有 AbortSignal），由浏览器等待请求完成；
 * 调用方必须维护 loading 态并禁用重复点击。
 * 不使用 `apiFetch`，因为它按 JSON 解析响应体。
 */
export async function downloadFileOverlayPdf(
  fileId: string,
  fileName: string,
): Promise<void> {
  const url = apiUrl(`/files/${encodeURIComponent(fileId)}/overlay-pdf`)
  // 第一次请求：等待后端生成完成并校验错误（失败时抛 ApiError，由页面提示）。
  let response: Response
  try {
    response = await fetch(url, {
      headers: { Accept: 'application/pdf, application/octet-stream' },
    })
  } catch (error) {
    throw new ApiError(
      '无法连接本地服务，导出失败。',
      0,
      error instanceof Error ? error.message : undefined,
    )
  }

  if (!response.ok) throw await toApiError(response)

  const fallbackName = `${sanitizeFileName(stripPdfExtension(fileName), '文件')}_标注版.pdf`
  const downloadName =
    filenameStarFromDisposition(response.headers.get('content-disposition')) ?? fallbackName
  // 生成已确认成功；丢弃这次响应体，避免在大 PDF 上空占内存。
  try {
    await response.body?.cancel()
  } catch {
    // 响应体取消失败不影响后续原生下载
  }

  // 第二次：用浏览器原生下载（a[href] 指向接口，响应带 Content-Disposition: attachment），
  // 让浏览器下载管理器接管：下载栏/下载气泡可见、可「在文件夹中显示」，
  // 浏览器开启「下载前询问保存位置」时会弹出另存为对话框。
  // 第二次请求会命中后端 OCR 缓存，通常 1-2 秒即可返回。
  const downloadUrl = `${url}${url.includes('?') ? '&' : '?'}_=${Date.now()}`
  const link = document.createElement('a')
  link.href = downloadUrl
  link.download = downloadName
  link.rel = 'noopener'
  document.body.appendChild(link)
  link.click()
  link.remove()
}
