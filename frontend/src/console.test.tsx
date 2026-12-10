import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { MotionConfig } from 'motion/react'
import { ActivityStack } from './Activity'
import { App } from './App'
import { gates, type Activity, type Lint, type Proof, type Task, type Tool } from './api'
import { compileConditions, removeAssertion } from './conditions'
import { DoctorStrip, ProofDrawer } from './Panels'
import { applyActivity } from './session'
import { Studio } from './Studio'
import { GateStepper } from './ui'

const asl = 'using python; test algo.add as add; given {} expect { add(2, 3) == 5; }'
const task: Task = {
  task_id: 'task-1', title: '整理周报导出格式', description: '把每周的销售数据整理成固定格式的 Excel。',
  status: 'FROZEN', fin_frozen: true, asl_spec: asl, suite_checks: [], protected_paths: [],
  backend: 'demo', max_attempts: 2, attempt: 0, worktree_active: false,
  gates: gates.map(([key]) => ({ key, status: 'pending' })),
}
const tool: Tool = {
  name: 'multica', kind: 'backend', available: false, status: 'missing',
  executable: null, version: null, guidance: 'Install Multica CLI.', capabilities: ['dispatch'],
}
const lint: Lint = {
  valid: true, errors: [], assertions_count: 1, compiled_tests_preview: 'def test_add(): pass',
  spec_sha256: 'abc123', fin_normalized_preview: '--FIN--', human_checks: ['核对加法结果'],
}
function event(type: string, extra: Partial<Activity> = {}): Activity {
  return {
    id: String(Math.random()), type, task_id: task.task_id, title: task.title,
    timestamp: '2026-12-10T05:10:00.000Z', message: '检查事件', ...extra,
  }
}
function apiResponse(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}
function view(content: React.ReactNode) {
  return render(<MotionConfig reducedMotion="always">{content}</MotionConfig>)
}
function sessionFetch(data = task) {
  return vi.fn(async (url: string) => {
    const routes: Record<string, unknown> = {
      '/api/project': { repo_root: '/tmp/repo', branch: 'refactor', head_sha: 'abc', clean: true },
      '/api/health': { version: '0.2.0' },
      '/api/tasks': { tasks: [data] },
      '/api/tasks/task-1': data,
    }
    if (!(url in routes)) throw new Error('Unexpected test request: ' + url)
    return apiResponse(routes[url])
  })
}

describe('v2 控制中心', () => {
  it('加载当前项目，显示单张主卡并恢复动作菜单触发焦点', async () => {
    vi.stubGlobal('fetch', sessionFetch())
    const user = userEvent.setup()
    view(<App />)
    expect(await screen.findByRole('heading', { name: task.title })).toBeVisible()
    expect(screen.queryByRole('dialog', { name: '高级工具' })).toBeNull()
    expect(screen.getAllByTestId('task-card')).toHaveLength(1)
    expect(document.body.textContent).not.toMatch(/（人话）|新手|零代码|不靠 AI 自述|用真实运行结果判断|放心使用|不需要安装任何东西|无需外部密钥/)
    const more = screen.getByRole('button', { name: '更多操作' })
    await waitFor(() => expect(more).toBeEnabled())
    await user.click(more)
    await waitFor(() => expect(screen.getByRole('dialog', { name: '任务操作' })).toBeVisible())
    expect(document.getElementById('console-page')).toHaveAttribute('inert')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务操作' })).toBeNull())
    await waitFor(() => expect(more).toHaveFocus())
  })

  it('从高级工具链接打开诊断抽屉，并可用 Escape 返回任务', async () => {
    const originalUrl = window.location.href
    window.history.replaceState(null, '', '/?mode=advanced')
    const fetchSession = sessionFetch()
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url === '/api/doctor') return Promise.resolve(apiResponse({ tools: [tool] }))
      if (url === '/api/worktrees') return Promise.resolve(apiResponse({ worktrees: [] }))
      return fetchSession(url)
    }))
    try {
      const user = userEvent.setup()
      view(<App />)
      const panel = await screen.findByRole('dialog', { name: '高级工具' })
      expect(await within(panel).findByText('Multica')).toBeVisible()
      await waitFor(() => expect(within(panel).getByLabelText('项目文件夹路径')).toHaveValue('/tmp/repo'))
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('dialog', { name: '高级工具' })).toBeNull())
      expect(screen.getByTestId('advanced-btn')).toHaveFocus()
      expect(screen.getByRole('heading', { name: task.title })).toBeVisible()
    } finally {
      window.history.replaceState(null, '', originalUrl)
    }
  })

  it('从列表摘要分别显示过期与有效的通过结果', async () => {
    const valid: Task = {
      task_id: task.task_id, title: task.title, description: task.description,
      status: 'PASSED', stale: false, fin_frozen: true, worktree_active: true,
      backend: task.backend, max_attempts: task.max_attempts,
    }
    const expired = { ...valid, task_id: 'old-sales', title: '旧销售任务', stale: true }
    const fetchSession = sessionFetch({ ...valid, latest_proof: { stale: false } })
    vi.stubGlobal('fetch', vi.fn((url: string) => url === '/api/tasks'
      ? Promise.resolve(apiResponse({ tasks: [valid, expired] }))
      : fetchSession(url)))
    view(<App />)
    const list = within(screen.getByTestId('task-list'))
    const staleRow = await list.findByRole('button', { name: '旧销售任务 · 证明已过期' })
    expect(staleRow.querySelector('.rail-mark')).toHaveAttribute('data-tone', 'fail')
    const validRow = list.getByRole('button', { name: task.title + ' · 检查通过' })
    expect(validRow.querySelector('.rail-mark')).toHaveAttribute('data-tone', 'pass')
  })

  it('通过 SSE 事件更新检查，并在返修重试时清除前一轮状态', () => {
    const passed: Task = { ...task, status: 'PASSED', stale: false, worktree_active: true }
    const expired = applyActivity(passed, event('worktree.cleaned', { payload: { status: 'PASSED' } }))
    expect(expired).toMatchObject({ stale: true, worktree_active: false })
    const running = applyActivity(expired, event('run.started', { payload: { status: 'RUNNING' } }))
    expect(running.stale).toBeUndefined()
    const first = applyActivity(running, event('gate.updated', { attempt: 1, gate_index: 0, gate_status: 'passed' }))
    const retry = applyActivity(first, event('gate.updated', {
      attempt: 2, gate_index: 1, gate_status: 'running', payload: { status: 'RUNNING', elapsed_ms: 12 },
    }))
    const { rerender } = view(<GateStepper task={first} />)
    expect(screen.getByTestId('check-item-0')).toHaveAttribute('data-status', 'passed')
    rerender(<GateStepper task={retry} />)
    expect(screen.getByTestId('check-item-0')).toHaveAttribute('data-status', 'pending')
    expect(screen.getByTestId('check-item-1')).toHaveAttribute('data-status', 'running')
    expect(screen.getAllByRole('listitem')).toHaveLength(5)
  })

  it('将命名与默认 SSE 消息接入实际任务卡并去重', async () => {
    let source: EventTarget & { onmessage?: (event: MessageEvent) => void }
    class Stream extends EventTarget {
      onmessage?: (event: MessageEvent) => void
      close() {}
      constructor() { super(); source = this }
    }
    vi.stubGlobal('EventSource', Stream)
    vi.stubGlobal('fetch', sessionFetch())
    view(<App />)
    const cell = await screen.findByTestId('check-item-0')
    await waitFor(() => expect(screen.getByTestId('card-more-btn')).toBeEnabled())
    act(() => {
      const running = event('run.started', { id: 'one', payload: { status: 'RUNNING' } })
      const passed = event('gate.updated', { id: 'two', attempt: 1, gate_index: 0, gate_status: 'passed' })
      source.onmessage?.(new MessageEvent('message', { data: JSON.stringify(running) }))
      source.dispatchEvent(new MessageEvent('gate.updated', { data: JSON.stringify(passed) }))
      source.onmessage?.(new MessageEvent('message', { data: JSON.stringify(running) }))
    })
    expect(cell).toHaveAttribute('data-status', 'passed')
    expect(screen.getAllByTestId('toast-one')).toHaveLength(1)
  })

  it('诊断条展开缺失工具的安装指引与能力', async () => {
    view(<DoctorStrip tools={[tool]} />)
    expect(screen.getByRole('button', { name: /Multica/ })).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(screen.getByRole('button', { name: /Multica/ }))
    expect(screen.getByText(tool.guidance)).toBeVisible()
    expect(screen.getByText('dispatch')).toBeVisible()
  })

  it('通知叠放，展开后可查看旧通知和单条详情', async () => {
    const user = userEvent.setup()
    view(<ActivityStack events={[event('rework.triggered', { id: '1' }), event('proof.signed', { id: '2' })]}
      select={vi.fn()} hidden={false} />)
    expect(screen.getByTestId('toast-stack')).toHaveAttribute('data-expanded', 'false')
    expect(screen.getByTestId('toast-1')).toHaveAttribute('aria-hidden', 'true')
    await user.click(screen.getByTestId('toast-expand-all'))
    expect(screen.getByTestId('toast-stack')).toHaveAttribute('data-expanded', 'true')
    await user.click(within(screen.getByTestId('toast-1')).getByRole('button'))
    expect(screen.getByTestId('toast-detail')).toHaveTextContent('本次检查未通过')
    await user.keyboard('{Escape}')
    expect(screen.queryByTestId('toast-detail')).not.toBeInTheDocument()
  })

  it('证明抽屉默认折叠技术细节，展开后可复制后端提供的原始证明', async () => {
    const user = userEvent.setup()
    const payload: Proof = {
      task_id: task.task_id, proof: { head_sha: 'abc123' }, lvf: '--LVF--\nPASS', stale: false,
      stale_reason: null, diff_summary: 'one file changed', stdout: 'pass', stderr: '',
    }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      expect(url).toBe('/api/tasks/task-1/proof')
      return apiResponse(payload)
    }))
    view(<ProofDrawer task={task} run={vi.fn()} onClose={vi.fn()} cleanup={vi.fn()} onStale={vi.fn()} />)
    expect(await screen.findByText('检查通过')).toBeVisible()
    expect(screen.getByTestId('proof-tech-panel')).not.toBeVisible()
    await user.click(screen.getByTestId('proof-tech-toggle'))
    expect(screen.getByTestId('proof-lvf-text')).toBeVisible()
    expect(screen.getByTestId('proof-stdout')).toHaveTextContent('pass')
    await user.click(screen.getByTestId('copy-proof-btn'))
    expect(await navigator.clipboard.readText()).toBe(payload.lvf)
    expect(screen.getByTestId('copy-proof-btn')).toHaveTextContent('已复制')
  })

  it('工作室生成结构化任务和人可读条件，按需展示编译预览', async () => {
    const user = userEvent.setup()
    const fetch = vi.fn(async (url: string, options: RequestInit) => {
      if (url === '/api/tasks/draft-from-goal') {
        expect(JSON.parse(options.body as string)).toMatchObject({ goal: '修复导出乱码', backend: 'demo' })
        return apiResponse({ ...task, rationale: '先核对导出内容。', generated_by: 'template', human_checks: lint.human_checks })
      }
      if (url === '/api/asl/lint') {
        expect(JSON.parse(options.body as string)).toEqual({ asl_spec: asl, title: task.title, suite_checks: [] })
        return apiResponse(lint)
      }
      throw new Error('Unexpected test request: ' + url)
    })
    vi.stubGlobal('fetch', fetch)
    view(<Studio repo="/tmp/repo" onClose={vi.fn()} onSaved={vi.fn()} />)
    expect(screen.getByTestId('tech-details-panel')).not.toBeVisible()
    await user.type(screen.getByTestId('goal-input'), '修复导出乱码')
    await user.click(screen.getByTestId('draft-from-goal-btn'))
    expect(await screen.findByText('核对加法结果')).toBeVisible()
    expect(screen.getByTestId('studio-title')).toHaveValue(task.title)
    expect(screen.getByTestId('tech-details-panel')).not.toBeVisible()
    await user.click(screen.getByTestId('tech-details-toggle'))
    await user.click(screen.getByTestId('studio-mode-source'))
    expect(screen.getByTestId('studio-asl')).toHaveValue(asl)
    expect(await screen.findByTestId('studio-compiled-preview')).toHaveTextContent('def test_add')
  })

  it('遇到冻结冲突后保留工作室输入并引导解锁', async () => {
    const data: Task = { ...task, fin_frozen: false, status: 'DRAFT', asl_spec: '' }
    const user = userEvent.setup()
    const fetch = vi.fn(async (url: string, options: RequestInit) => {
      if (url === '/api/tasks/task-1' && options.method === 'PATCH') return apiResponse({ detail: 'Release --FIN-- before editing this frozen task' }, 409)
      if (url === '/api/tasks/task-1') return apiResponse(task)
      if (url === '/api/tasks/task-1/freeze') return apiResponse(data)
      throw new Error('Unexpected test request: ' + url)
    })
    vi.stubGlobal('fetch', fetch)
    view(<Studio task={data} onClose={vi.fn()} onSaved={vi.fn()} />)
    await user.clear(screen.getByTestId('studio-title'))
    await user.type(screen.getByTestId('studio-title'), '修订标题')
    await user.click(screen.getByTestId('save-task-btn'))
    await user.click(screen.getByTestId('save-task-btn'))
    const unlock = await screen.findByTestId('studio-unlock')
    expect(screen.getByRole('alert')).toHaveTextContent('请先解除锁定再编辑')
    await user.click(unlock)
    await waitFor(() => expect(screen.queryByTestId('studio-unlock')).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '上一步' }))
    expect(await screen.findByTestId('studio-title')).toHaveValue('修订标题')
  })

  it('为 ASL 字面值保留中文与补充平面字符，并支持按条移除单独断言', () => {
    const withComment = asl.replace('given {} expect {', 'given // braces }\n{} expect // semicolon ;\n{')
    const compiled = compileConditions({ asl_spec: withComment, suite_checks: [], protected_paths: [] }, [
      { id: 1, kind: 'function', target: 'report.read', input: '中文😀', expected: '表头' },
    ])
    expect(compiled.asl_spec).toContain(String.raw`swm_check_1("\u4e2d\u6587\U0001f600") == "\u8868\u5934";`)
    expect(removeAssertion(compiled.asl_spec, 0, 2)).not.toContain('add(2, 3) == 5;')
    expect(removeAssertion(compiled.asl_spec, 0, 3)).toBeUndefined()
  })

  it('生成后端接受的 SuiteSpec 以及追加的 ASL 片段，保留既有断言', () => {
    const compiled = compileConditions({ asl_spec: asl, suite_checks: [], protected_paths: [] }, [
      { id: 1, kind: 'function', target: 'algo.sort', input: '[3,1,1]', expected: '[1,1,3]' },
      { id: 2, kind: 'regex', target: 'uv', input: 'run\nscript.py', expected: 'ready|ok' },
      { id: 3, kind: 'pytest', target: 'tests/test_sort.py', input: '', expected: '' },
      { id: 4, kind: 'protected', target: 'contracts', input: '', expected: '' },
      { id: 5, kind: 'command', target: 'git', input: 'status', expected: '0' },
    ])
    expect(compiled.asl_spec).toContain('test algo.sort as swm_check_1;')
    expect(compiled.asl_spec).toContain('add(2, 3) == 5;')
    expect(compiled.asl_spec).toContain('swm_check_1([3, 1, 1]) == [1, 1, 3];')
    expect(compiled.suite_checks).toEqual([
      { kind: 'regex', title: '核对输出中的文字', command: ['uv', 'run', 'script.py'], expected_exit_code: 0, regex: 'ready|ok', stream: 'stdout' },
      { kind: 'pytest', title: '运行一组现有检查', path: 'tests/test_sort.py' },
      { kind: 'exit_code', title: '确认操作成功完成', command: ['git', 'status'], expected_exit_code: 0 },
    ])
    expect(compiled.protected_paths).toEqual(['contracts'])
  })
})
