// dashboard.js
// Real-Time Web Dashboard for CCSU Collage Bot & Pipeline Mission Control
import express from 'express'
import path from 'node:path'
import fs from 'node:fs'
import os from 'node:os'
import crypto from 'node:crypto'
import { execFile, spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { registerEditor } from './editor-api.js'
import { registerAgentTest } from './agent-test.js'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)

const AUTH_DIR = path.join(__dirname, '.auth')
const RUNS_DIR = path.join(__dirname, 'runs')
const PUBLIC_DIR = path.join(__dirname, 'public')
const COLLAGE_CFG = path.join(__dirname, 'collage-config.json')
const PUBLISHERS = {
  amarujala: { name: 'Amar Ujala', domain: '.amarujala.com', login: true },
  hindustan: { name: 'Hindustan', domain: '.livehindustan.com', login: true },
  jagran: { name: 'Dainik Jagran', domain: '.jagran.com', login: true },
  inext: { name: 'iNext', domain: '.inextlive.com', login: true },
  janwani: { name: 'Janwani', login: false },
  dharanews: { name: 'Dhara News', login: false },
}
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
// Express refuses (404 "Not Found") any absolute path with a hidden folder in it, so a server that
// keeps the app under e.g. /home/user/.apps/ showed no login page. Every path sent below is built
// by this file and already checked, so hidden folders in the install path are allowed.
const SEND = { dotfiles: 'allow' }
const HHMM_RE = /^([01]\d|2[0-3]):[0-5]\d$/

const readJson = (file, fallback = null) => {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch {
    return fallback
  }
}

// a path inside base only; null for anything that escapes it (../, absolute paths)
function safeJoin(base, rel) {
  const full = path.resolve(base, rel)
  return full === base || full.startsWith(base + path.sep) ? full : null
}

function formatPhone(jid) {
  if (!jid) return null
  const num = jid.split('@')[0].split(':')[0]
  if (num.length === 12 && num.startsWith('91')) return `+91 ${num.slice(2, 7)} ${num.slice(7)}`
  return `+${num}`
}

// Saved newspaper login: age and cookie expiry, read from the Playwright storage state
function sessionInfo(key) {
  const file = path.join(AUTH_DIR, `${key}.json`)
  if (!fs.existsSync(file)) return { exists: false }
  const stat = fs.statSync(file)
  const state = readJson(file, {})
  const now = Date.now() / 1000
  const cookies = Array.isArray(state?.cookies) ? state.cookies : []
  const timed = cookies.filter((c) => typeof c.expires === 'number' && c.expires > 0)
  const expired = timed.filter((c) => c.expires < now)
  const live = timed.filter((c) => c.expires >= now).map((c) => c.expires)
  return {
    exists: true,
    savedAt: stat.mtimeMs,
    ageDays: Math.floor((Date.now() - stat.mtimeMs) / 86400000),
    cookies: cookies.length,
    expiredCookies: expired.length,
    nextExpiry: live.length ? Math.min(...live) * 1000 : null,
    allExpired: timed.length > 0 && live.length === 0,
  }
}

// Template + logo files the collage uses, as named in collage-config.json
function designFiles() {
  const cc = readJson(COLLAGE_CFG, {})
  const files = [{ key: 'template', label: 'Collage template', rel: cc.template }]
  for (const [pub, rel] of Object.entries(cc.logos || {})) {
    files.push({ key: `logo-${pub}`, label: `${PUBLISHERS[pub]?.name || pub} logo`, rel })
  }
  return files.map((f) => {
    const full = f.rel ? safeJoin(__dirname, f.rel) : null
    const exists = !!full && fs.existsSync(full)
    return { ...f, full, exists, size: exists ? fs.statSync(full).size : 0, mtime: exists ? fs.statSync(full).mtimeMs : null }
  })
}

function listRunDates() {
  if (!fs.existsSync(RUNS_DIR)) return []
  return fs.readdirSync(RUNS_DIR).filter((d) => DATE_RE.test(d)).sort().reverse()
}

// Everything known about one day's run: per-paper collection, every candidate and its decision
function runReport(date) {
  const dir = path.join(RUNS_DIR, date)
  if (!fs.existsSync(dir)) return { date, exists: false }
  const status = readJson(path.join(dir, 'daily-status.json'), {})
  const manifest = readJson(path.join(dir, 'manifest.json'), {})
  const decisions = readJson(path.join(dir, 'decisions.json'), {})
  const overrides = readJson(path.join(dir, 'manual-overrides.json'), {})
  const collage = readJson(path.join(dir, 'collage', 'manifest.json'), {})
  const handoff = readJson(path.join(dir, 'delivery', 'handoff.json'), null)
  const inCollage = new Set((collage.selected || []).map((s) => s.id))
  const omitted = new Set((collage.omitted || []).map((s) => (typeof s === 'string' ? s : s.id)))

  const papers = {}
  for (const key of Object.keys(PUBLISHERS)) papers[key] = { name: PUBLISHERS[key].name, status: 'not run', attempts: 0, candidates: 0, accepted: 0 }
  for (const a of status.attempts || []) {
    const p = papers[a.publication]
    if (!p) continue
    Object.assign(p, { status: a.status, pages: a.pages, error: a.error, failureKind: a.failure_kind, finishedAt: a.finished_at, attempts: a.attempt })
  }
  // each paper's collection.json is newest (a dashboard retry rewrites it without touching daily-status)
  for (const key of Object.keys(papers)) {
    const rec = readJson(path.join(dir, key, 'collection.json'))
    if (!rec?.status) continue
    Object.assign(papers[key], { status: rec.status, pages: (rec.pages || []).length, error: rec.error || (rec.status === 'collected' ? null : papers[key].error) })
  }
  const candidates = (manifest.candidates || []).map((c) => {
    const d = decisions[c.id] || {}
    const item = {
      id: c.id,
      publication: c.publication,
      page: c.page,
      headline: c.headline || '',
      image: c.image_file,
      decision: d.decision || 'pending',
      note: (d.note || '').replace(/^Auto text review: /, ''),
      override: overrides[c.id] || null,
      inCollage: inCollage.has(c.id),
      omitted: omitted.has(c.id),
    }
    if (papers[c.publication]) {
      papers[c.publication].candidates++
      if (item.decision === 'accept') papers[c.publication].accepted++
    }
    return item
  })
  return {
    date,
    exists: true,
    stage: status.stage || null,
    updatedAt: status.updated_at || null,
    papers,
    candidates,
    reviewList: readJson(path.join(dir, 'agent', 'review-list.json'), null),
    failedPages: Array.isArray(manifest.failed_pages) ? manifest.failed_pages : [],
    collage: {
      built: fs.existsSync(path.join(dir, 'delivery', 'collage.png')),
      articleCount: handoff?.article_count ?? null,
      inCollage: inCollage.size,
      omitted: omitted.size,
      layoutValid: collage.layout?.valid ?? null,
      minBodyTextPx: collage.layout?.min_body_text_pixels ?? null,
    },
  }
}

export function createDashboard({ cfg, getBotState, getLogBuffer, onLogMessage, whatsapp, pipeline, settings, restart }) {
  const app = express()
  const port = process.env.PORT || cfg.dashboard?.port || 3000

  app.use(express.json({ limit: '25mb' }))

  // Login: bot-config.json dashboard.user / dashboard.password, or DASHBOARD_USER / DASHBOARD_PASS (env wins)
  const ADMIN_USER = process.env.DASHBOARD_USER || cfg.dashboard?.user || 'admin'
  const ADMIN_PASS = process.env.DASHBOARD_PASS || cfg.dashboard?.password || 'admin123'
  const DEFAULT_PASSWORD = ADMIN_PASS === 'admin123'
  // derived from the password when AUTH_SECRET is not set, so changing the password logs everyone out
  const AUTH_SECRET = process.env.AUTH_SECRET || crypto.createHash('sha256').update(`ccsu-mission-control:${ADMIN_USER}:${ADMIN_PASS}`).digest('hex')

  function createToken(username) {
    const data = `${username}:${Date.now()}`
    const signature = crypto.createHmac('sha256', AUTH_SECRET).update(data).digest('hex')
    return Buffer.from(`${data}:${signature}`).toString('base64url')
  }

  function verifyToken(token) {
    if (!token) return false
    try {
      const [username, ts, signature] = Buffer.from(token, 'base64url').toString('utf8').split(':')
      if (username !== ADMIN_USER || !signature) return false
      const expectedSig = crypto.createHmac('sha256', AUTH_SECRET).update(`${username}:${ts}`).digest('hex')
      if (signature.length !== expectedSig.length || !crypto.timingSafeEqual(Buffer.from(signature), Buffer.from(expectedSig))) return false
      const age = Date.now() - parseInt(ts, 10)
      return !isNaN(age) && age >= 0 && age <= 30 * 24 * 60 * 60 * 1000
    } catch {
      return false
    }
  }

  function parseCookies(req) {
    const list = {}
    for (const cookie of (req.headers.cookie || '').split(';')) {
      const i = cookie.indexOf('=')
      if (i > 0) list[cookie.slice(0, i).trim()] = cookie.slice(i + 1).trim()
    }
    return list
  }

  app.post('/api/login', (req, res) => {
    const { username, password } = req.body || {}
    if (username === ADMIN_USER && password === ADMIN_PASS) {
      res.setHeader('Set-Cookie', `mission_auth=${createToken(username)}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${30 * 24 * 3600}`)
      return res.json({ success: true, message: 'Authenticated successfully' })
    }
    return res.status(401).json({ success: false, error: 'Invalid username or password' })
  })

  app.get('/logout', (req, res) => {
    res.setHeader('Set-Cookie', 'mission_auth=; Path=/; HttpOnly; Max-Age=0')
    res.redirect('/login')
  })

  app.get('/login', (req, res) => {
    if (verifyToken(parseCookies(req).mission_auth)) return res.redirect('/')
    res.sendFile(path.join(PUBLIC_DIR, 'login.html'), SEND)
  })

  // Global Authentication Guard
  app.use((req, res, next) => {
    if (req.path === '/login' || req.path === '/api/login' || req.path === '/favicon.ico') return next()
    const token = parseCookies(req).mission_auth || req.headers.authorization?.replace(/^Bearer\s+/i, '')
    if (verifyToken(token)) return next()
    if (req.path.startsWith('/api/')) return res.status(401).json({ error: 'Unauthorized. Please log in first.' })
    return res.redirect('/login')
  })

  app.use(express.static(PUBLIC_DIR, { index: false }))
  app.get(['/', '/index.html'], (req, res) => res.sendFile(path.join(PUBLIC_DIR, 'index.html'), SEND))

  // Collage layout editor (added next to the dashboard; the pipeline is not involved)
  app.use('/vendor/fabric', express.static(path.join(__dirname, 'node_modules', 'fabric', 'dist'), { index: false, dotfiles: 'allow' }))
  app.get('/editor', (req, res) => res.sendFile(path.join(PUBLIC_DIR, 'editor.html'), SEND))

  const today = () => new Date().toLocaleDateString('en-CA', { timeZone: cfg.timezone || 'Asia/Kolkata' })
  // wraps a handler: errors become {success:false,error} instead of a crash
  const handle = (fn) => async (req, res) => {
    try {
      const out = await fn(req, res)
      if (!res.headersSent) res.json({ success: true, ...(out || {}) })
    } catch (e) {
      if (!res.headersSent) res.status(e.status || 500).json({ success: false, error: e.message })
    }
  }
  const fail = (status, message) => Object.assign(new Error(message), { status })
  const requireIdle = () => {
    const s = getBotState()
    if (s.busy) throw fail(409, `A task is already running (${s.busyTask}). Please wait.`)
  }

  // ---------- archive: high-quality cut-outs of accepted stories + the full newspaper pages (runs/<date>/delivery/archive) ----------
  app.get('/archive', (req, res) => res.sendFile(path.join(PUBLIC_DIR, 'archive.html'), SEND))
  const archiveDir = (date) => path.join(RUNS_DIR, date, 'delivery', 'archive')
  const pyBin = () => {
    for (const dir of ['.venv', '.venv-layout']) {
      const v = process.platform === 'win32' ? path.join(__dirname, dir, 'Scripts', 'python.exe') : path.join(__dirname, dir, 'bin', 'python')
      if (fs.existsSync(v)) return v
    }
    return process.platform === 'win32' ? 'python' : 'python3'
  }
  const pyEnv = () => ({ ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8', PYTHONPATH: [__dirname, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter) })
  const needDate = (d) => { if (!DATE_RE.test(String(d || ''))) throw fail(400, 'Bad date'); return String(d) }
  app.get('/api/archive', handle(() => {
    const days = []
    try {
      for (const d of fs.readdirSync(RUNS_DIR).filter((x) => DATE_RE.test(x)).sort().reverse()) {
        const idx = readJson(path.join(archiveDir(d), 'index.json'), null)
        if (idx) days.push({ date: d, stories: idx.stories?.length || 0, pages: idx.pages?.length || 0, builtAt: idx.built_at || '' })
      }
    } catch { /* no runs yet */ }
    const runDates = listRunDates()
    return { days, runDates }
  }))
  app.get('/api/archive/:date', handle((req) => {
    const date = needDate(req.params.date)
    const idx = readJson(path.join(archiveDir(date), 'index.json'), null)
    if (!idx) throw fail(404, `No archive for ${date} yet`)
    return { archive: idx }
  }))
  app.post('/api/archive/:date/build', handle(async (req) => {
    const date = needDate(req.params.date)
    const out = await new Promise((resolve, reject) => {
      execFile(pyBin(), ['archive_day.py', '--date', date], { cwd: __dirname, env: pyEnv(), timeout: 300000, windowsHide: true, maxBuffer: 4e6 }, (err, so, se) => {
        if (err) reject(fail(500, (String(se || err.message).trim().split('\n').pop() || 'archive build failed').slice(0, 300)))
        else resolve(String(so).trim().split('\n').pop())
      })
    })
    return { message: out }
  }))
  // one file: kind = cutouts | pages, ?dl=1 forces a download
  app.get('/api/archive/:date/file/:kind/:name', (req, res) => {
    try {
      const date = needDate(req.params.date)
      const kind = req.params.kind
      if (!['cutouts', 'pages'].includes(kind)) throw fail(400, 'Bad kind')
      const name = path.basename(String(req.params.name))
      const file = path.join(archiveDir(date), kind, name)
      if (!fs.existsSync(file)) throw fail(404, 'File not found')
      if (req.query.dl) return res.download(file, name)
      return res.sendFile(file)
    } catch (e) { return res.status(e.status || 500).json({ success: false, error: e.message }) }
  })
  // zip streamed on the fly (nothing extra is stored): kind = cutouts | pages | all
  app.get('/api/archive/:date/zip/:kind', (req, res) => {
    try {
      const date = needDate(req.params.date)
      const kind = req.params.kind
      if (!['cutouts', 'pages', 'all'].includes(kind)) throw fail(400, 'Bad kind')
      if (!fs.existsSync(path.join(archiveDir(date), 'index.json'))) throw fail(404, `No archive for ${date} yet`)
      res.setHeader('Content-Type', 'application/zip')
      res.setHeader('Content-Disposition', `attachment; filename="ccsu-${date}-${kind}.zip"`)
      const child = spawn(pyBin(), ['archive_day.py', '--zip', date, kind], { cwd: __dirname, env: pyEnv(), windowsHide: true })
      child.stdout.pipe(res)
      child.on('error', () => res.end())
      res.on('close', () => child.kill())
    } catch (e) { res.status(e.status || 500).json({ success: false, error: e.message }) }
  })

  // ---------- status ----------
  app.get('/api/status', handle(() => {
    const s = getBotState()
    const user = s.sock?.user
    const date = today()
    return {
      connected: !!s.connected,
      manualDisconnect: !!s.manualDisconnect,
      lastDisconnectReason: s.lastDisconnectReason,
      busy: !!s.busy,
      busyTask: s.busyTask,
      qrCode: s.currentQrCode || null,
      qrUpdatedAt: s.qrUpdatedAt,
      user: user ? { jid: user.id, phone: formatPhone(user.id), name: user.name || 'WhatsApp User' } : null,
      group: { name: cfg.groupName, id: s.groupId || null, found: !!s.groupId },
      settings: {
        scrapeTime: cfg.scrapeTime || '07:00',
        postTime: cfg.postTime || '08:00',
        cleanupEnabled: cfg.cleanupEnabled !== false,
        cleanupTime: cfg.cleanupTime || '13:00',
        cleanupKeepDays: Number.isInteger(cfg.cleanupKeepDays) ? cfg.cleanupKeepDays : 0,
        cleanupRuns: cfg.cleanupRuns !== false,
        cleanupRunsKeepDays: Number.isInteger(cfg.cleanupRunsKeepDays) ? cfg.cleanupRunsKeepDays : 1,
        lastCleanup: (() => { const h = readJson(path.join(RUNS_DIR, 'cleanup-history.json'), []); return Array.isArray(h) && h.length ? h[h.length - 1] : null })(),
        timezone: cfg.timezone || 'Asia/Kolkata',
        manualCommand: cfg.manualCommand || '!collage',
        caption: cfg.caption || '',
        autoPost: cfg.autoPost !== false,
        requireApproval: !!cfg.requireApproval,
        pausedToday: cfg.pauseDate === date,
      },
      today: {
        date,
        collageReady: fs.existsSync(path.join(RUNS_DIR, date, 'delivery', 'collage.png')),
        previewReady: fs.existsSync(path.join(RUNS_DIR, date, 'collage', 'collage-preview.png')),
        approved: !!s.approvedToday,
        posted: !!s.postedToday,
        postedInfo: readJson(path.join(RUNS_DIR, date, 'delivery', 'posted.json')),
        autoPostBlocker: s.autoPostBlocker,
      },
      defaultPassword: DEFAULT_PASSWORD,
      supervised: !!s.supervised,
      serverTime: new Date().toLocaleTimeString('en-IN', { timeZone: cfg.timezone || 'Asia/Kolkata' }),
    }
  }))

  app.get('/api/health', handle(() => {
    let disk = null
    try {
      const st = fs.statfsSync(__dirname)
      disk = { free: st.bavail * st.bsize, total: st.blocks * st.bsize }
    } catch {}
    return {
      uptimeSec: Math.round(process.uptime()),
      hostUptimeSec: Math.round(os.uptime()),
      memory: { rss: process.memoryUsage().rss, free: os.freemem(), total: os.totalmem() },
      load: os.loadavg(),
      disk,
      runDays: listRunDates().length,
      node: process.version,
      platform: `${os.platform()} ${os.release()}`,
    }
  }))

  registerAgentTest(app, { handle, fail })
  registerEditor(app, { root: __dirname, runsDir: RUNS_DIR, dateRe: DATE_RE, handle, fail, requireIdle, log: console.log })

  // ---------- 1. design files ----------
  app.get('/api/design', handle(async () => {
    const problems = await pipeline.checkDesignFiles()
    const files = designFiles().map(({ full, ...f }) => ({
      ...f,
      problem: problems.find((p) => f.rel && p.startsWith(f.rel)) || (f.exists ? null : 'missing'),
    }))
    return { ok: problems.length === 0, problems, files }
  }))

  app.get('/api/design/file/:key', (req, res) => {
    const f = designFiles().find((x) => x.key === req.params.key)
    if (!f?.exists) return res.status(404).send('Not found')
    res.set('Cache-Control', 'no-store').sendFile(f.full, SEND)
  })

  // Upload a replacement template/logo (PNG). The old file is kept in assets/backup/.
  app.post('/api/design/upload', handle((req) => {
    const { key, data } = req.body || {}
    const f = designFiles().find((x) => x.key === key)
    if (!f?.full) throw fail(400, 'Unknown design file')
    const buf = Buffer.from(String(data || '').replace(/^data:[^,]*,/, ''), 'base64')
    if (buf.length < 100 || buf.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a') throw fail(400, 'Please upload a PNG image')
    fs.mkdirSync(path.dirname(f.full), { recursive: true })
    if (f.exists) {
      const backupDir = path.join(__dirname, 'assets', 'backup')
      fs.mkdirSync(backupDir, { recursive: true })
      fs.copyFileSync(f.full, path.join(backupDir, `${Date.now()}-${path.basename(f.full)}`))
    }
    fs.writeFileSync(f.full, buf)
    console.log(`[Dashboard] Replaced ${f.rel} (${buf.length} bytes)`)
    return { message: `${f.label} updated. Click "Rebuild collage" to use it.` }
  }))

  // ---------- 2. preview / approve / post ----------
  app.get('/api/preflight', handle(async (req) => {
    const date = DATE_RE.test(req.query.date || '') ? req.query.date : today()
    const problems = await pipeline.preflight(date)
    return { date, ok: problems.length === 0, problems }
  }))

  // a past date can be chosen on the Run tab; never a future one
  const pickDate = (req) => {
    const d = req.body?.date
    if (d === undefined || d === null || d === '') return today()
    // round-trip so 2026-02-30 is rejected instead of being read as 2 March
    const real = DATE_RE.test(d) && !Number.isNaN(Date.parse(d)) && new Date(`${d}T00:00:00Z`).toISOString().slice(0, 10) === d
    if (!real) throw fail(400, 'Invalid date')
    if (d > today()) throw fail(400, 'That date is in the future')
    return d
  }
  app.post('/api/action/build', handle((req) => {
    requireIdle()
    const date = pickDate(req)
    pipeline.build(date)
    return { message: `Rebuilding the ${date} collage… watch the live log.` }
  }))
  // download and scan the papers of an earlier date, then hand the candidates to the review agent
  app.post('/api/action/scrape-date', handle((req) => {
    requireIdle()
    const date = pickDate(req)
    pipeline.scrapeDate(date)
    return { message: `Downloading the papers for ${date}… watch the live log. Papers that are not online for that date show as failed.` }
  }))
  app.post('/api/action/scrape', handle(() => {
    requireIdle()
    pipeline.scrape()
    return { message: 'Scraper started. Watch the live log.' }
  }))
  app.post('/api/action/scrape-build', handle(() => {
    requireIdle()
    pipeline.scrapeAndBuild()
    return { message: 'Scraping and building started. Watch the live log.' }
  }))
  // ---------- agent (Claude) controls ----------
  // Stops the scraper or review agent that is running right now
  app.post('/api/action/stop', handle(() => {
    const n = pipeline.stop()
    return { message: `Stopping ${n} running process(es)… watch the live log.` }
  }))
  // Builds the collage from articles that are already accepted; no AI, no tokens
  app.post('/api/action/quick-build', handle((req) => {
    requireIdle()
    const date = pickDate(req)
    pipeline.quickBuild(date)
    return { message: `Quick collage for ${date} started (no AI). Watch the live log.` }
  }))
  // Starts the headless review agent for today, optionally with the owner's instructions
  app.post('/api/action/agent-build', handle((req) => {
    requireIdle()
    if (!getBotState().agentConfigured) throw fail(400, 'No agent is configured: set "agentCommand" in bot-config.json.')
    const instructions = typeof req.body?.instructions === 'string' ? req.body.instructions.slice(0, 4000) : ''
    const date = pickDate(req)
    pipeline.agentBuild(date, instructions)
    return { message: `Review agent started for ${date}. Watch the live log.` }
  }))
  // Deletes the downloaded papers of finished days now (same job as the daily cleanup)
  app.post('/api/action/cleanup-now', handle(() => {
    requireIdle()
    pipeline.cleanupNow()
    return { message: 'Cache cleanup started. Watch the live log.' }
  }))
  app.post('/api/action/agent-update', handle(() => {
    requireIdle()
    pipeline.updateAgent()
    return { message: 'Updating the Claude CLI… watch the live log.' }
  }))
  // Gemini key presence only (the value is never read out); free-limit usage comes from the quota ledger
  const geminiKeyPresent = () => {
    try { return fs.readFileSync(path.join(__dirname, '.env'), 'utf8').split(/\r?\n/).some((l) => /^GEMINI_API_KEY=\S{10,}/.test(l.trim())) } catch { return false }
  }
  const geminiUsage = () => {
    const out = {}
    const dir = path.join(__dirname, '.cache', 'ai-quota')
    try {
      for (const f of fs.readdirSync(dir)) {
        if (!/^gemini-.*\.json$/.test(f)) continue
        const ev = readJson(path.join(dir, f), {})?.events || []
        out[f.replace(/^gemini-|\.json$/g, '')] = ev.filter((e) => e.at > Date.now() / 1000 - 86400).length
      }
    } catch { /* no ledger yet */ }
    return out
  }
  // Model + effort for the review agent. Saved in agent-settings.json (read by bot.js at every run). Empty model = the Claude default (sonnet).
  const AGENT_SETTINGS = path.join(__dirname, 'agent-settings.json')
  const EFFORTS = ['low', 'medium', 'high']
  app.get('/api/agent-settings', handle(() => {
    const s = readJson(AGENT_SETTINGS, {}) || {}
    return { provider: s.provider === 'gemini' ? 'gemini' : 'claude', geminiFallback: s.geminiFallback !== false, model: typeof s.model === 'string' ? s.model : '', effort: EFFORTS.includes(s.effort) ? s.effort : 'medium', finalEffort: EFFORTS.includes(s.finalEffort) ? s.finalEffort : 'high', saved: fs.existsSync(AGENT_SETTINGS) }
  }))
  app.post('/api/agent-settings', handle((req) => {
    const model = String(req.body?.model ?? '').trim()
    if (model && !/^[A-Za-z0-9._:\/-]{1,60}$/.test(model)) throw fail(400, 'The model name may only contain letters, digits and . _ : / -')
    const effort = EFFORTS.includes(req.body?.effort) ? req.body.effort : 'medium'
    const finalEffort = EFFORTS.includes(req.body?.finalEffort) ? req.body.finalEffort : 'high'
    const provider = req.body?.provider === 'gemini' ? 'gemini' : 'claude'
    const geminiFallback = req.body?.geminiFallback !== false
    if (provider === 'gemini' && !geminiKeyPresent()) throw fail(400, 'GEMINI_API_KEY is not set in .env, so Gemini cannot be switched on')
    // switching Claude (back) on clears the "Claude ran out of tokens" memory so the next run tries Claude first
    if (provider === 'claude') fs.rmSync(path.join(__dirname, 'agent-state.json'), { force: true })
    fs.writeFileSync(AGENT_SETTINGS, JSON.stringify({ provider, geminiFallback, model, effort, finalEffort, savedAt: new Date().toISOString() }, null, 2))
    return { message: provider === 'gemini'
      ? `Saved: Gemini ON, Claude OFF (free limits kept). Effort ${effort}. Used from the next agent run.`
      : `Saved: Claude (${model || 'default model'}), effort ${effort}, final review ${finalEffort}${geminiFallback ? '; Gemini takes over if Claude runs out of tokens' : '; Gemini fallback is off'}. Used from the next agent run.` }
  }))
  // ---------- newspapers & editions, rules, prompts (all saved as small json/md files next to the app; the pipeline reads them at every run) ----------
  const PIPE_SETTINGS = path.join(__dirname, 'pipeline-settings.json')
  const RULES_FILE = path.join(__dirname, 'rules-settings.json')
  const serverSide = process.platform !== 'win32'
  const cfgName = (n) => (serverSide && fs.existsSync(path.join(__dirname, n.replace('.json', '.server.json'))) ? n.replace('.json', '.server.json') : n)
  const configuredPubs = () => {
    const c = readJson(path.join(__dirname, cfgName('config.json')), {}) || {}
    return Array.isArray(c.publications) ? c.publications.map(String) : []
  }
  const EDITION_PAPERS = { amarujala: 'Amar Ujala', hindustan: 'Hindustan', jagran: 'Dainik Jagran' }
  const arr = (v) => (Array.isArray(v) ? v.map(String) : [])
  const validEdition = (e) => !!e && typeof e === 'object' && !!EDITION_PAPERS[e.paper] && /^[a-z0-9]+(-[a-z0-9]+)*$/.test(String(e.slug)) && e.key === `${e.paper}-${e.slug}`
    && (e.paper !== 'jagran' || (Number.isInteger(e.eid) && e.eid > 0 && e.eid < 10000))
  const allEditions = () => {
    const cat = (readJson(path.join(__dirname, 'editions-catalog.json'), []) || []).filter(validEdition)
    const custom = ((readJson(PIPE_SETTINGS, {}) || {}).custom_editions || []).filter(validEdition)
    const seen = new Map()
    for (const e of cat) seen.set(e.key, { ...e, custom: false })
    for (const e of custom) if (!seen.has(e.key)) seen.set(e.key, { ...e, custom: true })
    for (const k of ['amarujala-ghaziabad', 'hindustan-ghaziabad', 'jagran-ghaziabad']) {
      if (!seen.has(k)) { const paper = k.split('-')[0]; seen.set(k, { key: k, paper, slug: 'ghaziabad', name: 'Ghaziabad', ...(paper === 'jagran' ? { eid: 242 } : {}), custom: false }) }
    }
    return [...seen.values()]
  }
  app.get('/api/pipeline-settings', handle(() => {
    const s = readJson(PIPE_SETTINGS, null) || {}
    const cfgPubs = configuredPubs()
    const editions = allEditions()
    const editionKeys = new Set(editions.map((e) => e.key))
    const disabled = arr(s.disabled), on = arr(s.editions_on)
    const optional = Array.isArray(s.optional) ? arr(s.optional) : editions.map((e) => e.key)
    const papers = []
    for (const key of cfgPubs) {
      if (editionKeys.has(key)) continue
      papers.push({ key, group: 'main', name: PUBLISHERS[key]?.name || key, enabled: !disabled.includes(key), optional: optional.includes(key) })
    }
    for (const e of editions) {
      papers.push({ key: e.key, group: 'edition', custom: e.custom, name: `${EDITION_PAPERS[e.paper]} (${e.name || e.slug})`, enabled: (cfgPubs.includes(e.key) || on.includes(e.key)) && !disabled.includes(e.key), optional: optional.includes(e.key) })
    }
    return { saved: !!readJson(PIPE_SETTINGS, null), papers }
  }))
  app.post('/api/pipeline-settings', handle((req) => {
    const rows = Array.isArray(req.body?.papers) ? req.body.papers : null
    if (!rows) throw fail(400, 'Nothing to save')
    const cfgPubs = configuredPubs()
    const editions = allEditions()
    const valid = new Set([...cfgPubs, ...editions.map((e) => e.key)])
    const editionKeys = new Set(editions.map((e) => e.key))
    if (rows.some((r) => !valid.has(String(r?.key)))) throw fail(400, 'Unknown newspaper in the list')
    const enabled = rows.filter((r) => r.enabled).map((r) => String(r.key))
    if (!enabled.length) throw fail(400, 'At least one newspaper must stay on')
    const old = readJson(PIPE_SETTINGS, null) || {}
    const next = {
      disabled: rows.filter((r) => !r.enabled).map((r) => String(r.key)),
      editions_on: enabled.filter((k) => editionKeys.has(k) && !cfgPubs.includes(k)),
      optional: rows.filter((r) => r.optional).map((r) => String(r.key)),
      custom_editions: Array.isArray(old.custom_editions) ? old.custom_editions : [],
      savedAt: new Date().toISOString(),
    }
    fs.writeFileSync(PIPE_SETTINGS, JSON.stringify(next, null, 2))
    return { message: `Saved: ${enabled.length} newspapers/editions on, ${next.optional.length} marked non-blocking. Used from the next run.` }
  }))
  // Add an edition that is not in the list (e.g. another city). A wrong slug/id only makes that edition fail to download; it never blocks the collage while it is "Never block".
  app.post('/api/editions/custom', handle((req) => {
    const paper = String(req.body?.paper || ''), slug = String(req.body?.slug || '').trim().toLowerCase()
    const eid = req.body?.eid === undefined || req.body?.eid === '' ? undefined : Number(req.body.eid)
    const name = String(req.body?.name || slug.replace(/-/g, ' ')).trim().slice(0, 40)
    const e = { key: `${paper}-${slug}`, paper, slug, name, ...(paper === 'jagran' ? { eid } : {}) }
    if (!validEdition(e) || ['main', 'my-city', 'city'].includes(slug)) throw fail(400, 'Use the city name from the e-paper web address (letters, digits and - only). Dainik Jagran also needs its edition number.')
    if (allEditions().some((x) => x.key === e.key) || configuredPubs().includes(e.key)) throw fail(400, 'That edition is already in the list')
    const old = readJson(PIPE_SETTINGS, null) || {}
    const next = { ...old, custom_editions: [...(Array.isArray(old.custom_editions) ? old.custom_editions : []), e], savedAt: new Date().toISOString() }
    fs.writeFileSync(PIPE_SETTINGS, JSON.stringify(next, null, 2))
    return { message: `${EDITION_PAPERS[paper]} (${name}) added. It is off until you switch Download on and save.` }
  }))
  app.post('/api/editions/custom-remove', handle((req) => {
    const key = String(req.body?.key || '')
    const old = readJson(PIPE_SETTINGS, null) || {}
    const customs = Array.isArray(old.custom_editions) ? old.custom_editions : []
    if (!customs.some((e) => e.key === key)) throw fail(400, 'Only editions you added yourself can be removed')
    const drop = (v) => arr(v).filter((k) => k !== key)
    fs.writeFileSync(PIPE_SETTINGS, JSON.stringify({ ...old, custom_editions: customs.filter((e) => e.key !== key), disabled: drop(old.disabled), editions_on: drop(old.editions_on), optional: Array.isArray(old.optional) ? drop(old.optional) : old.optional, savedAt: new Date().toISOString() }, null, 2))
    return { message: 'Edition removed.' }
  }))
  // Rules you may tune. The built-in CCSU keyword list and the ranking weights are never edited here: keywords can only be ADDED.
  app.get('/api/rules', handle(() => {
    const s = readJson(RULES_FILE, null) || {}
    const col = readJson(path.join(__dirname, cfgName('collage-config.json')), {}) || {}
    return { vcPriority: s.vc_priority !== false, articlePadding: Number.isInteger(s.article_padding) ? s.article_padding : null, defaultPadding: col.article_padding ?? null, extraKeywords: arr(s.extra_keywords),
      collageBalance: { mode: s.collage_balance?.mode === 'classic' ? 'classic' : 'balanced', vcBoost: s.collage_balance?.vc_boost ?? 1.5, photoBoost: s.collage_balance?.photo_boost ?? 1.2, maxShare: s.collage_balance?.max_share ?? 0.18 } }
  }))
  app.post('/api/rules', handle((req) => {
    const b = req.body || {}
    const pad = b.articlePadding === null || b.articlePadding === '' || b.articlePadding === undefined ? null : Number(b.articlePadding)
    if (pad !== null && !(Number.isInteger(pad) && pad >= 0 && pad <= 40)) throw fail(400, 'Padding must be a whole number from 0 to 40')
    const kws = arr(b.extraKeywords).map((k) => k.trim()).filter(Boolean)
    if (kws.length > 50 || kws.some((k) => k.length < 2 || k.length > 80)) throw fail(400, 'Up to 50 extra keywords, 2 to 80 characters each')
    const old = readJson(RULES_FILE, null) || {}
    let cb = old.collage_balance || {}
    if (b.collageBalance) {
      const c = b.collageBalance, vc = Number(c.vcBoost), ph = Number(c.photoBoost), mx = Number(c.maxShare)
      if (!['balanced', 'classic'].includes(c.mode)) throw fail(400, 'Collage layout must be Balanced or Classic')
      if (!(vc >= 1 && vc <= 3) || !(ph >= 1 && ph <= 2.5)) throw fail(400, 'VC boost must be 1 to 3 and photo boost 1 to 2.5')
      if (!(mx >= 0.10 && mx <= 0.40)) throw fail(400, 'Biggest single story must be 10% to 40% of the page')
      cb = { mode: c.mode, vc_boost: vc, photo_boost: ph, max_share: mx }
    }
    fs.writeFileSync(RULES_FILE, JSON.stringify({ vc_priority: b.vcPriority !== false, article_padding: pad, extra_keywords: [...new Set(kws)], collage_balance: cb, savedAt: new Date().toISOString() }, null, 2))
    return { message: 'Rules saved. They apply from the next scan / collage build.' }
  }))
  // The Claude instruction files. The first edit keeps a copy of the original (name.default) so "Reset" always works.
  const PROMPT_FILES = ['AGENT-PASS1.md', 'AGENT-PASS2.md', 'AGENT-PASS3.md', 'AGENT-AUDIT-REJECTS.md', 'AGENT-AUDIT-CROPS.md', 'AGENT-FINAL.md']
  app.get('/api/prompts', handle(() => ({
    files: PROMPT_FILES.filter((n) => fs.existsSync(path.join(__dirname, n))).map((name) => ({ name, text: fs.readFileSync(path.join(__dirname, name), 'utf8'), edited: fs.existsSync(path.join(__dirname, name + '.default')) })),
  })))
  app.post('/api/prompts', handle((req) => {
    requireIdle()
    const name = String(req.body?.name || ''), text = req.body?.text
    if (!PROMPT_FILES.includes(name)) throw fail(400, 'Unknown prompt file')
    if (typeof text !== 'string' || text.trim().length < 200 || text.length > 60000) throw fail(400, 'The instructions must be between 200 and 60,000 characters')
    const f = path.join(__dirname, name)
    if (fs.existsSync(f) && !fs.existsSync(f + '.default')) fs.copyFileSync(f, f + '.default')
    fs.writeFileSync(f, text)
    return { message: `${name} saved. The agent reads it at its next run.` }
  }))
  app.post('/api/prompts/reset', handle((req) => {
    requireIdle()
    const name = String(req.body?.name || '')
    if (!PROMPT_FILES.includes(name)) throw fail(400, 'Unknown prompt file')
    const f = path.join(__dirname, name)
    if (!fs.existsSync(f + '.default')) throw fail(400, 'This file has not been changed, so there is nothing to reset')
    fs.copyFileSync(f + '.default', f); fs.rmSync(f + '.default', { force: true })
    return { message: `${name} is back to the original.` }
  }))
  app.post('/api/action/approve-built', handle((req) => {
    requireIdle()
    const date = pickDate(req)
    pipeline.approveBuilt(date)
    return { message: `Approving the built collage for ${date}. Watch the live log.` }
  }))
  // Claude login: CLAUDE_CODE_OAUTH_TOKEN in .env (made on the owner PC with: claude setup-token). The token is never logged or returned.
  const ENV_FILE = path.join(__dirname, '.env')
  const TOKEN_RE = /^sk-ant-[A-Za-z0-9_-]{20,}$/
  const envHasToken = () => {
    try { return fs.readFileSync(ENV_FILE, 'utf8').split(/\r?\n/).some((l) => /^CLAUDE_CODE_OAUTH_TOKEN=\S{20,}/.test(l.trim())) } catch { return false }
  }
  app.get('/api/agent', handle(async () => {
    const stat = fs.existsSync(ENV_FILE) && envHasToken() ? fs.statSync(ENV_FILE) : null
    const version = await new Promise((resolve) => {
      execFile('claude', ['--version'], { shell: true, timeout: 15000, windowsHide: true }, (err, out) => resolve(err ? null : String(out).trim()))
    })
    return {
      configured: !!getBotState().agentConfigured,
      gemini: { keyPresent: geminiKeyPresent(), used24h: geminiUsage(), claudeBlocked: readJson(path.join(__dirname, 'agent-state.json'), null) },
      cliVersion: version,
      auth: stat ? { exists: true, savedAt: stat.mtimeMs, ageDays: Math.floor((Date.now() - stat.mtimeMs) / 86400000) } : { exists: false },
    }
  }))
  // Saves the Claude token (a text file or pasted text holding the sk-ant-... token, or the line CLAUDE_CODE_OAUTH_TOKEN=sk-ant-...) into .env.
  app.post('/api/agent/auth', handle((req) => {
    requireIdle()
    const payload = req.body?.payload
    if (typeof payload !== 'string' || !payload.trim() || payload.length > 5000) throw fail(400, 'Choose the text file that holds the token from "claude setup-token"')
    const token = payload.trim().replace(/^CLAUDE_CODE_OAUTH_TOKEN\s*=\s*/, '').replace(/^["']|["']$/g, '').trim()
    if (!TOKEN_RE.test(token)) throw fail(400, 'That does not look like a Claude token (it starts with sk-ant-)')
    const lines = fs.existsSync(ENV_FILE) ? fs.readFileSync(ENV_FILE, 'utf8').split(/\r?\n/) : []
    const kept = lines.filter((l) => !/^CLAUDE_CODE_OAUTH_TOKEN=/.test(l.trim()) && !TOKEN_RE.test(l.trim()))
    while (kept.length && kept[kept.length - 1] === '') kept.pop()
    kept.push(`CLAUDE_CODE_OAUTH_TOKEN=${token}`, '')
    if (fs.existsSync(ENV_FILE)) fs.copyFileSync(ENV_FILE, `${ENV_FILE}.bak`)
    const tmp = `${ENV_FILE}.tmp`
    fs.writeFileSync(tmp, kept.join('\n'), { mode: 0o600 })
    fs.renameSync(tmp, ENV_FILE)
    return { message: 'Claude login saved in .env. The previous .env was kept as .env.bak. It is used from the next agent run.' }
  }))

  app.post('/api/action/approve-post', handle(async () => {
    requireIdle()
    const r = await pipeline.approveAndPost()
    if (!r?.ok) throw fail(400, r?.error || 'Not posted')
    return { message: 'Approved and posted to the group ✅' }
  }))
  app.post('/api/action/approve', handle(() => {
    pipeline.approveOnly()
    return { message: `Approved. It will be posted at ${cfg.postTime}.` }
  }))
  app.post('/api/action/discard', handle(() => {
    requireIdle()
    pipeline.discard()
    return { message: 'Today\'s collage discarded. Nothing will be posted until you rebuild it.' }
  }))
  app.post('/api/action/repost', handle(async (req) => {
    requireIdle()
    const date = req.body?.date
    if (!DATE_RE.test(date || '')) throw fail(400, 'Invalid date')
    const r = await pipeline.repost(date)
    if (!r?.ok) throw fail(400, r?.error || 'Not posted')
    return { message: `Collage for ${date} posted to the group ✅` }
  }))

  // ---------- 3/4. WhatsApp ----------
  app.post('/api/wa/connect', handle(async () => {
    await whatsapp.connect()
    return { message: 'Connecting to WhatsApp…' }
  }))
  app.post('/api/wa/disconnect', handle(async () => {
    await whatsapp.disconnect()
    return { message: 'Disconnected. The number stays linked; click Connect to resume.' }
  }))
  app.post('/api/wa/unlink', handle(async () => {
    await whatsapp.unlink()
    return { message: 'Unlinked. Scan the new QR code to link a number.' }
  }))
  app.post('/api/wa/refresh-qr', handle(async () => {
    await whatsapp.refreshQr()
    return { message: 'Requesting a fresh QR code…' }
  }))
  app.get('/api/wa/groups', handle(async () => ({ groups: await whatsapp.listGroups(), current: getBotState().groupId })))
  app.post('/api/wa/group', handle(async (req) => {
    const name = await whatsapp.setGroup(String(req.body?.id || ''))
    return { message: `Collages will now go to "${name}".` }
  }))
  app.post('/api/wa/test', handle(async (req) => {
    await whatsapp.sendTest(String(req.body?.text || '').slice(0, 500))
    return { message: `Test message sent to "${cfg.groupName}".` }
  }))

  // ---------- 5. settings ----------
  app.post('/api/settings', handle((req) => {
    const b = req.body || {}
    const patch = {}
    for (const k of ['scrapeTime', 'postTime', 'cleanupTime']) {
      if (b[k] === undefined) continue
      if (!HHMM_RE.test(b[k])) throw fail(400, `${k} must be HH:MM (24-hour)`)
      patch[k] = b[k]
    }
    for (const k of ['autoPost', 'requireApproval', 'cleanupEnabled', 'cleanupRuns']) if (b[k] !== undefined) patch[k] = !!b[k]
    for (const k of ['cleanupKeepDays', 'cleanupRunsKeepDays']) {
      if (b[k] === undefined) continue
      const n = Number(b[k])
      if (!Number.isInteger(n) || n < 0 || n > 60) throw fail(400, 'Days to keep must be a whole number from 0 to 60')
      patch[k] = n
    }
    if (b.pausedToday !== undefined) patch.pauseDate = b.pausedToday ? today() : null
    if (b.caption !== undefined) {
      if (typeof b.caption !== 'string' || b.caption.length > 300) throw fail(400, 'Caption must be under 300 characters')
      patch.caption = b.caption
    }
    if (b.manualCommand !== undefined) {
      if (!/^\S{2,30}$/.test(b.manualCommand || '')) throw fail(400, 'Group command must be one word, e.g. !collage')
      patch.manualCommand = b.manualCommand
    }
    if (!Object.keys(patch).length) throw fail(400, 'Nothing to change')
    settings.update(patch)
    return { message: 'Settings saved and applied.' }
  }))

  // ---------- 6. newspaper sessions ----------
  app.get('/api/sessions', handle(() => {
    const out = {}
    for (const [key, p] of Object.entries(PUBLISHERS)) out[key] = { name: p.name, login: p.login, ...(p.login ? sessionInfo(key) : {}) }
    return { sessions: out }
  }))

  // Accepts a bookmarklet document.cookie string, Cookie-Editor JSON, or a Playwright storage state
  app.post('/api/auth/session', handle((req) => {
    const { publisher, payload } = req.body || {}
    const pub = PUBLISHERS[publisher]
    if (!pub?.login) throw fail(400, 'Invalid publisher')
    if (typeof payload !== 'string' || !payload.trim()) throw fail(400, 'Empty cookie payload provided')

    let storageState = { cookies: [], origins: [] }
    const trimmed = payload.trim()
    if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
      const parsed = JSON.parse(trimmed)
      if (Array.isArray(parsed)) {
        storageState.cookies = parsed.map((c) => ({
          name: c.name,
          value: c.value,
          domain: c.domain || pub.domain,
          path: c.path || '/',
          expires: c.expirationDate || c.expires || -1,
          httpOnly: !!c.httpOnly,
          secure: !!c.secure,
          sameSite: ['Strict', 'Lax', 'None'].includes(c.sameSite) ? c.sameSite : 'Lax',
        }))
      } else if (parsed && typeof parsed === 'object') {
        storageState = {
          cookies: Array.isArray(parsed.cookies) ? parsed.cookies : [],
          origins: Array.isArray(parsed.origins) ? parsed.origins : [],
        }
      }
    } else {
      for (const pair of trimmed.split(';')) {
        const idx = pair.indexOf('=')
        const name = idx > 0 ? pair.slice(0, idx).trim() : ''
        if (name) {
          storageState.cookies.push({ name, value: pair.slice(idx + 1).trim(), domain: pub.domain, path: '/', expires: -1, httpOnly: false, secure: true, sameSite: 'Lax' })
        }
      }
    }
    if (!storageState.cookies.length) throw fail(400, 'No valid cookies found in payload')
    fs.mkdirSync(AUTH_DIR, { recursive: true })
    fs.writeFileSync(path.join(AUTH_DIR, `${publisher}.json`), JSON.stringify(storageState, null, 2), 'utf8')
    console.log(`[Dashboard] Saved session for ${publisher}: ${storageState.cookies.length} cookies.`)
    return { message: `Saved ${storageState.cookies.length} cookies for ${pub.name}.` }
  }))

  // Re-download one paper now: tests its saved login and retries a paper that failed this morning
  app.post('/api/sessions/test', handle((req) => {
    requireIdle()
    const key = req.body?.publisher
    if (!PUBLISHERS[key]) throw fail(400, 'Invalid publisher')
    pipeline.collectOne(key)
    return { message: `Downloading today's ${PUBLISHERS[key].name}… watch the live log, then check Today's Run.` }
  }))

  // ---------- 7. today's run ----------
  // Plain-language state of every run date, for the date picker badges (read-only)
  function dateSummary(date) {
    const dir = path.join(RUNS_DIR, date)
    const manifest = readJson(path.join(dir, 'manifest.json'), {})
    const decisions = readJson(path.join(dir, 'decisions.json'), {})
    const collage = readJson(path.join(dir, 'collage', 'manifest.json'), {})
    const handoff = readJson(path.join(dir, 'delivery', 'handoff.json'), null)
    const posted = fs.existsSync(path.join(dir, 'delivery', 'posted.json'))
    const pubs = manifest.publications || []
    const failed = pubs.filter((p) => p.status && p.status !== 'complete').length
    const pending = Number(manifest.counts?.pending_review ?? 0) // the pipeline's own count of stories still awaiting a decision
    const accepted = Object.values(decisions).filter((d) => d.decision === 'accept').length
    let state = 'empty'
    let label = 'No data yet'
    if (posted) { state = 'posted'; label = 'Posted to WhatsApp' }
    else if (handoff?.delivery_allowed === true) { state = 'ready'; label = 'Approved, ready to post' }
    else if (collage.status === 'visual_review_required' || collage.status === 'layout_adjustment_required') { state = 'review'; label = 'Collage made, needs your review' }
    else if (pending > 0) { state = 'review'; label = `${pending} stories waiting for review` }
    else if (pubs.length) { state = 'collected'; label = failed ? `Papers downloaded (${failed} missing)` : 'Papers downloaded' }
    return { date, state, label, accepted, pending, papers: pubs.length, papersMissing: failed, inCollage: (collage.selected || []).length }
  }
  app.get('/api/runs/summary', handle(() => ({ runs: listRunDates().slice(0, 30).map(dateSummary), today: today() })))

  app.get('/api/run', handle((req) => {
    const date = DATE_RE.test(req.query.date || '') ? req.query.date : today()
    return { report: runReport(date), dates: listRunDates().slice(0, 30) }
  }))

  app.get('/api/run/:date/file', (req, res) => {
    if (!DATE_RE.test(req.params.date)) return res.status(400).send('Bad date')
    const base = path.join(RUNS_DIR, req.params.date)
    const full = safeJoin(base, String(req.query.f || ''))
    if (!full || !/\.(png|jpe?g)$/i.test(full) || !fs.existsSync(full)) return res.status(404).send('Not found')
    res.sendFile(full, SEND)
  })

  // accept / reject / auto (= let the text review decide again) for one article; Rebuild applies it
  app.post('/api/run/override', handle(async (req) => {
    const { date, id, decision } = req.body || {}
    if (!DATE_RE.test(date || '') || typeof id !== 'string') throw fail(400, 'Invalid request')
    const dir = path.join(RUNS_DIR, date)
    const manifest = readJson(path.join(dir, 'manifest.json'), {})
    if (!(manifest.candidates || []).some((c) => c.id === id)) throw fail(404, 'Article not found in that run')
    const file = path.join(dir, 'manual-overrides.json')
    const overrides = readJson(file, {})
    if (decision === 'accept' || decision === 'reject') {
      requireIdle()
      // record it in the pipeline first so a refused decision is never reported as saved
      if (pipeline.review) await pipeline.review(date, id, decision)
      overrides[id] = decision
    } else if (decision === 'auto') {
      delete overrides[id]
      // forget the earlier decision so the text review runs again on rebuild
      const dfile = path.join(dir, 'decisions.json')
      const decisions = readJson(dfile, {})
      delete decisions[id]
      fs.writeFileSync(dfile, JSON.stringify(decisions, null, 2))
    } else throw fail(400, 'decision must be accept, reject or auto')
    fs.writeFileSync(file, JSON.stringify(overrides, null, 2))
    return { message: pipeline.review ? 'Decision recorded in the pipeline. Click "Rebuild collage" to apply.' : 'Saved. Click "Rebuild collage" to apply.' }
  }))

  // ---------- collages + history ----------
  app.get('/api/collages', handle(() => ({
    collages: listRunDates()
      .map((date) => {
        const dir = path.join(RUNS_DIR, date, 'delivery')
        if (!fs.existsSync(path.join(dir, 'collage.png'))) return null
        const handoff = readJson(path.join(dir, 'handoff.json'), {})
        const posted = readJson(path.join(dir, 'posted.json'))
        return { date, articleCount: handoff?.article_count ?? null, posted: !!posted, postedAt: posted?.postedAt || null, approved: fs.existsSync(path.join(dir, 'approved.json')) }
      })
      .filter(Boolean),
  })))

  app.get('/api/collages/:date.png', (req, res) => {
    const date = req.params.date === 'latest' ? listRunDates().find((d) => fs.existsSync(path.join(RUNS_DIR, d, 'delivery', 'collage.png'))) : req.params.date
    if (!DATE_RE.test(date || '')) return res.status(404).send('No collage found yet.')
    let file = path.join(RUNS_DIR, date, 'delivery', 'collage.png')
    if (req.query.preview) file = path.join(RUNS_DIR, date, 'collage', 'collage-preview.png')
    if (!fs.existsSync(file)) return res.status(404).send('No collage found yet.')
    res.set('Cache-Control', 'no-store')
    if (req.query.download) res.attachment(`ccsu-collage-${date}.png`)
    res.sendFile(file, SEND)
  })

  app.get('/api/history', handle(() => ({
    history: (readJson(path.join(RUNS_DIR, 'post-history.json'), []) || []).slice(-100).reverse(),
  })))

  app.post('/api/action/restart', handle(() => {
    restart()
    return { message: 'Restarting… the page reconnects in a few seconds.' }
  }))

  // ---------- live logs (Server-Sent Events) ----------
  app.get('/api/logs', (req, res) => {
    res.setHeader('Content-Type', 'text/event-stream')
    res.setHeader('Cache-Control', 'no-cache')
    res.setHeader('Connection', 'keep-alive')
    res.flushHeaders?.()
    for (const line of getLogBuffer()) res.write(`data: ${JSON.stringify({ line })}\n\n`)
    const unsubscribe = onLogMessage((line) => res.write(`data: ${JSON.stringify({ line })}\n\n`))
    req.on('close', unsubscribe)
  })

  const host = process.env.DASHBOARD_HOST || cfg.dashboard?.host || '0.0.0.0'
  app.listen(port, host, () => {
    console.log(`🚀 Mission Control Dashboard online at: http://localhost:${port} (listening on ${host})`)
    if (DEFAULT_PASSWORD) console.log('⚠️  Dashboard is using the default password. Set DASHBOARD_PASS before going live.')
  })

  return app
}

// Standalone preview: "node dashboard.js" serves the UI with WhatsApp and the pipeline idle
if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  const cfg = readJson(path.join(__dirname, 'bot-config.json'), { groupName: 'TestBot', scrapeTime: '07:00', postTime: '08:00', timezone: 'Asia/Kolkata' })
  const logs = [`[${new Date().toLocaleTimeString('en-IN')}] Dashboard preview mode: WhatsApp and the scraper are not running.`]
  const idle = async () => {
    throw new Error('Preview mode: start the full bot (node bot.js) for this')
  }
  createDashboard({
    cfg,
    getBotState: () => ({ connected: false, busy: false, groupId: null, autoPostBlocker: 'preview mode' }),
    getLogBuffer: () => logs,
    onLogMessage: () => () => {},
    whatsapp: { connect: idle, disconnect: idle, unlink: idle, refreshQr: idle, listGroups: idle, setGroup: idle, sendTest: idle },
    pipeline: {
      scrape: idle, scrapeAndBuild: idle, build: idle, collectOne: idle, approveAndPost: idle, approveOnly: idle, discard: idle, repost: idle,
      preflight: async () => ['preview mode'],
      checkDesignFiles: async () => [],
    },
    settings: { update: idle },
    restart: idle,
  })
}
