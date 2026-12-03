// Starts the Mission Control dashboard on top of this pipeline folder. It only calls run.cmd; the Python
// pipeline is untouched. WhatsApp and posting are not wired here (nothing is ever sent from this server).
import path from 'node:path'
import fs from 'node:fs'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { createDashboard } from './dashboard.js'

const root = path.dirname(fileURLToPath(import.meta.url))
const password = process.env.DASHBOARD_PASS
if (!password || password.length < 8) {
  console.error('Set DASHBOARD_PASS (at least 8 characters) before starting the dashboard.')
  process.exit(1)
}
const cfg = {
  timezone: 'Asia/Kolkata',
  scrapeTime: '07:00',
  postTime: '08:00',
  manualCommand: '!collage',
  groupName: 'not connected',
  dashboard: { enabled: true, port: Number(process.env.PORT) || 3000, user: process.env.DASHBOARD_USER || 'admin', password },
}

const logs = []
const listeners = new Set()
const state = { connected: false, busy: false, busyTask: null, groupId: null, autoPostBlocker: 'WhatsApp posting is not enabled on this server' }
const log = (line) => {
  const text = `[${new Date().toLocaleTimeString('en-IN', { timeZone: cfg.timezone })}] ${line}`
  logs.push(text)
  if (logs.length > 500) logs.shift()
  for (const fn of listeners) fn(text)
}
const isWin = process.platform === 'win32'
// run.cmd on Windows, run.sh on Linux
const launch = (args) => (isWin ? spawn('cmd.exe', ['/c', path.join(root, 'run.cmd'), ...args], { cwd: root }) : spawn('bash', [path.join(root, 'run.sh'), ...args], { cwd: root }))
const readJson = (file) => JSON.parse(fs.readFileSync(file, 'utf8'))
// Runs run.cmd and resolves with its exit code and output (used for the short review command).
function runOnce(args) {
  return new Promise((resolve, reject) => {
    const proc = launch(args)
    let out = ''
    proc.stdout.on('data', (c) => (out += c))
    proc.stderr.on('data', (c) => (out += c))
    proc.on('error', reject)
    proc.on('close', (code) => resolve({ code, out }))
  })
}
// Dashboard accept/reject -> the pipeline's own `review` command, bound to the exact source hash.
async function reviewCandidate(date, id, decision) {
  const manifest = readJson(path.join(root, 'runs', date, 'manifest.json'))
  const cand = (manifest.candidates || []).find((c) => c.id === id)
  if (!cand) throw new Error('Article not found in that run')
  const args = ['review', '--date', date, '--id', id, '--decision', decision]
  if (decision === 'reject') {
    args.push('--note', 'Rejected by the owner from the dashboard')
  } else {
    if (!Array.isArray(cand.bbox_points) || cand.bbox_points.length !== 4) throw new Error('This item has no single crop box; accept it with run.cmd review --part')
    args.push('--bbox', ...cand.bbox_points.map((v) => String(v)), '--headline', cand.headline || id,
      '--sentiment', 'neutral', '--relevance', 'direct_ccsu', '--category', 'other', '--adverse-context', 'none',
      '--selection-evidence', 'Owner viewed the complete clipping on the dashboard and accepted it as a CCSU story with no adverse context.',
      '--complete-article-reviewed', '--note', 'Accepted by the owner from the dashboard')
  }
  log(`▶ review ${decision} ${id}`)
  const { code, out } = await runOnce(args)
  const last = out.trim().split(/\r?\n/).filter(Boolean).pop() || ''
  log(`■ review ${decision} ${id} (exit ${code}) ${last.slice(0, 200)}`)
  if (code !== 0) throw new Error(`The pipeline refused the decision: ${last.slice(0, 200)}`)
}
const today = () => new Date().toLocaleDateString('en-CA', { timeZone: cfg.timezone })

function runPipeline(task, args) {
  state.busy = true
  state.busyTask = task
  log(`▶ ${task}: run.cmd ${args.join(' ')}`)
  const proc = launch(args)
  const pipe = (chunk) => chunk.toString().split(/\r?\n/).filter(Boolean).forEach(log)
  proc.stdout.on('data', pipe)
  proc.stderr.on('data', pipe)
  proc.on('close', (code) => {
    log(`■ ${task} finished (exit ${code}). Exit 2 = incomplete coverage, 3 = review pending.`)
    state.busy = false
    state.busyTask = null
  })
  proc.on('error', (err) => {
    log(`❌ could not start the pipeline: ${err.message}`)
    state.busy = false
    state.busyTask = null
  })
}

const unavailable = async () => {
  throw new Error('Not enabled on this server: nothing is posted or sent from here')
}

createDashboard({
  cfg,
  getBotState: () => state,
  getLogBuffer: () => logs,
  onLogMessage: (fn) => {
    listeners.add(fn)
    return () => listeners.delete(fn)
  },
  whatsapp: { connect: unavailable, disconnect: unavailable, unlink: unavailable, refreshQr: unavailable, listGroups: unavailable, setGroup: unavailable, sendTest: unavailable },
  pipeline: {
    scrape: () => runPipeline(`Scrape and scan ${today()}`, ['daily', '--date', today()]),
    scrapeAndBuild: () => runPipeline(`Scrape and scan ${today()}`, ['daily', '--date', today()]),
    build: (date) => runPipeline(`Offline rebuild ${date || today()}`, ['daily', '--offline', '--date', date || today()]),
    scrapeDate: (date) => runPipeline(`Scrape ${date}`, ['daily', '--date', date, '--collection-cutoff', '23:59']),
    collectOne: (key) => runPipeline(`Collect ${key} ${today()}`, ['collect', '--date', today(), '--publications', key]),
    review: reviewCandidate,
    approveAndPost: unavailable,
    approveOnly: () => {
      throw new Error('Approval is done with run.cmd collage-approve after visual review')
    },
    discard: unavailable,
    repost: unavailable,
    preflight: async () => (fs.existsSync(path.join(root, isWin ? 'run.cmd' : 'run.sh')) ? [] : ['run script not found']),
    checkDesignFiles: async () => [],
  },
  settings: { update: unavailable },
  restart: () => process.exit(0),
})
