import { Component } from 'react'
import type { ErrorInfo, ReactNode } from 'react'

/** 顶层错误边界：某个面板渲染出错时只显示可恢复的提示，不再整页白屏。 */
export default class ErrorBoundary extends Component<
  { children: ReactNode },
  { error: Error | null }
> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 控制台留痕，方便定位是哪个组件树抛的错
    console.error('[DBWhisper] 页面渲染出错', error, info.componentStack)
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children
    return (
      <div className="error-fallback">
        <strong>页面出了点问题</strong>
        <p>{error.message || '未知的渲染错误'}</p>
        <p className="error-hint">可以先刷新页面重试；若反复出现，请打开浏览器控制台查看详细错误。</p>
        <button onClick={() => this.setState({ error: null })}>重新渲染</button>
        <button onClick={() => window.location.reload()}>刷新页面</button>
      </div>
    )
  }
}
