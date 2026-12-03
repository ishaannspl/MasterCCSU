// Collage layout editor: server side. Read-only on the pipeline's output; writes only inside runs/<date>/editor/
// and, when the owner explicitly confirms, the delivery folder (with a backup of what it replaces).
import path from 'node:path'
import fs from 'node:fs'
import { spawn } from 'node:child_process'

export function registerEditor(app, { root, runsDir, dateRe, handle, fail, requireIdle, log = () => {} }) {
  const readJson = (file, fallback = null) => {
    try {
      return JSON.parse(fs.readFileSync(file, 'utf8'))
    } catch {
      return fallback
    }
  }
  const isWin = process.platform === 'win32'
  const collageConfigFile = path.join(root, !isWin && fs.existsSync(path.join(root, 'collage-config.server.json')) ? 'collage-config.server.json' : 'collage-config.json')
  const configArgs = !isWin && fs.existsSync(path.join(root, 'collage-config.server.json')) ? [collageConfigFile] : []

  function pythonCmd() {
    for (const dir of ['.venv', '.venv-layout']) {
      const p = isWin ? path.join(root, dir, 'Scripts', 'python.exe') : path.join(root, dir, 'bin', 'python')
      if (fs.existsSync(p)) return p
    }
    return isWin ? 'python' : 'python3'
  }

  const runDir = (date) => {
    if (!dateRe.test(date || '')) throw fail(400, 'Invalid date')
    const dir = path.join(runsDir, date)
    if (!fs.existsSync(dir)) throw fail(404, 'No run for that date')
    return dir
  }

  // the empty page (template, date, blank news area); rebuilt when the config or template changed
  function ensureBackground(date) {
    const out = path.join(runDir(date), 'editor', 'background.png')
    const newest = Math.max(...[collageConfigFile, path.join(root, 'assets', 'collage-template-final.png')].map((f) => (fs.existsSync(f) ? fs.statSync(f).mtimeMs : 0)))
    if (fs.existsSync(out) && fs.statSync(out).mtimeMs >= newest) return Promise.resolve(out)
    return new Promise((resolve, reject) => {
      const proc = spawn(pythonCmd(), ['editor_background.py', date, ...configArgs], { cwd: root, env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } })
      let err = ''
      proc.stderr.on('data', (c) => (err += c))
      proc.on('error', (e) => reject(fail(500, `Could not start Python: ${e.message}`)))
      proc.on('close', (code) => (code === 0 && fs.existsSync(out) ? resolve(out) : reject(fail(500, `Could not draw the page background: ${err.trim().split('\n').pop() || 'unknown error'}`))))
    })
  }

  // ---- everything the editor needs for one date
  app.get('/api/editor/:date', handle(async (req) => {
    const date = req.params.date
    const dir = runDir(date)
    const manifest = readJson(path.join(dir, 'collage', 'manifest.json'))
    const request = readJson(path.join(dir, 'collage-request.json'), { articles: {} })
    const review = readJson(path.join(dir, 'collage-review.json'), { articles: {} })
    const runManifest = readJson(path.join(dir, 'manifest.json'), { candidates: [] })
    const decisions = readJson(path.join(dir, 'decisions.json'), {})
    const cfg = readJson(collageConfigFile, {})
    if (!manifest?.layout?.placements?.length) throw fail(404, 'No collage layout for this date yet. Build the collage first, then edit it here.')
    await ensureBackground(date)

    const articles = request.articles || {}
    const tiles = manifest.layout.placements
      .filter((p) => p.type === 'article' && articles[p.article_id])
      .map((p) => {
        const a = articles[p.article_id]
        const pub = (manifest.selected || []).find((s) => s.id === p.article_id)?.publication || p.article_id.split('-')[0]
        return {
          id: p.article_id,
          headline: a.headline || p.article_id,
          publication: pub,
          frame: p.frame,
          imageBox: p.image_box,
          headerAdded: !!p.header_added,
          padding: p.inner_padding ?? cfg.article_padding ?? 8,
          imageFile: a.image_file,
          imageSize: a.image_size,
          hasPhoto: !!(manifest.selected || []).find((s) => s.id === p.article_id)?.has_photo,
          score: review.articles?.[p.article_id]?.scores || null,
        }
      })
    const inCollage = new Set(tiles.map((t) => t.id))
    // a story's picture: the reviewed clipping if it has one, else the pipeline's own candidate crop
    const pictureOf = (c) => {
      const options = [c.image_file, `${c.publication}/candidates/${c.id}.png`].filter(Boolean)
      return options.find((rel) => /\.(png|jpe?g)$/i.test(rel) && fs.existsSync(path.join(dir, rel)))
    }
    const tray = (runManifest.candidates || [])
      .filter((c) => !inCollage.has(c.id) && pictureOf(c))
      .map((c) => ({ id: c.id, headline: c.headline || c.id, publication: c.publication, imageFile: pictureOf(c), decision: decisions[c.id]?.decision || 'pending', note: (decisions[c.id]?.note || '').slice(0, 140) }))
    return {
      date,
      canvas: cfg.canvas || [3332, 3744],
      contentBox: cfg.content_box,
      gap: cfg.gutter ?? 8,
      labelHeight: cfg.label_height ?? 58,
      logoMax: [cfg.logo_max_width ?? 300, cfg.logo_max_height ?? 44],
      logos: Object.keys(cfg.logos || {}),
      background: `/api/editor/${date}/background.png`,
      tiles,
      tray,
      layout: readJson(path.join(dir, 'editor', 'layout.json')),
      hasExport: fs.existsSync(path.join(dir, 'editor', 'collage-edited.png')),
      pipelineStatus: manifest.status,
    }
  }))

  const sendPng = (res, file) => {
    if (!fs.existsSync(file)) return res.status(404).send('Not found')
    res.set('Cache-Control', 'no-store').sendFile(file, { dotfiles: 'allow' })
  }
  app.get('/api/editor/:date/background.png', (req, res) => {
    ensureBackground(req.params.date).then((f) => sendPng(res, f)).catch((e) => res.status(e.status || 500).send(e.message))
  })
  app.get('/api/editor/:date/edited.png', (req, res) => {
    try {
      sendPng(res, path.join(runDir(req.params.date), 'editor', 'collage-edited.png'))
    } catch (e) {
      res.status(e.status || 500).send(e.message)
    }
  })

  // ---- autosave of the arrangement (small JSON, no image)
  app.post('/api/editor/:date/layout', handle((req) => {
    const dir = path.join(runDir(req.params.date), 'editor')
    fs.mkdirSync(dir, { recursive: true })
    const layout = req.body?.layout
    if (!layout || typeof layout !== 'object' || JSON.stringify(layout).length > 400000) throw fail(400, 'Invalid layout')
    fs.writeFileSync(path.join(dir, 'layout.json'), JSON.stringify({ savedAt: new Date().toISOString(), ...layout }, null, 2))
    return { message: 'Layout saved' }
  }))
  app.post('/api/editor/:date/layout/reset', handle((req) => {
    fs.rmSync(path.join(runDir(req.params.date), 'editor', 'layout.json'), { force: true })
    return { message: 'Back to the automatic layout' }
  }))

  // ---- full-size PNG made in the editor (kept in the editor folder only)
  app.post('/api/editor/:date/export', handle((req) => {
    const dir = path.join(runDir(req.params.date), 'editor')
    fs.mkdirSync(dir, { recursive: true })
    const buf = Buffer.from(String(req.body?.png || '').replace(/^data:[^,]*,/, ''), 'base64')
    if (buf.length < 1000 || buf.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a') throw fail(400, 'That is not a PNG image')
    const file = path.join(dir, 'collage-edited.png')
    if (fs.existsSync(file)) fs.copyFileSync(file, path.join(dir, `collage-edited-${Date.now()}.png`))
    fs.writeFileSync(file, buf)
    log(`🎨 Layout editor: saved ${req.params.date} (${Math.round(buf.length / 1024)} KB)`)
    return { message: 'Saved. The edited collage is ready.', bytes: buf.length }
  }))

  // ---- explicit, confirmed hand-off to the WhatsApp bot. Replaces delivery/collage.png (old one is kept).
  app.post('/api/editor/:date/use-for-delivery', handle((req) => {
    requireIdle?.()
    const date = req.params.date
    const dir = runDir(date)
    const edited = path.join(dir, 'editor', 'collage-edited.png')
    if (!fs.existsSync(edited)) throw fail(400, 'Save the collage from the editor first')
    if (req.body?.confirm !== true) throw fail(400, 'Confirmation required')
    const delivery = path.join(dir, 'delivery')
    fs.mkdirSync(delivery, { recursive: true })
    const old = path.join(delivery, 'collage.png')
    if (fs.existsSync(old)) {
      const backup = path.join(delivery, `backup-${Date.now()}`)
      fs.mkdirSync(backup, { recursive: true })
      for (const f of ['collage.png', 'handoff.json']) if (fs.existsSync(path.join(delivery, f))) fs.copyFileSync(path.join(delivery, f), path.join(backup, f))
    }
    fs.copyFileSync(edited, old)
    const layout = readJson(path.join(dir, 'editor', 'layout.json'), {})
    fs.writeFileSync(path.join(delivery, 'handoff.json'), JSON.stringify({
      schema_version: 1, date, status: 'ready', delivery_allowed: true, source: 'manual-layout-editor',
      article_count: layout.tileCount ?? null, created_at: new Date().toISOString(),
      note: 'Arranged by hand in the layout editor; the pipeline approval gates were not applied to this image.',
    }, null, 2))
    log(`🚀 Layout editor: ${date} collage set for delivery`)
    return { message: 'This collage is now the one the bot will post.' }
  }))
}
