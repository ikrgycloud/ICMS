const assert = require('node:assert/strict')
const fs = require('node:fs')
const { chromium } = require('playwright')
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage({ acceptDownloads: true })
    const login = await page.request.post('http://localhost:8081/api/auth/login', {
      data: { username: 'demo-associate-professor', password: 'Demo@2026!' }
    })
    assert(login.ok())
    const session = await login.json()
    await page.goto('http://localhost:8081')
    await page.evaluate(({ token, user }) => {
      localStorage.setItem('icms_token', token); localStorage.setItem('icms_user', JSON.stringify(user))
    }, session)
    await page.reload()
    const scheduleResponse = page.waitForResponse(response => response.url().includes('/faculty/schedule?') && response.ok())
    await page.getByText('My Schedule', { exact: true }).first().click()
    const schedule = await (await scheduleResponse).json()
    const pdfResponse = page.waitForResponse(response => response.url().includes('/faculty/schedule/download?'))
    const downloaded = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Download timetable (PDF)', exact: true }).click()
    const response = await pdfResponse
    assert.equal(response.status(), 200)
    assert(response.headers()['content-type'].includes('application/pdf'))
    const download = await downloaded
    assert.equal(download.suggestedFilename(), `faculty-timetable-${schedule.week_start}.pdf`)
    await download.saveAs('../demo-data/faculty-timetable-browser.pdf')
    assert.equal(fs.readFileSync('../demo-data/faculty-timetable-browser.pdf').subarray(0, 5).toString(), '%PDF-')
    const anonymous = await browser.newContext()
    const rejected = await anonymous.request.get('http://localhost:8081/api/portal/faculty/schedule/download')
    assert.equal(rejected.status(), 401)
    await anonymous.close()
    fs.writeFileSync('../demo-data/faculty-timetable-browser-schedule.json', JSON.stringify(schedule))
    console.log(`PASS: faculty views ${schedule.events.length} schedule events, downloads selected week PDF; anonymous download denied`)
  } finally { await browser.close() }
})().catch(error => { console.error(error); process.exitCode = 1 })
