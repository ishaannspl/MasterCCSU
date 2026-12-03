// "Test review agent": sends one short message to the Claude CLI and shows its reply, so the owner can see
// from the dashboard whether Claude is installed, logged in and answering. Read-only; touches nothing else.
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))

// Only the Claude login is taken from .env; nothing from it is logged or returned.
function claudeEnv() {
  const env = { ...process.env, PYTHONUTF8: '1' }
  try {
    for (const line of fs.readFileSync(path.join(HERE, '.env'), 'utf8').split(/\r?\n/)) {
      const m = /^CLAUDE_CODE_OAUTH_TOKEN=(\S+)/.exec(line.trim())
      if (m) env.CLAUDE_CODE_OAUTH_TOKEN = m[1]
    }
  } catch { /* no .env: the CLI's own login is used */ }
  delete env.ANTHROPIC_API_KEY // an API key would win over the owner's Claude login
  return env
}

export function registerAgentTest(app, { handle, fail }) {
  let running = false
  const CLI = 'claude'

  app.post('/api/agent/test', handle(async (req) => {
    const message = String(req.body?.message || 'Reply with OK only.').trim().slice(0, 300)
    if (!message) throw fail(400, 'Type a message first')
    if (running) throw fail(409, 'A test is already running')
    running = true
    const started = Date.now()
    try {
      const result = await new Promise((resolve) => {
        // one turn, no tools, run from the system temp folder: the agent cannot change the pipeline or its data
        const args = ['-p', '--max-turns', '1', '--allowedTools', '']
        const proc = spawn(CLI, args, { cwd: os.tmpdir(), shell: process.platform === 'win32', env: claudeEnv() })
        let out = ''
        let err = ''
        const timer = setTimeout(() => { proc.kill(); resolve({ code: null, out, err: err || 'Timed out after 90 seconds', timedOut: true }) }, 90000)
        proc.stdout.on('data', (c) => (out += c))
        proc.stderr.on('data', (c) => (err += c))
        proc.on('error', (e) => { clearTimeout(timer); resolve({ code: 127, out: '', err: e.code === 'ENOENT' ? `The "${CLI}" command was not found on this server` : e.message }) })
        proc.on('close', (code) => { clearTimeout(timer); resolve({ code, out, err }) })
        proc.stdin.on('error', () => {})
        proc.stdin.end(message + '\n')
      })
      const ok = result.code === 0
      const clean = (s) => s.replace(/\x1b\[[0-9;]*m/g, '').trim()
      return {
        ok,
        seconds: Math.round((Date.now() - started) / 100) / 10,
        reply: clean(result.out).slice(-1500),
        detail: ok ? '' : clean(result.err || result.out).slice(-800) || `Exit code ${result.code}`,
        message: ok ? 'Claude answered.' : (result.code === 127 || /not recognized|not found|ENOENT/i.test(result.err)) ? 'Claude is not installed on this server.' : result.timedOut ? 'Claude did not answer in time.' : 'Claude returned an error (see the details).',
      }
    } finally {
      running = false
    }
  }))
}
