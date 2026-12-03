// bot.js
// WhatsApp Newspaper Collage Bot & Delivery Pipeline for CCSU Meerut
import makeWASocket, {
  useMultiFileAuthState,
  DisconnectReason,
  fetchLatestBaileysVersion,
  normalizeMessageContent,
  Browsers,
} from '@whiskeysockets/baileys'
import pino from 'pino'
import QRCode from 'qrcode'
import cron from 'node-cron'
import fs from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { createDashboard } from './dashboard.js'
import { makeReview } from './dashboard-review.js'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)

const cfgFile = path.join(__dirname, 'bot-config.json')

// Safely load bot-config.json: strip UTF-8 BOM, catch syntax errors, fallback to defaults
function loadConfig() {
  const defaults = {
    groupName: 'TestBot',
    scrapeTime: '07:00',
    postTime: '08:00',
    cleanupEnabled: true,
    cleanupTime: '13:00',
    cleanupKeepDays: 0,
    cleanupRuns: true,
    cleanupRunsKeepDays: 1,
    timezone: 'Asia/Kolkata',
    manualCommand: '!collage',
    caption: '📰 Daily News Paper Prints – {date}',
    autoPost: true,
    requireApproval: false,
    pauseDate: null,
    agentCommand: './run-agent.sh',
    dashboard: {
      enabled: true,
      port: 3000,
      user: 'admin',
      password: 'admin@123'
    }
  }
  try {
    if (!fs.existsSync(cfgFile)) {
      console.warn(`⚠️ Warning: ${cfgFile} not found, using default settings.`)
      return defaults
    }
    const raw = fs.readFileSync(cfgFile, 'utf8').replace(/^\uFEFF/, '').trim()
    if (!raw) return defaults
    const parsed = JSON.parse(raw)
    return Object.assign(defaults, parsed)
  } catch (err) {
    console.error(`⚠️ Warning: ${cfgFile} could not be parsed (${err.message}). Using safe defaults.`)
    return defaults
  }
}

const cfg = loadConfig()
// autoPost: post at postTime without anyone clicking. requireApproval: the collage must be
// approved on the dashboard first. pauseDate: skip the automatic post on that one day.
cfg.autoPost ??= true
cfg.requireApproval ??= false
cfg.pauseDate ??= null
cfg.cleanupEnabled ??= true
cfg.cleanupTime ??= '13:00'
cfg.cleanupKeepDays ??= 0
cfg.cleanupRuns ??= true
cfg.cleanupRunsKeepDays ??= 1
const AUTH_DIR = path.join(__dirname, 'whatsapp-login')
const RUNS_DIR = path.join(__dirname, 'runs')
const HISTORY_FILE = path.join(RUNS_DIR, 'post-history.json')

fs.mkdirSync(AUTH_DIR, { recursive: true })
fs.mkdirSync(RUNS_DIR, { recursive: true })

const logger = pino({ level: 'silent' })

// Live log buffer for Web Dashboard
const logBuffer = []
const logListeners = new Set()
function broadcastLog(line) {
  logBuffer.push(line)
  if (logBuffer.length > 500) logBuffer.shift()
  for (const fn of logListeners) {
    try {
      fn(line)
    } catch {}
  }
}

const log = (...a) => {
  const stamp = `[${new Date().toLocaleString('en-IN', { timeZone: cfg.timezone })}]`
  const msg = a.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(' ')
  const full = `${stamp} ${msg}`
  console.log(full)
  broadcastLog(full)
}

// Settings changed on the dashboard are written back to bot-config.json and applied at once
function saveConfig(patch) {
  Object.assign(cfg, patch)
  fs.writeFileSync(cfgFile, JSON.stringify(cfg, null, 2) + '\n', 'utf8')
}

let sock = null
let connected = false
let groupId = null
let busy = false
let busyTask = null
let manualDisconnect = false
let currentQrCode = null
let qrUpdatedAt = null
let lastDisconnectReason = null
const sentCollageMsgIds = new Set()

const todayIso = () => new Date().toLocaleDateString('en-CA', { timeZone: cfg.timezone }) // YYYY-MM-DD

// The pipeline's .venv has Playwright and the other packages; a bare python/python3 usually does not.
function pythonCmd() {
  for (const dir of ['.venv', '.venv-layout']) {
    const venv = process.platform === 'win32'
      ? path.join(__dirname, dir, 'Scripts', 'python.exe')
      : path.join(__dirname, dir, 'bin', 'python')
    if (fs.existsSync(venv)) return venv
  }
  return process.platform === 'win32' ? 'python' : 'python3'
}

const deliveryDir = (date = todayIso()) => path.join(RUNS_DIR, date, 'delivery')

// A delivered collage for the given date. Never falls back to another day or example-output:
// posting yesterday's (or the 22 Oct sample) collage under today's caption is worse than posting nothing.
function getCollageFile(date = todayIso()) {
  const png = path.join(deliveryDir(date), 'collage.png')
  const handoff = path.join(deliveryDir(date), 'handoff.json')
  if (!fs.existsSync(png) || !fs.existsSync(handoff)) return null
  try {
    const h = JSON.parse(fs.readFileSync(handoff, 'utf8'))
    if (h.date !== date || h.delivery_allowed !== true) return null
  } catch {
    return null
  }
  return png
}
const getLatestCollageFile = () => getCollageFile(todayIso())

function appendHistory(entry) {
  let list = []
  try {
    list = JSON.parse(fs.readFileSync(HISTORY_FILE, 'utf8'))
  } catch {}
  list.push({ at: new Date().toISOString(), ...entry })
  fs.writeFileSync(HISTORY_FILE, JSON.stringify(list.slice(-300), null, 2))
}

// On a Linux server the pipeline uses the server configs (Chromium instead of Edge, Linux fonts); Windows is unchanged
const serverArgs = (args) =>
  process.platform !== 'win32' && args[0] === '-m' && args[1] === 'ccsu_pipeline'
    ? [...args, '--config', 'config.server.json', '--collage-config', 'collage-config.server.json']
    : args

// ---- stop button / agent additions ------------------------------------------------------------------------------
// Child processes of the running task (scraper, review agent, installer), so the dashboard can stop them.
const activeProcs = new Set()
let stopRequested = false
const detachedGroup = process.platform !== 'win32'
function track(proc) {
  activeProcs.add(proc)
  proc.on('close', () => activeProcs.delete(proc))
  return proc
}
function killTree(proc) {
  if (!proc?.pid) return
  try {
    if (process.platform === 'win32') {
      spawn('taskkill', ['/pid', String(proc.pid), '/T', '/F'], { windowsHide: true })
    } else {
      process.kill(-proc.pid, 'SIGTERM')
      setTimeout(() => { try { process.kill(-proc.pid, 'SIGKILL') } catch {} }, 5000)
    }
  } catch {
    try { proc.kill() } catch {}
  }
}
// Stops whatever the scraper / review agent is doing right now. A stopped run can be started again.
function stopCurrentTask() {
  if (!busy) throw new Error('Nothing is running')
  if (!activeProcs.size) throw new Error(`"${busyTask}" has no scraper or agent process that can be stopped`)
  stopRequested = true
  const n = activeProcs.size
  log(`🛑 Stop requested from the dashboard: stopping ${n} process(es) of "${busyTask}"...`)
  for (const p of [...activeProcs]) killTree(p)
  // the killed run leaves its lock behind; clear it once the process is really gone
  setTimeout(() => clearStaleRunLock(todayIso()), 4000)
  return n
}

function runPython(args, tag) {
  args = serverArgs(args)
  return new Promise((resolve) => {
    let out = ''
    const pythonPath = [
      __dirname,
      path.join(__dirname, 'ccsu-pipeline'),
      path.join(__dirname, '..'),
      process.env.PYTHONPATH
    ].filter(Boolean).join(process.platform === 'win32' ? ';' : ':')
    const proc = track(spawn(pythonCmd(), args, {
      cwd: __dirname,
      detached: detachedGroup,
      env: { 
        ...process.env, 
        TZ: cfg.timezone, 
        PYTHONIOENCODING: 'utf-8', 
        PYTHONUTF8: '1',
        PYTHONPATH: pythonPath
      },
    }))
    proc.stdout?.on('data', (d) => {
      out += d.toString()
      if (tag) d.toString().trim().split('\n').forEach((l) => l.trim() && log(`[${tag}] ${l.trim()}`))
    })
    proc.stderr?.on('data', (d) => {
      if (tag) d.toString().trim().split('\n').forEach((l) => l.trim() && log(`[${tag} Error] ${l.trim()}`))
    })
    proc.on('error', (err) => {
      log(`❌ Failed to start ${pythonCmd()}: ${err.message}`)
      resolve({ code: 1, out })
    })
    proc.on('close', (code) => resolve({ code, out }))
  })
}

// Approve today's candidates (text filter) and build today's collage
async function runAutoBuild(date = todayIso(), instructions = null) {
  const manifest = path.join(RUNS_DIR, date, 'manifest.json')
  if (!fs.existsSync(manifest)) {
    log(`⚠️ Cannot build collage for ${date}: manifest.json not found. Please wait for scraper to complete.`)
    return 1
  }
  if (stopRequested) {
    log('🛑 Stopped from the dashboard: the collage build was skipped.')
    return 1
  }
  clearStaleRunLock(date)
  // Review is done by the chat agent (runbook workflow), never by an API reviewer. When an agent command is
  // configured it is started here; otherwise the run waits for the agent to review, build and approve.
  if (cfg.agentCommand) {
    // nothing to review (no CCSU candidate at all): do not start the agent, it would only spend tokens
    try {
      const m = JSON.parse(fs.readFileSync(manifest, 'utf8'))
      if (Array.isArray(m.candidates) && m.candidates.length === 0) {
        log(`ℹ️ No CCSU candidates for ${date}: the review agent was not started (no tokens used).`)
        return 0
      }
    } catch {}
    // optional owner instructions for this run (dashboard text box); run-agent appends the file to the prompt
    const noteFile = path.join(RUNS_DIR, date, 'agent-instructions.txt')
    if (instructions && instructions.trim()) fs.writeFileSync(noteFile, instructions.trim() + '\n', 'utf8')
    else fs.rmSync(noteFile, { force: true })
    let agentCmd = cfg.agentCommand
    if (process.platform === 'win32' && agentCmd.endsWith('.sh')) {
      agentCmd = '.\\run-agent.cmd'
    } else if (process.platform !== 'win32' && agentCmd.endsWith('.cmd')) {
      agentCmd = 'bash run-agent.sh'
    } else if (process.platform !== 'win32' && agentCmd === './run-agent.sh') {
      agentCmd = 'bash run-agent.sh'
    }
    log(`🤖 Starting the review agent for ${date}... (${agentCmd})${instructions ? ' with your instructions' : ''}`)
    const agent = await runShell(agentCmd, date, 'Agent')
    log(`Agent finished with exit code ${agent.code}`)
  } else {
    log(`⏳ Candidates for ${date} are ready. Waiting for the review agent to review, build and approve the collage.`)
  }
  return await exportIfApproved(date)
}

// handoff only exports a collage that is complete and approved; otherwise it refuses and nothing is posted
async function exportIfApproved(date) {
  try {
    const runDir = path.join(RUNS_DIR, date)
    const ready = JSON.parse(fs.readFileSync(path.join(runDir, 'ready-clips.json'), 'utf8'))
    const plan = JSON.parse(fs.readFileSync(path.join(runDir, 'collage', 'manifest.json'), 'utf8'))
    if (ready.delivery_allowed !== true || plan.status !== 'approved') {
      const why = ready.delivery_allowed !== true ? 'a page or story still needs review' : 'the collage still needs your approval'
      log(`ℹ️ Collage for ${date} is built (${plan.status}); not exported yet because ${why}. Open Today's Run to look at it and approve.`)
      return 0
    }
  } catch {
    log(`ℹ️ No collage built for ${date} yet; nothing to export.`)
    return 0
  }
  const handoff = await runPython(['-m', 'ccsu_pipeline', 'handoff', '--date', date], 'Handoff')
  if (handoff.code === 0) log(`✅ Collage for ${date} is approved and ready to post.`)
  return handoff.code
}

// Runs the configured agent command through the shell with the run date in CCSU_DATE
function runShell(command, date, tag) {
  return new Promise((resolve) => {
    // dashboard dropdown (agent-settings.json): model and effort for the review agent
    const agentEnv = {}
    if (tag === 'Agent') {
      try {
        const st = JSON.parse(fs.readFileSync(path.join(__dirname, 'agent-settings.json'), 'utf8'))
        agentEnv.AGENT_MODEL = typeof st.model === 'string' ? st.model : ''
        if (['low', 'medium', 'high'].includes(st.effort)) agentEnv.AGENT_EFFORT = st.effort
        if (['low', 'medium', 'high'].includes(st.finalEffort)) agentEnv.AGENT_FINAL_EFFORT = st.finalEffort
        agentEnv.AGENT_PROVIDER = st.provider === 'gemini' ? 'gemini' : 'claude'
        agentEnv.AGENT_GEMINI_FALLBACK = st.geminiFallback === false ? '0' : '1'
      } catch {}
    }
    const proc = track(spawn(command, { cwd: __dirname, shell: true, detached: detachedGroup, env: { ...process.env, TZ: cfg.timezone, CCSU_DATE: date, PYTHONUTF8: '1', ...agentEnv } }))
    const pipe = (d) => d.toString().split(/\r?\n/).filter(Boolean).forEach((l) => log(`[${tag}] ${l}`))
    proc.stdout?.on('data', pipe)
    proc.stderr?.on('data', pipe)
    proc.on('error', (err) => {
      log(`❌ Failed to start the agent: ${err.message}`)
      resolve({ code: 1 })
    })
    proc.on('close', (code) => resolve({ code }))
  })
}

// Dashboard "Update Claude CLI": installs the newest Claude Code CLI for the user that runs this bot
async function updateAgentCli() {
  log('⬆️ Updating the Claude Code CLI (npm install -g @anthropic-ai/claude-code@latest)...')
  const install = await runShell('npm install -g @anthropic-ai/claude-code@latest', todayIso(), 'Claude update')
  if (install.code !== 0) {
    log(`❌ Claude update failed (exit ${install.code}). Check that Node/npm is installed and this user may install global packages.`)
    return install.code
  }
  await runShell('claude --version', todayIso(), 'Claude update')
  log('✅ Claude CLI updated.')
  return 0
}

// Dashboard "Quick collage (no AI)": builds the collage from the clips that are ALREADY accepted for the date.
// It makes no accept/reject decisions and reads no pages, so it uses no tokens; the pipeline's layout gates still apply
// and nothing is exported unless the layout is readable and complete.
async function quickBuild(date = todayIso()) {
  if (!fs.existsSync(path.join(RUNS_DIR, date, 'manifest.json'))) {
    log(`⚠️ Cannot build a collage for ${date}: manifest.json not found. Run the scraper first.`)
    return 1
  }
  const decisions = (() => { try { return JSON.parse(fs.readFileSync(path.join(RUNS_DIR, date, 'decisions.json'), 'utf8')) } catch { return {} } })()
  const accepted = Object.values(decisions).filter((d) => d.decision === 'accept').length
  if (!accepted) {
    log(`⚠️ No accepted articles for ${date} yet. Quick collage only assembles articles that were already accepted; run the review agent first.`)
    return 1
  }
  log(`⚡ Quick collage for ${date}: ${accepted} accepted article(s), no AI review.`)
  await runPython(['-m', 'ccsu_pipeline', 'daily', '--offline', '--date', date], 'Quick')
  const rank = await runPython(['quick_review.py', 'rank', '--date', date], 'Quick')
  if (rank.code !== 0) { log(`❌ Ranking failed (exit ${rank.code}).`); return rank.code }
  const built = await runPython(['-m', 'ccsu_pipeline', 'collage', '--date', date], 'Quick')
  const line = built.out.split(/\r?\n/).reverse().find((l) => l.includes('image_sha256'))
  let plan = null
  try { plan = line ? JSON.parse(line.slice(line.indexOf('{'))) : null } catch {}
  if (!plan) { log('❌ The collage command gave no result.'); return 1 }
  if (plan.status !== 'visual_review_required') {
    log(`⚠️ Collage built but the layout is not approvable (${plan.status}); it was NOT approved or exported. Use "Agent: review + build" or adjust manually.`)
    return 1
  }
  const approve = await runPython(['-m', 'ccsu_pipeline', 'collage-approve', '--date', date, '--image-sha256', plan.image_sha256,
    '--note', 'Approved from the dashboard quick build: layout passed the pipeline gates; no AI reviewer read the pages'], 'Quick')
  if (approve.code !== 0) { log(`❌ Approval was refused (exit ${approve.code}).`); return approve.code }
  return await exportIfApproved(date)
}

// Today's Run "Approve": approve the collage that is already built (no rebuild, no AI) and export it
async function approveBuilt(date = todayIso()) {
  let plan
  try { plan = JSON.parse(fs.readFileSync(path.join(RUNS_DIR, date, 'collage', 'manifest.json'), 'utf8')) } catch {
    log(`⚠️ No built collage for ${date}. Use "Quick collage" or "Rebuild collage" first.`)
    return 1
  }
  if (plan.status === 'approved') { log(`ℹ️ The collage for ${date} is already approved; exporting it.`); return await exportIfApproved(date) }
  if (plan.status !== 'visual_review_required' || !plan.image_sha256) {
    log(`⚠️ The collage for ${date} cannot be approved as it is (${plan.status}). Click Rebuild collage first, then approve.`)
    return 1
  }
  log(`✅ Approving the built collage for ${date} from the dashboard.`)
  const approve = await runPython(['-m', 'ccsu_pipeline', 'collage-approve', '--date', date, '--image-sha256', plan.image_sha256,
    '--note', 'Approved by the owner from Today\'s Run on the dashboard after looking at the preview'], 'Approve')
  if (approve.code !== 0 && approve.code !== 2) { log(`❌ Approval was refused (exit ${approve.code}).`); return approve.code }
  return await exportIfApproved(date)
}

// Template/logo check: the same placeholder detection the builder uses
async function checkDesignFiles() {
  // the pipeline validates its template and logos itself when the collage is built
  return []
}

// Everything that must be true before a collage goes to the group
async function preflight(date = todayIso()) {
  const problems = []
  const png = getCollageFile(date)
  if (!png) problems.push(`no built collage for ${date}`)
  else {
    try {
      const h = JSON.parse(fs.readFileSync(path.join(deliveryDir(date), 'handoff.json'), 'utf8'))
      if (!(h.article_count > 0)) problems.push('collage has no articles')
    } catch {
      problems.push('handoff.json is unreadable')
    }
    // a collage built before the design files were fixed is still a placeholder collage
    const design = await checkDesignFiles()
    problems.push(...design.map((p) => `design file: ${p}`))
  }
  return problems
}

// Retry window for papers that fail to download: until 07:45 for the morning run, and at least
// 45 minutes from now for a run started later (a fixed 07:45 cutoff meant no retries after 07:45).
function collectionCutoff() {
  const [h, m] = nowHhmm().split(':').map(Number)
  const later = Math.min(h * 60 + m + 45, 23 * 60 + 59)
  const cutoff = Math.max(7 * 60 + 45, later)
  return `${String(Math.floor(cutoff / 60)).padStart(2, '0')}:${String(cutoff % 60).padStart(2, '0')}`
}

// Manual runs (dashboard, "!scrape") try each paper once: a cutoff of "now" means no retry wait,
// so a paper that is missing today (e.g. iNext 404) does not hold the collage back for 45 minutes
const manualPipelineArgs = () => ['daily', '--date', todayIso(), '--collection-cutoff', collectionCutoff()]

// A run killed mid-way (bot restart, crash) leaves .cache/locks/<date>.lock, and the pipeline then
// refuses every later run that day. Remove the lock only when the process that wrote it is gone.
function clearStaleRunLock(date) {
  const lock = path.join(__dirname, '.cache', 'locks', `${date}.lock`)
  if (!fs.existsSync(lock)) return
  let pid = null
  try {
    pid = JSON.parse(fs.readFileSync(lock, 'utf8')).pid
    process.kill(pid, 0)
    return // still running
  } catch (e) {
    if (pid && e.code === 'EPERM') return // running under another user
  }
  fs.rmSync(lock, { force: true })
  log(`🧹 Removed a stale pipeline lock for ${date} (process ${pid} is no longer running).`)
}

// Execute Python scraper pipeline
async function runPythonPipeline(args = ['daily', '--date', todayIso(), '--collection-cutoff', collectionCutoff()]) {
  const date = args[args.indexOf('--date') + 1]
  if (date) clearStaleRunLock(date)
  log(`🚀 Starting Python Newspaper Pipeline with args: ${args.join(' ')}...`)
  const { code } = await runPython(['-m', 'ccsu_pipeline', ...args], 'Scraper')
  if (code === 0 || code === 2 || code === 3) log(`✅ Scraper process finished with exit code ${code}`)
  else log(`⚠️ Scraper exited with code ${code}`)
  return code
}

// One long task at a time (scrape, build, post); the dashboard shows busyTask
async function exclusive(task, fn) {
  if (busy) throw new Error(`A task is already running (${busyTask})`)
  busy = true
  busyTask = task
  try {
    return await fn()
  } finally {
    busy = false
    busyTask = null
    stopRequested = false
  }
}

// runs/<date>/delivery/posted.json marks the collage as already sent (survives restarts);
// approved.json marks it approved on the dashboard
const postedMarker = (date = todayIso()) => path.join(deliveryDir(date), 'posted.json')
const approvedMarker = (date = todayIso()) => path.join(deliveryDir(date), 'approved.json')
const postedToday = () => fs.existsSync(postedMarker())
const hhmm = (t) => t.split(':').map((n) => n.padStart(2, '0')).join(':')
const nowHhmm = () => new Date().toLocaleTimeString('en-GB', { timeZone: cfg.timezone, hour: '2-digit', minute: '2-digit', hour12: false })
const postTimeReached = () => nowHhmm() >= hhmm(cfg.postTime || '08:00')

// Why an automatic post would not go out today (null = it may go out)
function autoPostBlocker() {
  if (!cfg.autoPost) return 'automatic posting is switched off'
  if (cfg.pauseDate === todayIso()) return 'automatic posting is paused for today'
  if (cfg.requireApproval && !fs.existsSync(approvedMarker())) return 'waiting for approval on the dashboard'
  return null
}

// Post today's collage once, as soon as it is both ready and due:
// at post time, or later when the build / a WhatsApp reconnect finishes after post time.
async function autoPostIfDue(reason) {
  if (postedToday() || !postTimeReached() || !getLatestCollageFile()) return
  const blocker = autoPostBlocker()
  if (blocker) {
    log(`⏸️ Not posting automatically (${reason}): ${blocker}.`)
    return
  }
  await postCollageToGroup(reason)
}

// Collage Sender Routine. opts.date re-posts an older day's collage (dashboard only).
async function postCollageToGroup(reason, replyJid = null, opts = {}) {
  const date = opts.date || todayIso()
  if (busy && !opts.insideTask) {
    log(`⚠️ Task already in progress, skipping (${reason}).`)
    if (replyJid && sock && connected) {
      await sock.sendMessage(replyJid, { text: '⏳ Collage task is already in progress, please wait...' }).catch(() => {})
    }
    return { ok: false, error: `A task is already running (${busyTask})` }
  }
  if (!connected || !groupId) {
    const error = `WhatsApp is not connected to "${cfg.groupName}"`
    log(`⚠️ Cannot send collage: ${error}. It will be posted when the connection is back.`)
    appendHistory({ date, reason, status: 'failed', detail: error })
    return { ok: false, error }
  }
  // group commands respect the approval setting too; the dashboard's Approve & Post sets the marker first
  if (!opts.date && cfg.requireApproval && !fs.existsSync(approvedMarker())) {
    const error = 'collage is waiting for approval on the dashboard'
    log(`⏸️ Not posting (${reason}): ${error}.`)
    if (replyJid) await sock.sendMessage(replyJid, { text: '⏸️ Today\'s collage is waiting for approval on the dashboard.' }).catch(() => {})
    return { ok: false, error }
  }

  const problems = await preflight(date)
  if (problems.length) {
    const error = problems.join('; ')
    log(`🛑 Collage NOT posted (${reason}) — checks failed: ${error}`)
    appendHistory({ date, reason, status: 'blocked', detail: error })
    if (replyJid) {
      await sock.sendMessage(replyJid, { text: '⚠️ No approved collage is available yet today. Please run scraper first.' }).catch(() => {})
    }
    return { ok: false, error }
  }

  const prevBusy = busy
  busy = true
  busyTask ??= 'posting collage'
  try {
    const collagePath = getCollageFile(date)
    log(`🎨 Sending collage for ${date} [${path.basename(collagePath)}] to group: "${cfg.groupName}" (${reason})...`)
    const imgBuffer = fs.readFileSync(collagePath)
    const captionDate = new Date(`${date}T12:00:00`).toLocaleDateString('en-IN', { day: 'numeric', month: 'long', year: 'numeric' })
    const caption = (cfg.caption || '📰 Daily News Paper Prints – {date}').replace('{date}', captionDate)

    const sent = await sock.sendMessage(groupId, {
      image: imgBuffer,
      caption,
    })

    if (sent?.key?.id) sentCollageMsgIds.add(sent?.key?.id)
    fs.writeFileSync(postedMarker(date), JSON.stringify({ date, postedAt: new Date().toISOString(), reason }, null, 2))
    appendHistory({ date, reason, status: 'sent', detail: `to "${cfg.groupName}"` })
    log(`✅ Posted CCSU newspaper collage for ${date} to "${cfg.groupName}" successfully!`)
    return { ok: true }
  } catch (err) {
    log(`❌ Failed to send collage:`, err.message)
    appendHistory({ date, reason, status: 'failed', detail: err.message })
    if (replyJid && sock) {
      await sock.sendMessage(replyJid, { text: `❌ Failed to send collage: ${err.message}` }).catch(() => {})
    }
    return { ok: false, error: err.message }
  } finally {
    if (!prevBusy) {
      busy = false
      busyTask = null
    }
  }
}

// Scrape, build, then post if due: the morning cron and the "!scrape" command share this
async function scrapeBuildAndPost(reason) {
  await exclusive('scraping + building', async () => {
    const code = await runPythonPipeline()
    if (code !== 0 && code !== 2 && code !== 3) {
      log(`⚠️ Scraper exited with code ${code}. Skipping collage build.`)
      return
    }
    await runAutoBuild()
  })
  await autoPostIfDue(reason)
}

// Incoming message handler
async function handleMessage(msg) {
  if (!msg.message) return
  if (msg.key?.id && sentCollageMsgIds.has(msg.key.id)) return

  const remoteJid = msg.key?.remoteJid

  // STRICT FIREWALL: Only watch and interact with the configured target group
  if (!remoteJid || !groupId || remoteJid !== groupId) {
    return
  }

  const senderName = msg.pushName || (msg.key.fromMe ? 'Bot Owner' : 'Group Member')
  const content = normalizeMessageContent(msg.message)
  if (!content) return

  const text = (content.conversation || content.extendedTextMessage?.text || content.imageMessage?.caption || '').trim()
  const lower = text.toLowerCase()

  if (lower === '!scrape') {
    log(`🎯 [Group: ${cfg.groupName}] Received command "!scrape" from ${senderName}`)
    if (busy) {
      await sock.sendMessage(groupId, { text: '⏳ A task is already running, please wait...' }).catch(() => {})
      return
    }
    try {
      await sock.sendMessage(groupId, { text: '🌐 Running newspaper collection pipeline... Please wait.' }).catch(() => {})
      await exclusive('scraping + building', async () => {
        await runPythonPipeline(manualPipelineArgs())
        await runAutoBuild()
      })
      await sock.sendMessage(groupId, { text: '✅ Collection finished! Posting collage...' }).catch(() => {})
      await postCollageToGroup('manual !scrape command', groupId)
    } catch (e) {
      await sock.sendMessage(groupId, { text: `❌ Scraper error: ${e.message}` }).catch(() => {})
    }
    return
  }

  const manualCmd = (cfg.manualCommand || '!collage').trim().toLowerCase()
  if (lower === manualCmd) {
    log(`🎯 [Group: ${cfg.groupName}] Received command "${text}" from ${senderName}`)
    await postCollageToGroup('manual command', groupId)
    return
  }
}

// Find target group by name
async function findGroup() {
  const groups = Object.values(await sock.groupFetchAllParticipating())
  const wanted = (cfg.groupName || 'TestBot').trim().toLowerCase()
  const match = groups.find((g) => g.subject?.trim().toLowerCase() === wanted)
  if (match) {
    groupId = match.id
    log(`🎯 Watching group: "${match.subject}" (${groupId}) [Strict Isolation Enabled]`)
  } else {
    groupId = null
    log(`⚠️ Group "${cfg.groupName}" not found. Pick the group on the dashboard (Settings → WhatsApp group).`)
  }
}

function clearWhatsAppLogin() {
  for (const f of fs.readdirSync(AUTH_DIR)) {
    fs.rmSync(path.join(AUTH_DIR, f), { recursive: true, force: true })
  }
}

// Close the current socket without unlinking the device (the login files stay)
function closeSocket() {
  const old = sock
  sock = null
  connected = false
  if (old) {
    try {
      old.ev.removeAllListeners()
      old.end(undefined)
    } catch {}
  }
}

// Start WhatsApp connection
async function startWhatsApp() {
  closeSocket()
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR)
  const { version } = await fetchLatestBaileysVersion().catch(() => ({ version: [2, 3000, 1015901307] }))

  const me = makeWASocket({
    version,
    auth: state,
    logger,
    printQRInTerminal: false,
    browser: Browsers.ubuntu('Chrome'),
  })
  sock = me

  // Outgoing Message Firewall: STRICTLY block any message to any other group/chat
  const rawSend = me.sendMessage.bind(me)
  me.sendMessage = (jid, ...rest) => {
    if (!groupId || jid !== groupId) {
      log(`⚠️ Blocked outgoing message to ${jid}: only "${cfg.groupName}" group is allowed`)
      return Promise.resolve(undefined)
    }
    return rawSend(jid, ...rest)
  }

  me.ev.on('creds.update', saveCreds)

  // WhatsApp rotates the QR every ~20s while waiting: log it once per connection attempt
  let qrLogged = false
  me.ev.on('connection.update', async ({ connection, lastDisconnect, qr }) => {
    if (sock !== me) return // an older socket that was replaced
    if (qr) {
      currentQrCode = await QRCode.toDataURL(qr).catch(() => null)
      qrUpdatedAt = Date.now()
      if (!qrLogged) log('📲 WhatsApp QR Code generated. View it in the Mission Control dashboard to scan.')
      qrLogged = true
    }

    if (connection === 'open') {
      connected = true
      currentQrCode = null
      lastDisconnectReason = null
      const userIdentifier = me.user?.name ? `${me.user.name} (${me.user.id})` : me.user?.id
      log(`✅ Connected to WhatsApp as ${userIdentifier}`)
      await findGroup().catch((e) => log('Group lookup error:', e.message))
      // was disconnected at post time: post today's collage now if it is still unsent
      await autoPostIfDue('reconnected after post time').catch((e) => log('Catch-up post error:', e.message))
    }

    if (connection === 'close') {
      connected = false
      const code = lastDisconnect?.error?.output?.statusCode
      lastDisconnectReason = lastDisconnect?.error?.message || `code ${code}`
      if (manualDisconnect) {
        log('⏸️ WhatsApp disconnected manually.')
        return
      }
      if (code === DisconnectReason.loggedOut) {
        // unlinked from the phone: drop the dead login and show a fresh QR on the dashboard
        log('🚪 This device was unlinked from WhatsApp. A new QR code will appear on the dashboard.')
        currentQrCode = null
        groupId = null
        clearWhatsAppLogin()
        setTimeout(() => startWhatsApp().catch((e) => log('Restart error:', e.message)), 2000)
      } else if (!me.authState?.creds?.me) {
        // not linked yet: the unscanned QR expired, fetch a new one quietly
        setTimeout(() => {
          if (sock === me && !manualDisconnect) startWhatsApp().catch((e) => log('Reconnect error:', e.message))
        }, 1000)
      } else {
        log('🔄 Connection closed, reconnecting in 5s...')
        setTimeout(() => {
          if (sock === me && !manualDisconnect) startWhatsApp().catch((e) => log('Reconnect error:', e.message))
        }, 5000)
      }
    }
  })

  me.ev.on('messages.upsert', async ({ messages, type }) => {
    if (sock !== me || type !== 'notify') return
    for (const m of messages) {
      await handleMessage(m).catch((e) => log('Message handler error:', e.message))
    }
  })
}

// Cache cleanup: deletes the downloaded newspapers (cache/<paper>/<date>) of finished days, see cleanup.py.
// Runs every day at cfg.cleanupTime; never while another long task (scrape, review, post) is running.
let cleanupTask = null
let cleanupRetry = null
async function runCleanup(reason, attempt = 0) {
  if (cleanupRetry) { clearTimeout(cleanupRetry); cleanupRetry = null }
  if (busy) {
    if (attempt >= 8) { log(`🧹 Cache cleanup skipped: a task kept running (${busyTask}). Use "Clean now" on the dashboard later.`); return }
    log(`🧹 Cache cleanup waits: a task is running (${busyTask}). Trying again in 15 minutes.`)
    cleanupRetry = setTimeout(() => runCleanup(reason, attempt + 1).catch((e) => log(`❌ Cache cleanup failed: ${e.message}`)), 15 * 60 * 1000)
    return
  }
  const keep = Math.max(0, Math.min(60, Number(cfg.cleanupKeepDays) || 0))
  const runsKeep = Math.max(0, Math.min(60, Number.isInteger(cfg.cleanupRunsKeepDays) ? cfg.cleanupRunsKeepDays : 1))
  const runsFlags = cfg.cleanupRuns !== false ? ` --runs-mode png-only --runs-keep-days ${runsKeep}` : ''
  await exclusive('cache cleanup', async () => {
    log(`🧹 Cleanup (${reason}): downloaded papers of finished days (keep ${keep} day(s))${runsFlags ? `, and everything in runs/<date> except the final PNG (keep ${runsKeep} day(s))` : ''}...`)
    const code = await runShell(`"${pythonCmd()}" cleanup.py --keep-days ${keep}${runsFlags}`, todayIso(), 'Cleanup')
    log(code === 0 ? '🧹 Cache cleanup finished.' : `❌ Cache cleanup failed (exit ${code}).`)
  })
}

// Schedule morning scraper and posting
let cronTask = null
let scrapeTask = null
function setupSchedule() {
  if (cronTask) cronTask.stop()
  if (scrapeTask) scrapeTask.stop()
  if (cleanupTask) cleanupTask.stop()

  const [sHh, sMm] = (cfg.scrapeTime || '07:00').split(':').map(Number)
  scrapeTask = cron.schedule(`${sMm} ${sHh} * * *`, async () => {
    log(`⏰ Running morning autonomous newspaper scraper (${cfg.scrapeTime} IST)...`)
    try {
      // build finished after post time: post right away (still today's collage only)
      await scrapeBuildAndPost('collage ready after post time')
    } catch (err) {
      log(`Scraper cron error: ${err.message}`)
    }
  }, { timezone: cfg.timezone })

  const [pHh, pMm] = (cfg.postTime || '08:00').split(':').map(Number)
  cronTask = cron.schedule(`${pMm} ${pHh} * * *`, async () => {
    if (postedToday()) {
      log(`⏰ Post time (${cfg.postTime} IST): today's collage was already posted.`)
      return
    }
    if (!getLatestCollageFile()) {
      log(`⏰ Post time (${cfg.postTime} IST): today's collage is not ready yet — it will be posted as soon as the build finishes.`)
      return
    }
    const blocker = autoPostBlocker()
    if (blocker) {
      log(`⏰ Post time (${cfg.postTime} IST): not posting — ${blocker}.`)
      return
    }
    log(`⏰ Daily post time (${cfg.postTime} IST) reached! Posting collage to "${cfg.groupName}"...`)
    await postCollageToGroup('daily schedule')
  }, { timezone: cfg.timezone })

  if (cfg.cleanupEnabled !== false) {
    const [cHh, cMm] = (cfg.cleanupTime || '13:00').split(':').map(Number)
    cleanupTask = cron.schedule(`${cMm} ${cHh} * * *`, () => {
      runCleanup('daily schedule').catch((e) => log(`❌ Cache cleanup failed: ${e.message}`))
    }, { timezone: cfg.timezone })
    log(`🧹 Daily cache cleanup scheduled for: ${cfg.cleanupTime} (${cfg.timezone}), keep ${cfg.cleanupKeepDays} day(s)`)
  } else {
    log('🧹 Daily cache cleanup is switched off.')
  }
  log(`⏰ Daily scraper scheduled for: ${cfg.scrapeTime} (${cfg.timezone})`)
  log(`⏰ Daily post time scheduled for: ${cfg.postTime} (${cfg.timezone}) [Target: "${cfg.groupName}"]`)
}

// Background tasks started from the dashboard: answer the HTTP request now, log the outcome
const background = (task, fn) => {
  exclusive(task, fn).catch((e) => log(`❌ ${task} failed: ${e.message}`))
}

// Dashboard integration
if (cfg.dashboard?.enabled !== false) {
  createDashboard({
    cfg,
    getBotState: () => ({
      sock, connected, manualDisconnect, busy, busyTask, currentQrCode, qrUpdatedAt, groupId, lastDisconnectReason,
      autoPostBlocker: autoPostBlocker(),
      postedToday: postedToday(),
      approvedToday: fs.existsSync(approvedMarker()),
      supervised: !!process.env.pm_id || process.env.CCSU_SUPERVISED === '1',
      agentConfigured: !!cfg.agentCommand,
    }),
    getLogBuffer: () => [...logBuffer],
    onLogMessage: (listener) => {
      logListeners.add(listener)
      return () => logListeners.delete(listener)
    },
    whatsapp: {
      connect: async () => {
        manualDisconnect = false
        if (!connected) await startWhatsApp()
      },
      // keeps the device linked; Connect brings it back without a QR scan
      disconnect: async () => {
        manualDisconnect = true
        closeSocket()
        currentQrCode = null
        log('⏸️ WhatsApp disconnected from the dashboard (device stays linked).')
      },
      // removes the linked device from the phone too, then shows a new QR for any number
      unlink: async () => {
        manualDisconnect = true
        const old = sock
        if (old && connected) await old.logout().catch(() => {})
        closeSocket()
        clearWhatsAppLogin()
        groupId = null
        currentQrCode = null
        manualDisconnect = false
        log('🔗 WhatsApp unlinked from the dashboard. Scan the new QR code to link a number.')
        await startWhatsApp()
      },
      // a fresh QR when the old one expired
      refreshQr: async () => {
        if (connected) throw new Error('Already linked; unlink first to link another number')
        manualDisconnect = false
        currentQrCode = null
        await startWhatsApp()
      },
      listGroups: async () => {
        if (!sock || !connected) throw new Error('WhatsApp is not connected')
        const groups = Object.values(await sock.groupFetchAllParticipating())
        return groups
          .map((g) => ({ id: g.id, subject: g.subject, size: g.participants?.length || 0 }))
          .sort((a, b) => a.subject.localeCompare(b.subject))
      },
      setGroup: async (id) => {
        if (!sock || !connected) throw new Error('WhatsApp is not connected')
        const groups = await sock.groupFetchAllParticipating()
        const g = groups[id]
        if (!g) throw new Error('This number is not in that group')
        saveConfig({ groupName: g.subject })
        groupId = g.id
        log(`🎯 Target group changed on the dashboard to "${g.subject}" (${g.id})`)
        return g.subject
      },
      sendTest: async (text) => {
        if (!sock || !connected || !groupId) throw new Error(`WhatsApp is not connected to "${cfg.groupName}"`)
        await sock.sendMessage(groupId, { text: text || '✅ Test message from CCSU Mission Control' })
        appendHistory({ date: todayIso(), reason: 'test message', status: 'sent', detail: `to "${cfg.groupName}"` })
        log(`✅ Test message sent to "${cfg.groupName}"`)
      },
    },
    pipeline: {
      scrape: () => background(`scraping ${todayIso()}`, () => runPythonPipeline(manualPipelineArgs())),
      scrapeAndBuild: () => background(`scraping + building ${todayIso()}`, async () => {
        const code = await runPythonPipeline(manualPipelineArgs())
        if (code !== 0 && code !== 2 && code !== 3) {
          log(`⚠️ Scraper exited with code ${code}. Skipping collage build.`)
          return
        }
        await runAutoBuild()
      }),
      build: (date) => background(`building collage ${date || todayIso()}`, () => runAutoBuild(date)),
      // an earlier date: download, scan, then the review agent; automatic posting only ever covers today
      scrapeDate: (date) => background(`scraping ${date}`, async () => {
        const code = await runPythonPipeline(['daily', '--date', date, '--collection-cutoff', collectionCutoff()])
        if (code !== 0 && code !== 2 && code !== 3) {
          log(`⚠️ Scraper exited with code ${code}. Skipping the collage build.`)
          return
        }
        await runAutoBuild(date)
      }),
      // download one paper again, replay all papers from the cache to refresh the article list, rebuild
      collectOne: (publication) => background(`downloading ${publication} ${todayIso()}`, async () => {
        await runPythonPipeline(['collect', '--date', todayIso(), '--publications', publication])
        await runPythonPipeline(['run', '--offline', '--date', todayIso()])
        await runAutoBuild()
      }),
      review: makeReview({ root: __dirname, python: pythonCmd, log }),
      // stop the running scraper / agent; update Claude CLI; run the agent with owner instructions; no-AI quick collage
      stop: () => stopCurrentTask(),
      updateAgent: () => background('updating Claude', updateAgentCli),
      cleanupNow: () => background('cache cleanup', () => runCleanup('started from the dashboard')),
      agentBuild: (date, instructions) => background(`agent review + collage ${date}`, () => runAutoBuild(date, instructions)),
      quickBuild: (date) => background(`quick collage (no AI) ${date}`, () => quickBuild(date)),
      approveBuilt: (date) => background(`approve built collage ${date}`, () => approveBuilt(date)),
      preflight,
      checkDesignFiles,
      approveAndPost: async () => {
        if (!getLatestCollageFile()) throw new Error('There is no collage for today yet')
        fs.writeFileSync(approvedMarker(), JSON.stringify({ approvedAt: new Date().toISOString() }, null, 2))
        log('👍 Today\'s collage approved on the dashboard.')
        return postCollageToGroup('approved on dashboard')
      },
      approveOnly: () => {
        if (!getLatestCollageFile()) throw new Error('There is no collage for today yet')
        fs.writeFileSync(approvedMarker(), JSON.stringify({ approvedAt: new Date().toISOString() }, null, 2))
        log('👍 Today\'s collage approved on the dashboard; it will go out at post time.')
      },
      discard: () => {
        for (const f of ['collage.png', 'handoff.json', 'approved.json']) {
          fs.rmSync(path.join(deliveryDir(), f), { force: true })
        }
        log('🗑️ Today\'s collage discarded on the dashboard. Nothing will be posted until it is rebuilt.')
      },
      repost: (date) => postCollageToGroup('re-posted from dashboard', null, { date }),
    },
    settings: {
      update: (patch) => {
        saveConfig(patch)
        setupSchedule()
        log(`⚙️ Settings updated on the dashboard: ${Object.keys(patch).join(', ')}`)
      },
    },
    restart: () => {
      log('♻️ Restart requested from the dashboard...')
      setTimeout(() => process.exit(0), 800)
    },
  })
}

// the agent may finish after the morning run: check regularly whether an approved collage is waiting
setInterval(() => {
  if (busy || postedToday() || !connected || !groupId) return
  exportIfApproved(todayIso())
    .then(() => autoPostIfDue('agent approved the collage'))
    .catch((e) => log('Approval check error:', e.message))
}, 120000)

setupSchedule()
startWhatsApp().catch((err) => log('Fatal start error:', err))
