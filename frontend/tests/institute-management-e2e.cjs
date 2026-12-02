/* Run against backend/tenant_tests/test_institutes.py --serve and Vite with
   VITE_API_PROXY=http://127.0.0.1:8934 on port 5194. All actions use the UI. */
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const webUrl = process.env.ICMS_WEB_URL || 'http://127.0.0.1:5194'

async function login(page, username, password) {
  await page.goto(webUrl)
  await page.getByRole('button', { name: /sign in/i }).first().click()
  await page.locator('input[autocomplete="username"]').fill(username)
  await page.locator('input[autocomplete="current-password"]').fill(password)
  await page.locator('button.auth-submit').click()
  await page.locator('.app').waitFor({ timeout: 30000 })
}

async function main() {
  const instituteName = `Browser Verification College ${Date.now()}`
  const channel = process.env.PLAYWRIGHT_CHANNEL || (process.platform === 'win32' ? 'msedge' : undefined)
  const browser = await chromium.launch({ headless: true, channel })
  const errors = []
  const failedRequests = []
  function observe(page) {
    page.on('pageerror', error => errors.push(error.message))
    page.on('response', response => {
      if (response.url().includes('/api/') && response.status() >= 400) failedRequests.push(`${response.status()} ${response.url()}`)
    })
  }
  try {
    const context = await browser.newContext()
    const page = await context.newPage()
    observe(page)
    await login(page, 'superadmin', 'management123')
    await page.getByRole('heading', { name: 'Institutes', exact: true }).waitFor()
    await page.getByRole('button', { name: '+ Create institute', exact: true }).click()
    await page.getByLabel('Institute name', { exact: true }).fill(instituteName)
    await page.getByLabel('Location', { exact: true }).fill('Chennai, Tamil Nadu')
    await page.getByLabel('Address', { exact: true }).fill('123 College Road')
    await page.getByRole('button', { name: 'Create institute', exact: true }).click()
    await page.getByRole('button', { name: 'Open full institute workspace' }).waitFor({ timeout: 90000 })
    const instituteId = await page.getByLabel('Selected institute').inputValue()
    await page.locator('button.nav-item[title="Add Employee"]').click()
    await page.getByLabel('Selected institute').selectOption(instituteId)
    await page.getByRole('heading', { name: 'Add employee', exact: true }).waitFor()
    const employees = []
    for (const [office, name] of [['4', 'Browser Principal'], ['3', 'Browser Campus Head'], ['24', 'Browser HR Manager']]) {
      await page.getByLabel('Full name', { exact: true }).fill(name)
      await page.locator('label').filter({ hasText: /^Role/ }).locator('select').selectOption(office)
      await page.getByLabel('Assigned password', { exact: true }).fill('browser-password-123')
      await page.getByRole('button', { name: 'Create employee & generate ID', exact: true }).click()
      await page.locator('.institute-success').filter({ hasText: name }).waitFor()
      const id = await page.locator('.institute-success code').innerText()
      assert.match(id, /^INST[A-F0-9]+-EMP\d{5}$/)
      employees.push({ id, name })
      // Employee listing is a separate current navigation view.
    }
    await page.locator('button.nav-item[title="Employees"]').click()
    await page.getByLabel('Selected institute').selectOption(instituteId)
    for (const employee of employees) await page.locator('.institute-table').getByText(employee.id, { exact: true }).waitFor()
    await page.screenshot({ path: 'institute-management-check.png', fullPage: true })
    for (const employee of employees) {
      const employeeContext = await browser.newContext()
      const employeePage = await employeeContext.newPage()
      observe(employeePage)
      await login(employeePage, employee.id, 'browser-password-123')
      await employeePage.locator('.crumb').getByText(instituteName, { exact: false }).waitFor()
      await employeePage.waitForLoadState('networkidle')
      assert.equal(await employeePage.locator('button.nav-item[title="Institutes"]').count(), 0)
      assert.equal(await employeePage.getByText('Dashboard data could not be loaded.', { exact: true }).count(), 0)
      await employeeContext.close()
    }
    const chairmanContext = await browser.newContext()
    const chairmanPage = await chairmanContext.newPage()
    observe(chairmanPage)
    await login(chairmanPage, 'chairman', 'management123')
    assert.equal(await chairmanPage.locator('button.nav-item[title="Institutes"]').count(), 0)
    await chairmanContext.close()
    assert.deepEqual(errors, [])
    assert.deepEqual(failedRequests, [])
    console.log('Browser verification passed: Super Admin creates institute and three employees; employee logins work and Chairman has no institute-management navigation.')
  } finally {
    await browser.close()
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
