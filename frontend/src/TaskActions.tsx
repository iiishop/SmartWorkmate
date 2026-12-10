import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Archive, ChevronRight, ClipboardCheck, FileCheck2, Layers, Lock, LockOpen, Pencil, Play, RotateCcw, Trash2, X } from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { backends, proofStale, taskLabel, type Task, type TaskFields } from './api'
import { BackendPicker, CompletionRing, Dialog, easeOut, morph, Status, StepCounter } from './ui'

export type InlineAction = 'backend' | 'attempts' | 'lock' | 'clean' | 'archive' | 'run'
const rowIcons = { backend: Layers, attempts: RotateCcw, lock: Lock, clean: Trash2, archive: Archive, run: Play }

type Controls = {
  task: Task
  perform: (action: InlineAction, fields?: Partial<TaskFields>) => void
}

export function TaskHeading({ task, complete, duplicate = false }: { task: Task; complete: boolean; duplicate?: boolean }) {
  return <div className="task-title">
    {duplicate ? <h2>{taskLabel(task)}</h2> : <h1>{taskLabel(task)}</h1>}{complete && !proofStale(task) && <CompletionRing />}
  </div>
}

export function InlineControls({ action, task, perform, back }: Controls & { action: InlineAction; back: () => void }) {
  const [backend, setBackend] = useState(task.backend)
  const [limit, setLimit] = useState(task.max_attempts)
  const locked = task.fin_frozen
  const descriptions: Record<InlineAction, [string, string, string]> = {
    lock: locked ? ['解除锁定', '解锁后可以修改任务和验收条件。', '解除锁定']
      : ['锁定要求', '锁定当前的验收条件与受保护文件。', '锁定'],
    clean: ['清理工作区', '清理后，这张任务的证明可能失效。', '确认清理'],
    archive: [task.archived ? '恢复任务' : '归档任务', task.archived ? '恢复后可继续检查。' : '归档后可在任务列表中恢复。', '确认'],
    run: ['锁定并检查', '开始检查前需要锁定任务要求。', '锁定并检查'],
    backend: ['执行方式', locked ? '请先解除锁定再修改执行方式。' : '', '保存'],
    attempts: ['最多尝试次数', locked ? '请先解除锁定再修改尝试次数。' : '', '保存'],
  }
  const [title, subtitle, confirm] = descriptions[action]
  const disabled = locked && (action === 'backend' || action === 'attempts' || action === 'archive')
  return <div className="inline-contents" data-testid={'menu-' + action + '-panel'}>
    <div className="section-row"><h3>{title}</h3><button type="button" className="icon-button" aria-label="返回任务操作" onClick={back}
      data-testid={'menu-' + action + '-back'}><X size={16} /></button></div>
    {subtitle && <p>{subtitle}</p>}
    {action === 'backend' && !disabled && <BackendPicker value={backend} select={setBackend} testPrefix="menu-backend" all />}
    {action === 'attempts' && !disabled && <StepCounter value={limit} change={setLimit} />}
    <div className="inline-actions">
      <button type="button" className="button quiet" onClick={back}>取消</button>
      {disabled
        ? <button type="button" className="button primary" onClick={() => perform('lock')}>解除锁定</button>
        : <button type="button" className={'button ' + (action === 'clean' ? 'danger' : 'primary')} data-testid={'confirm-' + action}
          onClick={() => perform(action, action === 'backend' ? { backend } : action === 'attempts' ? { max_attempts: limit } : undefined)}>{confirm}</button>}
    </div>
  </div>
}

export function TaskActions({ task, rect, complete, active, perform, action, onAction, onClose, run, verify, proof, edit }: Controls & {
  rect: DOMRect
  complete: boolean
  active: boolean
  action?: InlineAction
  onAction: (next?: InlineAction) => void
  onClose: () => void
  run: () => void
  verify: () => void
  proof: () => void
  edit: () => void
}) {
  const reduce = useReducedMotion()
  const rowList = useRef<HTMLDivElement>(null)
  const lastAction = useRef<InlineAction>()
  useEffect(() => {
    const previous = lastAction.current
    lastAction.current = action
    if (!action && !previous) return
    const target = action ? 'menu-' + action + '-back' : 'menu-' + previous
    rowList.current?.querySelector<HTMLElement>('[data-testid="' + target + '"]')?.focus({ preventScroll: true })
  }, [action])
  const menuItems: { id: string; label: string; icon: typeof Play; select: () => void; disabled?: boolean; secondary?: ReactNode }[] = [
    { id: 'run', label: task.status === 'PASSED' ? '重新检查' : '开始检查', icon: Play, select: run, disabled: active || task.archived },
    { id: 'verify', label: '仅运行检查', icon: ClipboardCheck, select: verify, disabled: active || task.archived || !task.fin_frozen },
    { id: 'lock', label: task.fin_frozen ? '解除锁定' : '锁定要求', icon: task.fin_frozen ? LockOpen : Lock, select: () => onAction('lock'), disabled: active },
    { id: 'proof', label: '查看证明', icon: FileCheck2, select: proof },
    { id: 'edit', label: '编辑任务', icon: Pencil, select: edit, disabled: active },
    { id: 'backend', label: '执行方式', icon: Layers, select: () => onAction('backend'), disabled: active,
      secondary: backends.find(([key]) => key === task.backend)?.[1] ?? task.backend },
    { id: 'attempts', label: '尝试次数', icon: RotateCcw, select: () => onAction('attempts'), disabled: active, secondary: task.max_attempts },
    { id: 'clean', label: '清理工作区', icon: Trash2, select: () => onAction('clean'), disabled: active || !task.worktree_active },
    { id: 'archive', label: task.archived ? '恢复任务' : '归档任务', icon: Archive, select: () => onAction('archive'), disabled: active },
  ]
  return <Dialog title="任务操作" kind="focus" rect={rect} testId="card-menu" layoutId={'task-card-' + task.task_id}
    onClose={action ? () => onAction(undefined) : onClose}
    header={<div className="focus-top"><div className="card-top"><Status task={task} /></div><TaskHeading task={task} complete={complete} duplicate /></div>}>
    <div className="menu-rows" ref={rowList}>
      {menuItems.map(({ id, label, icon: Icon, select, disabled, secondary }, index) => {
        const expanded = action === id
        const expandable = id in rowIcons && id !== 'run'
        const layout = 'menu-control-' + id
        return <div key={id} className="menu-row-slot">
          <AnimatePresence initial={false}>
            {expanded
              ? <motion.section className="inline-card" key="inline" layout layoutId={reduce ? undefined : layout}
                transition={morph}>
                  <InlineControls action={action} task={task} perform={perform} back={() => onAction()} />
                </motion.section>
              : <motion.button className={'menu-row' + (id === 'clean' ? ' menu-danger' : '')}
                key="button" type="button" layoutId={reduce ? undefined : layout}
                data-testid={id === 'edit' ? 'edit-task-asl-btn' : 'menu-' + id}
                aria-expanded={expandable ? false : undefined} disabled={disabled} onClick={select}
                initial={reduce ? false : { opacity: 0, x: -7 }} animate={{ opacity: 1, x: 0 }}
                transition={{ duration: .20, delay: reduce ? 0 : index * .03, ease: easeOut, layout: morph }}>
                  <Icon size={16} /><span data-testid={id === 'edit' ? 'menu-edit' : undefined}>{label}</span>
                  {secondary !== undefined && <small>{secondary}</small>}
                  {expandable && secondary !== undefined && <ChevronRight size={15} />}
                </motion.button>}
          </AnimatePresence>
        </div>
      })}
    </div>
  </Dialog>
}
