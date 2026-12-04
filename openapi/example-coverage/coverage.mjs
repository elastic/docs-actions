// Example coverage of an OpenAPI spec, and how a pull request changes it.
//
// Usage: node coverage.mjs --spec <spec or coverage.json> [--base <spec or coverage.json>]
//          [--languages curl,Console] [--warn-columns Request,Response] [--output <dir>]
//
// Writes coverage.json and report.md (the full report) to --output. With --base it also writes comment.md (the
// pull request comment) and, inside GitHub Actions, prints annotations, appends
// the comment to the job summary and sets the `has-changes` output.
//
// coverage.json is the contract: { version, columns, endpoints: { name: { namespace,
// location, cells: { column: 1 | 0 | null } } } }, where null means the column
// doesn't apply. Any spec that writes it (the Elasticsearch specification does)
// can use the comparison.

import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { parseArgs } from 'node:util'
import { LineCounter, parseDocument } from 'yaml'

export const VERSION = 1
const METHODS = ['get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace']
const MAX_LISTED = 100 // keeps the comment under GitHub's size limit
const MAX_COMMENT = 65000 // GitHub rejects a comment over 65,536 characters
const MAX_REF_HOPS = 20 // stops a $ref cycle

export const marker = (spec) => `<!-- openapi-example-coverage: ${spec} -->`

// One endpoint per operation, named "METHOD /path". Columns: one per code sample
// language (x-codeSamples), a request body example, and a 2xx response example.
export function fromOpenApi (text, specPath, languages) {
  const lineCounter = new LineCounter()
  const doc = parseDocument(text, { lineCounter })
  const root = doc.toJS() ?? {}
  // Follows local $refs, as bundled specs keep shared path items, request bodies and responses in components.
  const deref = (obj) => {
    for (let hops = 0; hops < MAX_REF_HOPS && typeof obj?.$ref === 'string' && obj.$ref.startsWith('#/'); hops++) {
      obj = obj.$ref.slice(2).split('/').reduce((o, k) => o?.[k.replace(/~1/g, '/').replace(/~0/g, '~')], root)
    }
    return obj
  }
  const hasExample = (content) => Object.values(content ?? {}).some(media => media?.example !== undefined || Object.keys(media?.examples ?? {}).length > 0)

  const endpoints = {}
  for (const pathPair of doc.get('paths')?.items ?? []) {
    const path = String(pathPair.key.value)
    // An operation in a shared path item has no line under this path: point at the path instead.
    const offsets = Object.fromEntries((pathPair.value?.items ?? []).map(p => [String(p.key.value), p.key.range[0]]))
    // A path item can reference a shared one and still define its own operations.
    const item = root.paths[path]
    for (const [method, op] of Object.entries({ ...deref(item), ...item })) {
      if (!METHODS.includes(method) || op?.['x-internal'] === true) continue
      const samples = (op['x-codeSamples'] ?? op['x-code-samples'] ?? []).map(s => String(s.lang ?? '').toLowerCase())
      const requestBody = deref(op.requestBody)
      const ok = Object.entries(op.responses ?? {}).filter(([code]) => /^2/.test(code)).map(([, r]) => deref(r))
      const cells = Object.fromEntries(languages.map(l => [l, samples.includes(l.toLowerCase()) ? 1 : 0]))
      cells.Request = requestBody == null ? null : hasExample(requestBody.content) ? 1 : 0
      // A 2xx response without a body (204) has nothing to show.
      cells.Response = ok.every(r => r?.content == null) ? null : ok.some(r => hasExample(r.content)) ? 1 : 0
      endpoints[`${method.toUpperCase()} ${path}`] = {
        namespace: op.tags?.[0] ?? '_untagged',
        location: `${specPath}#L${lineCounter.linePos(offsets[method] ?? pathPair.key.range[0]).line}`,
        cells
      }
    }
  }
  return { version: VERSION, columns: [...languages, 'Request', 'Response'], endpoints }
}

// A spec or a coverage.json; a missing file is an empty spec, for example a spec a pull request adds.
export function load (path, languages) {
  if (!existsSync(path)) return { version: VERSION, columns: [...languages, 'Request', 'Response'], endpoints: {} }
  const text = readFileSync(path, 'utf8')
  // A coverage.json is JSON; trying JSON first parses a YAML spec only once.
  let json = null
  try { json = JSON.parse(text) } catch {}
  if (json?.version == null) return fromOpenApi(text, path, languages)
  if (json.version !== VERSION) throw new Error(`${path}: unsupported coverage.json version ${json.version}`)
  return json
}

const applicable = (e) => Object.entries(e.cells).filter(([, v]) => v != null)
const found = (es) => es.reduce((n, e) => n + applicable(e).filter(([, v]) => v === 1).length, 0)
const required = (es) => es.reduce((n, e) => n + applicable(e).length, 0)
const pct = (n, d) => d === 0 ? 'n/a' : `${n}/${d} (${(100 * n / d).toFixed(1)}%)`
// A null Request or Response cell means there is no body to show; a null language cell, from a
// coverage.json like the Elasticsearch one, means the client doesn't ship the endpoint.
const notApplicable = (col) => col === 'Request' || col === 'Response' ? 'no body' : 'unsupported'
const cell = (e, col) => e.cells[col] == null ? notApplicable(col) : `${e.cells[col]}/1`
const names = (c) => Object.keys(c.endpoints).sort()
const all = (c) => Object.values(c.endpoints)

// Endpoints that are new, or whose cells differ from the base, including in a column only one side has.
export function changedEndpoints (pr, base) {
  const columns = [...new Set([...pr.columns, ...base.columns])]
  return names(pr).filter(name => {
    const before = base.endpoints[name]
    return before == null || columns.some(col => before.cells[col] !== pr.endpoints[name].cells[col])
  })
}

export const removedEndpoints = (pr, base) => names(base).filter(name => pr.endpoints[name] == null)

// Gaps the pull request adds: missing examples where the base had none to give (a new endpoint, or a
// cell that didn't apply, like a new request body), and examples an endpoint loses. Only in
// `warnColumns`, for a spec whose other columns are generated after the pull request.
export function findings (pr, base, warnColumns = pr.columns) {
  const warned = new Set(warnColumns.map(col => col.toLowerCase()))
  const columns = pr.columns.filter(col => warned.has(col.toLowerCase()))
  const out = []
  for (const name of names(pr)) {
    const e = pr.endpoints[name]
    const was = (col) => base.endpoints[name]?.cells[col]
    const lacking = columns.filter(col => e.cells[col] === 0 && was(col) == null)
    const lost = columns.filter(col => e.cells[col] === 0 && was(col) === 1)
    if (lacking.length > 0) out.push({ location: e.location, message: `\`${name}\` has no ${lacking.join(', ')} examples` })
    if (lost.length > 0) out.push({ location: e.location, message: `\`${name}\` lost its ${lost.join(', ')} examples` })
  }
  return out
}

export const hasChanges = (pr, base) => changedEndpoints(pr, base).length > 0 || removedEndpoints(pr, base).length > 0

const listed = (items, limit) => items.length > limit ? [...items.slice(0, limit), `…and ${items.length - limit} more, see the job summary`] : items

// The pull request comment.
export function comparison (spec, pr, base, limit = MAX_LISTED, warnColumns = pr.columns) {
  const withExample = (col) => (c) => pct(all(c).filter(e => e.cells[col] === 1).length, all(c).filter(e => e.cells[col] != null).length)
  // A spec without a Request or Response column, like the Elasticsearch one, gets no row for it.
  const rows = [
    ['Cells covered', (c) => pct(found(all(c)), required(all(c)))],
    ...[['Request', 'With a request example'], ['Response', 'With a response example']]
      .filter(([col]) => pr.columns.includes(col)).map(([col, label]) => [label, withExample(col)]),
    // Shows why the denominator moves when only cells become unsupported or lose their body.
    ['Cells not counted (unsupported or no body)', (c) => String(all(c).reduce((n, e) => n + c.columns.filter(col => e.cells[col] == null).length, 0))]
  ]
  const lines = [
    marker(spec),
    `## Example coverage: \`${spec}\``,
    '',
    '| Endpoints | Base | This PR |',
    '| --- | --- | --- |',
    ...rows.map(([label, total]) => `| ${label} | ${total(base)} | ${total(pr)} |`),
    '',
    'Each cell is found/required. "no body" means the operation has no request body, or no 2xx response with a body. "unsupported" means the client doesn\'t ship the endpoint. Neither is counted.',
    ''
  ]
  const changed = changedEndpoints(pr, base)
  const removed = removedEndpoints(pr, base)
  const problems = findings(pr, base, warnColumns)
  if (changed.length === 0 && removed.length === 0) lines.push('No example coverage changes.', '')
  if (changed.length > 0) {
    // Collapsed, so the totals and findings stay visible on a pull request that changes many endpoints.
    lines.push('<details>', `<summary><strong>${changed.length} changed endpoint${changed.length === 1 ? '' : 's'}</strong></summary>`, '',
      `| Endpoint | ${pr.columns.join(' | ')} |`, `| --- |${' --- |'.repeat(pr.columns.length)}`)
    for (const name of changed.slice(0, limit)) {
      const [e, before] = [pr.endpoints[name], base.endpoints[name]]
      const diff = (col) => before == null || before.cells[col] === e.cells[col] ? cell(e, col) : `${cell(before, col)} → **${cell(e, col)}**`
      lines.push(`| \`${name}\`${before == null ? ' (new)' : ''} | ${pr.columns.map(diff).join(' | ')} |`)
    }
    if (changed.length > limit) lines.push('', `…and ${changed.length - limit} more, see the job summary.`)
    lines.push('', '</details>', '')
  }
  if (removed.length > 0) {
    lines.push(`### ${removed.length} removed endpoint${removed.length === 1 ? '' : 's'}`, '', listed(removed.map(n => `\`${n}\``), limit).join(', '), '')
  }
  if (problems.length > 0) {
    lines.push(`### ${problems.length} finding${problems.length === 1 ? '' : 's'}`, '', ...listed(problems.map(f => `:warning: ${f.message}`), limit).map(l => `- ${l}`), '')
  }
  const body = lines.join('\n')
  // Long operation paths can still go over the limit: the job summary has everything.
  return limit !== Infinity && body.length > MAX_COMMENT ? `${body.slice(0, MAX_COMMENT)}\n\n…cut, see the job summary.` : body
}

// GitHub's heading anchor: lower case, punctuation dropped (letters in any script stay), spaces to hyphens.
const anchor = (heading) => heading.toLowerCase().replace(/[^\p{L}\p{M}\p{N}_\- ]/gu, '').replace(/ /g, '-')

// The full report: totals, then a section per namespace with a row per endpoint and its gaps.
export function fullReport (spec, c) {
  const byNamespace = Map.groupBy(names(c), name => c.endpoints[name].namespace ?? '_untagged')
  const namespaces = [...byNamespace.keys()].sort()
  const of = (list) => list.map(name => c.endpoints[name])
  const title = `Example coverage: \`${spec}\``
  // GitHub suffixes a repeated anchor with -1, -2…, counting every heading above it.
  const seen = new Map([[anchor(title), 1]])
  const anchors = new Map(namespaces.map(ns => {
    const n = seen.get(anchor(ns)) ?? 0
    seen.set(anchor(ns), n + 1)
    return [ns, n === 0 ? anchor(ns) : `${anchor(ns)}-${n}`]
  }))
  const lines = [
    `# ${title}`,
    '',
    'Each cell is found/required. "no body" means the operation has no request body, or no 2xx response with a body. "unsupported" means the client doesn\'t ship the endpoint. Neither is counted.',
    '',
    `**Total: ${pct(found(all(c)), required(all(c)))}**`,
    '',
    '| Namespace | Endpoints | Covered |',
    '| --- | --- | --- |',
    ...namespaces.map(ns => `| [${ns}](#${anchors.get(ns)}) | ${byNamespace.get(ns).length} | ${pct(found(of(byNamespace.get(ns))), required(of(byNamespace.get(ns))))} |`)
  ]
  for (const ns of namespaces) {
    const list = byNamespace.get(ns)
    lines.push('', `## ${ns}`, '', `| Endpoint | ${c.columns.join(' | ')} | Total |`, `| --- |${' --- |'.repeat(c.columns.length + 1)}`)
    for (const name of list) {
      const e = c.endpoints[name]
      lines.push(`| \`${name}\` | ${c.columns.map(col => cell(e, col)).join(' | ')} | ${found([e])}/${required([e])} |`)
    }
    lines.push('', `Section total: ${found(of(list))}/${required(of(list))}`)
    const gaps = (pick) => list.map(name => [name, c.columns.filter(col => pick(c.endpoints[name].cells[col], col))]).filter(([, cols]) => cols.length > 0)
      .map(([name, cols]) => `\`${name}\` (${cols.join(', ')})`)
    const reasons = [
      ['Missing examples', gaps(v => v === 0)],
      ['Unsupported by the client, not counted', gaps((v, col) => v == null && notApplicable(col) === 'unsupported')]
    ].filter(([, list]) => list.length > 0)
    if (reasons.length > 0) lines.push('', `Gaps in ${ns}:`, '', ...reasons.map(([reason, list]) => `- ${reason}: ${list.join(', ')}`))
  }
  return lines.join('\n') + '\n'
}

// A GitHub Actions warning on the operation; `location` is file#Lline.
export function annotation ({ location, message }) {
  const [file, line] = (location ?? '').split('#L')
  const props = file ? ` file=${file},line=${parseInt(line, 10) || 1},title=Example coverage` : ''
  return `::warning${props}::${message.replace(/`/g, '').replace(/%/g, '%25').replace(/\n/g, '%0A')}`
}

function run () {
  const { values } = parseArgs({ options: { spec: { type: 'string' }, base: { type: 'string' }, languages: { type: 'string', default: 'curl,Console' }, 'warn-columns': { type: 'string', default: '' }, output: { type: 'string', default: 'example-coverage' } } })
  if (values.spec == null) throw new Error('--spec is required')
  const languages = values.languages.split(',').map(l => l.trim()).filter(Boolean)
  const pr = load(values.spec, languages)
  mkdirSync(values.output, { recursive: true })
  writeFileSync(join(values.output, 'coverage.json'), JSON.stringify(pr, null, 2) + '\n')
  writeFileSync(join(values.output, 'report.md'), fullReport(values.spec, pr))
  if (values.base == null) return

  const base = load(values.base, languages)
  const warnColumns = values['warn-columns'] === '' ? pr.columns : values['warn-columns'].split(',').map(c => c.trim()).filter(Boolean)
  if (process.env.GITHUB_ACTIONS === 'true') findings(pr, base, warnColumns).forEach(f => console.log(annotation(f)))
  writeFileSync(join(values.output, 'comment.md'), comparison(values.spec, pr, base, MAX_LISTED, warnColumns))
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, comparison(values.spec, pr, base, Infinity, warnColumns))
  if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, `has-changes=${hasChanges(pr, base)}\n`)
}

// Node 24+, which the action sets up.
if (import.meta.main) run()
