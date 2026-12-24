import type { ConditionKey, DesignConditions } from '../../api/designMemory'

export const labels: Record<ConditionKey,string> = {
  device_type: '设备类型', frequency_hz: '频率', sound_speed_mps: '声速', depth_m: '深度',
}
export function conditionValue(key: ConditionKey, raw?: string) {
  if (!raw) return '未确认'
  if (key === 'device_type') return raw
  if (key === 'frequency_hz') return raw.endsWith('000') ? raw.slice(0,-3) + ' kHz' : raw + ' Hz'
  return raw + (key === 'depth_m' ? ' m' : ' m/s')
}

export function conditionSummary(c?: DesignConditions) {
  if (!c) return ''
  return (Object.keys(labels) as ConditionKey[]).filter(k => c[k])
    .map(k => (k === 'device_type' ? '' : labels[k] + ' ') + conditionValue(k, c[k])).join(' · ')
}
