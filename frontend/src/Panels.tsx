import { useEffect, useState } from 'react'
import { Check, ChevronRight, FileCheck2, FlaskConical, Trash2 } from 'lucide-react'
import { api, errorText, gates, taskLabel, type Activity, type Project, type Proof, type Task, type Tool } from './api'
import { ActivityLog } from './Activity'
import { Code, Dialog, Facts, GateStepper, InlineError, TechnicalDetails } from './ui'

export function ProofDrawer({ task, onClose, run, cleanup, onStale }: {
  task: Task
  onClose: () => void
  run: () => void
  cleanup: () => Promise<void>
  onStale: (stale: boolean) => void
}) {
  const [proof, setProof] = useState<Proof>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [confirm, setConfirm] = useState(false)
  const [cleaning, setCleaning] = useState(false)
  const [copied, setCopied] = useState(false)
  const [revision, setRevision] = useState(0)
  const taskId = task.task_id
  useEffect(() => {
    let active = true
    setError('')
    setLoading(true)
    api.proof(taskId).then(value => {
      if (!active) return
      setProof(value)
      onStale(value.stale)
    }, failure => { if (active) setError(errorText(failure)) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [taskId, revision, task.latest_proof?.bundle_sha256, task.status])

  async function copy() {
    if (!proof?.lvf || loading || error) return
    try {
      await navigator.clipboard.writeText(proof.lvf)
      setCopied(true)
    } catch (failure) { setError('无法复制证明。' + errorText(failure)) }
  }

  async function clean() {
    setCleaning(true)
    setError('')
    try {
      await cleanup()
      setConfirm(false)
      setRevision(value => value + 1)
    } catch (failure) {
      setError(errorText(failure))
    } finally { setCleaning(false) }
  }

  return <Dialog title="可信证明" subtitle={taskLabel(task)} kind="proof" testId="proof-drawer" onClose={onClose}
    footer={proof && <><button className="button primary grow" type="button" data-testid="copy-proof-btn"
      disabled={!proof.lvf || loading} onClick={copy}>{copied ? '已复制' : '复制证明'}</button>
      {task.worktree_active && <button className="button quiet" type="button" data-testid="clean-worktree-btn"
        disabled={cleaning} onClick={() => setConfirm(!confirm)}><Trash2 size={15} /> 清理工作区</button>}</>}>
    <InlineError>{error}</InlineError>
    {loading && <p role="status">正在读取证明…</p>}
    {!loading && !proof && <button type="button" className="button secondary" onClick={() => setRevision(v => v + 1)}>重新读取</button>}
    {!loading && proof && <div className="proof-content">
      <div className="proof-summary" data-tone={proof.stale ? 'fail' : proof.proof ? 'pass' : 'stale'}>
        {proof.proof && !proof.stale ? <Check size={20} /> : <FileCheck2 size={20} />}
        <strong>{proof.stale ? '证明已过期' : proof.proof ? '检查通过' : '暂无证明'}</strong>
      </div>
      <GateStepper task={task} proof />
      {(proof.stale || !proof.proof) && <button type="button" className="button secondary self-start" data-testid="run-from-proof-btn"
        disabled={['RUNNING', 'VERIFYING', 'REWORK'].includes(task.status)} onClick={run}>开始检查</button>}
      {confirm && <div className="notice" data-tone="fail">
        <span>清理后，这张任务的证明可能失效。</span>
        <button className="button secondary" type="button" onClick={() => setConfirm(false)}>取消</button>
        <button className="button danger" type="button" disabled={cleaning} onClick={clean} data-testid="confirm-clean-worktree">
          {cleaning ? '正在清理…' : '确认清理'}</button>
      </div>}
      <TechnicalDetails scope="proof-tech">
        <Facts entries={[
          ['任务编号', taskId], ['head_sha', proof.proof?.head_sha], ['spec_sha256', task.spec_sha256],
          ['protected_paths_sha256', task.protected_paths_sha256], ['bundle_sha256', proof.proof?.bundle_sha256],
          ['signature', proof.proof?.signature], ['Worktree', task.worktree_path], ['Branch', task.worktree_branch],
          ['失效原因', proof.stale_reason], ['最近错误', task.last_error],
        ]} />
        <h3>检查明细</h3>
        <ol className="activity-log">{gates.map(([key, label], index) => {
          const entry = proof.proof?.gates?.[index] ?? (Array.isArray(task.gates) ? task.gates[index] : task.gates?.[key])
          return <li key={key}><strong>{label}</strong>
            <span>{entry?.detail || '—'} {proof.proof?.step_timings_ms?.[key] != null && proof.proof.step_timings_ms[key] + ' ms'}</span></li>
        })}</ol>
        <h3>逐项结果</h3><Code>{proof.proof?.checks}</Code>
        <h3>变更摘要</h3><Code testId="proof-diff">{proof.diff_summary}</Code>
        <h3>原始证明 .lvf</h3><Code testId="proof-lvf-text">{proof.lvf}</Code>
        <h3>stdout</h3><Code testId="proof-stdout">{proof.stdout}</Code>
        <h3>stderr</h3><Code testId="proof-stderr">{proof.stderr}</Code>
        {task.attempts_history?.length ? <><h3>执行记录</h3><Code>{task.attempts_history}</Code></> : null}
      </TechnicalDetails>
    </div>}
  </Dialog>
}

const toolNames: Record<string, string> = {
  demo: '本地演示', local: '本地命令', multica: 'Multica', opencode: 'OpenCode',
  codex: 'Codex', orca: 'Orca', kimaki: 'Kimaki', git: 'Git', uv: 'uv',
}
export function DoctorStrip({ tools }: { tools: Tool[] }) {
  const [selected, select] = useState<string>()
  return <ul className="doctor-strip" data-testid="doctor-strip">
    {tools.map(tool => <li key={tool.name}>
      <button className="tool-row" type="button" data-testid={'doctor-tool-' + tool.name} aria-expanded={selected === tool.name}
        onClick={() => select(current => current === tool.name ? undefined : tool.name)}>
        <i data-tone={tool.available ? 'pass' : 'fail'} />{toolNames[tool.name] ?? tool.name}
        <span className="tool-status">{tool.status === 'ready' ? '就绪' : tool.status === 'missing' ? '未安装' : '配置待完善'}</span><ChevronRight size={15} />
      </button>
      {selected === tool.name && <div className="tool-detail">
        <p>{tool.guidance || '可以使用。'}</p>{tool.version && <p>{tool.version}</p>}
        {tool.executable && <code>{tool.executable}</code>}
        {!!tool.capabilities.length && <ul className="examples">{tool.capabilities.map(value => <li className="chip" key={value}>{value}</li>)}</ul>}
      </div>}
    </li>)}
  </ul>
}

export function Advanced({ project, changeProject, events, connection, onClose, demo, busy }: {
  project?: Project
  changeProject: (path: string) => Promise<void>
  events: Activity[]
  connection: string
  onClose: () => void
  demo: () => void
  busy: boolean
}) {
  const [editedPath, setPath] = useState<string>()
  const path = editedPath ?? project?.repo_root ?? ''
  const [tools, setTools] = useState<Tool[]>()
  const [trees, setTrees] = useState<Awaited<ReturnType<typeof api.worktrees>>['worktrees']>([])
  const [checking, setChecking] = useState(false)
  const [switching, setSwitching] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    let active = true
    setChecking(true)
    Promise.allSettled([api.doctor(), api.worktrees()]).then(([doctor, worktrees]) => {
      if (!active) return
      if (doctor.status === 'fulfilled') setTools(doctor.value.tools)
      else setError('诊断失败。' + errorText(doctor.reason))
      if (worktrees.status === 'fulfilled') setTrees(worktrees.value.worktrees)
      else setError('无法读取工作区。' + errorText(worktrees.reason))
      setChecking(false)
    })
    return () => { active = false }
  }, [project?.repo_root, revision])

  return <Dialog title="高级工具" testId="advanced-panel" onClose={onClose}>
    <button className="button primary" type="button" data-testid="demo-run-button" disabled={busy || switching || !project} onClick={demo}>
      <FlaskConical size={16} /> 运行实操演示
    </button>
    <InlineError>{error}</InlineError>
    <section className="advanced-section">
      <h3>项目文件夹</h3>
      <form className="project-form" onSubmit={async e => {
        e.preventDefault()
        setSwitching(true)
        setError('')
        try {
          await changeProject(path.trim())
          setPath(undefined)
        }
        catch (failure) { setError(errorText(failure)) }
        finally { setSwitching(false) }
      }}>
        <input aria-label="项目文件夹路径" data-testid="project-path-input" value={path} onChange={e => setPath(e.target.value)} />
        <button className="button secondary" type="submit" disabled={!path.trim() || busy || switching}>切换</button>
      </form>
      {project && <Facts entries={[['当前分支', project.branch], ['head_sha', project.head_sha], ['文件状态', project.clean ? '干净' : '有改动']]} />}
    </section>
    <section className="advanced-section">
      <div className="section-row"><h3>环境诊断</h3>
        <button className="button quiet" type="button" disabled={checking} onClick={() => setRevision(n => n + 1)}>{checking ? '正在检查…' : '重新检查'}</button></div>
      {tools && <DoctorStrip tools={tools} />}
    </section>
    <section className="advanced-section">
      <h3>任务工作区</h3>
      {trees.length ? <ul className="activity-log">{trees.map(tree =>
        <li key={tree.task_id}><strong>{tree.task_id}</strong><span>{tree.active ? tree.path : '已卸载'}</span></li>,
      )}</ul> : <p>暂无工作区。</p>}
    </section>
    <section className="advanced-section"><p>事件连接 · {connection === 'live' ? '已连接' : connection === 'offline' ? '正在重连' : '连接中'}</p>
      <ActivityLog events={events} />
    </section>
  </Dialog>
}
