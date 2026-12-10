import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, errorText, eventTypes, gates, gateState, taskStates, type Activity, type Project, type Task, type TaskStatus } from './api'

export function applyActivity(task: Task, event: Activity): Task {
  const payload = event.payload
  const status = payload?.status as TaskStatus | undefined
  const hasGate = event.gate_index != null && gates[event.gate_index] && event.gate_status
  const attempt = event.attempt ?? task.attempt
  const cleaned = event.type === 'worktree.cleaned'
  const reset = event.type === 'run.started' || (event.type === 'gate.updated' && (attempt ?? 0) > (task.attempt ?? 0))
  const nextGates = reset ? gates.map(() => ({ status: 'pending' as const })) : gates.map((_, index) => gateState(task, index))
  if (hasGate) {
    nextGates[event.gate_index!] = {
      status: event.gate_status!, detail: event.message,
      duration_ms: typeof payload?.elapsed_ms === 'number' ? payload.elapsed_ms : undefined,
    }
  }
  return {
    ...task, attempt, gates: nextGates, status: status && status in taskStates ? status : task.status,
    worktree_active: cleaned ? false : task.worktree_active,
    stale: cleaned && task.status === 'PASSED' ? true : task.stale,
    fin_frozen: typeof payload?.fin_frozen === 'boolean' ? payload.fin_frozen : task.fin_frozen,
    ...(reset ? { stale: undefined, latest_proof: undefined, latest_lvf: undefined } : {}),
  }
}

const timestamp = (value: string) => value.replace(/(?:\.(\d+))?(?:Z|\+00:00)$/,
  (_, fraction = '') => '.' + fraction.padEnd(6, '0') + 'Z')

function composeTask(task: Task, activities: Activity[]) {
  return activities.reduce((current, event) => event.task_id === task.task_id
    && (!task.updated_at || timestamp(event.timestamp) > timestamp(task.updated_at))
    ? applyActivity(current, event) : current, task)
}

export function useSession() {
  const [project, setProject] = useState<Project>()
  const [summaries, setSummaries] = useState<Task[]>([])
  const [details, setDetails] = useState<Record<string, Task>>({})
  const [selectedId, setSelectedId] = useState<string>()
  const [activities, setActivities] = useState<Activity[]>([])
  const [loading, setLoading] = useState(true)
  const [connection, setConnection] = useState<'connecting' | 'live' | 'offline'>('connecting')
  const [error, setError] = useState('')
  const workspace = useRef(0)
  const listRequest = useRef(0)
  const selected = useRef<string>()
  const demoPending = useRef(false)
  const detailRequests = useRef(new Map<string, number>())
  const nextDetail = useRef(0)
  const selectionChange = useRef<(id: string) => void>(() => {})
  const projectPath = project?.repo_root

  const upsert = useCallback((task: Task) => {
    setDetails(current => ({ ...current, [task.task_id]: task }))
    setSummaries(current => current.some(item => item.task_id === task.task_id)
      ? current.map(item => item.task_id === task.task_id ? task : item)
      : [task, ...current])
  }, [])

  const refreshTask = useCallback(async (id: string) => {
    const generation = workspace.current
    const request = ++nextDetail.current
    detailRequests.current.set(id, request)
    try {
      const task = await api.task(id)
      if (workspace.current === generation && detailRequests.current.get(id) === request) upsert(task)
      return task
    } catch (failure) {
      if (workspace.current === generation && selected.current === id && detailRequests.current.get(id) === request) {
        setError('无法加载任务。' + errorText(failure))
      }
      return undefined
    }
  }, [upsert])

  const select = useCallback((id: string) => {
    selected.current = id
    setSelectedId(id)
    setError('')
    void refreshTask(id)
  }, [refreshTask])
  selectionChange.current = select

  const refreshList = useCallback(async () => {
    const generation = workspace.current
    const request = ++listRequest.current
    try {
      const { tasks } = await api.tasks()
      if (workspace.current !== generation || listRequest.current !== request) return
      setSummaries(tasks)
      if (!selected.current && tasks.some(task => !task.archived)) {
        selectionChange.current(tasks.find(task => !task.archived)!.task_id)
      }
    } catch (failure) {
      if (workspace.current === generation && listRequest.current === request) {
        setError('无法加载任务。' + errorText(failure))
      }
    }
  }, [])

  const connect = useCallback(async () => {
    const generation = workspace.current
    setLoading(true)
    setError('')
    try {
      const [info] = await Promise.all([api.project(), api.health()])
      if (generation !== workspace.current) return
      setProject(info)
      await refreshList()
      if (selected.current) void refreshTask(selected.current)
    } catch (failure) {
      if (generation === workspace.current) setError('无法连接到本地服务。' + errorText(failure))
    } finally {
      if (generation === workspace.current) setLoading(false)
    }
  }, [refreshList, refreshTask])

  useEffect(() => { void connect() }, [connect])

  useEffect(() => {
    if (!projectPath || typeof EventSource !== 'function') return
    const generation = workspace.current
    let timer: ReturnType<typeof setTimeout> | undefined
    function reconcile() {
      clearTimeout(timer)
      timer = setTimeout(() => {
        void refreshList()
        if (selected.current) void refreshTask(selected.current)
      }, 150)
    }
    setConnection('connecting')
    const stream = new EventSource('/api/events')
    stream.onopen = () => { setConnection('live'); reconcile() }
    stream.onerror = () => setConnection('offline')
    function ingest(raw: MessageEvent) {
      if (generation !== workspace.current) return
      let event: Activity
      try { event = JSON.parse(raw.data) } catch { return }
      if (event?.id == null || !event.type || !event.timestamp) return
      setActivities(current => current.some(item => item.id === event.id) ? current : [...current.slice(-299), event])
      if (event.type === 'task.created' && demoPending.current && event.task_id?.startsWith('demo-')) {
        select(event.task_id)
      }
      if (event.type !== 'gate.updated' && event.type !== 'run.started' && event.type !== 'rework.triggered') reconcile()
    }
    stream.onmessage = ingest
    window.addEventListener('focus', reconcile)
    for (const type of eventTypes) stream.addEventListener(type, ingest as EventListener)
    return () => {
      stream.close()
      window.removeEventListener('focus', reconcile)
      clearTimeout(timer)
    }
  }, [projectPath, refreshList, refreshTask, select])

  async function changeProject(path: string) {
    const info = await api.setProject(path)
    if (info.repo_root !== projectPath) {
      workspace.current++
      selected.current = undefined
      setSelectedId(undefined)
      setDetails({})
      setSummaries([])
      setActivities([])
    }
    setProject(info)
    setError('')
    await refreshList()
  }

  function record(task: Task, choose = false) {
    detailRequests.current.delete(task.task_id)
    upsert(task)
    if (choose) {
      selected.current = task.task_id
      setSelectedId(task.task_id)
    }
  }

  const eventsByTask = useMemo(() => {
    const index = new Map<string, Activity[]>()
    for (const activity of activities) {
      if (!activity.task_id) continue
      const previous = index.get(activity.task_id)
      if (previous) previous.push(activity)
      else index.set(activity.task_id, [activity])
    }
    return index
  }, [activities])
  const items = summaries.map(task => composeTask(task, eventsByTask.get(task.task_id) ?? []))
  const active = selectedId ? details[selectedId] ?? summaries.find(task => task.task_id === selectedId) : undefined

  return {
    project, items, task: active ? composeTask(active, eventsByTask.get(active.task_id) ?? []) : undefined,
    hasDetail: selectedId ? Boolean(details[selectedId]) : false,
    selectedId, select, activities, loading, error, setError, connection, demoPending,
    connect, changeProject, record, refreshTask, refreshList,
  }
}
