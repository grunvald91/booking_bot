import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const source = path => readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')

test('chat time choice keeps its handler and progress, without a decorative arrow', () => {
  const page = source('pages/client/ChatPage.tsx')
  assert.doesNotMatch(page, /\bArrowRight\b/)
  assert.match(page, /onChoose\(choice\.employee_id, time\)/)
  assert.match(page, /Выбрать \{time\}/)
  assert.match(page, /<Loader2\b/)
  assert.match(page, /<ChevronRight\b/)
})

test('business blog actions remain labeled links without redundant arrows', () => {
  const page = source('pages/client/BusinessBlogPage.tsx')
  assert.doesNotMatch(page, /\bArrowRight\b/)
  assert.match(page, /<Link to=\{base\} className="bf-primary">О компании<\/Link>/)
  assert.match(page, /<Link to=\{bookingLink\} className="bf-primary">Записаться<\/Link>/)
  assert.match(page, /<ChevronRight className="bf-chevron"/)
})

test('admin actions retain click handlers and visible styles without decorative underlining', () => {
  const css = source('styles/design-system.css')
  const hover = css.match(/\.dash-context-all:hover\s*\{[^}]*\}/)?.[0]
  assert.ok(hover)
  assert.doesNotMatch(hover, /text-decoration:\s*underline/)
  const modal = source('components/AdminPaymentAttention.tsx')
  const action = modal.match(/<button[^\n]*onClick=\{queue\}>Открыть список предоплат<\/button>/)?.[0]
  assert.ok(action)
  assert.doesNotMatch(action, /textDecoration:\s*'underline'/)
})

test('text-labeled return, external and scroll actions have no directional glyph', () => {
  const sale = source('pages/admin/SalesSettingsPage.tsx')
  assert.match(sale, /<Link to="\/admin\/sales">Диалоги для оператора<\/Link>/)
  const booking = source('pages/client/BookingPage.tsx')
  assert.match(booking, /href=\{publicUrl\} target="_blank" rel="noopener noreferrer" title="Откроется в новой вкладке">Открыть<\/a>/)
  assert.doesNotMatch(booking, /Открыть [←↑→↓↗]/)
  const template = name => readFileSync(new URL('../../../webapp/templates/' + name, import.meta.url), 'utf8')
  assert.match(template('landing.html'), /href="#growth">Смотреть возможности<\/a>/)
  assert.match(template('blog.html'), /href="\/blog">Вернуться ко всем статьям<\/a>/)
  assert.doesNotMatch(template('blog.html'), /{{ title }} [←↑→↓↗]/)
  assert.match(template('analytics.html'), /onclick="openSchedule\(\)"/)
  assert.doesNotMatch(template('analytics.html'), /class="schedule-btn-arrow"/)
})
