import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { AnimatePresence, LayoutGroup, motion, useReducedMotion } from 'motion/react'
import { Diamond, FileText, FlaskConical, LoaderCircle, MoreHorizontal, PanelLeftClose, PanelLeftOpen, Plus, SlidersHorizontal } from 'lucide-react'
import { api, errorText, gates, gateState, proofStale, taskLabel, type Task, type TaskFields } from './api'
import { ActivityStack } from './Activity'
import { Advanced, ProofDrawer } from './Panels'
import { Studio } from './Studio'
import { InlineControls, TaskActions, TaskHeading, type InlineAction } from './TaskActions'
import { focusSpring, GateStepper, InlineError, morph, RollingNumber, Status, statusOf, useAnticipation } from './ui'
import { useSession } from './session'

type Panel = 'advanced' | 'new' | 'edit' | 'proof' | 'actions'
const railSpring = { type: 'spring', stiffness: 420, damping: 36 } as const

export function App() {
  const session = useSession()
  const { task, project, activities } = session
  const reduce = useReducedMotion()
  const [panel, setPanel] = useState<Panel | undefined>(() =>
    new URLSearchParams(window.location.search).get('mode') === 'advanced' ? 'advanced' : undefined,
  )
  const [action, setAction] = useState<InlineAction>()
  const [inlineRun, setInlineRun] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const [busy, setBusy] = useState('')
  const [rect, setRect] = useState<DOMRect>()
  const actionInFlight = useRef(false)
  const cardRef = useRef<HTMLElement>(null)
  const opener = useRef<HTMLElement>()
  const advancedButton = useRef<HTMLButtonElement>(null)
  const pageRef = useRef<HTMLDivElement>(null)
  const primaryButton = useRef<HTMLButtonElement>(null)
  const inlineHeading = useRef<HTMLDivElement>(null)
  const bodyGlow = useAnticipation()
  const topGlow = useAnticipation()

  const active = Boolean(task && (['RUNNING', 'VERIFYING', 'REWORK'].includes(task.status) || busy === task.task_id))
  const count = task ? gates.filter((_, index) => gateState(task, index).status === 'passed').length : 0
  const complete = count === 5 && task?.status === 'PASSED' && !proofStale(task)
  const items = session.items.filter(item => showArchived || !item.archived)
  const hasArchived = session.items.some(item => item.archived)
  const visibleTask = task && (!task.archived || showArchived) ? task : undefined

  useEffect(() => {
    function hotkey(event: KeyboardEvent) {
      if (panel || (event.target as HTMLElement | null)?.closest('input,textarea,select,[contenteditable]')) return
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'b' && matchMedia('(min-width: 881px)').matches) {
        event.preventDefault()
        setCollapsed(current => !current)
      }
      if (event.key === 'Escape' && inlineRun) {
        setInlineRun(false)
        requestAnimationFrame(() => primaryButton.current?.focus())
      }
    }
    window.addEventListener('keydown', hotkey)
    return () => window.removeEventListener('keydown', hotkey)
  }, [panel, inlineRun])

  const panelOpen = Boolean(panel)
  useLayoutEffect(() => {
    const page = pageRef.current
    if (!panelOpen) {
      if (opener.current) {
        const trigger = opener.current
        opener.current = undefined
        const next = trigger.isConnected && !trigger.matches(':disabled')
          ? trigger : page?.querySelector<HTMLElement>('[data-testid="card-more-btn"]:not(:disabled), [data-testid="new-task-btn"]:not(:disabled)')
        next?.focus({ preventScroll: true })
      }
      return
    }
    const overflow = document.body.style.overflow
    if (!opener.current) opener.current = advancedButton.current ?? undefined
    page?.setAttribute('inert', '')
    document.body.style.overflow = 'hidden'
    return () => {
      page?.removeAttribute('inert')
      document.body.style.overflow = overflow
    }
  }, [panelOpen])

  useEffect(() => { if (inlineRun) inlineHeading.current?.focus() }, [inlineRun])
  useEffect(() => {
    if (panel !== 'actions') return
    const reposition = () => setRect(cardRef.current?.getBoundingClientRect())
    window.addEventListener('resize', reposition)
    return () => window.removeEventListener('resize', reposition)
  }, [panel])

  function open(next: Panel) {
    if (!panel) opener.current = document.activeElement as HTMLElement
    setAction(undefined)
    setPanel(next)
  }
  function close() {
    setPanel(undefined)
    setAction(undefined)
  }
  function pick(id: string) {
    setInlineRun(false)
    session.select(id)
  }

  async function invoke(key: string, call: () => Promise<void>) {
    if (actionInFlight.current) return
    actionInFlight.current = true
    setBusy(key)
    session.setError('')
    try {
      await call()
    } catch (failure) {
      session.setError(errorText(failure))
      if (key !== 'demo') await session.refreshTask(key)
    } finally {
      actionInFlight.current = false
      setBusy('')
    }
  }

  function run(mode: 'run' | 'verify' = 'run', forceFreeze = false) {
    if (!task || active) return
    close()
    if (!task.fin_frozen && !forceFreeze) {
      setInlineRun(true)
      return
    }
    setInlineRun(false)
    void invoke(task.task_id, async () => {
      if (!task.fin_frozen) session.record(await api.freeze(task.task_id, true))
      const result = await (mode === 'verify' ? api.verify(task.task_id) : api.run(task.task_id))
      session.record(result)
    })
  }

  function demo() {
    if (!project || busy || actionInFlight.current) return
    close()
    setInlineRun(false)
    session.demoPending.current = true
    void invoke('demo', async () => {
      try { session.record(await api.demo(), true) }
      finally { session.demoPending.current = false }
    })
  }

  function perform(next: InlineAction, fields?: Partial<TaskFields>) {
    if (!task) return
    if (next === 'run') { run('run', true); return }
    close()
    void invoke(task.task_id, async () => {
      if (next === 'clean') {
        await api.cleanup(task.task_id)
        await session.refreshTask(task.task_id)
      } else if (next === 'lock') {
        session.record(await api.freeze(task.task_id, !task.fin_frozen))
      } else {
        const updated = await api.update(task.task_id, next === 'archive' ? { archived: !task.archived } : fields ?? {})
        session.record(updated)
        if (updated.archived) setShowArchived(true)
      }
    })
  }

  const displayed = visibleTask

  const primaryLabel = active ? '正在检查…' : task?.status === 'PASSED' && !proofStale(task) ? '查看证明'
    : task?.status === 'BLOCKED' || (task?.status === 'PASSED' && proofStale(task)) ? '重新检查' : '开始检查'

  return <LayoutGroup>
    <div id="console-page" className="app-shell" ref={pageRef}>
      <a className="skip-link" href="#main">跳到任务</a>
      <header className="topbar" {...topGlow}>
        <div className="brand">
          {collapsed ? <button type="button" className="brand-icon icon-button rail-brand" aria-label="展开任务栏"
            aria-expanded={false} aria-controls="task-rail" onClick={() => setCollapsed(false)}><PanelLeftOpen size={17} /></button>
            : <span className="brand-icon" aria-hidden="true"><Diamond size={17} /></span>}
          {collapsed && <span className="brand-icon mobile-brand" aria-hidden="true"><Diamond size={17} /></span>}
          <span>SmartWorkmate</span>
        </div>
        <div className="top-actions">
          <button className="button quiet" type="button" ref={advancedButton} data-testid="advanced-btn" aria-haspopup="dialog"
            aria-expanded={panel === 'advanced'} onClick={() => open('advanced')}><SlidersHorizontal size={17} /><span>高级工具</span></button>
          <button className="button primary" type="button" data-anticipate data-testid="new-task-btn" onClick={() => open('new')} disabled={!project}>
            <Plus size={16} /> 新建任务
          </button>
        </div>
      </header>
      <div className="workspace">
        <motion.aside className="task-rail" id="task-rail" data-collapsed={collapsed}
          initial={false} animate={{ width: collapsed ? 64 : 240 }} transition={reduce ? { duration: 0 } : railSpring}>
          <div className="rail-head">
            <motion.span initial={false} animate={{ opacity: collapsed ? 0 : 1, x: reduce || !collapsed ? 0 : -6 }}
              transition={{ duration: .16, delay: !collapsed && !reduce ? .06 : 0 }}>任务</motion.span>
            <button type="button" className="icon-button rail-toggle" aria-label={collapsed ? '展开任务栏' : '折叠任务栏'}
              aria-expanded={!collapsed} aria-controls="task-list" data-testid="rail-toggle" onClick={() => setCollapsed(!collapsed)}>
              {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
            </button>
          </div>
          <ul className="task-list" id="task-list" data-testid="task-list">
            {items.map(item => {
              const [label, tone] = statusOf(item)
              const current = item.task_id === session.selectedId
              return <li key={item.task_id}>
                <button type="button" className="task-item" aria-current={current ? 'true' : undefined}
                  data-testid={'task-item-' + item.task_id} title={taskLabel(item)} aria-label={taskLabel(item) + ' · ' + label}
                  onClick={() => pick(item.task_id)}>
                  <span className="rail-mark" data-tone={tone}>{collapsed ? <FileText size={17} /> : <i />}</span>
                  <motion.span className="rail-label" initial={false} animate={{ opacity: collapsed ? 0 : 1, x: reduce || !collapsed ? 0 : -6 }}
                    transition={{ duration: .16, delay: collapsed || reduce ? 0 : .06 }}>{taskLabel(item)}</motion.span>
                </button>
              </li>
            })}
          </ul>
          {hasArchived && <button type="button" className="button quiet archive-filter"
            aria-pressed={showArchived} aria-label={showArchived ? '隐藏归档任务' : '显示归档任务'}
            onClick={() => setShowArchived(!showArchived)}>{collapsed ? '归' : showArchived ? '隐藏归档' : '显示归档'}</button>}
        </motion.aside>
        <main className="stage" id="main" tabIndex={-1} {...bodyGlow}>
          {(items.length > 0 || hasArchived) && <nav className="task-switcher" aria-label="任务列表" data-testid="task-switcher">
            {items.map(item => <button className="chip" type="button" key={item.task_id} aria-pressed={item.task_id === session.selectedId}
              data-testid={'switch-' + item.task_id} onClick={() => pick(item.task_id)}>{taskLabel(item)}</button>)}
            {hasArchived && <button className="chip" type="button" aria-pressed={showArchived}
              onClick={() => setShowArchived(!showArchived)}>{showArchived ? '隐藏归档' : '显示归档'}</button>}
          </nav>}
          <InlineError>{session.error}</InlineError>
          {displayed
            ? <motion.section className="task-card" ref={cardRef} data-testid="task-card" layoutId={'task-card-' + displayed.task_id}
              transition={{ layout: focusSpring }}>
                <div className="card-top"><Status task={displayed} />
                  <button className="icon-button" type="button" data-testid="card-more-btn" aria-haspopup="dialog"
                    aria-expanded={panel === 'actions'} aria-label="更多操作" disabled={!session.hasDetail} onClick={() => {
                      setRect(cardRef.current?.getBoundingClientRect()); setInlineRun(false); open('actions')
                    }}><MoreHorizontal size={20} /></button>
                </div>
                <TaskHeading task={displayed} complete={complete} />
                {displayed.description && <p className="task-goal">{displayed.task_id.startsWith('demo-') && displayed.title === 'Fail → Rework → Pass'
                  ? '观察任务从检查失败到自动返修，再到生成可信证明。' : displayed.description}</p>}
                <div className="checks-heading"><h2>检查</h2>
                  <span aria-label={count + ' / ' + gates.length}><RollingNumber value={count} /> / {gates.length}</span>
                </div>
                <GateStepper task={displayed} />
                <div className="sr-only" role="status">{count === 5 && displayed.status === 'PASSED' && !proofStale(displayed) ? '五项检查通过' : ''}</div>
                {displayed.status === 'REWORK' && <p className="substatus">自动返修第 {displayed.attempt ?? 1}/{displayed.max_attempts} 次</p>}
                {displayed.status === 'TAMPER_DETECTED' && <p className="substatus">受保护文件有改动，请先核对任务要求。</p>}
                {displayed.archived && <p className="substatus">已归档</p>}
                <div className="card-action-wrap">
                  <AnimatePresence initial={false}>
                    {inlineRun
                      ? <motion.div ref={inlineHeading} tabIndex={-1} className="inline-card" key="inline" layoutId="card-run" transition={morph}>
                          <InlineControls action="run" task={displayed} perform={perform} back={() => {
                            setInlineRun(false); requestAnimationFrame(() => primaryButton.current?.focus())
                          }} />
                        </motion.div>
                      : <motion.button ref={primaryButton} type="button" className="button primary" layoutId="card-run" key="primary" data-anticipate
                        data-testid="task-primary-btn" disabled={active || !session.hasDetail || (displayed.archived && displayed.status !== 'PASSED')}
                        onClick={() => displayed.status === 'PASSED' && !proofStale(displayed) ? open('proof') : run()}>
                          {active && <LoaderCircle size={16} className="spinner" />}{primaryLabel}
                        </motion.button>}
                  </AnimatePresence>
                </div>
              </motion.section>
            : <section className="task-card empty" data-testid="empty-state">
                {session.loading ? <h1 role="status">正在载入任务…</h1> : session.error && !project
                  ? <><h1>连接失败</h1><button className="button primary" type="button" onClick={session.connect}>重试</button></>
                  : busy === 'demo' ? <h1 role="status">正在准备演示…</h1> : <>
                    <h1>开始第一项任务</h1>
                    <button className="button primary" type="button" onClick={() => open('new')} disabled={!project}>新建任务</button>
                    <button className="button quiet" type="button" onClick={demo} disabled={!project} data-testid="empty-demo-btn">
                      <FlaskConical size={16} /> 运行实操演示</button>
                  </>}
              </section>}
        </main>
      </div>
      <ActivityStack events={activities} select={pick} hidden={!!panel} />
    </div>
    <AnimatePresence initial={false}>
      {panel === 'advanced' && <Advanced key="advanced" project={project} changeProject={session.changeProject}
        events={activities} connection={session.connection} onClose={close} demo={demo} busy={!!busy} />}
      {(panel === 'new' || (panel === 'edit' && displayed)) && <Studio key={panel === 'edit' ? 'edit-' + displayed?.task_id : 'new'}
        task={panel === 'edit' ? displayed : undefined} repo={project?.repo_root} onClose={close}
        onSaved={(result, dismiss) => { session.record(result, true); if (dismiss) close() }} />}
      {panel === 'proof' && displayed && <ProofDrawer key={'proof-' + displayed.task_id} task={displayed} onClose={close}
        run={() => run()}
        cleanup={async () => { await api.cleanup(displayed.task_id); await session.refreshTask(displayed.task_id) }}
        onStale={stale => { if (stale !== proofStale(displayed)) void session.refreshTask(displayed.task_id) }} />}
      {panel === 'actions' && displayed && rect && <TaskActions key={'actions-' + displayed.task_id}
        task={displayed} rect={rect} complete={complete} active={active}
        perform={perform} action={action} onAction={setAction} onClose={close}
        run={() => run()} verify={() => run('verify')} proof={() => open('proof')} edit={() => open('edit')} />}
    </AnimatePresence>
  </LayoutGroup>
}
