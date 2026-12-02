/* Run against the disposable tenant_tests/test_institutes.py --serve API only. */
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
const api = 'http://127.0.0.1:8934/api'
const web = 'http://127.0.0.1:5197'

;(async () => {
  const browser = await chromium.launch({ headless: true, channel: process.env.ICMS_BROWSER_CHANNEL || 'chrome' })
  const context = await browser.newContext()
  const page = await context.newPage()
  page.setDefaultTimeout(15000)
  async function call(path, token, data) {
    const response = await context.request.fetch(api + path, { method: data ? 'POST' : 'GET', data,
      headers: token ? { Authorization: `Bearer ${token}` } : {} })
    assert(response.ok(), `${path}: ${response.status()} ${await response.text()}`)
    return response.json()
  }
  async function openSession(session) {
    await page.goto(web)
    await page.evaluate(({ token, user }) => {
      localStorage.clear(); localStorage.setItem('icms_token', token); localStorage.setItem('icms_user', JSON.stringify(user))
    }, session)
    await page.reload()
    await page.getByText('Campus & Colleges', { exact: true }).first().click()
  }
  try {
    const admin = await call('/auth/login', null, { username: 'superadmin', password: 'management123' })
    const colleges = (await call('/institutes', admin.token)).institutes
    assert.equal(colleges.length, 2)
    await openSession(admin)
    await page.getByLabel('Campus code', { exact: true }).fill(`BROWSER-${Date.now()}`)
    await page.getByLabel('Campus name', { exact: true }).fill('Browser Campus')
    await page.getByLabel('Location', { exact: true }).fill('Chennai')
    await page.getByRole('button', { name: 'Create campus', exact: true }).click()
    await page.getByRole('status').filter({ hasText: 'Campus created.' }).waitFor()
    const campuses = (await call('/campus-groups', admin.token)).campuses
    await page.getByRole('combobox').first().selectOption(campuses[campuses.length - 1].id)
    for (const college of colleges) {
      await page.getByLabel(/^College/).selectOption(college.id)
      await page.getByRole('button', { name: 'Link college', exact: true }).click()
      await page.getByRole('status').filter({ hasText: 'College linked to campus.' }).waitFor()
    }
    const employee = (await call(`/institutes/${colleges[0].id}/employees`, admin.token, {
      name: 'Browser Campus Head', office_n: 3, password: 'employee123', email: 'head@example.test'
    })).employee
    await page.getByLabel(/^Campus Head's college/).selectOption(colleges[0].id)
    await page.getByLabel('Campus Head employee ID', { exact: true }).fill(employee.employee_id)
    await page.getByRole('button', { name: 'Assign oversight', exact: true }).click()
    await page.getByRole('status').filter({ hasText: 'Campus oversight assigned.' }).waitFor()
    const head = await call('/auth/login', null, { username: employee.employee_id, password: 'employee123' })
    await openSession(head)
    await page.getByRole('heading', { name: 'Browser Campus', exact: true }).waitFor()
    assert.equal(await page.getByRole('button', { name: 'Create campus', exact: true }).count(), 0)
    for (const college of colleges) await page.getByRole('cell').filter({ hasText: college.name }).waitFor()
    await openSession(admin)
    await page.getByRole('combobox').first().selectOption(campuses[campuses.length - 1].id)
    page.once('dialog', dialog => dialog.accept())
    await page.getByRole('button', { name: 'Revoke oversight', exact: true }).click()
    await page.getByRole('status').filter({ hasText: 'Campus oversight revoked.' }).waitFor()
    await openSession(head)
    await page.getByText('No campuses are available.', { exact: false }).waitFor()
    console.log('PASS: create campus, link two colleges, assign head, read dashboard, revoke oversight in browser')
  } finally {
    await context.close(); await browser.close()
  }
})().catch(error => { console.error(error); process.exitCode = 1 })
