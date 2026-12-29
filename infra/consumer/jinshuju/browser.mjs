// Read-only worker. Never print account details or browser errors.
import { createServer } from 'node:net'
import { recentWindow, responseBlock, restriction } from './reader-policy.mjs'
import { chromium } from 'playwright-core'
import { mkdir, writeFile, rm, access } from 'node:fs/promises'
import { join } from 'node:path'

const mode = process.argv[2]
const forms = new Set((mode === 'serve' ? process.env.JSJ_FORMS : process.env.JSJ_FORM)?.split(' '))
const recent = recentWindow()
const dir = process.env.STATE_DIRECTORY
const origin = 'https://next.jinshuju.net'
if (!['login', 'serve'].includes(mode) || !forms.size || [...forms].some(f => !/^[A-Za-z0-9_-]{1,128}$/.test(f)) || !dir) process.exit(1)
const profile = join(dir, 'profile')
const halted = join(dir, 'login-required')
const checkPage = (url,form) => {
  const u = new URL(url)
  return u.origin === origin && (u.pathname === '/forms/' + form || u.pathname.startsWith('/forms/' + form + '/views/'))
}
const fail = code => { throw Object.assign(new Error('reader failed'), { safe:code }) }
const table = async (page, form, full) => {
  const header = page.getByRole('columnheader')
  await header.filter({hasText:'交易状态'}).first().waitFor({ timeout:14000 })
  const labels=await header.evaluateAll(els => els.map(e=>[Number(e.getAttribute('aria-colindex')),e.textContent.trim()]))
  const fields=['序号','应付金额','优惠金额','交易号','交易状态','支付渠道','AI 分析服务','扩展属性']
  const keys=fields.map(field=>{
    const columns=labels.filter(([,name])=>name===field)
    if (columns.length!==1 || !columns[0][0]) fail('UNKNOWN_COLUMNS')
    return columns[0][0]
  })
  const grid=page.getByRole('gridcell')
  await grid.first().waitFor({timeout:9000})
  if(!checkPage(page.url(),form)) fail('WRONG_FORM')
  const viewport = page.getByRole('grid')
  const rows = new Map()
  let total, window
  // 金数据 virtualises the data rows. Scan in overlapping viewports and require the pinned total.
  await viewport.evaluate(el => { el.scrollTop = 0 })
  for (;;) {
    const slice = await viewport.evaluate((grid, ids) => {
      const entries = []
      let count
      for (const row of grid.querySelectorAll('[role=row]')) {
        const cells = [...row.querySelectorAll('[role=gridcell]')]
        if (!cells.length) continue
        const values = ids.map(id => cells.find(c => Number(c.getAttribute('aria-colindex')) === id)?.innerText.trim())
        const [index, due, discount, trade, status, channel, product, reference] = values
        const summary = index?.match(/^数据总数\s+([0-9,]+)$/)
        if (summary && !trade && !status && !channel && !reference) {
          count = Number(summary[1].replaceAll(',', ''))
          continue
        }
        if (values.some(v => v === undefined)) continue
        const serial = index.split('\n')[0].trim()
        entries.push({serial, due, discount, trade, status, channel, product, reference})
      }
      return {entries, count, top: grid.scrollTop, height: grid.clientHeight, bottom: grid.scrollHeight}
    }, keys)
    if (slice.count === undefined || (total !== undefined && total !== slice.count)) fail('GRID_CHANGED')
    if (total === undefined) {
      window = recent(form, slice, full)
      if (window.skip) return null
    }
    total = slice.count
    for (const row of slice.entries) {
      if (rows.has(row.serial) && JSON.stringify(rows.get(row.serial)) !== JSON.stringify(row)) fail('GRID_CHANGED')
      rows.set(row.serial, row)
    }
    if (rows.size === total) break
    if (!slice.height || slice.top + slice.height >= slice.bottom - 1 || rows.size > total) fail('INCOMPLETE_GRID')
    await viewport.evaluate(el => new Promise(resolve => {
      el.scrollTop += Math.max(1, Math.floor(el.clientHeight * 0.7))
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    }))
    if (await viewport.evaluate(el => el.scrollTop) <= slice.top) fail('NO_SCROLL')
  }
  if (!checkPage(page.url(),form)) fail('WRONG_FORM')
  window.commit?.()
  return [...rows.values()]
}
let ctx, blocked
const tabs = new Map()
async function launch() {
  await mkdir(profile,{recursive:true, mode:0o700})
  ctx=await chromium.launchPersistentContext(profile,{
    executablePath:'/opt/google/chrome/chrome',chromiumSandbox:true,headless:mode !== 'login',acceptDownloads:false,
    locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:mode==='login' ? null : {width:1760,height:900},args:['--restore-last-session', '--disable-gpu', ...(mode==='login' ? ['--window-position=0,0','--window-size=1240,840'] : [])],timeout:22000,
  })
  ctx.on('close',()=>{ctx=undefined;tabs.clear()})
  tabs.clear()
  if (mode === 'serve') {
    console.log('JSJ_BROWSER ready')
    for (const tab of ctx.pages()) {
      const form = [...forms].find(f=>checkPage(tab.url(),f))
      if (form && !tabs.has(form)) tabs.set(form,tab)
    }
    ctx.on('response', response => {
      if (blocked) return
      const reason = responseBlock(response.status(),response.request().resourceType(),response.url())
      if (reason) {
        blocked = reason
        void report({safe:reason})
      }
    })
  }
}

const navigation = {waitUntil:'domcontentloaded',timeout:25000}

async function update(page,form) {
  if (!checkPage(page.url(),form)) fail('ACCESS_DENIED')
  const risk = restriction(await page.locator('body').innerText({timeout:3000}))
  if (risk) fail(risk)
  const refresh = page.getByRole('button',{name:/^(刷新|刷新数据|刷新表格)$/})
  if (await refresh.count() === 1 && await refresh.isVisible()) {
    // Only observe the result of the visible action, not undocumented endpoints or response bodies.
    const [result] = await Promise.all([
      page.waitForResponse(r => ['fetch','xhr'].includes(r.request().resourceType()) &&
        new URL(r.url()).origin === origin && r.ok(), {timeout:12000}),
      refresh.click({timeout:4000}),
    ])
    await result.finished()
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))))
    return 'button'
  }
  await page.reload(navigation)
  return 'reload'
}

async function read(form,full) {
  const url=origin+'/forms/'+form
  let page=tabs.get(form)
  if(mode==='login'){
    page=ctx.pages()[0] ?? await ctx.newPage()
    await page.goto('https://jinshuju.net/signin',navigation)
  } else if (!page || page.isClosed()) {
    page=ctx.pages().find(p => p.url()==='about:blank' && ![...tabs.values()].includes(p)) ?? await ctx.newPage()
    tabs.set(form,page)
    await page.goto(url,navigation)
    console.log('JSJ_PAGE action=open tabs='+tabs.size)
  } else {
    const action = await update(page,form)
    console.log('JSJ_PAGE action='+action+' tabs='+tabs.size)
  }
  const signingIn=()=>new URL(page.url()).pathname.startsWith('/signin') || new URL(page.url()).hostname==='open.weixin.qq.com'
  if(mode==='login'){
    if(signingIn()) {
      await page.getByText('手机号登录',{exact:true}).click({timeout:10000})
      // Login can finish in a new tab. Leave the official UI alone until the user finishes.
      await new Promise((resolve,reject) => {
        const check = () => {
          const done = ctx.pages().some(tab => {
            const { origin: site, pathname } = new URL(tab.url())
            return (site === origin && !pathname.startsWith('/signin')) ||
              (site === 'https://jinshuju.net' && pathname === '/home')
          })
          if (done) { clearInterval(timer); resolve() }
        }
        const timer = setInterval(check, 1500)
        ctx.once('close', () => { clearInterval(timer); reject(new Error('closed')) })
      })
    }

    const signed = ctx.pages().find(t => new URL(t.url()).origin === origin) ?? page
    for(const tab of ctx.pages()) if(tab!==signed) await tab.close()
    page=signed
    await page.goto(url,navigation)
  }
  if(signingIn()) fail('LOGIN_REQUIRED')
  if (blocked) fail(blocked)
  await Promise.race([
    page.getByRole('columnheader').filter({hasText:'交易状态'}).first().waitFor({timeout:12500}),
    page.getByText('微信扫码登录',{exact:true}).waitFor({timeout:12500}),
    page.getByText('暂无数据',{exact:true}).first().waitFor({timeout:12500}),
  ]).catch(()=>{})
  if(signingIn() || await page.getByText('微信扫码登录',{exact:true}).isVisible()) fail('LOGIN_REQUIRED')
  if (blocked) fail(blocked)
  if(!checkPage(page.url(),form)) fail('ACCESS_DENIED')
  const risk = restriction(await page.locator('body').innerText({timeout:2500}))
  if (risk) fail(risk)
  let rows
  if(!await page.getByRole('columnheader').count()){
    const text = await page.locator('body').innerText({timeout:2500})
    if(/登录|登 录|扫码/.test(text)) fail('LOGIN_REQUIRED')
    if(/权限|授权|无权|访问受限/.test(text)) fail('ACCESS_DENIED')
    if(!/暂无数据/.test(text)) fail('NO_GRID')
    rows=[]
  } else {
    rows=await table(page,form,full)
  }
  if(blocked) fail(blocked)
  return rows
}

async function serve(form, full) {
  if (await access(halted).then(()=>true,()=>false)) fail('PAUSED')
  if (blocked) fail(blocked)
  if (!ctx) await launch()
  try {
    const rows = await read(form,full)
    return rows === null ? {form,unchanged:true} : {form,rows}
  } catch (error) {
    if (blocked) fail(blocked)
    throw error
  }
}

async function report(error) {
  const reason = error.safe ?? (error.name === 'TimeoutError' ? 'PAGE_TIMEOUT' : 'READ_FAILED')
  if (['LOGIN_REQUIRED','ACCESS_DENIED','CHALLENGE','RATE_LIMIT'].includes(reason)) {
    await writeFile(halted, reason+'\n', {mode:0o600})
    blocked = reason
    if (mode === 'serve') await ctx?.close()
  }
  console.error('JSJ_READER '+reason, error.stack ?? error)
}

if (mode === 'login') {
  try {
    await launch()
    const rows = await read(process.env.JSJ_FORM,true)
    if (!rows.length) fail('EMPTY_GRID')
    await rm(halted,{force:true})
    console.log('ACCESS_OK rows='+rows.length)
  } catch (error) {
    await report(error)
    process.exitCode = 1
  } finally {await ctx?.close()}
} else {
  // systemd owns the root-only Unix socket. The browser never receives database credentials.
  let busy = false
  const server = createServer(socket => {
    socket.on('error',()=>socket.destroy())
    socket.setTimeout(65000,()=>socket.destroy())
    let input = ''
    function request(chunk) {
      input += chunk.toString('ascii')
      if (input.length > 150) return socket.destroy()
      if (!input.endsWith('\n')) return
      socket.off('data',request)
      const [form,scan,extra] = input.trim().split(' ')
      if (busy || !forms.has(form) || extra || !['recent','full'].includes(scan)) return socket.destroy()
      busy = true
      const watchdog = setTimeout(()=>process.exit(1),62000)
      serve(form,scan==='full').then(
        value => socket.end(JSON.stringify(value)+'\n'),
        async error => {await report(error);socket.end()},
      ).finally(()=>{clearTimeout(watchdog);busy=false})
    }
    socket.on('data',request)
  })
  server.listen({fd:3})
  process.on('SIGTERM',async()=>{server.close();await ctx?.close();process.exit(0)})
}
