/**
 * ECharts 轻封装（ADR-012 UI-2 仪表盘/报告图表）：
 * 按需注册（Line/Bar/Pie + Grid/Tooltip/Legend + Canvas）控制包体；
 * 浅色主题配色与 styles/theme.css token 同源（ADR-021）；容器尺寸变化自动 resize。
 * 仅本组件触达 echarts，vendor-echarts 分包随引用页面 lazy 加载。
 *
 * ⚠ 使用铁律（UI-1 实翻车的弧段不渲染 bug）：
 *  1. option 必须引用稳定——useMemo 且 deps 完整，否则每次渲染 notMerge setOption 重启入场动画；
 *  2. 静态图一律 option.animation = false；
 *  3. 饼图 radius 用像素值不用百分比（容器尺寸波动下更稳）。
 */
import { useEffect, useRef } from 'react'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsCoreOption } from 'echarts/core'

echarts.use([BarChart, LineChart, PieChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

/** 图表语义色（与 theme.css --accent/--ok/--warn/--err/--info 一致；青-蓝仅表交互/强调序列） */
export const CHART_COLORS = {
  accent: '#0e7490',
  accent2: '#0891b2',
  ok: '#059669',
  warn: '#d97706',
  err: '#dc2626',
  info: '#0369a1',
  text3: '#94a3b8',
  text2: '#475569',
  split: 'rgba(100, 116, 139, .18)',
} as const

interface EChartProps {
  option: EChartsCoreOption
  /** 容器高度（仪表盘/报告卡内固定高度，避免循环依赖自动量测） */
  height?: number | string
  style?: React.CSSProperties
}

export default function EChart({ option, height = 260, style }: EChartProps) {
  const holder = useRef<HTMLDivElement>(null)
  const chart = useRef<echarts.ECharts | undefined>(undefined)

  useEffect(() => {
    if (!holder.current) return
    chart.current = echarts.init(holder.current)
    const observer = new ResizeObserver(() => chart.current?.resize())
    observer.observe(holder.current)
    return () => {
      observer.disconnect()
      chart.current?.dispose()
      chart.current = undefined
    }
  }, [])

  useEffect(() => {
    chart.current?.setOption(option, true)
  }, [option])

  return <div ref={holder} style={{ width: '100%', height, ...style }} />
}
