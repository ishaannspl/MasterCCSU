// Dashboard accept/reject -> the pipeline's own `review` command, bound to the exact source hash.
import path from 'node:path'
import fs from 'node:fs'
import { spawn } from 'node:child_process'

export function makeReview({ root, python, log }) {
  const runOnce = (args) =>
    new Promise((resolve, reject) => {
      const extra = process.platform !== 'win32' ? ['--config', 'config.server.json', '--collage-config', 'collage-config.server.json'] : []
      const proc = spawn(typeof python === 'function' ? python() : python, ['-m', 'ccsu_pipeline', ...args, ...extra], { cwd: root, env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } })
      let out = ''
      proc.stdout.on('data', (c) => (out += c))
      proc.stderr.on('data', (c) => (out += c))
      proc.on('error', reject)
      proc.on('close', (code) => resolve({ code, out }))
    })
  return async function reviewCandidate(date, id, decision) {
    const manifest = JSON.parse(fs.readFileSync(path.join(root, 'runs', date, 'manifest.json'), 'utf8'))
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
}
