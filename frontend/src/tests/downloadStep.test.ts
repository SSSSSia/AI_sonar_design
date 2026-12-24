import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { get } from '../api/client'
import { downloadStep } from '../api/downloadStep'

vi.mock('../api/client', () => ({ get: vi.fn() }))

const url = 'https://storage.example.test/model'
const file = { url, filename:'sonar_model_v3.step' }
const fetchMock = vi.fn()
const save = vi.fn()
const release = vi.fn()

describe('STEP 文件下载', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(get).mockResolvedValue(file)
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('URL', {createObjectURL: ()=>'blob:test', revokeObjectURL: release})
    vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(function(this:HTMLAnchorElement) {
      save(this.download, this.href, this.target, this.isConnected)
    })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.clearAllMocks()
  })

  it('按批准版本获取模型，跨域请求不携带平台身份，下载后释放地址', async () => {
    fetchMock.mockResolvedValue(new Response('ISO-10303-21;\nHEADER;'))
    await downloadStep('demo', 3)
    expect(get).toHaveBeenCalledWith('/cad/sessions/demo/download',{ kind:'step', version:3 })
    expect(fetchMock).toHaveBeenCalledWith(url,expect.objectContaining({credentials:'omit',referrerPolicy:'no-referrer'}))
    expect(fetchMock.mock.calls[0][1].headers).toBeUndefined()
    expect(save).toHaveBeenCalledWith(file.filename, 'blob:test', '', true)
    expect(document.querySelector('a[download]')).toBeNull()
    vi.runAllTimers()
    expect(release).toHaveBeenCalledWith('blob:test')
  })

  it('对象存储异常或返回错误页面时不保存', async () => {
    fetchMock.mockResolvedValueOnce(new Response('denied',{status:403}))
      .mockResolvedValueOnce(new Response('<html>error</html>'))
    await expect(downloadStep('demo')).rejects.toThrow('无法读取模型')
    await expect(downloadStep('demo')).rejects.toThrow('STEP 格式')
    expect(save).not.toHaveBeenCalled()
  })

  it('校验不符时拒绝下载', async () => {
    vi.stubGlobal('crypto', {subtle:{digest:async ()=>new Uint8Array(32).buffer}})
    vi.mocked(get).mockResolvedValue({...file,sha256:'ab'.repeat(32)})
    fetchMock.mockResolvedValue(new Response('ISO-10303-21;\nHEADER;'))
    await expect(downloadStep('demo',3)).rejects.toThrow('校验失败')
    expect(save).not.toHaveBeenCalled()
  })
})
