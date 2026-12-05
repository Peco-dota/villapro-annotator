// Browser test of accounts & permissions against a fresh test server (tests/e2e/server.sh).
//   cd tests/e2e && npm install && node ui.js [base_url] [screenshot_dir]
// Env: CHROME (path to Chrome), SLOW (multiply waits, e.g. 4 under arm64 emulation),
//      SKIP_TRT=1 to skip the TensorRT conversion (needs an NVIDIA GPU, takes minutes).
//
// Every user browses in its own isolated browser session. Besides the explicit checks, any 403 the
// UI receives while a restricted user clicks around their allowed modules is a failure: the UI must
// never call endpoints the user may not use.
const puppeteer = require('puppeteer-core')
const fs = require('fs')
const BASE = process.argv[2] || 'http://localhost:8030'
const SHOTS = process.argv[3] || require('os').tmpdir()
const CHROME = process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const SLOW = +process.env.SLOW || 1
const SVC = 'ui_gate'
let passed = 0, failed = 0
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); c ? passed++ : failed++ }
const sleep = ms => new Promise(r => setTimeout(r, ms * SLOW))

async function api(path, method = 'GET', tok, body) {
  const r = await fetch(BASE + path, { method, headers: { 'Content-Type': 'application/json', ...(tok ? { Authorization: 'Bearer ' + tok } : {}) }, body: body ? JSON.stringify(body) : undefined })
  return { status: r.status, json: await r.json().catch(() => null) }
}
const token = async (u, p) => (await api('/api/auth/login', 'POST', null, { username: u, password: p })).json?.access_token

let browser
const forbidden = []          // 403s seen by the UI in the current session
async function session(u, p) {
  const ctx = await browser.createBrowserContext()
  const page = await ctx.newPage()
  await page.setViewport({ width: 1400, height: 1000 })
  page.on('response', r => { if (r.status() === 403) forbidden.push(`${u}: ${r.request().method()} ${r.url().replace(BASE, '')}`) })
  page.on('dialog', d => d.accept(page._promptAnswer))
  await page.goto(BASE + '/login', { waitUntil: 'networkidle0' })
  await page.type('input[type=text], input:not([type])', u)
  await page.type('input[type=password]', p)
  await page.keyboard.press('Enter')
  try { await page.waitForFunction(() => location.pathname !== '/login', { timeout: 15000 * SLOW }) }
  catch { await page.screenshot({ path: `${SHOTS}/login_failed_${u}.png` }); throw new Error('login failed for ' + u) }
  await sleep(1500)
  return page
}
const text = p => p.evaluate(() => document.body.innerText)
const nav = p => p.$$eval('aside button', bs => bs.map(b => b.innerText.split('\n')[0].trim()))
const buttons = p => p.$$eval('button', bs => bs.map(b => b.innerText.trim()).filter(Boolean))
// exact label match after dropping a leading icon ("■  Stop" → "Stop"), so "Rec" ≠ "Receiver"
const has = (list, label) => list.some(b => b === label || b.replace(/^[^A-Za-z0-9-]+/, '').trim() === label)
async function click(p, label) {
  const found = await p.evaluate(l => {   // exact text, then text without leading icon
    const all = [...document.querySelectorAll('button')], t = b => b.innerText.trim()
    const b = all.find(b => t(b) === l) || all.find(b => t(b).replace(/^[^A-Za-z0-9-]+/, '').trim() === l)
    if (b) b.click(); return !!b
  }, label)
  if (!found) throw new Error('no button ' + label)
  await sleep(800)
}
// Preview is on/off per service (shared by all users), so only toggle it when it isn't showing
async function openPreview(p) {
  if (!(await text(p)).includes('Live Preview')) await click(p, 'Preview')
}
async function tab(p, name) { await p.goto(`${BASE}/?tab=${name}`, { waitUntil: 'domcontentloaded' }); await sleep(3000) }   // live streams never go network-idle
function noForbidden(who) {
  const mine = forbidden.filter(f => f.startsWith(who + ':'))
  ok(mine.length === 0, `${who}: UI made no forbidden (403) calls${mine.length ? ' — ' + mine.slice(0, 4).join(', ') : ''}`)
}
async function userRow(p, name) {   // the user's row in Settings → Users
  return p.evaluateHandle(n => [...document.querySelectorAll('#users .rounded-lg')].find(r => r.innerText.split('\n')[0].trim().startsWith(n)), name)
}
async function rowClick(p, name, label) {
  const row = await userRow(p, name)
  await row.evaluate((r, l) => [...r.querySelectorAll('button')].find(b => b.innerText.trim() === l).click(), label)
  await sleep(1000)
}

;(async () => {
  browser = await puppeteer.launch({ executablePath: CHROME, headless: 'new', protocolTimeout: 0 })
  const ADM = await token('admin', 'villapro-2026')
  ok(!!ADM, 'admin logs in with villapro-2026')

  // fixtures: a running video service with a gate line + counter; a trained model for TensorRT
  await api('/api/detection/services', 'POST', ADM, { name: SVC, input_mode: 'video', video_path: '/villapro-data/videos/gate.mp4', video_loop: true, model_path: '/villapro-data/models/ultimate_best_yolo26n.pt', gate_trigger_mode: 'line', gate_line: [0.1, 0.5, 0.9, 0.5], gate_line_side: [0.5, 0.8] })
  await api('/api/counting/services', 'POST', ADM, { name: SVC + '_counter', source_service: SVC })
  await api(`/api/detection/services/${SVC}/start`, 'POST', ADM)
  await api(`/api/counting/services/${SVC}_counter/start`, 'POST', ADM)
  const train = SKIP_TRT() ? null : (await api('/api/datasets/train', 'POST', ADM, { data_yaml: '/villapro-data/datasets/tiny/data.yaml', model: '/villapro-data/models/yolo26n.pt', epochs: 1, batch: 4, imgsz: 320, run_name: 'ui_trt' })).json
  for (const [u, perms] of [['viewer', ['detection_view']], ['dataman', ['data']], ['trainer', ['train']], ['recman', ['recordings']], ['fileman', ['files']], ['nobody', []]])
    await api('/api/auth/users', 'POST', ADM, { username: u, password: 'secret1', permissions: perms })
  await api('/api/projects/create', 'POST', await token('dataman', 'secret1'), { name: 'ui_proj', image_folders: ['/villapro-data/datasets/tiny/val/images'], classes: ['car', 'car_rear'] })   // default location = user's own projects folder

  // ── admin: Users screen — create, edit, password, role ──
  let p = await session('admin', 'villapro-2026')
  ok((await nav(p)).length === 8, 'admin sees all 8 modules')
  await p.goto(BASE + '/settings', { waitUntil: 'networkidle0' }); await sleep(800)
  const create = async (name, pw, perms) => {
    const inputs = await (await p.$('#users')).$$('input[type=text], input:not([type]), input[type=password]')
    await inputs[0].click({ clickCount: 3 }); await inputs[0].type(name); await inputs[1].type(pw)
    await p.evaluate(want => {
      for (const l of document.querySelector('#users').querySelectorAll('label')) {
        const cb = l.querySelector('input[type=checkbox]'); if (!cb || l.closest('.rounded-lg')) continue
        if (cb.checked !== want.some(w => l.innerText.startsWith(w))) cb.click()
      }
    }, perms)
    await click(p, 'Create User'); await sleep(1000)
  }
  await create('operator', 'secret1', ['Detection – view', 'Detection – start'])
  await create('technik', 'secret1', ['Detection – view', 'Detection – start', 'Detection – create', 'Recordings'])
  let users = (await api('/api/auth/users', 'GET', ADM)).json
  ok(JSON.stringify(users.find(u => u.username === 'operator')?.permissions) === '["detection_view","detection_control"]', 'operator created through the form with view + start/stop')
  await create('operator', 'secret1', ['Detection – view'])
  ok((await text(p)).includes('already exists'), 'duplicate username → "already exists"')
  await p.reload({ waitUntil: 'networkidle0' }); await sleep(800)

  // Edit → tick "Detection – start / stop" for viewer → Save
  await rowClick(p, 'viewer', 'Edit')
  const vrow = await userRow(p, 'viewer')
  await vrow.evaluate(r => [...r.querySelectorAll('label')].find(l => l.innerText.startsWith('Detection – start')).querySelector('input').click())
  await vrow.evaluate(r => [...r.querySelectorAll('button')].find(b => b.innerText.trim() === 'Save').click())
  await sleep(1200)
  users = (await api('/api/auth/users', 'GET', ADM)).json
  ok(users.find(u => u.username === 'viewer').permissions.includes('detection_control'), 'Edit → Save adds a permission')
  await api('/api/auth/users/viewer', 'PATCH', ADM, { permissions: ['detection_view'] })   // back to view-only

  // Password button → prompt → new password works, old does not
  p._promptAnswer = 'newpass9'
  await rowClick(p, 'nobody', 'Password'); await sleep(800)
  ok(!!(await token('nobody', 'newpass9')) && !(await token('nobody', 'secret1')), 'Password button sets a new password (old one stops working)')
  p._promptAnswer = undefined

  // Role → Administrator and back
  await rowClick(p, 'technik', 'Edit')
  let trow = await userRow(p, 'technik')
  await trow.evaluate(r => { const s = r.querySelector('select'); s.value = 'admin'; s.dispatchEvent(new Event('change', { bubbles: true })) })
  await sleep(300)
  await trow.evaluate(r => [...r.querySelectorAll('button')].find(b => b.innerText.trim() === 'Save').click())
  await sleep(1200)
  ok((await api('/api/auth/users', 'GET', ADM)).json.find(u => u.username === 'technik').role === 'admin', 'Edit → role Administrator saved')
  let tp = await session('technik', 'secret1')
  ok((await nav(tp)).length === 8, 'technik as administrator sees all modules')
  await tp.goto(BASE + '/settings', { waitUntil: 'networkidle0' }); await sleep(800)
  ok((await text(tp)).includes('Create User'), 'technik as administrator sees the Users screen')
  await tp.browserContext().close()
  await p.reload({ waitUntil: 'networkidle0' }); await sleep(800)
  await rowClick(p, 'technik', 'Edit')
  trow = await userRow(p, 'technik')
  await trow.evaluate(r => { const s = r.querySelector('select'); s.value = 'user'; s.dispatchEvent(new Event('change', { bubbles: true })) })
  await sleep(300)
  await trow.evaluate(r => [...r.querySelectorAll('button')].find(b => b.innerText.trim() === 'Save').click())
  await sleep(1200)
  const tech = (await api('/api/auth/users', 'GET', ADM)).json.find(u => u.username === 'technik')
  ok(tech.role === 'user' && tech.permissions.length === 4, 'role back to User keeps the 4 permissions')
  noForbidden('admin')
  await p.browserContext().close()

  // wait for the service to run
  for (let i = 0; i < 60; i++) { if ((await api(`/api/detection/services/${SVC}/status`, 'GET', ADM)).json?.state === 'running') break; await sleep(2000) }

  // ── viewer: watch only ──
  p = await session('viewer', 'secret1')
  ok(JSON.stringify(await nav(p)) === '["Detection"]', 'viewer: only the Detection module')
  await tab(p, 'detection')
  let b = await buttons(p)
  ok(!has(b, 'Start') && !has(b, 'Stop') && !has(b, 'Rec') && !has(b, 'Debug') && !has(b, 'Dataset') && !has(b, 'Reset') && !b.includes('⋯') && !has(b, 'Add Service'),
    'viewer: no Start/Stop/Rec/Debug/Dataset/Reset/⋯/Add Service ' + JSON.stringify(b))
  await openPreview(p); await sleep(4000)
  const t = await text(p)
  ok(t.includes('Live Preview'), 'viewer opens the live preview')
  const imgOk = await p.evaluate(() => [...document.querySelectorAll('img')].some(i => i.src.includes('mjpeg') && i.naturalWidth > 0))
  ok(imgOk, 'viewer sees live video frames in the preview')
  b = await buttons(p)
  ok(!has(b, '-5s') && !has(b, 'Draw gate line'), 'viewer: no video controls, no gate-line drawing')
  await p.screenshot({ path: `${SHOTS}/viewer_preview.png` })
  noForbidden('viewer')
  // permission removed while logged in → gone after reload
  await api('/api/auth/users/viewer', 'PATCH', ADM, { permissions: [] })
  await p.goto(BASE + '/', { waitUntil: 'domcontentloaded' }); await sleep(3000)
  ok((await text(p)).includes('no modules assigned'), 'viewer loses Detection after admin removes the permission (no re-login)')
  await p.browserContext().close()

  // ── operator: start/stop + video controls, but no configuration ──
  p = await session('operator', 'secret1')
  await tab(p, 'detection')
  b = await buttons(p)
  ok(has(b, 'Stop') && has(b, 'Rec') && has(b, 'Reset'), 'operator: Stop, Rec, counter Reset visible')
  ok(!has(b, 'Debug') && !has(b, 'Dataset') && !has(b, 'Add Service'), 'operator: no Debug/Dataset/Add Service')
  await click(p, '⋯')
  b = await buttons(p)
  ok(has(b, 'Relaunch') && !has(b, 'Edit config') && !has(b, 'Remove') && !has(b, 'Duplicate'), 'operator ⋯ menu: Relaunch only')
  await p.keyboard.press('Escape'); await p.mouse.click(5, 5); await sleep(500)
  // the video keeps running, so a car may be counted right after the reset — check the reset time instead of count 0
  const before = (await api(`/api/counting/services/${SVC}_counter/status`, 'GET', ADM)).json?.last_reset
  await sleep(1100)
  await click(p, 'Reset'); await sleep(1000)
  const after = (await api(`/api/counting/services/${SVC}_counter/status`, 'GET', ADM)).json?.last_reset
  ok(after && after !== before, `operator resets the counter from the UI (last_reset ${before} → ${after})`)
  await openPreview(p); await sleep(3000)
  b = await buttons(p)
  ok(has(b, '-5s') && !has(b, 'Draw gate line'), 'operator: video controls yes, gate-line drawing no')
  await click(p, '⏸'); await sleep(1200)
  ok((await api(`/api/detection/services/${SVC}/video/state`, 'GET', ADM)).json?.paused === true, 'operator pauses the video from the UI')
  await click(p, '▶'); await sleep(800)
  noForbidden('operator')
  await p.browserContext().close()

  // ── technik: full detection management ──
  p = await session('technik', 'secret1')
  ok(JSON.stringify(await nav(p)) === '["Detection","Recordings","Debug Logs"]', 'technik: Detection, Recordings, Debug Logs')
  await tab(p, 'detection')
  b = await buttons(p)
  ok(has(b, 'Add Service') && has(b, 'Debug') && has(b, 'Dataset'), 'technik: Add Service, Debug, Dataset visible')
  await click(p, '⋯')
  b = await buttons(p)
  ok(has(b, 'Edit config') && has(b, 'Duplicate') && has(b, 'Remove'), 'technik ⋯ menu: Edit config / Duplicate / Remove')
  await p.mouse.click(5, 5); await sleep(500)
  await openPreview(p); await sleep(3000)
  ok(has(await buttons(p), 'Edit') || (await text(p)).includes('Line set'), 'technik: gate-line controls visible')
  await tab(p, 'recordings'); await tab(p, 'debug-logs')
  noForbidden('technik')
  await p.browserContext().close()

  // ── data user: annotate a project ──
  p = await session('dataman', 'secret1')
  ok(JSON.stringify(await nav(p)) === '["Annotate","Merge Datasets","Augment"]', 'data user: Annotate, Merge, Augment')
  await tab(p, 'annotate')
  ok((await text(p)).includes('ui_proj'), 'data user sees their project in Recent Projects')
  await p.evaluate(() => [...document.querySelectorAll('button')].find(b => b.innerText.includes('ui_proj')).click())
  await p.waitForFunction(() => location.pathname === '/annotate', { timeout: 20000 * SLOW }).catch(() => {})
  await sleep(4000)
  ok((await p.evaluate(() => location.pathname)) === '/annotate' && (await p.evaluate(() => document.querySelectorAll('canvas, img').length)) > 0, 'data user opens the annotation editor with images')
  await p.screenshot({ path: `${SHOTS}/dataman_annotate.png` })
  await tab(p, 'merge'); await tab(p, 'augment')
  noForbidden('dataman')
  await p.browserContext().close()

  // ── recordings / files users ──
  p = await session('recman', 'secret1')
  ok(JSON.stringify(await nav(p)) === '["Recordings","Debug Logs"]', 'recordings user: Recordings, Debug Logs')
  await tab(p, 'recordings'); await tab(p, 'debug-logs')
  noForbidden('recman')
  await p.browserContext().close()
  p = await session('fileman', 'secret1')
  ok(JSON.stringify(await nav(p)) === '["Files"]', 'files user: Files only')
  await tab(p, 'files')
  ok((await text(p)).includes('villapro-data') || (await text(p)).includes('/'), 'files user sees the file browser')
  noForbidden('fileman')
  await p.browserContext().close()

  // ── trainer: TensorRT conversion from Training History ──
  if (train) {
    for (let i = 0; i < 180; i++) { const j = (await api(`/api/datasets/jobs/${train.job_id}`, 'GET', ADM)).json; if (['done', 'failed'].includes(j?.status)) break; await sleep(5000) }
    p = await session('trainer', 'secret1')
    ok(JSON.stringify(await nav(p)) === '["Train Model"]', 'trainer: Train Model only')
    await tab(p, 'train')
    ok((await text(p)).includes('ui_trt'), 'trainer sees the finished run in Training History')
    await p.evaluate(() => {
      const row = [...document.querySelectorAll('tr')].find(r => r.innerText.includes('ui_trt'))
      ;[...row.querySelectorAll('button')].find(b => b.innerText.includes('Convert to TensorRT')).click()
    })
    await sleep(3000)
    ok((await text(p)).includes('Converting'), 'trainer starts TensorRT conversion (spinner shown)')
    let done = false
    for (let i = 0; i < 120 && !done; i++) { await sleep(10000); done = (await text(p)).includes('✓ TensorRT') }
    ok(done, 'TensorRT conversion finishes (✓ TensorRT)')
    const h = (await api('/api/datasets/train/history', 'GET', ADM)).json.find(e => e.run_name === 'ui_trt')
    ok(h?.engine_model?.endsWith('.engine'), 'history records the .engine file: ' + h?.engine_model)
    await p.screenshot({ path: `${SHOTS}/trainer_trt.png` })
    noForbidden('trainer')
    await p.browserContext().close()
  } else console.log('SKIP TensorRT conversion (SKIP_TRT=1)')

  // ── no permissions; delete a user ──
  p = await session('nobody', 'newpass9')
  ok((await text(p)).includes('no modules assigned'), 'user without permissions sees the explanation')
  await p.browserContext().close()
  p = await session('admin', 'villapro-2026')
  await p.goto(BASE + '/settings', { waitUntil: 'networkidle0' }); await sleep(800)
  const opTok = await token('operator', 'secret1')
  await rowClick(p, 'operator', 'Delete'); await sleep(1000)
  ok(!(await text(p)).includes('operator'), 'Delete removes the user from the list')
  ok((await api('/api/detection/services', 'GET', opTok)).status === 401, 'deleted user is locked out immediately')
  const adminRow = await userRow(p, 'admin')
  ok(!(await adminRow.evaluate(r => [...r.querySelectorAll('button')].some(b => b.innerText.trim() === 'Delete'))), 'own account has no Delete button')
  await p.browserContext().close()

  await api(`/api/counting/services/${SVC}_counter/stop`, 'POST', ADM)
  await api(`/api/detection/services/${SVC}/stop`, 'POST', ADM)
  await browser.close()
  console.log(`\nui.js: ${passed} passed, ${failed} failed`)
  process.exit(failed ? 1 : 0)
})().catch(async e => { console.error(e); try { await browser.close() } catch {} ; process.exit(1) })

function SKIP_TRT() { return process.env.SKIP_TRT === '1' }
