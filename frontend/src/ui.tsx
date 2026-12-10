import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronRight, X } from 'lucide-react'
import { AnimatePresence, motion, useIsPresent, useReducedMotion } from 'motion/react'
import { backends, gates, gateState, proofStale, taskStates, type Task } from './api'

export const easeOut = [0.22, 1, 0.36, 1] as const
export const morph = { type: 'spring', stiffness: 400, damping: 32 } as const
export const focusSpring = { type: 'spring', visualDuration: 0.28, bounce: 0 } as const

export function TechnicalDetails({ children, scope = 'tech-details' }: { children: ReactNode; scope?: string }) {
  const id = useId()
  const [open, setOpen] = useState(false)
  return <section className="technical">
    <button className="technical-toggle" type="button" aria-expanded={open} aria-controls={id}
      data-testid={scope + '-toggle'} onClick={() => setOpen(!open)}>
      查看技术细节{scope === 'tech-details' ? '（高级选项）' : ''}<ChevronRight size={15} />
    </button>
    <div id={id} hidden={!open} className="technical-body" data-testid={scope + '-panel'}>{children}</div>
  </section>
}

export function Facts({ entries }: { entries: [string, ReactNode][] }) {
  return <dl className="facts">{entries.map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{value ?? '—'}</dd></div>,
  )}</dl>
}

export function Code({ children, testId }: { children: unknown; testId?: string }) {
  return <pre data-testid={testId}>{(typeof children === 'string' ? children : JSON.stringify(children, null, 2)) || '—'}</pre>
}

export function statusOf(task: Task) {
  return task.status === 'PASSED' && proofStale(task) ? ['证明已过期', 'fail'] as const : taskStates[task.status]
}

export function Status({ task }: { task: Task }) {
  const [label, tone] = statusOf(task)
  return <span className="status" data-tone={tone} data-testid="task-status-chip"><i />{label}</span>
}

const gateLabels = { pending: '等待检查', running: '正在检查', passed: '已通过', failed: '未通过', tamper: '发现改动' }

export function GateStepper({ task, proof = false }: { task: Task; proof?: boolean }) {
  const reduce = useReducedMotion()
  return <ol className="check-list" data-testid={proof ? 'proof-gate-stepper' : 'gate-stepper'}>
    {gates.map(([key, title], index) => {
      const gate = gateState(task, index)
      return <li key={key} data-testid={proof ? 'proof-check-item-' + index : 'check-item-' + index}
        data-status={gate.status} className="check-item">
        <span className="check-icon" aria-hidden="true">
          {gate.status === 'passed' && <motion.span initial={reduce ? false : { scale: .4, opacity: 0 }}
            animate={reduce ? { opacity: 1 } : { scale: [.4, 1.14, 1], opacity: 1 }}
            transition={{ duration: .32, ease: [.34, 1.36, .64, 1] }}><Check size={12} strokeWidth={2.8} /></motion.span>}
          {(gate.status === 'failed' || gate.status === 'tamper') && <X size={12} strokeWidth={2.6} />}
        </span>
        <span className="check-label" data-testid={proof ? undefined : 'gate-row-' + key}>{title}</span>
        <span className={gate.status === 'failed' || gate.status === 'tamper' ? 'check-note' : 'sr-only'}>{gateLabels[gate.status]}</span>
      </li>
    })}
  </ol>
}

export function CompletionRing() {
  const reduce = useReducedMotion()
  return <svg className="completion-ring" viewBox="0 0 22 22" aria-hidden="true">
    <motion.circle cx="11" cy="11" r="8.5" initial={reduce ? false : { pathLength: 0 }}
      animate={{ pathLength: 1 }} transition={{ duration: reduce ? 0 : .7, delay: reduce ? 0 : .12, ease: easeOut }} />
    <motion.path d="M7.5 11.2 10 13.4l4.6-5" initial={reduce ? false : { pathLength: 0, opacity: 0 }}
      animate={{ pathLength: 1, opacity: 1 }} transition={{ duration: reduce ? 0 : .42, delay: reduce ? 0 : .42, ease: easeOut }} />
  </svg>
}

export function RollingNumber({ value }: { value: number }) {
  const reduce = useReducedMotion()
  const previous = useRef(value)
  const direction = value >= previous.current ? 1 : -1
  useLayoutEffect(() => { previous.current = value }, [value])
  return <span className="rolling-number" aria-label={String(value)}>
    {String(value).split('').reverse().map((digit, place) =>
      <span className="digit-cell" aria-hidden="true" key={place}>
        <AnimatePresence initial={false} custom={direction}>
          <motion.span key={digit} className="digit"
            variants={{
              enter: (dir: number) => ({ y: dir * 12, opacity: 0, filter: 'blur(1px)' }),
              exit: (dir: number) => ({ y: -dir * 12, opacity: 0, filter: 'blur(1px)' }),
              center: { y: 0, opacity: 1, filter: 'blur(0px)' },
            }}
            custom={direction} initial={reduce ? false : 'enter'} animate="center" exit={reduce ? undefined : 'exit'}
            transition={{ ...morph, opacity: { duration: .13 }, filter: { duration: .13 } }}>{digit}</motion.span>
        </AnimatePresence>
      </span>,
    )}
  </span>
}

export function BackendPicker({ value, select, testPrefix = 'studio-backend', all = false }: {
  value: string; select: (id: string) => void; testPrefix?: string; all?: boolean
}) {
  const id = useId()
  const options = all ? backends : backends.slice(0, 4)
  return <div className="segments" data-testid="backend-group" role="group" aria-label="执行方式">
    {(options.some(([key]) => key === value) ? options : [...options, [value, value]]).map(([key, label]) =>
      <button type="button" key={key} aria-pressed={key === value} data-testid={testPrefix + '-' + key} onClick={() => select(key)}>
        {key === value && <motion.span className="segment-highlight" layoutId={id} transition={morph} />}
        <span>{label}</span>
      </button>)}
  </div>
}

export function StepCounter({ value, change }: { value: number; change: (n: number) => void }) {
  return <div className="step-counter" data-testid="studio-retries">
    <button type="button" aria-label="减少尝试次数" data-testid="retry-minus" disabled={value <= 1} onClick={() => change(value - 1)}>−</button>
    <output aria-label="最多尝试次数" data-testid="retry-value"><RollingNumber value={value} /></output>
    <button type="button" aria-label="增加尝试次数" data-testid="retry-plus" disabled={value >= 20} onClick={() => change(value + 1)}>+</button>
  </div>
}

export function LockSwitch({ checked, onChange }: { checked: boolean; onChange: (value: boolean) => void }) {
  return <label className="setting-row">
    <span><strong>锁定要求</strong><small>锁定后，修改前需要解除锁定。</small></span>
    <span className="switch"><input type="checkbox" role="switch" aria-label="锁定要求" data-testid="lock-switch"
      checked={checked} onChange={e => onChange(e.target.checked)} />
      <span className="switch-track"><motion.span layout transition={morph} /></span>
    </span>
  </label>
}

const focusable = 'button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]'
function focusTargets(element: HTMLElement) {
  return [...element.querySelectorAll<HTMLElement>(focusable)].filter(target =>
    !target.closest('[hidden], [inert], [aria-hidden="true"], fieldset:disabled') && target.tabIndex >= 0,
  )
}

export function Dialog({ title, subtitle, kind = 'drawer', testId, layoutId, rect, header, children, footer, onClose, onKeys }: {
  title: string
  subtitle?: string
  kind?: 'drawer' | 'proof' | 'focus'
  testId: string
  layoutId?: string
  rect?: DOMRect
  header?: ReactNode
  children: ReactNode
  footer?: ReactNode
  onClose: () => void
  onKeys?: (event: KeyboardEvent<HTMLDivElement>) => void
}) {
  const reduce = useReducedMotion()
  const present = useIsPresent()
  const titleId = useId()
  const panel = useRef<HTMLDivElement>(null)
  const dismiss = useRef(onClose)
  dismiss.current = onClose

  useLayoutEffect(() => {
    if (!present) return
    const dialog = panel.current
    const initial = dialog?.querySelector<HTMLElement>('[data-autofocus]:not(:disabled)') ?? dialog
    initial?.focus({ preventScroll: true })
    function capture(event: globalThis.KeyboardEvent) {
      const top = [...document.querySelectorAll('.overlay:not([aria-hidden="true"]) .modal')].at(-1)
      if (event.key !== 'Escape' || top !== dialog) return
      event.preventDefault()
      event.stopPropagation()
      dismiss.current()
    }
    document.addEventListener('keydown', capture, true)
    return () => document.removeEventListener('keydown', capture, true)
  }, [present])

  function keyboard(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Tab' || (kind === 'focus' && ['ArrowUp', 'ArrowDown'].includes(event.key)
      && !['INPUT', 'TEXTAREA', 'SELECT'].includes((event.target as HTMLElement).tagName))) {
      const targets = focusTargets(event.currentTarget)
      const index = targets.indexOf(document.activeElement as HTMLElement)
      const reverse = event.key === 'ArrowUp' || event.shiftKey
      if (event.key !== 'Tab' || index < 0 || (reverse ? index === 0 : index === targets.length - 1)) {
        event.preventDefault()
        const next = index < 0 ? reverse ? targets.at(-1) : targets[0]
          : targets[(index + (reverse ? -1 : 1) + targets.length) % targets.length]
        ;(next ?? event.currentTarget).focus()
      }
    }
    if (!event.defaultPrevented) onKeys?.(event)
  }

  const focus = kind === 'focus'
  const initial = reduce ? { opacity: 0 } : focus ? { opacity: 0, scale: .98 } : { opacity: 0, x: '100%' }
  const animate = reduce ? { opacity: 1 } : focus ? { opacity: 1, scale: 1.02 } : { opacity: 1, x: 0 }
  return createPortal(<div className={'overlay overlay-' + kind} aria-hidden={!present || undefined}
    ref={element => { if (element) element.inert = !present }}>
    <motion.div className="scrim" aria-hidden="true" onClick={onClose}
      initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: .16 }} />
    <motion.div className={'modal modal-' + kind} tabIndex={-1} ref={panel} role="dialog"
      aria-modal="true" aria-labelledby={titleId} onKeyDown={keyboard} data-testid={testId}
      layoutId={reduce ? undefined : layoutId}
      style={rect && rect.width > 0 ? {
        left: rect.left, top: Math.min(Math.max(8, rect.top), Math.max(8, window.innerHeight - 240)),
        width: rect.width, minHeight: Math.min(rect.height, window.innerHeight - Math.max(8, rect.top) - 12),
        maxHeight: Math.max(220, window.innerHeight - Math.max(8, rect.top) - 12),
      } : undefined}
      initial={focus && !reduce ? false : initial} animate={animate}
      exit={{ ...initial, transition: { duration: .16, ease: easeOut } }}
      transition={{ duration: .32, ease: easeOut, layout: focusSpring }}>
      {header}
      <header className="modal-header">
        <div><h2 id={titleId}>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>
        <button className="icon-button" type="button" aria-label="关闭" onClick={onClose}
          data-testid={focus ? 'card-menu-close' : testId + '-close'}><X size={17} /></button>
      </header>
      <div className="modal-body">{children}</div>
      {footer && <footer className="modal-footer">{footer}</footer>}
    </motion.div>
  </div>, document.body)
}

export function InlineError({ children }: { children?: ReactNode }) {
  return children ? <p className="inline-error" role="alert">{children}</p> : null
}

export function useAnticipation() {
  const reduce = useReducedMotion()
  const previous = useRef<{ x: number; y: number; time: number }>()
  const resetTimer = useRef<number>()
  const glowing = useRef<HTMLElement | null>(null)

  function clear() {
    window.clearTimeout(resetTimer.current)
    glowing.current?.removeAttribute('data-anticipated')
    glowing.current = null
    previous.current = undefined
  }
  useEffect(() => clear, [])

  function predict(event: PointerEvent<HTMLElement>) {
    if (reduce || event.pointerType !== 'mouse' || !matchMedia('(hover: hover) and (pointer: fine)').matches) return
    const point = { x: event.clientX, y: event.clientY, time: event.timeStamp }
    const target = event.currentTarget.querySelector<HTMLButtonElement>('[data-anticipate]:not(:disabled)')
    const rect = target?.getBoundingClientRect()
    const last = previous.current
    const elapsed = last ? point.time - last.time : 0
    previous.current = point
    if (!rect || !target || !last || elapsed <= 0 || elapsed > 160) return
    const dx = (point.x - last.x) / elapsed
    const dy = (point.y - last.y) / elapsed
    const cx = (rect.left + rect.right) / 2 - point.x
    const cy = (rect.top + rect.bottom) / 2 - point.y
    const arrival = Math.min(200, (cx * dx + cy * dy) / Math.max(.0001, dx * dx + dy * dy))
    const x = point.x + dx * arrival
    const y = point.y + dy * arrival
    if (arrival > 0 && x >= rect.left - 6 && x <= rect.right + 6 && y >= rect.top - 6 && y <= rect.bottom + 6) {
      if (glowing.current !== target) glowing.current?.removeAttribute('data-anticipated')
      target.setAttribute('data-anticipated', '')
      glowing.current = target
      window.clearTimeout(resetTimer.current)
      resetTimer.current = window.setTimeout(clear, 200)
    } else if (glowing.current) {
      glowing.current.removeAttribute('data-anticipated')
      glowing.current = null
    }
  }
  return { onPointerMove: predict, onPointerLeave: clear }
}
