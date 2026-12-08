import { spawn } from 'node:child_process'
import { createServer } from 'node:http'
import { accessSync, appendFileSync, constants, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const MAX_BODY = 1_000_000
const DEFAULT_TIMEOUT_MS = 30_000

export function assertSafePath (value, label) {
  if (typeof value !== 'string' || value === '' || value.startsWith('/') || value.includes('\\') || /[\0\r\n]/.test(value) || value.split('/').includes('..')) {
    throw new Error(`${label} must be a relative path`)
  }
}

function assertToken (value, label, pattern) {
  if (typeof value !== 'string' || !pattern.test(value)) throw new Error(`${label} is not allowed`)
}

function stable (value) {
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stable(value[key])}`).join(',')}}`
  }
  return JSON.stringify(value)
}

export function sameRequest (captured, expected) {
  if (captured == null) return false
  return captured.method === expected.method &&
    captured.path === expected.path &&
    stable(captured.query ?? {}) === stable(expected.query ?? {}) &&
    stable(captured.body ?? {}) === stable(expected.body ?? {})
}

export function startCaptureServer ({ product = 'Elasticsearch', port = 0 } = {}) {
  assertToken(product, 'product', /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$/)
  let captured = null
  const server = createServer((req, res) => {
    const reply = (status, body, headers = {}) => {
      if (res.writableEnded || res.headersSent) return
      res.writeHead(status, { 'content-type': 'application/json', ...headers })
      res.end(body)
    }
    const requestUrl = req.url ?? '/'
    if (requestUrl === '/__getLastRequest' || requestUrl.startsWith('/__getLastRequest?')) {
      const body = captured == null ? 'null' : JSON.stringify(captured)
      captured = null
      reply(200, body)
      return
    }
    let parsed
    try {
      parsed = new URL(requestUrl, 'http://127.0.0.1')
    } catch {
      reply(400, '{"error":"bad url"}')
      return
    }
    let pathname = decodeURIComponent(parsed.pathname).replace(/(.)\/$/, '$1')
    pathname = pathname.replaceAll('&lt;', '<').replaceAll('&gt;', '>')
    const query = {}
    for (const [key, value] of parsed.searchParams) {
      const decoded = value === '' ? 'true' : value
      if (query[key] === undefined) query[key] = decoded
      else if (Array.isArray(query[key])) query[key].push(decoded)
      else query[key] = [query[key], decoded]
    }
    const chunks = []
    let size = 0
    let tooBig = false
    req.on('data', (chunk) => {
      size += chunk.length
      if (size > MAX_BODY) {
        tooBig = true
        reply(413, '{"error":"body too large"}')
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      if (tooBig) return
      const raw = Buffer.concat(chunks).toString('utf8')
      let body = {}
      if (raw.length > 0) {
        const type = req.headers['content-type'] ?? ''
        try {
          body = type.includes('ndjson')
            ? raw.trim().split('\n').filter(Boolean).map((line) => JSON.parse(line))
            : JSON.parse(raw)
        } catch {
          body = raw
        }
      }
      captured = { method: req.method ?? 'GET', path: pathname, query, body }
      reply(200, '{}', { 'x-elastic-product': product })
    })
    req.on('error', () => reply(400, '{"error":"bad request"}'))
  })
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(port, '127.0.0.1', () => {
      const address = server.address()
      resolve({
        url: `http://127.0.0.1:${address.port}`,
        close () {
          return new Promise((done, fail) => server.close((err) => err ? fail(err) : done()))
        }
      })
    })
  })
}

function runProcess (command, args, env, timeoutMs) {
  return new Promise((resolvePromise) => {
    // detached so the timeout can kill the runner and any child it started.
    // Killing only the parent leaves children holding pipes, and close waits.
    const child = spawn(command, args, { env, detached: true })
    let stderr = ''
    let settled = false
    const finish = (code, extra) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolvePromise({ code: code ?? 1, stderr: (extra ?? stderr).slice(0, 2000) })
    }
    const timer = setTimeout(() => {
      try { process.kill(-child.pid, 'SIGKILL') } catch { child.kill('SIGKILL') }
      finish(1, 'timed out')
    }, timeoutMs)
    child.stderr.on('data', (chunk) => {
      if (stderr.length < 2000) stderr += chunk.toString('utf8')
    })
    child.on('error', (err) => finish(1, err.message))
    child.on('close', (code) => finish(code))
  })
}

async function lastRequest (url) {
  const response = await fetch(`${url}/__getLastRequest`)
  return response.json()
}

export async function checkExamples ({
  examplesPath,
  language,
  runner = '',
  product = 'Elasticsearch',
  urlEnv = 'CAPTURE_URL',
  resultsPath = 'results.json',
  failOnError = false,
  timeoutMs = DEFAULT_TIMEOUT_MS
}) {
  assertSafePath(examplesPath, 'examples')
  assertSafePath(resultsPath, 'results-path')
  assertToken(language, 'language', /^[A-Za-z0-9#+.]{1,32}$/)
  assertToken(urlEnv, 'url-env', /^[A-Z_][A-Z0-9_]*$/)
  let runnerPath = ''
  if (runner !== '') {
    assertSafePath(runner, 'runner')
    runnerPath = resolve(runner)
    accessSync(runnerPath, constants.X_OK)
  }
  const examples = JSON.parse(readFileSync(examplesPath, 'utf8'))
  if (!Array.isArray(examples)) throw new Error('examples file must be an array')
  const mine = examples.filter((example) => example.language === language)
  if (mine.length === 0) throw new Error(`no ${language} examples in ${examplesPath}`)

  if (runnerPath === '' && language !== 'curl') {
    const results = mine.map((example, index) => ({
      example: typeof example.example === 'string' && example.example !== '' ? example.example : String(index),
      endpoint: example.endpoint ?? '',
      language,
      status: 'unsupported',
      error: `${language} is not implemented`
    }))
    writeFileSync(resultsPath, `${JSON.stringify(results, null, 2)}\n`)
    note(resultsPath, results.length)
    if (failOnError) process.exitCode = 1
    return results.length
  }

  const server = await startCaptureServer({ product })
  const snippetDir = runnerPath === '' ? '' : mkdtempSync(join(tmpdir(), 'example-check-'))
  const results = []
  try {
    for (const [index, example] of mine.entries()) {
      const name = typeof example.example === 'string' && example.example !== '' ? example.example : String(index)
      const row = {
        example: name,
        endpoint: example.endpoint ?? '',
        language,
        status: 'fail',
        error: null
      }
      if (typeof example.code !== 'string' || example.code.trim() === '') {
        row.error = 'empty snippet'
        results.push(row)
        continue
      }
      const env = { ...process.env, [urlEnv]: server.url }
      let outcome
      if (runnerPath !== '') {
        const snippetFile = join(snippetDir, `${index}.snippet`)
        writeFileSync(snippetFile, example.code)
        outcome = await runProcess(runnerPath, [snippetFile], env, timeoutMs)
      } else {
        outcome = await runProcess('sh', ['-c', example.code], env, timeoutMs)
      }
      const captured = await lastRequest(server.url)
      if (sameRequest(captured, example.expected ?? {})) {
        row.status = outcome.code === 0 ? 'pass' : 'response_shape'
        row.error = outcome.code === 0 ? null : `exit ${outcome.code}: ${outcome.stderr}`
      } else {
        row.status = 'fail'
        row.error = `exit ${outcome.code}: ${outcome.stderr} captured ${JSON.stringify(captured)}`
      }
      results.push(row)
    }
  } finally {
    if (snippetDir !== '') rmSync(snippetDir, { recursive: true, force: true })
    await server.close()
  }
  writeFileSync(resultsPath, `${JSON.stringify(results, null, 2)}\n`)
  const bad = results.filter((row) => row.status === 'fail').length
  note(resultsPath, bad)
  if (failOnError && bad > 0) process.exitCode = 1
  return bad
}

function note (resultsPath, bad) {
  if (process.env.GITHUB_OUTPUT) {
    appendFileSync(process.env.GITHUB_OUTPUT, `results-file=${resultsPath}\nfailed=${bad}\n`)
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  checkExamples({
    examplesPath: process.env.EXAMPLES,
    language: process.env.LANGUAGE,
    runner: process.env.RUNNER || '',
    product: process.env.PRODUCT || 'Elasticsearch',
    urlEnv: process.env.URL_ENV || 'CAPTURE_URL',
    resultsPath: process.env.RESULTS_PATH || 'results.json',
    failOnError: process.env.FAIL_ON_ERROR === 'true'
  }).catch((err) => {
    console.error(err.message)
    process.exit(1)
  })
}
