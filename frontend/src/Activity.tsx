import { useEffect, useState, type PointerEvent } from 'react'
import { ChevronDown } from "lucide-react"
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { type Activity, type Tone } from './api'
import { easeOut } from './ui'

const labels: Record<string, [string, Tone, string]> = {
  'task.created': ['已创建任务', 'stale', '任务已加入列表。'],
  'task.frozen': ['已更新锁定状态', 'fin', '可在任务操作中查看当前锁定状态。'],
  'run.started': ['开始检查', 'run', '正在执行任务并核对结果。'],
  'rework.triggered': ['正在自动返修', 'fail', '本次检查未通过，正在准备下一次尝试。'],
  'tamper.detected': ['受保护文件有改动', 'tamper', '检查已停止，请核对任务要求。'],
  'proof.signed': ['证明已生成', 'pass', '可打开任务查看证明。'],
  'worktree.cleaned': ['已清理工作区', 'stale', '任务的临时工作区已卸载。'],
  'run.completed': ['检查结束', 'pass', '可打开任务查看检查结果。'],
  'run.blocked': ['检查已暂停', 'tamper', '请查看任务并处理未通过的检查。'],
}

function content(event: Activity): [string, Tone, string] {
  if (event.type === 'run.completed' && event.payload?.status === 'TAMPER_DETECTED') return labels['tamper.detected']
  if (event.type === 'task.frozen' && event.payload?.fin_frozen === false) return ['已解除锁定', 'fin', '现在可以修改任务。']
  return labels[event.type] ?? ['任务有更新', 'stale', '可打开任务查看详情。']
}

export function ActivityStack({ events, select, hidden }: { events: Activity[]; select: (id: string) => void; hidden: boolean }) {
  const reduce = useReducedMotion()
  const [pinned, setPinned] = useState(false)
  const [hover, setHover] = useState(false)
  const [hiddenId, setHiddenId] = useState<Activity['id']>()
  const [detail, setDetail] = useState<Activity['id']>()
  const notices = events.filter(event => event.type in labels).slice(-25).reverse()
  const newest = notices[0]
  const expanded = pinned || hover
  const displayed = expanded ? notices : notices.slice(0, 3)
  const collapsed = !expanded && hiddenId === newest?.id

  useEffect(() => {
    if (!newest || hover || pinned) return
    const timeout = window.setTimeout(() => setHiddenId(newest.id), 8000)
    return () => window.clearTimeout(timeout)
  }, [newest, hover, pinned])

  if (!newest || hidden) return null

  function enter(event: PointerEvent<HTMLElement>) {
    if (event.pointerType === 'mouse' && matchMedia('(hover: hover) and (pointer: fine)').matches) setHover(true)
  }

  return <aside className="activity-stack" data-testid="toast-stack" data-expanded={expanded} data-collapsed={collapsed}
    aria-label="通知" onPointerEnter={enter} onPointerLeave={() => { setHover(false); if (!pinned) setDetail(undefined) }}
    onKeyDown={event => {
      if (event.key !== 'Escape') return
      event.stopPropagation()
      if (detail != null) setDetail(undefined)
      else { setHover(false); setPinned(false) }
    }}>
    <span className="sr-only" role="status">{content(newest)[0]}</span>
    {collapsed ? <button type="button" className="button secondary activity-pill" onClick={() => setPinned(true)}
      data-testid="toast-expand-all">通知 <span>{notices.length}</span></button> : <>
      {expanded && <div className="activity-header"><strong>通知</strong>
        <button className="icon-button" aria-label="收起通知" type="button" data-testid="toast-collapse"
          onClick={() => { setPinned(false); setHover(false); setDetail(undefined) }}><ChevronDown size={17} /></button></div>}
      <div className="activity-items" role="log" aria-live="off">
        <AnimatePresence initial={false}>
          {displayed.map((event, index) => {
            const [title, tone, summary] = content(event)
            const open = expanded && detail === event.id
            return <motion.article layout={reduce ? false : 'position'} className="activity-card"
              data-tone={tone} key={event.id} data-testid={'toast-' + event.id}
              aria-hidden={!expanded && index > 0 || undefined}
              style={{ zIndex: displayed.length - index }}
              initial={reduce ? false : { opacity: 0, y: 14, scale: .97 }}
              animate={{ opacity: expanded ? 1 : 1 - index * .12, y: expanded || reduce ? 0 : -8 * index,
                scale: expanded || !index || reduce ? 1 : .94 - (index - 1) * .03 }}
              exit={{ opacity: 0, x: reduce ? 0 : 12, transition: { duration: .16, ease: easeOut } }}
              transition={{ type: 'spring', stiffness: 400, damping: 32, opacity: { duration: .18 } }}>
              <button type="button" className="activity-item" aria-expanded={open}
                tabIndex={!expanded && index > 0 ? -1 : undefined}
                data-testid={!expanded && !index ? 'toast-expand-all' : undefined} onClick={() => {
                  if (!expanded) setPinned(true)
                  else { setPinned(true); setDetail(open ? undefined : event.id) }
                }}>
                <span className="pixels" aria-hidden="true">{Array.from({ length: 9 }, (_, i) => <i key={i} style={{ animationDelay: i * .035 + 's' }} />)}</span>
                <span>{title}</span>
                {Number.isFinite(Date.parse(event.timestamp)) &&
                  <time dateTime={event.timestamp}>{new Date(event.timestamp).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}</time>}
              </button>
              {open && <div className="activity-detail" data-testid="toast-detail">
                <p>{summary}</p>
                {event.task_id && <button className="button quiet" type="button" onClick={() => {
                  select(event.task_id!); setDetail(undefined); setHover(false); setPinned(false)
                }}>打开任务</button>}
              </div>}
            </motion.article>
          })}
        </AnimatePresence>
      </div>
    </>}
  </aside>
}

export function ActivityLog({ events }: { events: Activity[] }) {
  return <section data-testid="event-log-panel">
    <h3>实时事件</h3>
    {!events.length ? <p>暂无事件。</p> : <ol className="activity-log">
      {events.slice(-20).reverse().map(event =>
        <li key={event.id}><strong>{event.type}</strong><span>{event.message}</span></li>)}
    </ol>}
  </section>
}
