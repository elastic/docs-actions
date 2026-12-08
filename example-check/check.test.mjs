import assert from 'node:assert/strict'
import { chmodSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { assertSafePath, checkExamples, sameRequest, startCaptureServer } from './check.mjs'

const scratch = 'example-check/fixtures/scratch'
mkdirSync(scratch, { recursive: true })
test.after(() => rmSync(scratch, { recursive: true, force: true }))

function writeExamples (name, examples) {
  const path = join(scratch, name)
  writeFileSync(path, JSON.stringify(examples))
  return path
}

test('rejects paths that leave the workspace', () => {
  for (const value of ['../secret', '/etc/passwd', 'foo/../../x', '', 'a\\b', 'a\nb']) {
    assert.throws(() => assertSafePath(value, 'examples'), /relative path/)
  }
  assert.doesNotThrow(() => assertSafePath('example-check/fixtures/curl.json', 'examples'))
})

test('compares method, path, query, and body without key order', () => {
  assert.equal(sameRequest(
    { method: 'POST', path: '/x', query: { b: '1', a: '2' }, body: { z: 1, y: [2] } },
    { method: 'POST', path: '/x', query: { a: '2', b: '1' }, body: { y: [2], z: 1 } }
  ), true)
  assert.equal(sameRequest(
    { method: 'GET', path: '/x', query: {}, body: {} },
    { method: 'GET', path: '/other', query: {}, body: {} }
  ), false)
  assert.equal(sameRequest(null, { method: 'GET', path: '/', query: {}, body: {} }), false)
})

test('records the product header, an empty query flag, ndjson, and a bad body', async () => {
  const server = await startCaptureServer({ product: 'Kibana' })
  try {
    let response = await fetch(`${server.url}/_cluster/health/?pretty`)
    assert.equal(response.headers.get('x-elastic-product'), 'Kibana')
    let captured = await (await fetch(`${server.url}/__getLastRequest`)).json()
    assert.deepEqual(captured, { method: 'GET', path: '/_cluster/health', query: { pretty: 'true' }, body: {} })

    response = await fetch(`${server.url}/_bulk`, {
      method: 'POST',
      headers: { 'content-type': 'application/x-ndjson' },
      body: '{"a":1}\n{"b":2}\n'
    })
    assert.equal(response.status, 200)
    captured = await (await fetch(`${server.url}/__getLastRequest`)).json()
    assert.deepEqual(captured.body, [{ a: 1 }, { b: 2 }])

    await fetch(`${server.url}/_doc`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: 'not-json'
    })
    captured = await (await fetch(`${server.url}/__getLastRequest`)).json()
    assert.equal(captured.body, 'not-json')

    response = await fetch(`${server.url}/too-big`, { method: 'POST', body: 'x'.repeat(1_000_001) })
    assert.equal(response.status, 413)
    captured = await (await fetch(`${server.url}/__getLastRequest`)).json()
    assert.equal(captured, null)

    await fetch(`${server.url}/q?x=%3F%23&y=../`)
    captured = await (await fetch(`${server.url}/__getLastRequest`)).json()
    assert.equal(captured.path, '/q')
    assert.deepEqual(captured.query, { x: '?#', y: '../' })
  } finally {
    await server.close()
  }
})

test('curl pass, wrong path, response shape, empty snippet, and a second example', async () => {
  const examplesPath = writeExamples('curl.json', [
    {
      example: 'health',
      endpoint: 'cluster.health',
      language: 'curl',
      code: 'curl -sS -o /dev/null "$CAPTURE_URL/_cluster/health?level=indices"',
      expected: { method: 'GET', path: '/_cluster/health', query: { level: 'indices' }, body: {} }
    },
    {
      example: 'wrong',
      language: 'curl',
      code: 'curl -sS -o /dev/null "$CAPTURE_URL/nope"',
      expected: { method: 'GET', path: '/yes', query: {}, body: {} }
    },
    {
      example: 'shape',
      language: 'curl',
      code: 'curl -sS -o /dev/null "$CAPTURE_URL/ok"; exit 7',
      expected: { method: 'GET', path: '/ok', query: {}, body: {} }
    },
    { example: 'blank', language: 'curl', code: '   ', expected: { method: 'GET', path: '/', query: {}, body: {} } },
    { example: 'other', language: 'JavaScript', code: 'nope', expected: { method: 'GET', path: '/', query: {}, body: {} } }
  ])
  const resultsPath = join(scratch, 'results-curl.json')
  const bad = await checkExamples({ examplesPath, language: 'curl', resultsPath, failOnError: false })
  assert.equal(bad, 2)
  const results = JSON.parse(readFileSync(resultsPath, 'utf8'))
  assert.deepEqual(results.map((row) => [row.example, row.status, row.endpoint]), [
    ['health', 'pass', 'cluster.health'],
    ['wrong', 'fail', ''],
    ['shape', 'response_shape', ''],
    ['blank', 'fail', '']
  ])
  assert.match(results[2].error, /exit 7/)
})

test('an unimplemented language is reported and does not run the snippet', async () => {
  const examplesPath = writeExamples('js.json', [
    { example: 'one', language: 'JavaScript', code: 'curl -sS "$CAPTURE_URL/should-not-run"', expected: { method: 'GET', path: '/should-not-run' } }
  ])
  const resultsPath = join(scratch, 'results-js.json')
  const bad = await checkExamples({ examplesPath, language: 'JavaScript', resultsPath })
  assert.equal(bad, 1)
  const results = JSON.parse(readFileSync(resultsPath, 'utf8'))
  assert.equal(results[0].status, 'unsupported')
})

test('a hung snippet is killed', async () => {
  const examplesPath = writeExamples('hang.json', [
    { example: 'hang', language: 'curl', code: 'sleep 30', expected: { method: 'GET', path: '/no', query: {}, body: {} } }
  ])
  const started = Date.now()
  await checkExamples({ examplesPath, language: 'curl', resultsPath: join(scratch, 'hang-results.json'), timeoutMs: 200 })
  assert.ok(Date.now() - started < 5000)
})

test('fail-on-error sets the process exit code', async () => {
  const examplesPath = writeExamples('bad.json', [
    { example: 'blank', language: 'curl', code: '', expected: { method: 'GET', path: '/', query: {}, body: {} } }
  ])
  process.exitCode = 0
  await checkExamples({ examplesPath, language: 'curl', resultsPath: join(scratch, 'bad-results.json'), failOnError: true })
  assert.equal(process.exitCode, 1)
  process.exitCode = 0
})

test('missing language and a non-array file throw', async () => {
  const examplesPath = writeExamples('none.json', [{ example: 'x', language: 'curl', code: 'true', expected: {} }])
  await assert.rejects(() => checkExamples({ examplesPath, language: 'PHP', resultsPath: join(scratch, 'nope.json') }), /no PHP examples/)
  const badFile = writeExamples('obj.json', { language: 'curl' })
  await assert.rejects(() => checkExamples({ examplesPath: badFile, language: 'curl', resultsPath: join(scratch, 'obj-results.json') }), /array/)
  await assert.rejects(() => checkExamples({ examplesPath: '../outside.json', language: 'curl', resultsPath: 'results.json' }), /relative path/)
})

test('runner executes another language with snippet path and url env', async () => {
  const runnerPath = join(scratch, 'runner.sh')
  writeFileSync(runnerPath, [
    '#!/usr/bin/env bash',
    'set -euo pipefail',
    'line="$(cat "$1")"',
    'if [ "$line" = "SLEEP" ]; then sleep 30; fi',
    'if [ "$line" = "SHAPE" ]; then curl -sS -o /dev/null "$ELASTICSEARCH_URL/ok"; exit 9; fi',
    'curl -sS -o /dev/null "$ELASTICSEARCH_URL$line"',
    ''
  ].join('\n'))
  chmodSync(runnerPath, 0o755)
  const examplesPath = writeExamples('python.json', [
    { example: 'ok', endpoint: 'cluster.health', language: 'Python', code: '/_cluster/health?level=indices', expected: { method: 'GET', path: '/_cluster/health', query: { level: 'indices' }, body: {} } },
    { example: 'wrong', language: 'Python', code: '/wrong', expected: { method: 'GET', path: '/right', query: {}, body: {} } },
    { example: 'shape', language: 'Python', code: 'SHAPE', expected: { method: 'GET', path: '/ok', query: {}, body: {} } },
    { example: 'hang', language: 'Python', code: 'SLEEP', expected: { method: 'GET', path: '/ok', query: {}, body: {} } }
  ])
  const resultsPath = join(scratch, 'results-python.json')
  const bad = await checkExamples({
    examplesPath,
    language: 'Python',
    runner: runnerPath,
    urlEnv: 'ELASTICSEARCH_URL',
    resultsPath,
    timeoutMs: 250
  })
  assert.equal(bad, 2)
  const results = JSON.parse(readFileSync(resultsPath, 'utf8'))
  assert.deepEqual(results.map((row) => [row.example, row.status]), [
    ['ok', 'pass'],
    ['wrong', 'fail'],
    ['shape', 'response_shape'],
    ['hang', 'fail']
  ])
  assert.match(results[2].error, /exit 9/)
  assert.match(results[3].error, /timed out/)
})

test('runner rejects unsafe, missing, or non-executable paths', async () => {
  const examplesPath = writeExamples('runner-bad.json', [
    { example: 'x', language: 'Python', code: 'x', expected: { method: 'GET', path: '/', query: {}, body: {} } }
  ])
  for (const bad of ['../evil.sh', '/bin/sh', 'a\\b.sh', 'a\nb.sh']) {
    await assert.rejects(() => checkExamples({ examplesPath, language: 'Python', runner: bad, resultsPath: join(scratch, 'r.json') }), /relative path/)
  }
  await assert.rejects(() => checkExamples({ examplesPath, language: 'Python', runner: join(scratch, 'missing.sh'), resultsPath: join(scratch, 'r.json') }))
  const nonExec = join(scratch, 'nonexec.sh')
  writeFileSync(nonExec, '#!/usr/bin/env bash\nexit 0\n')
  chmodSync(nonExec, 0o644)
  await assert.rejects(() => checkExamples({ examplesPath, language: 'Python', runner: nonExec, resultsPath: join(scratch, 'r.json') }))
})
