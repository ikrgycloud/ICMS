// Real UI navigation audit. Mutations other than sign-in are explicitly blocked.
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright')
const out = path.resolve(process.env.QA_OUTPUT || '../docs/qa-evidence/ICMS-QA-2026-1129')
fs.mkdirSync(out, { recursive: true })
const roles = process.env.QA_ROLES?.split(',') || ['chairman','vice_chairman','campus_head','principal','vice_principal','dean_academics','dean_administration','dean_student_affairs','dean_rd_iqac','hod','professor','associate_professor','assistant_professor','lecturer','admissions','exam_controller','academic_coordinator','placement','librarian','grievance','discipline','finance_manager','accounts','hr_manager','hr_executive','admin_manager','it_manager','system_admin','maintenance','hostel_warden','transport','purchase','store','security','front_office','student','parent','alumni','external_auditor','governing_body','program_coordinator','academic_office','timetable_coordinator']
const results = []
const save = () => fs.writeFileSync(path.join(out, 'browser-navigation.json'), JSON.stringify(results, null, 2))
async function audit(browser, username) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const page = await context.newPage()
  page.setDefaultTimeout(12000)
  const errors = [], network = []
  page.on('pageerror', error => errors.push(error.message.slice(0, 300)))
  page.on('response', response => {
    if (response.url().includes('/api/')) network.push({ path: new URL(response.url()).pathname, status: response.status() })
  })
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url())
    if (!['127.0.0.1','localhost'].includes(url.hostname)) return route.abort()
    if (!['GET','HEAD'].includes(request.method()) && !url.pathname.endsWith('/auth/login')) return route.abort()
    return route.continue()
  })
  const record = { role: username, login: 'NOT TESTED', pages: [], errors }
  results.push(record)
  try {
    await page.goto(process.env.QA_WEB || 'http://127.0.0.1:5198')
    await page.getByRole('button', { name: /sign in/i }).first().click()
    await page.locator('input[autocomplete="username"]').fill(process.env.QA_ALIASES ? 'demo-' + username.replaceAll('_', '-') : username)
    await page.locator('input[autocomplete="current-password"]').fill(process.env.QA_ALIASES ? 'Demo@2026!' : 'demo123')
    await page.locator('button.auth-submit').click()
    await page.locator('.app').waitFor({ timeout: 25000 })
    record.login = 'PASS'
    const labels = await page.locator('aside.sidebar .nav-item').allTextContents()
    for (let index = 0; index < labels.length; index++) {
      const item = { navigation: labels[index].trim(), result: 'NOT TESTED', controls: [] }
      record.pages.push(item)
      const start = Date.now(), networkStart = network.length, errorStart = errors.length
      try {
        const button = page.locator('aside.sidebar .nav-item').nth(index)
        if (await button.isDisabled()) { item.result = 'BLOCKED'; item.reason = 'Navigation disabled for role'; continue }
        await button.click()
        await page.waitForTimeout(500)
        await page.locator('.spinner').waitFor({ state: 'hidden', timeout: 8000 }).catch(() => {})
        item.route = new URL(page.url()).hash
        item.controls = await page.locator('main button:visible, .content button:visible, main input:visible, .content input:visible, main select:visible, .content select:visible, main textarea:visible, .content textarea:visible').evaluateAll(elements => elements.map(element => ({
          tag: element.tagName.toLowerCase(), label: element.getAttribute('aria-label') || element.innerText?.trim().slice(0, 120) || element.getAttribute('placeholder') || element.getAttribute('type') || '',
          disabled: !!element.disabled, business_action_tested: false
        })))
        item.alerts = await page.locator('[role="alert"]:visible, .calendar-banner.warn:visible, .institute-error:visible').allTextContents()
        item.network = network.slice(networkStart)
        item.result = item.network.some(event => event.status >= 500) || errors.length > errorStart ? 'FAIL' : item.alerts.length || item.network.some(event => event.status >= 400) ? 'NEEDS REVIEW' : 'PASS'
        item.meaning = 'Navigation/render only; business controls remain NOT TESTED unless covered separately'
      } catch (error) { item.result = 'FAIL'; item.reason = error.message.split('\n')[0] }
      item.elapsed_ms = Date.now() - start
      save()
    }
    await page.screenshot({ path: path.join(out, `${username}-desktop.png`), fullPage: false })
    await page.setViewportSize({ width: 390, height: 844 })
    record.mobile_document_overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)
  } catch (error) { record.login = 'FAIL'; record.reason = error.message.split('\n')[0] }
  finally { save(); await context.close(); console.log(`AUDITED ${username}: ${record.pages.length} navigation entries`) }
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    let cursor = 0
    await Promise.all(Array.from({ length: 3 }, async () => {
      while (cursor < roles.length) { const role = roles[cursor++]; await audit(browser, role) }
    }))
  } finally { await browser.close(); save() }
})().catch(error => { console.error(error.message); process.exitCode = 1 })
