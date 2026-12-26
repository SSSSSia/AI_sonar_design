import { formatReferenceUsed } from './referenceUsed'
import { Component, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, App, Button, Card, Collapse, Segmented, Slider, Space, Table, Tag, Timeline, Typography } from 'antd'
import { Canvas } from '@react-three/fiber'
import { OrbitControls } from '@react-three/drei'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { Box3, MOUSE, Vector3, type Group, type Mesh } from 'three'
import { http, ApiError, errText } from '../../api/client'
import { downloadStep } from '../../api/downloadStep'
import { getIrVersion, type Ir3 } from '../../api/workflow'
import { listTunes } from '../../api/cadAgent'
import { roundStatusLabel, summarizeTunes } from './tuneSummary'

type GltfState = 'idle' | 'converting' | 'ready' | 'failed' | 'no-ir3'

/** STEP→GLB 异步转换状态轮询；ready 后直接解析 GLB 二进制，避免再次请求临时 URL。
 *  网络抖动容错：连续 3 次查询失败才判失败（此前任一次超时都会把 axios 原码甩给用户）；
 *  retry() 重新触发转换并恢复轮询。 */
function useGltf(sid: string, version?: number) {
  const [state, setState] = useState<GltfState>('idle')
  const [detail, setDetail] = useState('')
  const [scene, setScene] = useState<Group | null>(null)
  const [nonce, setNonce] = useState(0)
  const failCount = useRef(0)

  useEffect(() => {
    setScene(null)
    setState('idle')
    setDetail('')
    failCount.current = 0
    if (!version) return
    let stopped = false
    let model: Group | undefined
    function dispose() {
      model?.traverse(o => {
        const mesh = o as Mesh
        if (!mesh.isMesh) return
        mesh.geometry.dispose()
        const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
        materials.forEach(m => m.dispose())
      })
    }
    let timer: number | undefined

    async function poll() {
      try {
        const resp = await http.get(`/cad/sessions/${sid}/gltf`, {
          params: { expected_version: version }, responseType: 'arraybuffer', timeout: 20_000,
        })
        if (stopped) return
        if (resp.headers['x-ir-version'] && Number(resp.headers['x-ir-version']) !== version) {
          setDetail('模型版本已变化，请刷新核对最新版本。')
          setState('failed')
          return
        }
        failCount.current = 0
        const ct = String(resp.headers['content-type'] ?? '')
        if (ct.includes('model/gltf-binary')) {
          try {
            model = (await new GLTFLoader().parseAsync(resp.data, '')).scene
            if (stopped) { dispose(); return }
            setScene(model)
            setState('ready')
          } catch {
            if (!stopped) { setDetail('无法解析当前模型的 GLB 数据，请重试或下载 STEP。'); setState('failed') }
          }
          return
        }
        setState('converting')
      } catch (e) {
        if (stopped) return
        const status = e instanceof ApiError ? e.code : undefined
        const respDetail = errText(e)
        if (status === 404) {
          setState('no-ir3')
          return
        }
        if (status === 409 || status === 503) {
          setState('failed')
          setDetail(respDetail ?? '')
          return
        }
        failCount.current += 1
        if (failCount.current >= 3) {
          setState('failed')
          setDetail('三维服务暂时无响应——模型较大时转换可能仍在后台进行，请稍后点击重试或刷新页面。')
          return
        }
        setState('converting') // 单次查询失败先容忍，继续轮询
      }
      if (!stopped) timer = window.setTimeout(poll, 5000)
    }

    // 首次先触发转换（幂等：已缓存直接 ready）
    void http.post('/cad/sessions/' + sid + '/gltf/convert', null, { params: { expected_version: version } }).then(() => {
      if (!stopped) void poll()
    }).catch(e => {
      if (!stopped) { setDetail(errText(e)); setState('failed') }
    })

    return () => {
      stopped = true
      if (timer) window.clearTimeout(timer)
      dispose()
    }
  }, [sid, nonce, version])

  return {
    state, detail, scene,
    retry() {
      failCount.current = 0
      setState('idle')
      setDetail('')
      setNonce((n) => n + 1)
    },
  }
}

/** 仅改变预览坐标，保留原模型、尺寸与交付文件。 */
function frameModel(scene: Group | null) {
  if (!scene) return null
  const bounds = new Box3().setFromObject(scene, true)
  const size = bounds.getSize(new Vector3())
  const offsets = bounds.getCenter(new Vector3()).negate()
  const axes: Array<'x' | 'y' | 'z'> = ['x', 'y', 'z']
  axes.sort((a,b) => size[b] - size[a])
  const [main, side] = axes
  const length = size[main]
  const rotation: [number, number, number] = main === 'x' ? [0,0,0] :
    main === 'y' ? [0,0,-Math.PI/2] : [0,Math.PI/2,0]
  // 把第二大跨度对准画面纵轴，避免侧向看成一条线。
  const tilt = (main === 'z' ? side === 'x' : side === 'z') ? Math.PI/2 : 0
  const detail = length > 20 * size[side] ? 32 : 1
  const meshes: { mesh: Mesh; matrix: Group['matrixWorld'] }[] = []
  if (detail > 1) scene.traverse(child => {
    const mesh = child as Mesh
    if (mesh.isMesh) meshes.push({ mesh, matrix: mesh.matrixWorld.clone() })
  })
  return { rotation, offsets, tilt, main, length, detail, meshes, narrow: size[side] < length * 0.4, scale: length > 0 ? 4 / length : 1 }
}

// 细长装配的首尾可能偏离中心轴。局部视图只调整镜头中心和等比缩放。
function focusModel(frame: NonNullable<ReturnType<typeof frameModel>>, part: number) {
  if (part < 0) return frame.offsets
  const offset = frame.offsets.clone()
  const axis = frame.main
  offset[axis] -= (part / 1000 - 0.5) * frame.length
  const clip = new Box3()
  const point = new Vector3()
  const radius = frame.length / (2 * frame.detail)
  frame.meshes.forEach(({mesh, matrix}) => {
    const positions = mesh.geometry.getAttribute('position')
    for (let i = 0; i < positions.count; i++) {
      point.fromBufferAttribute(positions, i).applyMatrix4(matrix)
      if (Math.abs(point[axis] + offset[axis]) <= radius) clip.expandByPoint(point)
    }
  })
  if (clip.isEmpty()) return offset
  const center = clip.getCenter(new Vector3()).negate()
  center[axis] = offset[axis]
  return center
}

function GltfModel({ scene, wireframe }: { scene: Group; wireframe: boolean }) {
  useEffect(() => {
    scene.traverse((o) => {
      const mesh = o as { isMesh?: boolean; material?: { wireframe?: boolean } }
      if (mesh.isMesh && mesh.material) mesh.material.wireframe = wireframe
    })
  }, [scene, wireframe])
  return <primitive object={scene} />
}

/** FreeCAD 交互微调卡片（T8.5）：活跃会话状态 + 轮次/版本时间线 + 插件使用提示。 */
function TuneCard({ sessionId, ir3Version }: { sessionId: string; ir3Version?: number }) {
  const tunesQuery = useQuery({
    queryKey: ['cad-tune', sessionId],
    queryFn: () => listTunes(sessionId),
    enabled: !!sessionId,
  })
  const sum = summarizeTunes(tunesQuery.data?.sessions)
  const statusTag = sum.active ? (
    <Tag color="processing">微调进行中{sum.activeRoundCount > 0 ? ` · ${sum.activeRoundCount} 轮未收敛` : ''}</Tag>
  ) : sum.latest?.status === 'finalized' ? (
    <Tag color="success">已定稿（待审阅关②）</Tag>
  ) : sum.latest?.status === 'abandoned' ? (
    <Tag>已放弃</Tag>
  ) : (
    <Tag>未开始</Tag>
  )

  return (
    <Card
      title="FreeCAD 交互微调"
      size="small"
      extra={statusTag}
      styles={{ body: { paddingTop: 8 } }}
    >
      {sum.rows.length === 0 ? (
        <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
          在 FreeCAD 中安装 SonarCADLink 插件后，可对当前模型（IR3 v{ir3Version ?? '?'}）进行
          点选 + 自然语言微调；每轮微调产生新版本并全部留痕。
        </Typography.Paragraph>
      ) : (
        <Timeline
          style={{ marginBottom: 0 }}
          items={sum.rows.map((r) => ({
            color: r.status === 'failed' ? 'red' : r.irVersion ? 'green' : r.status === 'running' ? 'blue' : 'gray',
            children: (
              <div style={{ fontSize: 12, lineHeight: 1.6 }}>
                <div>
                  <b>r{r.roundNo}</b> · {roundStatusLabel(r.status)}
                  {r.irVersion ? <Tag color="green" style={{ marginLeft: 6 }}>IR3 v{r.irVersion}</Tag> : null}
                  {r.isQuestion ? <Tag style={{ marginLeft: 6 }}>问答</Tag> : null}
                  {r.toolCount > 0 ? <span style={{ color: 'var(--text-3)' }}>（{r.toolCount} 次编辑）</span> : null}
                </div>
                <div style={{ color: 'var(--text-2)' }}>{r.prompt}</div>
                {r.failedError ? <div style={{ color: '#cf222e' }}>{r.failedError}</div> : null}
              </div>
            ),
          }))}
        />
      )}
      <Collapse
        ghost
        size="small"
        items={[{
          key: 'how',
          label: <span style={{ fontSize: 12 }}>如何在 FreeCAD 中微调？</span>,
          children: (
            <Typography.Paragraph style={{ fontSize: 12, marginBottom: 0 }} type="secondary">
              把仓库 <code>clients/freecad-plugin/SonarCADLink</code> 复制进 FreeCAD 的 Mod
              目录，重启后切到 SonarCADLink 工作台：登录平台 → 下拉选择本会话
              （自动开微调并载入模型到 3D 视口）→ 对话微调，或直接在视口手动调整后点
              「上传当前模型」→ 满意后「定稿」，审阅关②审的即最新版本
              （详见插件 README 的人工验收清单）。
            </Typography.Paragraph>
          ),
        }]}
      />
    </Card>
  )
}

/** 三维预览 + 交付物下载（T4.3）。 */
class PreviewBoundary extends Component<{ children: React.ReactNode }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <Alert type="warning" message="此设备无法显示三维预览，仍可下载 STEP。" /> : this.props.children
  }
}

export function ModelTab({ children, sessionId, ir3, ir3Version, ir2Version, ir4Version }: {
  sessionId: string
  children?: React.ReactNode
  ir3: Ir3 | null
  ir3Version?: number
  ir2Version?: number
  ir4Version?: number
}) {
  const [wireframe, setWireframe] = useState(false)
  const [showAllScript, setShowAllScript] = useState(false)
  const [resetKey, setResetKey] = useState(0)
  const { state, detail, scene, retry } = useGltf(sessionId, ir3 ? ir3Version : undefined)
  const frame = useMemo(() => frameModel(scene), [scene])
  const [part, setPart] = useState(-1)
  const offset = useMemo(() => frame && scene ? focusModel(frame, part) : undefined, [scene, frame, part])
  const { message } = App.useApp()

  const downloadLock = useRef(false)
  const [downloadingStep, setDownloadingStep] = useState(false)

  async function download(kind: 'step' | 'script' | 'ir2' | 'ir4') {
    if (kind === 'step') {
      if (!ir3Version || downloadLock.current) return
      downloadLock.current = true
      setDownloadingStep(true)
      try {
        await downloadStep(sessionId, ir3Version)
        message.success('已请求下载 STEP 模型 v' + ir3Version)
      } catch (e) {
        message.error('STEP 下载失败。' + errText(e))
      } finally {
        downloadLock.current = false
        setDownloadingStep(false)
      }
      return
    }
    try {
    if (kind === 'ir2' || kind === 'ir4') {
      // IR JSON 快照下载（审查 P2-6）：走既有快照 API，客户端落文件
      const irType = kind === 'ir2' ? 'IR2' : 'IR4'
      const version = kind === 'ir2' ? ir2Version : ir4Version
      if (!version) return
      const r = await getIrVersion(sessionId, irType, version)
      const content = typeof r.content === 'string' ? r.content : JSON.stringify(r.content, null, 2)
      const blob = new Blob([content], { type: 'application/json' })
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download = `${irType.toLowerCase()}_v${r.version}.json`
      a.click()
      URL.revokeObjectURL(a.href)
      return
    }
    const resp = await http.get<{ url: string; filename: string }>(`/cad/sessions/${sessionId}/download`, { params: { kind, version: ir3Version } })
    const a = document.createElement('a')
    a.href = resp.data.url
    a.download = resp.data.filename
    a.rel = 'noopener'
    a.click()
    } catch (e) { message.error('无法下载文件。' + errText(e)) }
  }

  if (!ir3) {
    return <Alert type="info" showIcon message="三维模型尚未生成。请先在「方案与审阅」核对参数并批准建模。" />
  }

  return (
    <div className="sonar-model"><div style={{display:"grid", gap:16}}>
      <Card
        title={'三维预览 · v' + ir3Version}
        extra={
          <Space wrap size={6}>
            <Button size="small" type="primary" disabled={!ir3Version} onClick={() => void download('step')}>下载 STEP</Button>
            <Button disabled={state!=='ready'} size="small" autoInsertSpace={false} onClick={() => { setPart(-1); setResetKey(k => k + 1) }}>复位视角</Button>
            <Button disabled={state!=='ready'} size="small" autoInsertSpace={false} onClick={() => setWireframe((w) => !w)}>{wireframe ? '实体' : '线框'}</Button>
          </Space>
        }
      >
        {state === 'ready' && scene && frame && (
          <div
            key={resetKey}
            style={{ position: 'relative', border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden' }}
            // 中键留给平移：拦掉浏览器的自动滚动/小圆盘；右键拖动平移时不弹菜单
            onMouseDown={(e) => { if (e.button === 1) e.preventDefault() }}
            onAuxClick={(e) => e.preventDefault()}
            onContextMenu={(e) => e.preventDefault()}
          >
            <PreviewBoundary><Canvas style={{ height: 'clamp(240px, 56vw, 440px)', background: '#cddce6' }}
              camera={{position:ir3.reference_used?.file === 'towfish_recipe.py' ? [-3.25,2.95,4.25] : [1.2,1.6,5.9], fov:frame.narrow ? 34 : 42, near:0.01, far:150}}>
              <hemisphereLight intensity={1.25} groundColor="#adbad0" />
              <directionalLight position={[-2,-3,2]} intensity={0.65} />
              <directionalLight position={[1, 1.5, 1]} intensity={1.5} />
              <directionalLight position={[-1, 0.5, -1]} intensity={1.2} />
              <group rotation-x={frame.tilt} scale={frame.scale * (part < 0 ? 1 : frame.detail)}>
                <group rotation={frame.rotation}>
                  <group position={offset}>
                    <GltfModel scene={scene} wireframe={wireframe} />
                  </group>
                </group>
              </group>
              <OrbitControls
                makeDefault
                mouseButtons={{ LEFT: MOUSE.ROTATE, MIDDLE: MOUSE.PAN, RIGHT: MOUSE.PAN }}
              />
              {/* 旋转到基准面下方时，网格也只作背景，不遮挡实体。 */}
              <gridHelper renderOrder={-1} material-depthWrite={false} position={[0,-1.1,0]} args={[12, 24, '#adbdce', '#d2dde8']} />
            </Canvas>
            {frame.detail > 1 && <div style={{position:'absolute', top:10, left:10, right:10}}>
              <Segmented size="small" aria-label="查看模型分段" value={part < 0 ? -1 : part < 330 ? 13 : part > 670 ? 987 : 500}
                options={[{label:'全貌',value:-1},{label:'左端',value:13},{label:'中段',value:500},{label:'右端',value:987}]}
                onChange={value => setPart(Number(value))}/>
              {part >= 0 && <Slider min={0} max={1000} value={part} onChange={setPart} aria-label="沿长轴查看"
                tooltip={{formatter:v => ((v || 0)/10).toFixed(1) + '%'}} />}
            </div>}
            <div style={{
              position: 'absolute', left: 8, bottom: 8, pointerEvents: 'none',
              background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 6, padding: '2px 8px',
              fontSize: 11, color: 'var(--text-2)',
            }}>
              左键旋转 · 右键/中键拖动平移 · 滚轮缩放
            </div></PreviewBoundary>
          </div>
        )}
        {state === 'converting' && (
          <Alert type="warning" showIcon message="正在生成三维预览…" description="首次打开需要把设计模型转换为预览格式，结构复杂时可能需要几分钟；完成后自动显示，下次打开同一版本即刻呈现。" />
        )}
        {state === 'failed' && (
          <Alert
            type="error" showIcon message="三维预览生成失败"
            description={detail || '可先下载 STEP 模型查看，或点击重试再次转换。'}
            action={<Button size="small" onClick={retry}>重试</Button>}
          />
        )}
        {state === 'no-ir3' && <Alert type="warning" message="当前模型暂不可用，请刷新后重试。" />}
        {state === 'idle' && <Alert type="info" showIcon message="准备转换…" />}
        {ir3.reference_used && <details style={{marginTop:12, fontSize:13}}>
          <summary style={{cursor:'pointer'}}>{ir3.reference_used.generation_source === 'deterministic_recipe' ? '按模板和设计参数建模' : '建模方式与版本'} · 查看来源</summary>
          <Typography.Text type="secondary">{formatReferenceUsed(ir3.reference_used)} {ir3.reference_used.catalog_version} · {ir3.reference_used.sha256?.slice(0,10)}</Typography.Text>
        </details>}
      </Card>
      <TuneCard sessionId={sessionId} ir3Version={ir3Version} />
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        {children}
        <Card title="交付物下载" size="small" extra={<Typography.Text type="secondary" style={{ fontSize: 11 }}>下载链接 15 分钟内有效</Typography.Text>} styles={{ body: { padding: 0 } }}>
          <Table
            rowKey="k" size="small" pagination={false}
            dataSource={[
              { k: 'step', name: 'STEP 模型', meta: `模型 v${ir3Version ?? '?'}` },
              { k: 'script', name: 'CadQuery 脚本', meta: `${ir3.cadquery_script.split('\n').length} 行` },
              { k: 'ir2', name: 'IR2 参数方案', meta: ir2Version ? `JSON · v${ir2Version}` : 'JSON' },
              { k: 'ir4', name: 'IR4 校验报告', meta: ir4Version ? `JSON · v${ir4Version}` : 'JSON' },
            ]}
            columns={[
              { title: '文件', key: 'n', render: (_, r) => <div><div style={{ fontWeight: 500 }}>{r.name}</div><div style={{ fontSize: 11, color: 'var(--text-3)', fontFamily: 'monospace' }}>{r.meta}</div></div> },
              { title: '', key: 'a', width: 88, render: (_, r) => <Button size="small" type="primary" autoInsertSpace={false}
                loading={r.k === 'step' && downloadingStep}
                disabled={r.k === 'ir2' ? !ir2Version : r.k === 'ir4' ? !ir4Version : !ir3Version}
                onClick={() => void download(r.k as 'step' | 'script' | 'ir2' | 'ir4')}>下载</Button> },
            ]}
          />
        </Card>

        <details style={{padding:12,background:'var(--panel)', borderRadius:8}}>
          <summary style={{cursor:'pointer'}}>查看建模脚本 · {ir3.cadquery_script.split('\n').length} 行</summary>
        <Card
          title="建模脚本"
          size="small"
          extra={
            ir3.cadquery_script.split('\n').length > 60 ? (
              <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setShowAllScript((s) => !s)}>
                {showAllScript ? '收起' : `展开全部 ${ir3.cadquery_script.split('\n').length} 行`}
              </Button>
            ) : undefined
          }
          styles={{ body: { padding: 0 } }}
        >
          <pre style={{ maxHeight: showAllScript ? 480 : 220, overflow: 'auto', margin: 0, padding: '10px 14px', fontFamily: 'monospace', fontSize: 11.5, lineHeight: 1.8, color: 'var(--text-2)', background: 'var(--bg-deep)' }}>
            {(showAllScript ? ir3.cadquery_script : ir3.cadquery_script.split('\n').slice(0, 60).join('\n')).trimEnd()}
          </pre>
        </Card>
        </details>
      </div>
    </div>
  )
}
