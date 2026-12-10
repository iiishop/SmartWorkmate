import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { ChevronLeft, Lock, Plus, Sparkles, X } from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { api, ApiError, errorText, type Draft, type Lint, type Task, type TaskFields } from './api'
import { compileConditions, conditionInputs, conditionKinds, parseSuite, removeAssertion, type Condition, type ConditionKind } from './conditions'
import { BackendPicker, Code, Dialog, easeOut, InlineError, LockSwitch, morph, RollingNumber, StepCounter, TechnicalDetails } from './ui'

const examples = [
  ['修复导出乱码', '修复导出文件中的中文乱码'],
  ['加上搜索', '给设置页加上搜索'],
  ['整理周报格式', '把每周的销售数据整理成固定格式的 Excel'],
]
const lockedMessage = '请先解除锁定再编辑。'
const stepSpring = { type: 'spring', stiffness: 400, damping: 34 } as const
const fieldNames = ['target', 'input', 'expected'] as const

export function Studio({ task, repo, onClose, onSaved }: {
  task?: Task
  repo?: string
  onClose: () => void
  onSaved: (task: Task, close: boolean) => void
}) {
  const reduce = useReducedMotion()
  const [goal, setGoal] = useState(task?.description || '')
  const [fields, setFields] = useState<TaskFields>(() => ({
    title: task?.title ?? '', description: task?.description ?? '', backend: task?.backend ?? 'demo',
    asl_spec: task?.asl_spec ?? '', suite_checks: task?.suite_checks ?? [],
    protected_paths: task?.protected_paths ?? [], max_attempts: task?.max_attempts ?? 2,
  }))
  const [locked, setLocked] = useState(task?.fin_frozen ?? false)
  const [lockOnSave, setLock] = useState(!task || task.fin_frozen)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [rows, setRows] = useState<Condition[]>([])
  const rowId = useRef(0)
  const [suiteText, setSuiteText] = useState(() => JSON.stringify(fields.suite_checks, null, 2))
  const [tab, setTab] = useState<'visual' | 'source' | 'preview'>('visual')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [lintError, setLintError] = useState('')
  const [lint, setLint] = useState<Lint>()
  const [linting, setLinting] = useState(false)
  const [step, setStep] = useState(task ? 2 : 1)
  const requestActive = useRef(false)
  const stepTitle = useRef<HTMLHeadingElement>(null)
  const goalInput = useRef<HTMLTextAreaElement>(null)
  const didMount = useRef(false)
  const direction = useRef(1)
  const taskId = task?.task_id

  const compiled = useMemo(() => {
    try {
      return { value: compileConditions({ ...fields, suite_checks: parseSuite(suiteText) }, rows), error: '' }
    } catch (failure) {
      return { error: failure instanceof SyntaxError ? '命令检查格式有误。' : errorText(failure) }
    }
  }, [fields.asl_spec, fields.protected_paths, rows, suiteText])

  useEffect(() => {
    setLint(undefined)
    setLintError('')
    if (!compiled.value || (!compiled.value.asl_spec.trim() && !compiled.value.suite_checks.length)) {
      setLinting(false)
      return
    }
    setLinting(true)
    const controller = new AbortController()
    const { asl_spec, suite_checks } = compiled.value
    const timer = window.setTimeout(async () => {
      try {
        const result = await api.lint({ asl_spec, suite_checks, title: fields.title }, controller.signal)
        if (!controller.signal.aborted) setLint(result)
      } catch (failure) {
        if (!controller.signal.aborted) setLintError(errorText(failure))
      } finally {
        if (!controller.signal.aborted) setLinting(false)
      }
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [compiled, fields.title])

  useEffect(() => {
    if (didMount.current) {
      const target = step === 1 ? goalInput.current : stepTitle.current
      target?.focus({ preventScroll: true })
    }
    didMount.current = true
  }, [step])

  function change<K extends keyof TaskFields>(key: K, value: TaskFields[K]) {
    setFields(current => ({ ...current, [key]: value }))
  }

  function move(next: number) {
    direction.current = next >= step ? 1 : -1
    setStep(next)
    setError('')
  }

  async function act(label: string, action: () => Promise<void>) {
    if (requestActive.current) return
    requestActive.current = true
    setBusy(label)
    setError('')
    try {
      await action()
    } catch (failure) {
      if (label === 'save' && failure instanceof ApiError && failure.status === 409 && taskId) {
        const latest = await api.task(taskId).catch(() => null)
        if (latest?.fin_frozen || /frozen|--FIN--/i.test(failure.message)) {
          setLocked(true)
          setError(lockedMessage)
          return
        }
      }
      setError(errorText(failure))
    } finally {
      setBusy('')
      requestActive.current = false
    }
  }

  function prepare(next: number) {
    if (!goal.trim()) {
      setError('请填写想让 AI 完成的目标。')
      goalInput.current?.focus()
      return
    }
    if (!fields.title.trim()) change('title', goal.trim().split('\n')[0].slice(0, 160))
    move(next)
  }

  function draftGoal() {
    if (!goal.trim()) { prepare(2); return }
    if (locked) return
    void act('draft', async () => {
      const result = await api.draft(goal.trim(), fields.backend, repo)
      const suite = result.suite_checks ?? []
      setFields(current => ({
        ...current, title: result.title ?? current.title, description: result.description ?? goal,
        asl_spec: result.asl_spec ?? '', suite_checks: suite, protected_paths: result.protected_paths ?? [],
        max_attempts: result.max_attempts ?? current.max_attempts,
      }))
      setSuiteText(JSON.stringify(suite, null, 2))
      if (result.description) setGoal(result.description)
      setDraft(result)
      move(2)
    })
  }

  function addCondition() {
    const id = ++rowId.current
    setRows(current => [...current, { id, kind: 'function', target: '', input: '', expected: '' }])
  }

  function updateCondition(id: number, patch: Partial<Condition>) {
    setRows(current => current.map(row => row.id === id ? { ...row, ...patch } : row))
  }

  function save() {
    if (locked || busy) return
    if (!compiled.value || (lint && !lint.valid)) {
      setError(compiled.error || '请在技术细节中查看并修正验收条件。')
      return
    }
    if (!goal.trim() || !fields.title.trim()) {
      prepare(2)
      return
    }
    const body = { ...fields, ...compiled.value, title: fields.title.trim(), description: goal.trim() }
    void act('save', async () => {
      if (!taskId) {
        onSaved(await api.create({ ...body, freeze_fin: lockOnSave }), true)
        return
      }
      const updated = await api.update(taskId, body)
      if (!lockOnSave) { onSaved(updated, true); return }
      try {
        onSaved(await api.freeze(taskId, true), true)
      } catch (failure) {
        onSaved(updated, false)
        throw new Error('任务已保存。锁定失败。' + errorText(failure))
      }
    })
  }

  function unlock() {
    if (!taskId) return
    void act('unlock', async () => {
      const updated = await api.freeze(taskId, false)
      setLocked(updated.fin_frozen)
      setLock(false)
      onSaved(updated, false)
    })
  }

  function keys(event: KeyboardEvent<HTMLDivElement>) {
    if (locked || busy) return
    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
      event.preventDefault()
      if (step === 3) save()
      else prepare(step + 1)
      return
    }
    const interactive = (event.target as HTMLElement).closest('button, input, textarea, select, [contenteditable]')
    if (event.key === 'Backspace' && !interactive && step > 1) {
      event.preventDefault()
      move(step - 1)
    }
    if (!interactive && (event.key === 'Enter' || event.key === String(step + 1))) {
      event.preventDefault()
      if (step === 3) save()
      else prepare(step + 1)
    }
  }

  const suiteCount = compiled.value?.suite_checks.length ?? 0
  const addedAsl = rows.filter(row => row.kind === 'function').length
  const addedSuite = rows.filter(row => ['regex', 'command', 'pytest'].includes(row.kind)).length
  const baseSuite = Math.max(0, suiteCount - addedSuite)
  const descriptions = lint?.human_checks ?? draft?.human_checks ?? []
  const aslCount = lint?.human_checks ? Math.max(0, descriptions.length - suiteCount) : Math.max(0, descriptions.length - baseSuite)
  const baseAsl = Math.max(0, aslCount - (lint ? addedAsl : 0))
  const existingChecks = [...descriptions.slice(0, baseAsl), ...descriptions.slice(aslCount, aslCount + baseSuite)]
  const canRemoveAsl = removeAssertion(fields.asl_spec, 0, baseAsl) !== undefined
  function deleteCheck(index: number) {
    if (index >= baseAsl) removeSuite(index - baseAsl)
    else {
      const remaining = removeAssertion(fields.asl_spec, index, baseAsl)
      if (remaining !== undefined) {
        change('asl_spec', remaining)
        setDraft(null)
      }
    }
  }
  function removeSuite(index: number) {
    try {
      setSuiteText(JSON.stringify(parseSuite(suiteText).filter((_, i) => i !== index), null, 2))
      setDraft(null)
    } catch (failure) { setError(errorText(failure)) }
  }

  const saveLabel = taskId ? '保存修改' : '创建任务'
  return <Dialog title={taskId ? '编辑任务' : '新建任务'} onClose={onClose} onKeys={keys} testId="task-drawer" footer={<>
    {step > 1 && !locked && <button type="button" className="button quiet" onClick={() => move(step - 1)} disabled={!!busy} aria-label="上一步">
      <ChevronLeft size={17} />
    </button>}
    <button type="button" className="button primary grow" data-testid="save-task-btn" disabled={locked || !!busy}
      onClick={() => step < 3 ? prepare(step + 1) : save()}>{busy === 'save' ? '正在保存…' : step < 3 ? '继续' : saveLabel}</button>
    <button type="button" className="button quiet" data-testid="task-drawer-cancel" onClick={onClose}>取消</button>
  </>}>
    <InlineError>{error}</InlineError>
    {locked && <div className="notice" data-tone="fin"><Lock size={16} />
      <span>{lockedMessage}</span><button type="button" className="button secondary" data-testid="studio-unlock"
        onClick={unlock} disabled={!!busy}>解除锁定</button>
    </div>}
    <fieldset className="studio-fields" disabled={locked || !!busy}>
      <div className="goal-section">
        <label className="field">想让 AI 做什么
          <span data-testid="draft-from-goal-input"><textarea data-testid="goal-input" data-autofocus ref={goalInput}
            rows={3} maxLength={10000} value={goal} onChange={e => setGoal(e.target.value)}
            placeholder="例如：把每周的销售数据整理成固定格式的 Excel" /></span>
        </label>
        <div className="examples">{examples.map(([label, value]) =>
          <button type="button" className="chip" key={label} onClick={() => setGoal(value)}>{label}</button>,
        )}</div>
        {step !== 3 && <button type="button" className="button secondary self-start" onClick={draftGoal} data-testid="draft-from-goal-btn">
          <Sparkles size={15} />{busy === 'draft' ? '正在生成…' : '生成验收条件'}
        </button>}
      </div>

      <motion.div layout transition={stepSpring} className="studio-step">
        <AnimatePresence initial={false} custom={direction.current}>
          {step > 1 && <motion.section key={step} className="studio-fields"
            initial={reduce ? false : { opacity: 0, x: direction.current * 14 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: reduce ? 0 : direction.current * -14, position: 'absolute', inset: 0, pointerEvents: 'none' }}
            transition={{ duration: .18, ease: easeOut }}>
            {step === 2 ? <>
              <label className="field">任务名称<input data-testid="studio-title" value={fields.title}
                maxLength={300} onChange={e => change('title', e.target.value)} /></label>
              {draft?.rationale && <p className="draft-note">{draft.rationale}</p>}
              <div className="section-row"><h3 tabIndex={-1} ref={stepTitle}>验收条件</h3>
                <span><RollingNumber value={existingChecks.length + rows.length} /> 条</span></div>
              <div className="conditions" data-testid="conditions-list">
                {existingChecks.map((check, index) =>
                  <div className="condition-preview" key={index}><span>{check}</span>{(index >= baseAsl || canRemoveAsl) &&
                    <button type="button" className="icon-button" aria-label={'移除生成条件 ' + (index + 1)}
                      onClick={() => deleteCheck(index)}><X size={15} /></button>}</div>,
                )}
                {rows.map((row, index) =>
                  <motion.div layout="position" transition={morph} className="condition" key={row.id}>
                    <div className="section-row"><strong>条件 {index + 1}</strong>
                      <button type="button" className="icon-button" aria-label={'删除条件 ' + (index + 1)}
                        onClick={() => setRows(current => current.filter(item => item.id !== row.id))}><X size={16} /></button></div>
                    <label className="field">检查类型<select value={row.kind} onChange={e => updateCondition(row.id, {
                      kind: e.target.value as ConditionKind, target: '', input: '', expected: '',
                    })}>
                      {conditionKinds.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                    </select></label>
                    {conditionInputs[row.kind].map(({ label, placeholder }, fieldIndex) => {
                      const field = fieldNames[fieldIndex]
                      return <label className="field" key={field}>{label}
                        {field === 'input'
                          ? <textarea rows={2} placeholder={placeholder} value={row[field]} onChange={e => updateCondition(row.id, { [field]: e.target.value })} />
                          : <input placeholder={placeholder} value={row[field]} onChange={e => updateCondition(row.id, { [field]: e.target.value })} />}
                      </label>
                    })}
                  </motion.div>,
                )}
              </div>
              <button type="button" className="button quiet self-start" data-testid="add-condition-btn" onClick={addCondition}><Plus size={16} /> 添加条件</button>
            </> : <div className="confirmation">
              <h3 tabIndex={-1} ref={stepTitle}>确认任务</h3>
              <strong>{fields.title}</strong>
              <p>{existingChecks.length + rows.length} 条条件 · 最多尝试 {fields.max_attempts} 次</p>
              <kbd>Ctrl / ⌘ ↵</kbd>
            </div>}
          </motion.section>}
      </AnimatePresence>
      </motion.div>
      {step > 1 && <div className="studio-settings">
        <LockSwitch checked={locked || lockOnSave} onChange={setLock} />
        <div className="setting-row"><strong>最多尝试次数</strong>
          <StepCounter value={fields.max_attempts} change={value => change('max_attempts', value)} /></div>
        <div className="setting-row backend-setting"><strong>执行方式</strong>
          <BackendPicker value={fields.backend} select={id => change('backend', id)} /></div>
      </div>}
    </fieldset>
    <TechnicalDetails>
      {draft?.generated_by && <p>起草来源 <code>{draft.generated_by}</code></p>}
      <div className="segments" role="group" aria-label="编辑器视图">
        {([['visual', '检查配置'], ['source', 'ASL 源码'], ['preview', '编译预览']] as const).map(([key, label]) =>
          <button type="button" key={key} aria-pressed={key === tab} data-testid={'studio-mode-' + key}
            onClick={() => setTab(key)}>{label}</button>,
        )}
      </div>
      {tab === 'visual' && <div className="studio-fields">
        <label className="field">受保护路径（每行一条）
          <textarea rows={3} disabled={locked || !!busy} value={fields.protected_paths.join('\n')}
            onChange={e => change('protected_paths', e.target.value.split('\n'))} />
        </label>
        <label className="field">SuiteSpec 命令检查（JSON）
          <textarea rows={5} className="mono" disabled={locked || !!busy} value={suiteText}
            onChange={e => setSuiteText(e.target.value)} spellCheck={false} />
        </label>
        {rows.some(row => ['command', 'regex', 'pytest'].includes(row.kind)) && <Code>{compiled.value?.suite_checks}</Code>}
      </div>}
      {tab === 'source' && <div className="studio-fields">
        <label className="field">ASL 源码
          <textarea rows={8} maxLength={100000} className="mono" data-testid="studio-asl" disabled={locked || !!busy}
            value={fields.asl_spec} onChange={e => change('asl_spec', e.target.value)} spellCheck={false} />
        </label>
        {rows.some(row => row.kind === 'function') && <div className="studio-fields">
          <h4>合并后的检查源码</h4><Code>{compiled.value?.asl_spec}</Code>
          <button type="button" className="button secondary self-start" disabled={locked || !!busy || !compiled.value}
            onClick={() => {
              if (!compiled.value) return
              change('asl_spec', compiled.value.asl_spec)
              setRows(current => current.filter(row => row.kind !== 'function'))
              setDraft(null)
            }}>在源码中编辑合并结果</button>
        </div>}
      </div>}
      <div data-testid="asl-lint-preview" className="lint-preview">
        <p data-testid="studio-lint-status" aria-live="polite">{compiled.error || (linting ? '正在编译…' :
          lintError ? '无法编译预览。' : lint ? lint.valid ? '编译通过' : '编译发现问题' : '等待验收条件')}</p>
        {lintError && <InlineError>{lintError}</InlineError>}
        {!!lint?.errors?.length && <ul className="lint-errors">{lint.errors.map((entry, index) =>
          <li key={index}>第 {entry.line} 行，第 {entry.column} 列 · {entry.message}</li>,
        )}</ul>}
        {lint && (tab === 'preview' || tab === 'source') && <>
          <h4>编译用例预览 · {lint.assertions_count} 条断言</h4>
          <Code testId="studio-compiled-preview">{lint.compiled_tests_preview}</Code>
          <h4>标准化任务要求</h4><Code>{lint.fin_normalized_preview}</Code>
          <h4>spec_sha256</h4><Code testId="studio-spec-sha">{lint.spec_sha256}</Code>
        </>}
      </div>
    </TechnicalDetails>
  </Dialog>
}
