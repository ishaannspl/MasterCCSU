// Collage layout editor (Fabric.js). Reads what the pipeline produced and lets the owner re-arrange it.
// The page is drawn at full print size (3332x3744); only its on-screen size changes with zoom.
import * as fabric from '/vendor/fabric/fabric.min.mjs'

const $ = (id) => document.getElementById(id)
const qs = new URLSearchParams(location.search)
let date = qs.get('date') || ''
let data = null // payload from /api/editor/:date
let canvas = null
let zoom = 0.4
let snapOn = true
let dirty = false
let lastExportBlobUrl = null
const tiles = new Map() // id -> fabric.Group
const specs = new Map() // id -> spec (collage tiles and tray stories)
let guides = []
let history = []
let future = []
let applying = false
let saveTimer = null

// ---------- small helpers ----------
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
function toast(msg, kind = '') {
  const t = $('toast')
  t.textContent = msg
  t.className = kind
  t.style.display = 'block'
  clearTimeout(toast._h)
  toast._h = setTimeout(() => (t.style.display = 'none'), kind === 'bad' ? 7000 : 3200)
}
function overlay(text) {
  if (!text) return void ($('overlay').style.display = 'none')
  $('ovText').innerHTML = text
  $('overlay').style.display = 'flex'
}
async function api(url, body) {
  const res = await fetch(url, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  if (res.status === 401) { location.href = '/login'; throw new Error('Logged out') }
  const j = await res.json().catch(() => ({ success: false, error: `HTTP ${res.status}` }))
  if (!res.ok || j.success === false) throw new Error(j.error || j.message || `HTTP ${res.status}`)
  return j
}
function setSaveChip(kind, text) {
  const c = $('saveChip')
  c.className = `chip ${kind}`
  c.textContent = text
}
function markDirty() {
  dirty = true
  setSaveChip('warn', 'Unsaved changes')
  clearTimeout(saveTimer)
  saveTimer = setTimeout(autosave, 1500)
}
window.addEventListener('beforeunload', (e) => { if (dirty) { e.preventDefault(); e.returnValue = '' } })

// ---------- loading ----------
async function loadDates() {
  const sel = $('dateSel')
  try {
    const r = await api('/api/runs/summary')
    const icons = { posted: '✅', ready: '🟢', review: '🟡', collected: '🔵', empty: '⚪' }
    sel.innerHTML = r.runs.map((x) => `<option value="${x.date}">${x.date}  ${icons[x.state] || ''} ${esc(x.label)}</option>`).join('')
    if (!date) date = r.today in Object.fromEntries(r.runs.map((x) => [x.date, 1])) ? r.today : r.runs[0]?.date
  } catch (e) { toast(e.message, 'bad') }
  sel.value = date
  $('backLink').href = '/'
}
$('dateSel').addEventListener('change', (e) => {
  if (dirty && !confirm('You have unsaved changes for this date. Open another date anyway?')) { e.target.value = date; return }
  date = e.target.value
  history.pushState({}, '', `/editor?date=${date}`)
  load()
})

async function load() {
  overlay('Opening the collage…<br><small>The first time, drawing the page background takes a few seconds.</small>')
  if (canvas) { canvas.dispose(); canvas = null; tiles.clear(); specs.clear() }
  history = []; future = []; dirty = false
  try {
    data = await api(`/api/editor/${date}`)
  } catch (e) {
    overlay(`<b>No collage is available for this date yet.</b><br><br>${esc(e.message)}<br><div class="modal-actions"><a class="back" href="/" style="color:#fff;background:#4f46e5;padding:10px 16px;border-radius:8px;text-decoration:none;font-weight:700">Back to the dashboard</a></div>`)
    return
  }
  const [W, H] = data.canvas
  canvas = new fabric.Canvas('c', { width: W, height: H, preserveObjectStacking: true, selection: false, backgroundColor: '#ffffff', uniformScaling: true })
  const bg = await fabric.FabricImage.fromURL(data.background, { crossOrigin: 'anonymous' })
  canvas.backgroundImage = bg
  data.tiles.forEach((t) => specs.set(t.id, { ...t, source: 'collage' }))
  data.tray.forEach((t) => specs.set(t.id, { ...t, source: 'tray' }))
  const saved = data.layout?.tiles
  if (saved?.length) {
    for (const s of saved) { if (specs.has(s.id)) await addTile(s.id, s) }
    $('tip').insertAdjacentHTML('afterend', '')
    toast('Your last saved arrangement was restored. Click “Auto layout” to go back to the automatic layout.', 'ok')
  } else {
    for (const t of data.tiles) await addTile(t.id)
  }
  wireCanvas()
  fitZoom()
  refreshTray()
  refreshStatus()
  pushHistory(true)
  dirty = false
  setSaveChip(data.layout ? 'ok' : '', data.layout ? 'Restored saved arrangement' : 'Automatic layout')
  overlay('')
}

// ---------- tile geometry: one builder serves a fresh tile and a cropped one ----------
const NOCROP = () => ({ t: 0, r: 0, b: 0, l: 0 })
function buildGroup(base, crop) {
  const { l, t, fw, fh, ibx, iby, imgW, imgH, nw, nh } = base
  const c = { ...NOCROP(), ...crop }
  const rl = l + c.l * imgW, rt = t + c.t * imgH
  const rw = fw - (c.l + c.r) * imgW, rh = fh - (c.t + c.b) * imgH
  const rect = new fabric.Rect({ left: rl, top: rt, width: rw, height: rh, rx: 12, ry: 12, fill: '#ffffff', stroke: '#d9d9e2', strokeWidth: 2 })
  const parts = [rect]
  if (base.logoEl) {
    const logo = new fabric.FabricImage(base.logoEl, { scaleX: base.logoS, scaleY: base.logoS })
    logo.set({ left: Math.round(rl + (rw - logo.width * base.logoS) / 2), top: Math.round(rt + base.padding + (base.label - logo.height * base.logoS) / 2) })
    parts.push(logo)
  }
  const img = new fabric.FabricImage(base.imgEl, {
    left: l + ibx + c.l * imgW, top: t + iby + c.t * imgH,
    cropX: c.l * nw, cropY: c.t * nh, width: nw * (1 - c.l - c.r), height: nh * (1 - c.t - c.b),
    scaleX: imgW / nw, scaleY: imgH / nh,
  })
  parts.push(img)
  const g = new fabric.Group(parts, { objectCaching: true, hasRotatingPoint: false, lockRotation: true, transparentCorners: false, cornerStyle: 'circle', cornerColor: '#6366f1', cornerStrokeColor: '#ffffff', borderColor: '#6366f1', hoverCursor: 'move' })
  g.setControlsVisibility({ mt: false, mb: false, ml: false, mr: false, mtr: false })
  return g
}

// Figma-style: dragging an edge crops the picture (the frame collapses); content stays where it is.
function setCrop(g, crop, select = true) {
  const old = { ...NOCROP(), ...g.data.crop }
  const nc = { ...NOCROP(), ...crop }
  const b = g.data.base
  const ng = buildGroup(b, nc)
  ng.data = { ...g.data, crop: nc }
  ng.set({ scaleX: g.scaleX, scaleY: g.scaleY, left: g.left + (nc.l - old.l) * b.imgW * g.scaleX, top: g.top + (nc.t - old.t) * b.imgH * g.scaleY })
  ng.setCoords()
  const idx = canvas.getObjects().indexOf(g)
  canvas.remove(g)
  canvas.insertAt(idx < 0 ? canvas.getObjects().length : idx, ng)
  tiles.set(g.data.id, ng)
  styleControls()
  if (select) canvas.setActiveObject(ng)
  canvas.requestRenderAll()
  return ng
}
function cropBy(edge, delta) {
  const g = activeTile()
  if (!g) return
  const c = { ...NOCROP(), ...g.data.crop }
  const other = { t: 'b', b: 't', l: 'r', r: 'l' }[edge]
  c[edge] = Math.max(0, Math.min(0.85 - c[other], +(c[edge] + delta).toFixed(4)))
  setCrop(g, c)
  changed()
}

// the four edge handles are plain page elements laid over the canvas (they follow the selected story)
let handleEls = null
function ensureHandles() {
  if (handleEls || !canvas) return
  const wrap = canvas.wrapperEl
  wrap.style.position = 'relative'
  handleEls = {}
  for (const edge of ['t', 'b', 'l', 'r']) {
    const d = document.createElement('div')
    d.dataset.edge = edge
    const horiz = edge === 't' || edge === 'b'
    d.style.cssText = `position:absolute;display:none;z-index:30;background:#6366f1;border:2px solid #fff;border-radius:6px;box-shadow:0 1px 4px rgba(0,0,0,.4);touch-action:none;cursor:${horiz ? 'ns-resize' : 'ew-resize'};width:${horiz ? 72 : 18}px;height:${horiz ? 18 : 72}px`
    d.title = 'Drag to crop this edge'
    d.addEventListener('pointerdown', startCropDrag)
    wrap.appendChild(d)
    handleEls[edge] = d
  }
  canvas.on('after:render', updateHandles)
}
function updateHandles() {
  if (!handleEls) return
  const g = activeTile()
  for (const d of Object.values(handleEls)) d.style.display = g ? 'block' : 'none'
  if (!g) return
  const r = g.getBoundingRect()
  const z = zoom
  const cx = (r.left + r.width / 2) * z, cy = (r.top + r.height / 2) * z
  const L = r.left * z, T = r.top * z, R = (r.left + r.width) * z, B = (r.top + r.height) * z
  const put = (d, x, y) => { d.style.left = `${Math.round(x - d.offsetWidth / 2)}px`; d.style.top = `${Math.round(y - d.offsetHeight / 2)}px` }
  put(handleEls.t, cx, T); put(handleEls.b, cx, B); put(handleEls.l, L, cy); put(handleEls.r, R, cy)
}
function startCropDrag(e) {
  const g0 = activeTile()
  if (!g0) return
  e.preventDefault(); e.stopPropagation()
  const el = e.currentTarget, edge = el.dataset.edge, id = g0.data.id
  const start = { ...NOCROP(), ...g0.data.crop }
  const x0 = e.clientX, y0 = e.clientY
  el.setPointerCapture(e.pointerId)
  const other = { t: 'b', b: 't', l: 'r', r: 'l' }[edge]
  const move = (ev) => {
    const g = tiles.get(id)
    if (!g) return
    const b = g.data.base
    const dx = (ev.clientX - x0) / zoom, dy = (ev.clientY - y0) / zoom
    const delta = { t: dy / (b.imgH * g.scaleY), b: -dy / (b.imgH * g.scaleY), l: dx / (b.imgW * g.scaleX), r: -dx / (b.imgW * g.scaleX) }[edge]
    const c = { ...NOCROP(), ...g.data.crop }
    c[edge] = Math.max(0, Math.min(0.85 - start[other], start[edge] + delta))
    setCrop(g, c)
  }
  const up = () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up); changed() }
  el.addEventListener('pointermove', move); el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up)
}

// ---------- building a tile (frame + publisher logo + cutout, moved/resized as one) ----------
async function addTile(id, state = null) {
  const sp = specs.get(id)
  if (!sp || tiles.has(id)) return
  const [W] = data.canvas
  let frame = sp.frame
  let imageBox = sp.imageBox
  const logoMax = data.logoMax
  const imgUrl = `/api/run/${date}/file?f=${encodeURIComponent(sp.imageFile)}`
  const img = await fabric.FabricImage.fromURL(imgUrl, { crossOrigin: 'anonymous' })
  if (!frame) {
    // a story from the tray: a neat card of about 600 px, dropped in the middle of the news area
    const pad = data.gap
    const w = 600
    const iw = w - pad * 2
    const ih = Math.round(iw * (img.height / img.width))
    const cb = data.contentBox
    const left = Math.round(cb[0] + (cb[2] - cb[0] - w) / 2)
    const top = Math.round(cb[1] + 40)
    frame = [left, top, left + w, top + data.labelHeight + pad * 2 + ih]
    imageBox = [left + pad, top + pad + data.labelHeight, left + pad + iw, top + pad + data.labelHeight + ih]
    sp.padding = pad
    sp.headerAdded = true
  }
  const [l, t, r, b] = frame
  let logoEl = null, logoS = 1
  if (sp.headerAdded && data.logos.includes(sp.publication)) {
    try {
      const logo = await fabric.FabricImage.fromURL(`/api/design/file/logo-${sp.publication}`, { crossOrigin: 'anonymous' })
      logoS = Math.min((logoMax[0] > r - l - sp.padding * 2 ? r - l - sp.padding * 2 : logoMax[0]) / logo.width, logoMax[1] / logo.height, 1)
      logoEl = logo.getElement()
    } catch { /* a missing logo must never stop the editor */ }
  }
  const base = {
    l, t, fw: r - l, fh: b - t, ibx: imageBox[0] - l, iby: imageBox[1] - t, imgW: imageBox[2] - imageBox[0], imgH: imageBox[3] - imageBox[1],
    imgEl: img.getElement(), nw: img.width, nh: img.height, logoEl, logoS, padding: sp.padding, label: data.labelHeight,
  }
  const crop = state && state.crop ? { t: 0, r: 0, b: 0, l: 0, ...state.crop } : { t: 0, r: 0, b: 0, l: 0 }
  const g = buildGroup(base, crop)
  g.data = { id, base, crop, autoFrame: sp.frame ? true : false }
  g.data.baseLeft = g.left; g.data.baseTop = g.top
  if (state) g.set({ left: state.left, top: state.top, scaleX: state.scaleX, scaleY: state.scaleY })
  g.setCoords()
  canvas.add(g)
  tiles.set(id, g)
  styleControls()
  return g
}

function styleControls() {
  const k = 1 / zoom
  tiles.forEach((g) => {
    g.set({ cornerSize: Math.max(14, 16 * k), touchCornerSize: Math.max(26, 30 * k), padding: 0, borderScaleFactor: Math.max(2, 2 * k), borderDashArray: null })
    g.setCoords()
  })
}

// ---------- zoom ----------
function setZoom(z) {
  zoom = Math.min(1.2, Math.max(0.12, z))
  const [W, H] = data.canvas
  canvas.setDimensions({ width: `${Math.round(W * zoom)}px`, height: `${Math.round(H * zoom)}px` }, { cssOnly: true })
  $('zoomChip').textContent = `${Math.round(zoom * 100)}%`
  styleControls()
  canvas.requestRenderAll()
}
function fitZoom() {
  const st = $('stage')
  const [W, H] = data.canvas
  setZoom(Math.min((st.clientWidth - 40) / W, (st.clientHeight - 40) / H))
}
$('btnZoomIn').onclick = () => setZoom(zoom * 1.2)
$('btnZoomOut').onclick = () => setZoom(zoom / 1.2)
$('btnFit').onclick = fitZoom
$('stage').addEventListener('wheel', (e) => { if (e.ctrlKey) { e.preventDefault(); setZoom(zoom * (e.deltaY < 0 ? 1.1 : 1 / 1.1)) } }, { passive: false })
window.addEventListener('resize', () => { if (canvas && zoom < 0.2) fitZoom() })

// ---------- snapping with guide lines ----------
function clearGuides() { guides.forEach((l) => canvas.remove(l)); guides = [] }
function addGuide(x1, y1, x2, y2) {
  const l = new fabric.Line([x1, y1, x2, y2], { stroke: '#f43f5e', strokeWidth: Math.max(2, 2 / zoom), selectable: false, evented: false, excludeFromExport: true })
  canvas.add(l); guides.push(l)
}
function rectOf(o) { const b = o.getBoundingRect(); return { l: b.left, t: b.top, r: b.left + b.width, b: b.top + b.height } }
function snapMove(o) {
  clearGuides()
  if (!snapOn) return
  const gap = data.gap
  const th = 14 / zoom
  const me = rectOf(o)
  const cb = data.contentBox
  const xs = [[cb[0], 'l'], [cb[2], 'r']]
  const ys = [[cb[1], 't'], [cb[3], 'b']]
  tiles.forEach((g) => {
    if (g === o) return
    const q = rectOf(g)
    xs.push([q.l, 'l'], [q.r, 'r'], [q.r + gap, 'l'], [q.l - gap, 'r'], [q.l, 'r'], [q.r, 'l'])
    ys.push([q.t, 't'], [q.b, 'b'], [q.b + gap, 't'], [q.t - gap, 'b'], [q.t, 'b'], [q.b, 't'])
  })
  let bestX = null, bestY = null
  for (const [v, side] of xs) { const d = v - me[side]; if (Math.abs(d) <= th && (!bestX || Math.abs(d) < Math.abs(bestX.d))) bestX = { d, v } }
  for (const [v, side] of ys) { const d = v - me[side]; if (Math.abs(d) <= th && (!bestY || Math.abs(d) < Math.abs(bestY.d))) bestY = { d, v } }
  if (bestX) { o.left += bestX.d; addGuide(bestX.v, 0, bestX.v, data.canvas[1]) }
  if (bestY) { o.top += bestY.d; addGuide(0, bestY.v, data.canvas[0], bestY.v) }
  o.setCoords()
}

// ---------- checks (overlap / outside the news area) ----------
let checkQueued = false
function refreshStatus() {
  if (checkQueued) return
  checkQueued = true
  setTimeout(() => {
    checkQueued = false
    if (!canvas) return
    const list = [...tiles.values()]
    const bad = new Set()
    let outside = 0
    const cb = data.contentBox
    const rs = list.map(rectOf)
    for (let i = 0; i < list.length; i++) {
      if (rs[i].l < cb[0] - 2 || rs[i].t < cb[1] - 2 || rs[i].r > cb[2] + 2 || rs[i].b > cb[3] + 2) { outside++; bad.add(list[i]) }
      for (let j = i + 1; j < list.length; j++) {
        const ox = Math.min(rs[i].r, rs[j].r) - Math.max(rs[i].l, rs[j].l)
        const oy = Math.min(rs[i].b, rs[j].b) - Math.max(rs[i].t, rs[j].t)
        if (ox > 3 && oy > 3) { bad.add(list[i]); bad.add(list[j]) }
      }
    }
    let overlaps = 0
    for (let i = 0; i < list.length; i++) for (let j = i + 1; j < list.length; j++) {
      const ox = Math.min(rs[i].r, rs[j].r) - Math.max(rs[i].l, rs[j].l), oy = Math.min(rs[i].b, rs[j].b) - Math.max(rs[i].t, rs[j].t)
      if (ox > 3 && oy > 3) overlaps++
    }
    list.forEach((g) => {
      const rect = g.getObjects()[0]
      const want = bad.has(g) ? '#ef4444' : '#d9d9e2'
      if (rect.stroke !== want) { rect.set({ stroke: want, strokeWidth: bad.has(g) ? 6 : 2 }); g.dirty = true }
    })
    $('stCount').textContent = list.length
    $('stOverlap').innerHTML = `Overlaps: <b style="color:${overlaps ? '#fca5a5' : 'inherit'}">${overlaps}</b>`
    $('stOutside').innerHTML = `Outside news area: <b style="color:${outside ? '#fca5a5' : 'inherit'}">${outside}</b>`
    canvas.requestRenderAll()
    refreshSelection()
  }, 30)
}

// ---------- selection panel ----------
function activeTile() { const o = canvas?.getActiveObject(); return o && o.data?.id ? o : null }
function refreshSelection() {
  const g = activeTile()
  ;['btnBigger', 'btnSmaller', 'btnFront', 'btnBack', 'btnRemove'].forEach((id) => ($(id).disabled = !g))
  if (!g) { $('selBox').className = 'sel-empty'; $('selBox').textContent = 'Click a story to see its details here.'; return }
  const sp = specs.get(g.data.id)
  const pct = Math.round(g.scaleX * 100)
  $('selBox').className = ''
  $('selBox').innerHTML = `<div class="sel-title">${esc(sp.headline)}</div>
    <div class="s" style="color:#8b97b3;font-size:12px">${esc(sp.publication)} · size ${pct}% of automatic layout${sp.hasPhoto ? ' · has photo' : ''}</div>
    ${pct < 70 ? '<div style="color:#fcd34d;font-size:12px;margin-top:6px">⚠ This story is now quite small; its text may be hard to read.</div>' : ''}
    <div class="row"><button class="mini" data-act="bigger">🔼 Bigger</button><button class="mini" data-act="smaller">🔽 Smaller</button><button class="mini" data-act="orig">↺ Original size</button><button class="mini danger" data-act="remove">🗑 Remove</button></div>
    <div class="s" style="color:#8b97b3;font-size:12px;margin-top:8px">✂ Crop: drag the four purple edge handles on the story (or use these buttons)</div>
    <div class="row">${['t:Top', 'b:Bottom', 'l:Left', 'r:Right'].map((x) => { const [k, n] = x.split(':'); return `<span style="display:inline-flex;gap:2px;align-items:center"><button class="mini" data-crop="${k}:+">✂ ${n}</button><button class="mini" data-crop="${k}:-">−</button></span>` }).join('')}<button class="mini" data-act="uncrop">↺ Whole picture</button></div>`
}
$('selBox').addEventListener('click', (e) => {
  const a = e.target.dataset?.act
  if (a === 'bigger') scaleBy(1.08)
  if (a === 'smaller') scaleBy(1 / 1.08)
  if (a === 'remove') removeActive()
  if (a === 'uncrop') { const g = activeTile(); if (g) { setCrop(g, NOCROP()); changed() } }
  const cr = e.target.dataset?.crop
  if (cr) { const [k, sg] = cr.split(':'); cropBy(k, sg === '+' ? 0.02 : -0.02) }
  if (a === 'orig') { const g = activeTile(); if (g) { g.set({ scaleX: 1, scaleY: 1 }); g.setCoords(); changed() } }
})

// ---------- tray (stories not on the page) ----------
function refreshTray() {
  const items = [...specs.values()].filter((s) => !tiles.has(s.id))
  $('trayCount').textContent = items.length
  $('tray').innerHTML = items.length ? items.map((s) => `<div class="tray-item" data-id="${esc(s.id)}">
      <img loading="lazy" src="/api/run/${date}/file?f=${encodeURIComponent(s.imageFile)}" alt="">
      <div style="flex:1;min-width:0"><div class="t">${esc(s.headline)}</div><div class="s">${esc(s.publication)}${s.decision ? ' · ' + esc(s.decision) : ''}</div>
      <button class="mini" style="margin-top:6px" data-add="${esc(s.id)}">＋ Add to page</button></div></div>`).join('')
    : '<div class="sel-empty" style="font-size:12px">No unused stories.</div>'
}
$('tray').addEventListener('click', async (e) => {
  const id = e.target.dataset?.add
  if (!id) return
  e.target.disabled = true
  const g = await addTile(id)
  if (g) { canvas.setActiveObject(g); toast('Story added to the page. Drag it into position.', 'ok'); changed() }
})

// ---------- actions ----------
function scaleBy(f) {
  const g = activeTile()
  if (!g) return
  const c = g.getCenterPoint()
  g.set({ scaleX: g.scaleX * f, scaleY: g.scaleY * f })
  g.setPositionByOrigin(c, 'center', 'center')
  g.setCoords()
  changed()
}
function removeActive() {
  const g = activeTile()
  if (!g) return
  canvas.discardActiveObject()
  canvas.remove(g)
  tiles.delete(g.data.id)
  clearGuides()
  refreshTray()
  changed()
  toast('Story removed. It is in “Unused stories”, where you can add it back.')
}
$('btnBigger').onclick = () => scaleBy(1.08)
$('btnSmaller').onclick = () => scaleBy(1 / 1.08)
$('btnRemove').onclick = removeActive
$('btnFront').onclick = () => { const g = activeTile(); if (g) { canvas.bringObjectToFront(g); changed() } }
$('btnBack').onclick = () => { const g = activeTile(); if (g) { canvas.sendObjectToBack(g); changed() } }
$('btnSnap').onclick = () => { snapOn = !snapOn; $('btnSnap').classList.toggle('on', snapOn); $('btnSnap').innerHTML = `<span class="ic">🧲</span>Snap: ${snapOn ? 'ON' : 'OFF'}` }
$('tipClose').onclick = () => { $('tip').classList.add('hidden'); try { localStorage.setItem('editorTipClosed', '1') } catch {} }
try { if (localStorage.getItem('editorTipClosed')) $('tip').classList.add('hidden') } catch {}
$('btnHelp').onclick = () => { $('tip').classList.toggle('hidden') }

$('btnReset').onclick = async () => {
  if (!confirm('All your changes will be discarded and the automatic layout will be restored. Continue?')) return
  overlay('Restoring the automatic layout…')
  try { await api(`/api/editor/${date}/layout/reset`, {}) } catch (e) { toast(e.message, 'bad') }
  await load()
  toast('Automatic layout restored.', 'ok')
}

// ---------- history (undo / redo) ----------
function snapshot() {
  return canvas.getObjects().filter((o) => o.data?.id).map((o) => ({ id: o.data.id, left: o.left, top: o.top, scaleX: o.scaleX, scaleY: o.scaleY, crop: o.data.crop && Object.values(o.data.crop).some(Boolean) ? { ...o.data.crop } : undefined }))
}
function pushHistory(first = false) {
  if (applying) return
  const s = JSON.stringify(snapshot())
  if (history.length && history[history.length - 1] === s) return
  history.push(s)
  if (history.length > 60) history.shift()
  if (!first) future = []
  updateUndoButtons()
}
function updateUndoButtons() { $('btnUndo').disabled = history.length < 2; $('btnRedo').disabled = !future.length }
async function restore(json) {
  applying = true
  const target = JSON.parse(json)
  const ids = new Set(target.map((t) => t.id))
  canvas.discardActiveObject()
  for (const [id, g] of [...tiles]) if (!ids.has(id)) { canvas.remove(g); tiles.delete(id) }
  for (const t of target) {
    let g = tiles.get(t.id)
    if (!g) g = await addTile(t.id, t)
    else {
      const want = { ...NOCROP(), ...t.crop }, have = { ...NOCROP(), ...g.data.crop }
      if (JSON.stringify(want) !== JSON.stringify(have)) g = setCrop(g, want, false)
      g.set({ left: t.left, top: t.top, scaleX: t.scaleX, scaleY: t.scaleY }); g.setCoords()
    }
    canvas.bringObjectToFront(g)
  }
  clearGuides(); refreshTray(); refreshStatus(); canvas.requestRenderAll()
  applying = false
}
$('btnUndo').onclick = async () => { if (history.length < 2) return; future.push(history.pop()); await restore(history[history.length - 1]); updateUndoButtons(); markDirty() }
$('btnRedo').onclick = async () => { if (!future.length) return; const s = future.pop(); history.push(s); await restore(s); updateUndoButtons(); markDirty() }

function changed() { pushHistory(); refreshStatus(); markDirty() }

// ---------- canvas events ----------
function wireCanvas() {
  ensureHandles()
  canvas.on('object:moving', (e) => { snapMove(e.target); refreshStatus() })
  canvas.on('object:scaling', () => refreshStatus())
  canvas.on('object:modified', () => { clearGuides(); changed() })
  canvas.on('mouse:up', () => { clearGuides(); canvas.requestRenderAll() })
  canvas.on('selection:created', refreshSelection)
  canvas.on('selection:updated', refreshSelection)
  canvas.on('selection:cleared', refreshSelection)
  canvas.on('mouse:over', (e) => { if (e.target?.data?.id) $('stHover').textContent = specs.get(e.target.data.id)?.headline || '' })
  canvas.on('mouse:out', () => ($('stHover').textContent = ''))
  updateUndoButtons()
}
window.addEventListener('keydown', (e) => {
  if (!canvas || /INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName)) return
  const g = activeTile()
  const step = (e.shiftKey ? 20 : 2)
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); $('btnUndo').click(); return }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') { e.preventDefault(); $('btnRedo').click(); return }
  if (e.key === '+' || e.key === '=') return void $('btnZoomIn').click()
  if (e.key === '-') return void $('btnZoomOut').click()
  if (e.key === 'Escape') { canvas.discardActiveObject(); canvas.requestRenderAll(); return }
  if (!g) return
  if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); removeActive(); return }
  if (e.key === ']') return void $('btnFront').click()
  if (e.key === '[') return void $('btnBack').click()
  const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key]
  if (d) { e.preventDefault(); g.set({ left: g.left + d[0], top: g.top + d[1] }); g.setCoords(); canvas.requestRenderAll(); clearTimeout(window.__nudge); window.__nudge = setTimeout(changed, 350); refreshStatus() }
})

// ---------- saving ----------
async function autosave() {
  if (!canvas) return
  try {
    await api(`/api/editor/${date}/layout`, { layout: { tiles: snapshot().map((s, z) => ({ ...s, z })), tileCount: tiles.size } })
    setSaveChip('ok', 'Draft saved (PNG not exported yet)')
  } catch (e) { setSaveChip('bad', 'Autosave failed') }
}
async function exportPng() {
  canvas.discardActiveObject()
  clearGuides()
  // the red overlap warning is only for the editor screen: draw the normal border in the exported picture
  tiles.forEach((g) => { g.getObjects()[0].set({ stroke: '#d9d9e2', strokeWidth: 2 }); g.dirty = true })
  canvas.renderAll()
  const url = canvas.toDataURL({ format: 'png', multiplier: 1 })
  refreshStatus()
  const blob = await (await fetch(url)).blob()
  if (lastExportBlobUrl) URL.revokeObjectURL(lastExportBlobUrl)
  lastExportBlobUrl = URL.createObjectURL(blob)
  return url
}
async function saveCollage() {
  overlay('Saving the collage (3332×3744)…')
  try {
    await autosave()
    const url = await exportPng()
    await api(`/api/editor/${date}/export`, { png: url })
    dirty = false
    setSaveChip('ok', 'Saved ✓')
    toast('Collage saved. You can now download it or use it for delivery.', 'ok')
    return true
  } catch (e) { toast(`Could not save: ${e.message}`, 'bad'); return false } finally { overlay('') }
}
$('btnSave').onclick = saveCollage
$('btnDownload').onclick = async () => {
  await exportPng()
  const a = document.createElement('a')
  a.href = lastExportBlobUrl
  a.download = `ccsu-collage-${date}.png`
  a.click()
}
$('btnDeliver').onclick = () => {
  $('ovText').innerHTML = `<b>Use this collage for WhatsApp delivery?</b><br><br><span style="color:#8b97b3;font-size:13px">This marks your hand-arranged collage as the one the bot will post. The pipeline's own checks (such as readability) do not apply to this image. The previous delivery collage is kept as a backup.</span>
    <div class="modal-actions"><button class="btn" id="dNo">Cancel</button><button class="btn green" id="dYes">Yes, use it</button></div>`
  $('overlay').style.display = 'flex'
  $('dNo').onclick = () => overlay('')
  $('dYes').onclick = async () => {
    overlay('Preparing…')
    if (!(await saveCollage())) return
    try { const r = await api(`/api/editor/${date}/use-for-delivery`, { confirm: true }); toast(r.message, 'ok') } catch (e) { toast(e.message, 'bad') } finally { overlay('') }
  }
}

// read-only handle for diagnostics in the browser console
window.__editor = { get canvas() { return canvas }, get zoom() { return zoom }, tiles }

// ---------- start ----------
await loadDates()
await load()
