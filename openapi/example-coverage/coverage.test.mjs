import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { annotation, changedEndpoints, comparison, findings, fromOpenApi, fullReport, hasChanges, load, marker, removedEndpoints } from './coverage.mjs'

const fixtures = new URL('../test-fixtures/', import.meta.url)
const spec = (name) => fromOpenApi(readFileSync(new URL(name, fixtures), 'utf8'), `openapi/test-fixtures/${name}`, ['curl', 'Console'])
const base = spec('example-coverage-base.yaml')
const pr = spec('example-coverage-pr.yaml')

test('reads code samples, request and response examples per operation', () => {
  assert.deepEqual(base.columns, ['curl', 'Console', 'Request', 'Response'])
  assert.deepEqual(base.endpoints['GET /things'], {
    namespace: 'things',
    location: 'openapi/test-fixtures/example-coverage-base.yaml#L7',
    cells: { curl: 1, Console: 1, Request: null, Response: 1 }
  })
  // The request body is a $ref, and a 204 has no body to show.
  assert.deepEqual(base.endpoints['POST /things'].cells, { curl: 0, Console: 0, Request: 1, Response: null })
  assert.equal(base.endpoints['GET /old'].namespace, '_untagged')
})

test('compares a pull request with its base', () => {
  assert.deepEqual(changedEndpoints(pr, base), ['GET /things', 'PUT /new'])
  assert.deepEqual(removedEndpoints(pr, base), ['GET /old'])
  assert.ok(hasChanges(pr, base))
  assert.deepEqual(findings(pr, base).map(f => f.message), [
    '`GET /things` lost its Console examples',
    '`PUT /new` has no curl, Console, Request, Response examples'
  ])
  const body = comparison('kibana.yaml', pr, base)
  assert.ok(body.startsWith(marker('kibana.yaml')))
  assert.ok(body.includes('| `GET /things` | 1/1 | 1/1 → **0/1** | no body | 1/1 |'))
  assert.ok(body.includes('| `PUT /new` (new) |'))
  assert.ok(body.includes('### 1 removed endpoint\n\n`GET /old`'))
  assert.ok(comparison('kibana.yaml', base, base).includes('No example coverage changes.'))
  assert.ok(!hasChanges(base, base))
})

test('long lists are cut in the comment', () => {
  assert.ok(comparison('kibana.yaml', pr, base, 1).includes('…and 1 more, see the job summary.'))
})

test('annotations point at the operation', () => {
  const [finding] = findings(pr, base)
  assert.equal(annotation(finding), '::warning file=openapi/test-fixtures/example-coverage-pr.yaml,line=7,title=Example coverage::GET /things lost its Console examples')
})

test('loads a coverage.json, and a missing file as an empty spec', () => {
  const path = new URL('es-coverage.json', fixtures)
  const es = load(path.pathname, [])
  assert.equal(es.endpoints.search.location, 'specification/_global/search/SearchRequest.ts#L1')
  assert.deepEqual(load('/no/such/spec.yaml', ['curl']).endpoints, {})
  assert.throws(() => load(new URL('example-coverage-bad-version.json', fixtures).pathname, []), /unsupported coverage.json version/)
})

test('a null language cell reads as unsupported', () => {
  const es = { columns: ['C#', 'Response'], endpoints: { 'cat.count': { location: 'a.ts#L1', cells: { 'C#': null, Response: 1 } } } }
  assert.ok(comparison('es', es, { columns: es.columns, endpoints: {} }).includes('| `cat.count` (new) | unsupported | 1/1 |'))
})

test('a spec without a Request column gets no request example row', () => {
  const es = { columns: ['C#', 'Response'], endpoints: { 'cat.count': { location: 'a.ts#L1', cells: { 'C#': 1, Response: 0 } } } }
  const body = comparison('es', es, es)
  assert.ok(!body.includes('With a request example'))
  assert.ok(body.includes('| With a response example | 0/1 (0.0%) | 0/1 (0.0%) |'))
})

test('follows shared path items and $ref chains', () => {
  const c = fromOpenApi(JSON.stringify({
    paths: { '/things': { $ref: '#/components/pathItems/Things' } },
    components: {
      pathItems: { Things: { post: { requestBody: { $ref: '#/components/requestBodies/A' }, responses: { 200: { $ref: '#/components/responses/A' } } } } },
      requestBodies: { A: { $ref: '#/components/requestBodies/B' }, B: { content: { 'application/json': { example: {} } } } },
      responses: { A: { $ref: '#/components/responses/B' }, B: { content: { 'application/json': { example: {} } } } }
    }
  }), 'spec.json', [])
  assert.deepEqual(c.endpoints['POST /things'], { namespace: '_untagged', location: 'spec.json#L1', cells: { Request: 1, Response: 1 } })
  // A cycle stops instead of looping.
  assert.deepEqual(fromOpenApi('paths: { /a: { $ref: "#/paths/~1a" } }', 'spec.yaml', []).endpoints, {})
})

test('a cell that starts to apply without an example is a finding', () => {
  const was = { columns: ['C#', 'Request'], endpoints: { a: { cells: { 'C#': null, Request: null } } } }
  const now = { columns: ['C#', 'Request'], endpoints: { a: { cells: { 'C#': 0, Request: 0 } } } }
  assert.deepEqual(findings(now, was).map(f => f.message), ['`a` has no C#, Request examples'])
})

test('the comment stays under GitHub\'s size limit', () => {
  const endpoints = Object.fromEntries(Array.from({ length: 300 }, (_, i) => [`GET /${'x'.repeat(300)}/${i}`, { cells: { curl: 0 } }]))
  const big = { columns: ['curl'], endpoints }
  const empty = { columns: ['curl'], endpoints: {} }
  assert.ok(comparison('s', big, empty).length < 65536)
  assert.ok(comparison('s', big, empty).endsWith('…cut, see the job summary.'))
  assert.ok(comparison('s', big, empty, Infinity).length > 65536)
})

test('a path item keeps its own operations next to a $ref', () => {
  const c = fromOpenApi(JSON.stringify({
    paths: { '/things': { $ref: '#/components/pathItems/Things', post: { responses: {} } } },
    components: { pathItems: { Things: { get: { responses: {} } } } }
  }), 'spec.json', [])
  assert.deepEqual(Object.keys(c.endpoints).sort(), ['GET /things', 'POST /things'])
})

test('a column only the base has is a change', () => {
  const was = { columns: ['curl', 'Response'], endpoints: { a: { cells: { curl: 0, Response: 1 } } } }
  const now = { columns: ['Response'], endpoints: { a: { cells: { Response: 1 } } } }
  assert.deepEqual(changedEndpoints(now, was), ['a'])
  assert.ok(hasChanges(now, was))
})

test('the full report has a section per namespace with totals and gaps', () => {
  const c = {
    columns: ['curl', 'C#', 'Response'],
    endpoints: {
      search: { namespace: '_global', cells: { curl: 1, 'C#': 1, Response: 0 } },
      'cat.help': { namespace: 'cat', cells: { curl: 1, 'C#': null, Response: null } },
      'GET /a': { namespace: 'Saved objects', cells: { curl: 0, 'C#': 0, Response: 1 } }
    }
  }
  const report = fullReport('spec.json', c)
  assert.ok(report.includes('**Total: 4/7 (57.1%)**'))
  assert.ok(report.includes('| [Saved objects](#saved-objects) | 1 | 1/3 (33.3%) |'))
  assert.ok(report.includes('| `cat.help` | 1/1 | unsupported | no body | 1/1 |'))
  assert.ok(report.includes('Gaps in _global:\n\n- Missing examples: `search` (Response)'))
  assert.ok(report.includes('- Unsupported by the client, not counted: `cat.help` (C#)'))
  assert.ok(!report.includes('`cat.help` (C#, Response)'))
})

test('namespace links match GitHub\'s heading anchors', () => {
  const ns = (namespace) => ({ namespace, cells: { curl: 1 } })
  const report = fullReport('s', { columns: ['curl'], endpoints: { a: ns('Café'), b: ns('Foo'), c: ns('foo'), d: ns('Saved objects') } })
  assert.ok(report.includes('[Café](#café)'))
  assert.ok(report.includes('[Foo](#foo)'))
  assert.ok(report.includes('[foo](#foo-1)'))
  assert.ok(report.includes('[Saved objects](#saved-objects)'))
})

test('the changed endpoints are collapsed, and cells not counted are totalled', () => {
  const was = { columns: ['C#', 'Response'], endpoints: { a: { cells: { 'C#': 0, Response: 1 } } } }
  const now = { columns: ['C#', 'Response'], endpoints: { a: { cells: { 'C#': null, Response: 1 } } } }
  const body = comparison('s', now, was)
  assert.ok(body.includes('<details>\n<summary><strong>1 changed endpoint</strong></summary>'))
  assert.ok(body.includes('</details>'))
  assert.ok(body.includes('| Cells not counted (unsupported or no body) | 0 | 1 |'))
})

test('warnings only check the warn columns, and the comment still shows every column', () => {
  const was = { columns: ['Python', 'Request'], endpoints: {} }
  const now = { columns: ['Python', 'Request'], endpoints: { a: { location: 'a.ts#L1', cells: { Python: 0, Request: 1 } }, b: { location: 'b.ts#L1', cells: { Python: 0, Request: 0 } } } }
  assert.deepEqual(findings(now, was, ['request']).map(f => f.message), ['`b` has no Request examples'])
  const body = comparison('s', now, was, 100, ['Request'])
  assert.ok(body.includes('| `a` (new) | 0/1 | 1/1 |'))
  assert.ok(body.includes(':warning: `b` has no Request examples'))
  assert.ok(!body.includes('Python examples'))
})
