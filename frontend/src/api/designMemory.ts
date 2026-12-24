import { get, post } from './client'

export type MemoryKey = 'spacing' | 'count' | 'speed' | 'hull_radius' | 'hull_length'
export type ConditionKey = 'device_type' | 'frequency_hz' | 'sound_speed_mps' | 'depth_m'
export type DesignConditions = Partial<Record<ConditionKey, string>>

export interface DesignMemory {
  id: string
  projectId: string
  key: MemoryKey
  name: string
  value: string
  unit: string
  sessionId: string
  sessionTitle: string
  ir2Version: number
  updatedAt: string
  conditions?: DesignConditions
}

export function listMemory(projectId: string) {
  return get<{ items: DesignMemory[] }>('/workflow/memory', { projectId })
}

export function saveMemory(body: {
  projectId: string
  sessionId: string
  ir2Version: number
  paramId: string
  expectedId?: string
}) {
  return post<DesignMemory>('/workflow/memory', body)
}

export function forgetMemory(projectId: string, id: string) {
  return post<{ forgotten: boolean }>('/workflow/memory/forget', { projectId, id })
}
