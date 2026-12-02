// Inspect the existing demo account without mutating academic records.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    const login = await page.request.post('http://localhost:8081/api/auth/login', {
      data: { username: 'demo-associate-professor', password: 'Demo@2026!' }
    })
    assert(login.ok())
    const session = await login.json()
    await page.goto('http://localhost:8081')
    await page.evaluate(({ token, user }) => {
      localStorage.setItem('icms_token', token)
      localStorage.setItem('icms_user', JSON.stringify(user))
    }, session)
    const homeResponse = page.waitForResponse(response => response.url().includes('/faculty/home') && response.status() === 200)
    await page.reload()
    const home = await (await homeResponse).json()
    await page.locator('.prof-overview').waitFor()
    assert.equal(await page.locator('.associate-home').count(), 0)
    const stat = page.locator('.prof-stat').first()
    assert.equal(Number(await stat.locator('b').innerText()), home.kpis.assigned_courses)
    assert.equal(await page.locator('.prof-stat-grid').evaluate(el => getComputedStyle(el).display), 'grid')
    await stat.click()
    await page.getByRole('heading', { name: 'My Courses and Sections', exact: true }).waitFor()
    assert.equal(await page.locator('.prof-sections-modal tbody tr').count(), home.sections.length || 1)
    await page.getByRole('button', { name: 'Close', exact: true }).click()
    await page.screenshot({ path: '../demo-data/associate-dashboard-desktop.png', fullPage: true })
    await page.setViewportSize({ width: 390, height: 844 })
    assert(await page.locator('.prof-overview').evaluate(el => el.scrollWidth <= el.clientWidth + 1))
    await page.screenshot({ path: '../demo-data/associate-dashboard-mobile.png', fullPage: true })
    console.log(`PASS: styled dashboard, ${home.kpis.assigned_courses} assigned courses match API, ${home.sections.length} section rows, details modal, mobile layout`)
  } finally { await browser.close() }
})().catch(error => { console.error(error); process.exitCode = 1 })
