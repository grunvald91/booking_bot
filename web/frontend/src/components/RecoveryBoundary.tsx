import { Component, type ReactNode } from 'react'

type Props = {
  children: ReactNode
  resetKey?: string
  fallback: ReactNode
}

/** Catch render and lazy-import failures without replaying commands or changing the session. */
export class RecoveryBoundary extends Component<Props, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() { return { failed: true } }

  componentDidCatch(error: unknown) {
    // Do not display raw exception text or potentially private request details.
    console.error('ServGo screen failed', error instanceof Error ? error.name : 'Error')
  }

  componentDidUpdate(previous: Props) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) {
      this.setState({ failed: false })
    }
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children
  }
}

export function refreshAfterFailure() {
  // A GET navigation is explicit; never automatically replay an ambiguous write.
  if (window.confirm('Несохранённые данные могут быть потеряны. Обновить страницу?')) {
    window.location.replace(window.location.href)
  }
}

export function RecoveryActions() {
  return <div role="alert" className="ds-card" style={{ padding: 18, marginTop: 12 }}>
    <h2 className="ds-h2">Не удалось загрузить раздел</h2>
    <p className="ds-sub" style={{ margin: '10px 0' }}>Проверьте подключение. Можно обновить страницу или открыть другой раздел.</p>
    <button className="ds-btn ds-btn--primary" type="button" onClick={refreshAfterFailure}>Обновить страницу</button>
    <p className="ds-sub" style={{ marginTop: 12 }}>Если операция уже была отправлена, сначала проверьте её результат.</p>
  </div>
}

export function RootRecovery() {
  return <main role="alert" style={{ maxWidth: 560, margin: '48px auto', padding: 20 }}>
    <h1 className="ds-h2">Не удалось открыть ServGo</h1>
    <p className="ds-sub" style={{ margin: '12px 0' }}>Попробуйте обновить страницу. Несохранённые данные могут быть потеряны.</p>
    <button type="button" className="ds-btn ds-btn--primary" onClick={refreshAfterFailure}>Обновить страницу</button>
    <p style={{ marginTop: 16 }}><a href="/">На главную</a></p>
  </main>
}
