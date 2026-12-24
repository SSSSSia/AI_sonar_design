import { get } from './client'

interface StepFile {
  url: string
  filename: string
  sha256?: string | null
}

/** 由网关确认会话版本。临时对象链接单独读取，不携带网关令牌或 Cookie。 */
export async function downloadStep(sessionId: string, version?: number) {
  const file = await get<StepFile>('/cad/sessions/' + encodeURIComponent(sessionId) + '/download',
    { kind: 'step', version })
  if (!/^https?:\/\//i.test(file.url)) throw new Error('模型下载地址无效，请刷新后重试。')

  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), 60_000)
  let bytes: ArrayBuffer
  try {
    const response = await fetch(file.url, {
      credentials: 'omit', referrerPolicy: 'no-referrer', signal: controller.signal,
    })
    if (!response.ok) throw new Error()
    bytes = await response.arrayBuffer()
  } catch {
    throw new Error(controller.signal.aborted ? '模型下载超时，请重试。' : '无法读取模型文件，请检查文件服务后重试。')
  } finally {
    window.clearTimeout(timer)
  }
  if (!new TextDecoder().decode(bytes.slice(0, 32)).trimStart().startsWith('ISO-10303-21;')) {
    throw new Error('返回的文件不符合 STEP 格式，请检查模型产物。')
  }
  if (file.sha256 && globalThis.crypto?.subtle) {
    const digest = await crypto.subtle.digest('SHA-256', bytes)
    const actual = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
    if (actual !== file.sha256.toLowerCase()) throw new Error('模型文件校验失败，请重新下载。')
  }

  // 跨域地址会使浏览器忽略 download 属性，改为下载本页创建的本地文件。
  const link = document.createElement('a')
  link.download = /\.st(?:ep|p)$/i.test(file.filename) ? file.filename.replace(/[\\/:*?"<>|]/g, '_') : 'sonar_model.step'
  link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/step' }))
  document.body.appendChild(link)
  try {
    link.click()
  } finally {
    link.remove()
    const url = link.href
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }
  return link.download
}
