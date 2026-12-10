import type { SuiteCheck, TaskFields } from './api'

export const conditionKinds = [
  ['function', '核对功能输出'], ['command', '确认操作成功完成'],
  ['pytest', '运行一组现有检查'], ['regex', '核对输出中的文字'], ['protected', '保护文件不被改动'],
] as const

export type ConditionKind = typeof conditionKinds[number][0]
export interface Condition {
  id: number
  kind: ConditionKind
  target: string
  input: string
  expected: string
}

export const conditionInputs: Record<ConditionKind, { label: string; placeholder: string }[]> = {
  function: [
    { label: '要检查的功能', placeholder: '例如 math_ops.add' },
    { label: '输入值（每行一个，可留空）', placeholder: '2\n3' },
    { label: '预期输出', placeholder: '5' },
  ],
  command: [
    { label: '要运行的程序', placeholder: '例如 uv' },
    { label: '要传给程序的选项（每行一个）', placeholder: 'run\ncheck.py' },
    { label: '预期完成状态码（通常是 0）', placeholder: '0' },
  ],
  pytest: [{ label: '检查文件或目录', placeholder: 'tests/test_sort.py' }],
  regex: [
    { label: '要运行的程序', placeholder: '例如 uv' },
    { label: '要传给程序的选项（每行一个）', placeholder: 'run\ncheck.py' },
    { label: '要匹配的文字模式', placeholder: '完成|成功' },
  ],
  protected: [{ label: '要保护的文件或目录', placeholder: 'tests/' }],
}

export type ConditionSource = Pick<TaskFields, 'asl_spec' | 'suite_checks' | 'protected_paths'>

function literal(value: string): string {
  let parsed: unknown
  try {
    parsed = JSON.parse(value)
  } catch {
    parsed = value
  }
  function serialize(item: unknown): string {
    if (typeof item === 'boolean') return String(item)
    if (typeof item === 'string') {
      return JSON.stringify(item).replace(/[^\x00-\x7f]/gu, character => {
        const point = character.codePointAt(0)!
        // ASL decodes strings with Python's unicode_escape codec.
        return point <= 0xffff ? '\\u' + point.toString(16).padStart(4, '0')
          : '\\U' + point.toString(16).padStart(8, '0')
      })
    }
    if (typeof item === 'number' && Number.isFinite(item) && !/[eE]/.test(String(item))) return String(item)
    if (Array.isArray(item)) return '[' + item.map(serialize).join(', ') + ']'
    throw new Error('请输入文字、普通数字、真假值或列表。')
  }
  return serialize(parsed)
}

const aslTokens = /"(?:[^"\\]|\\.)*"|\/\/[^\n]*|\b(given|expect)\b|[{};]/gi

export function removeAssertion(source: string, index: number, expectedCount: number): string | undefined {
  let previous: number | undefined
  let inExpect = false
  const statements: [number, number][] = []
  for (const match of source.matchAll(aslTokens)) {
    if (match[1]?.toLowerCase() === 'expect') inExpect = true
    else if (inExpect && previous === undefined && match[0] === '{') previous = match.index + 1
    else if (previous !== undefined && match[0] === ';') {
      statements.push([previous, match.index + 1])
      previous = match.index + 1
    } else if (previous !== undefined && match[0] === '}') break
  }
  // The backend counts individual predicates, while a statement can group several.
  if (statements.length !== expectedCount || !statements[index]) return undefined
  if (statements.length === 1) return ''
  const [start, end] = statements[index]
  return source.slice(0, start) + source.slice(end)
}

export function compileConditions(base: ConditionSource, conditions: Condition[]): ConditionSource {
  const bindings: string[] = []
  const assertions: string[] = []
  const suite: SuiteCheck[] = [...base.suite_checks]
  const paths = new Set(base.protected_paths)
  for (const row of conditions) {
    const target = row.target.trim()
    if (!target) throw new Error('请填写每条验收条件的检查对象。')
    const args = row.input.split('\n').map(value => value.trim()).filter(Boolean)
    const name = conditionKinds.find(([key]) => key === row.kind)?.[1] ?? target
    if (row.kind === 'function') {
      if (!/^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$/.test(target) || !row.expected.trim()) {
        throw new Error('请填写完整的功能名称（如 math_ops.add）以及预期输出。')
      }
      let alias = 'swm_check_' + row.id
      while (base.asl_spec.includes(alias)) alias += '_'
      bindings.push('test ' + target + ' as ' + alias + ';')
      assertions.push('  ' + alias + '(' + args.map(literal).join(', ') + ') == ' + literal(row.expected.trim()) + ';')
    } else if (row.kind === 'protected') {
      paths.add(target)
    } else if (row.kind === 'pytest') {
      suite.push({ kind: 'pytest', title: name, path: target })
    } else {
      const expected = row.expected.trim()
      const code = expected ? Number(expected) : 0
      if (row.kind === 'command' && !Number.isInteger(code)) throw new Error('完成状态码必须是整数。')
      if (row.kind === 'regex' && !expected) throw new Error('请填写要核对的文字模式。')
      suite.push({
        kind: row.kind === 'regex' ? 'regex' : 'exit_code',
        title: name,
        command: [target, ...args],
        expected_exit_code: row.kind === 'command' ? code : 0,
        ...(row.kind === 'regex' ? { regex: expected, stream: 'stdout' } : {}),
      })
    }
  }

  let asl_spec = base.asl_spec
  if (assertions.length) {
    const source = asl_spec.trim() || 'using python;\ngiven {}\nexpect {\n}'
    // The parser requires TEST bindings before GIVEN and the expectation block at the end.
    let given = -1
    let lastBrace = -1
    for (const match of source.matchAll(aslTokens)) {
      if (match[1]?.toLowerCase() === 'given' && given === -1) given = match.index
      if (match[0] === '}') lastBrace = match.index
    }
    if (given < 0 || lastBrace < given) throw new Error('请在技术细节中修正现有源码，再添加功能输出检查。')
    asl_spec = source.slice(0, given) + bindings.join('\n') + '\n' + source.slice(given, lastBrace)
      + '\n' + assertions.join('\n') + '\n' + source.slice(lastBrace)
  }
  return { asl_spec, suite_checks: suite, protected_paths: [...paths].map(path => path.trim()).filter(Boolean) }
}

export function parseSuite(value: string): SuiteCheck[] {
  const parsed: unknown = JSON.parse(value)
  if (!Array.isArray(parsed) || parsed.some(item => !item || typeof item !== 'object' || Array.isArray(item))) {
    throw new Error('命令检查需要填写为对象列表。')
  }
  return parsed
}
