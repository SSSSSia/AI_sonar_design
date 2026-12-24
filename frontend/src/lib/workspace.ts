export const steps = [
  ['overview', '需求总览'], ['review', '方案与审阅'], ['evidence', '参数溯源'],
  ['model', '三维模型'], ['report', '校验与交付'], ['logs', '运行记录'],
] as const

export function menuKey(pathname: string, search: string) {
  const q = new URLSearchParams(search)
  if (pathname === '/kb') return '/kb?tab=' + (q.get('tab') || 'bases')
  if (pathname === '/sessions' && q.get('status') === 'paused') return '/sessions?status=paused'
  if (/^\/sessions\/(?!new$)[^/]+$/.test(pathname)) return pathname + '/overview'
  return pathname
}

export function listOrigin(state: { from?: string } | null) {
  return state?.from && /^\/(sessions|projects|kb)?(\?|$)/.test(state.from) ? state.from : '/sessions'
}

/** 在同一会话的溯源与模型视图切换时，保留用户选定的参数。 */
export function sessionTarget(key: string, pathname: string, search: string) {
  const scope = pathname.match(/^\/sessions\/([^/]+)\/(model|evidence)$/)
  const id = new URLSearchParams(search).get('param')
  if (!scope || !id || !['model','evidence'].some(part => key === '/sessions/' + scope[1] + '/' + part)) return key
  return key + '?' + new URLSearchParams({ param:id })
}
