// antd v5 × React 19 官方兼容补丁（必须在任何 antd 组件渲染前引入一次）
import '@ant-design/v5-patch-for-react-19'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { App as AntdApp, ConfigProvider, theme as antdTheme } from 'antd'
import type { ThemeConfig } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import dayjs from 'dayjs'
import 'dayjs/locale/zh-cn'
import { queryClient } from './lib/queryClient'
import App from './App'
import './styles/font.css'
import './styles/theme.css'

dayjs.locale('zh-cn')

// 风格基线（宪法 §7.3 + ADR-021，2026-12-18 起）：浅色现代工程风；
// 交互 accent 青-蓝 #0e7490 仅用于可操作语义元素，语义四色不用于装饰，
// 装饰克制（去辉光/渐变球/毛玻璃）。token 与 docs/mockups/mockup.css
// 及 styles/theme.css 同源。拉丁/数字字体 Figtree（OFL，styles/font.css）。
const theme: ThemeConfig = {
  algorithm: antdTheme.defaultAlgorithm,
  token: {
    // CSS-only 0.01ms transitions can finish before rc-trigger measures the popup.
    motion: !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches,
    colorPrimary: '#0e7490',
    colorInfo: '#0e7490',
    colorLink: '#0e7490',
    colorSuccess: '#059669',
    colorWarning: '#d97706',
    colorError: '#dc2626',
    colorText: '#0f172a',
    colorTextSecondary: '#475569',
    colorTextTertiary: '#94a3b8',
    colorTextQuaternary: '#cbd5e1',
    colorBorder: '#cbd5e1',
    colorBorderSecondary: '#e2e8f0',
    colorSplit: '#eef2f7',
    colorBgLayout: '#f5f7fa',
    colorBgContainer: '#ffffff',
    colorBgElevated: '#ffffff',
    borderRadius: 8,
    fontFamily:
      "'Figtree', -apple-system, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', 'Helvetica Neue', Arial, sans-serif",
    fontSize: 14,
    controlHeight: 32,
    boxShadow: '0 4px 14px rgba(15, 23, 42, .08), 0 1px 3px rgba(15, 23, 42, .05)',
    boxShadowSecondary: '0 8px 24px rgba(15, 23, 42, .10)',
  },
  components: {
    Layout: { siderBg: 'transparent', headerBg: 'rgba(255, 255, 255, .92)', headerHeight: 52, bodyBg: '#f5f7fa' },
    Menu: {
      itemBg: 'transparent',
      itemColor: '#475569',
      itemHoverBg: 'rgba(15, 23, 42, .04)',
      itemHoverColor: '#0f172a',
      itemSelectedBg: 'rgba(14, 116, 144, .10)',
      itemSelectedColor: '#0e7490',
      itemHeight: 36,
      itemMarginInline: 8,
      itemBorderRadius: 8,
    },
    Table: {
      headerBg: '#f8fafc',
      headerColor: '#475569',
      headerSplitColor: 'transparent',
      rowHoverBg: 'rgba(14, 116, 144, .05)',
      borderColor: '#eef2f7',
      cellPaddingBlock: 10,
    },
    Card: { headerFontSize: 14 },
    Statistic: { titleFontSize: 12, contentFontSize: 24 },
    Tabs: {
      titleFontSize: 14,
      inkBarColor: '#0e7490',
      itemSelectedColor: '#0f172a',
      itemColor: '#475569',
      itemHoverColor: '#0f172a',
    },
    Tag: { defaultBg: 'rgba(15, 23, 42, .04)', defaultColor: '#475569' },
    Badge: { fontSize: 11 },
    Button: {
      primaryShadow: '0 1px 2px rgba(15, 23, 42, .10)',
      defaultShadow: 'none',
      dangerShadow: 'none',
    },
    Progress: { remainingColor: 'rgba(15, 23, 42, .08)' },
    Input: { activeShadow: '0 0 0 2px rgba(14, 116, 144, .15)' },
  },
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <ConfigProvider locale={zhCN} theme={theme}>
        <AntdApp>
          <BrowserRouter>
            <App />
          </BrowserRouter>
        </AntdApp>
      </ConfigProvider>
    </QueryClientProvider>
  </StrictMode>,
)
