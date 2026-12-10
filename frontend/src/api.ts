export const gates = [
  ['gate_1_fin_freeze', '任务要求已锁定'],
  ['gate_2_worktree_guard', '关键文件完好'],
  ['gate_3_asl_suite', '验收条件通过'],
  ['gate_4_head_clean_pin', '代码状态完整'],
  ['gate_5_proof_bundle', '可信证明已生成'],
] as const

export type GateKey = typeof gates[number][0]
export type GateStatus = 'pending' | 'running' | 'passed' | 'failed' | 'tamper'
export type TaskStatus = 'DRAFT' | 'FROZEN' | 'RUNNING' | 'VERIFYING' | 'REWORK' | 'PASSED' | 'TAMPER_DETECTED' | 'BLOCKED'
export type Tone = 'fin' | 'run' | 'pass' | 'fail' | 'tamper' | 'stale'

export const taskStates: Record<TaskStatus, [string, Tone]> = {
  DRAFT: ['未开始', 'stale'],
  FROZEN: ['已锁定', 'fin'],
  RUNNING: ['正在检查', 'run'],
  VERIFYING: ['正在检查', 'run'],
  REWORK: ['自动返修中', 'fail'],
  PASSED: ['检查通过', 'pass'],
  TAMPER_DETECTED: ['需要处理', 'tamper'],
  BLOCKED: ['已暂停', 'stale'],
}

export const backends = [
  ['demo', '本地演示'], ['multica', 'Multica'], ['opencode', 'OpenCode'],
  ['codex', 'Codex'], ['orca', 'Orca'], ['kimaki', 'Kimaki'],
] as const

export interface Gate {
  key?: GateKey
  status: GateStatus
  title?: string
  detail?: string
  duration_ms?: number
  details?: unknown
}

export interface TaskFields {
  title: string
  description: string
  backend: string
  asl_spec: string
  suite_checks: SuiteCheck[]
  protected_paths: string[]
  max_attempts: number
}

export type SuiteCheck = Record<string, unknown>

export interface Task extends Pick<TaskFields, 'title' | 'description' | 'backend' | 'max_attempts'> {
  asl_spec?: string
  suite_checks?: SuiteCheck[]
  protected_paths?: string[]
  task_id: string
  status: TaskStatus
  fin_frozen: boolean
  spec_sha256?: string | null
  protected_paths_sha256?: string | null
  gates?: Gate[] | Partial<Record<GateKey, Gate>>
  latest_proof?: ProofBundle | null
  latest_lvf?: string | null
  attempts_history?: unknown[]
  attempt?: number
  worktree_path?: string | null
  worktree_branch?: string | null
  worktree_active?: boolean
  archived?: boolean
  human_checks?: string[]
  stale?: boolean
  updated_at?: string
  last_error?: string | null
}

export interface Project {
  repo_root: string
  branch: string
  head_sha: string
  clean: boolean
}
export interface Tool {
  name: string
  kind: 'tool' | 'backend'
  available: boolean
  executable: string | null
  version: string | null
  status: 'ready' | 'missing' | 'degraded'
  guidance: string
  capabilities: string[]
}

export interface ProofBundle {
  head_sha?: string
  bundle_sha256?: string
  spec_sha256?: string
  protected_paths_sha256?: string
  clean_tree?: boolean
  checks?: { key: string; title: string; status: 'passed' | 'failed'; duration_ms: number; detail: string }[]
  signature?: string
  gates?: Gate[]
  step_timings_ms?: Record<string, number>
  stale?: boolean
}

export interface Proof {
  task_id: string
  proof: ProofBundle | null
  lvf: string | null
  stale: boolean
  stale_reason: string | null
  diff_summary: string
  stdout: string
  stderr: string
}

export interface Lint {
  valid: boolean
  errors: { line: number; column: number; message: string }[]
  assertions_count: number
  compiled_tests_preview: string
  spec_sha256: string
  fin_normalized_preview: string
  human_checks?: string[]
}

export interface Draft extends Partial<TaskFields> {
  rationale?: string
  generated_by?: string
  human_checks?: string[]
}

export interface Activity {
  id: string | number
  type: string
  task_id: string | null
  attempt?: number | null
  gate_index?: number | null
  gate_status?: GateStatus | null
  title: string
  message: string
  timestamp: string
  payload?: Record<string, unknown>
}

export const eventTypes = [
  'task.created', 'task.updated', 'task.frozen', 'run.started', 'gate.updated',
  'rework.triggered', 'tamper.detected', 'proof.signed', 'worktree.cleaned',
  'run.completed', 'run.blocked', 'verify.started', 'verify.completed', 'project.changed',
]

export function gateState(task: Task, index: number): Gate {
  const stored = Array.isArray(task.gates) ? task.gates[index] : task.gates?.[gates[index][0]]
  return stored ?? { status: 'pending' }
}

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
  }
}

async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api' + path, {
    method,
    signal,
    headers: body == null ? undefined : { 'Content-Type': 'application/json' },
    body: body == null ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const detail = data?.detail
    const message = typeof detail === 'string' ? detail : Array.isArray(detail)
      ? detail.map(({ loc, msg }) => [loc?.slice(1).join('.'), msg].filter(Boolean).join(' · ')).join('\n')
      : typeof detail?.message === 'string' ? detail.message : response.statusText
    throw new ApiError(response.status, message || '请求失败')
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export function taskPath(id: string) {
  return '/tasks/' + encodeURIComponent(id)
}

export const api = {
  health: () => request<{ version: string }>('/health'),
  project: () => request<Project>('/project'),
  setProject: (repo_root: string) => request<Project>('/project', 'POST', { repo_root }),
  doctor: () => request<{ tools: Tool[] }>('/doctor'),
  tasks: () => request<{ tasks: Task[] }>('/tasks'),
  task: (id: string) => request<Task>(taskPath(id)),
  create: (body: TaskFields & { freeze_fin: boolean }) => request<Task>('/tasks', 'POST', body),
  update: (id: string, fields: Partial<TaskFields> & { archived?: boolean }) => request<Task>(taskPath(id), 'PATCH', fields),
  freeze: (id: string, freeze: boolean) => request<Task>(taskPath(id) + '/freeze', 'POST', { freeze }),
  run: (id: string) => request<Task>(taskPath(id) + '/run', 'POST'),
  verify: (id: string) => request<Task>(taskPath(id) + '/verify', 'POST'),
  proof: (id: string) => request<Proof>(taskPath(id) + '/proof'),
  worktrees: () => request<{worktrees: {task_id: string; path: string; branch: string; active: boolean; clean: boolean}[]}>('/worktrees'),
  cleanup: (id: string) => request('/worktrees/' + encodeURIComponent(id) + '/cleanup', 'POST'),
  demo: () => request<Task>('/demo/fail-rework-pass', 'POST'),
  draft: (goal: string, backend: string, repo_hint?: string) =>
    request<Draft>('/tasks/draft-from-goal', 'POST', { goal, backend, repo_hint }),
  lint: (fields: Pick<TaskFields, 'asl_spec' | 'title' | 'suite_checks'>, signal: AbortSignal) =>
    request<Lint>('/asl/lint', 'POST', fields, signal),
}

export function taskLabel(task: Task) {
  return task.task_id.startsWith('demo-') && task.title === 'Fail → Rework → Pass' ? '失败、返修与通过演示' : task.title
}

export function proofStale(task: Task) {
  return task.stale === true || task.latest_proof?.stale === true
    || (task.status === 'PASSED' && 'latest_proof' in task && task.latest_proof === null)
}

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error)
}
