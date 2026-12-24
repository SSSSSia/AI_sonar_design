import { http, post } from './client'

export interface Preferences {
  reportFormat: 'pdf' | 'docx'
  expandEvidence: boolean
  expandTrace: boolean
  version: number
}

export const defaults: Preferences = {
  reportFormat: 'pdf', expandEvidence: false, expandTrace: false, version: 0,
}

const endpoint = '/workflow/preferences'

function checked(data: Preferences) {
  if (!data || !['pdf', 'docx'].includes(data.reportFormat) ||
      typeof data.expandEvidence !== 'boolean' || typeof data.expandTrace !== 'boolean' ||
      !Number.isSafeInteger(data.version) || data.version < 0) throw new Error('偏好数据不完整')
  const { reportFormat, expandEvidence, expandTrace, version } = data
  return { reportFormat, expandEvidence, expandTrace, version }
}

export async function loadPreferences(signal: AbortSignal) {
  return checked((await http.get<Preferences>(endpoint, { signal })).data)
}

export async function savePreferences(next: Preferences) {
  return checked(await post<Preferences>(endpoint, checked(next)))
}
