const { chromium } = require('playwright')
const assert = require('node:assert/strict')
async function main() {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' })
  try {
    const page = await browser.newPage()
    await page.goto(process.env.ICMS_WEB_URL || 'http://localhost:8081')
    await page.getByRole('button', { name: /sign in/i }).first().click()
    await page.locator('input[autocomplete="username"]').fill('demo-principal')
    await page.locator('input[autocomplete="current-password"]').fill('Demo@2026!')
    await page.locator('button.auth-submit').click()
    await page.locator('.app').waitFor()
    await page.locator('.nav-item').filter({ hasText: /^My Approvals$/ }).click()
    const row = page.getByRole('row').filter({ hasText: 'Demo Faculty CIV 05' }).filter({ hasText: 'HOD appointment' })
    await row.getByRole('button', { name: 'Review', exact: true }).click()
    const modal = page.locator('.modal')
    await modal.getByText('Appointment rationale', { exact: true }).waitFor()
    let calls = 0
    let fail = true
    await page.route('**/api/academics/hod-appointments/*/decision/*', async route => {
      calls++
      const body = route.request().postDataJSON()
      assert.ok(body.expected_status_version >= 1)
      await route.fulfill({ status: fail ? 409 : 200, contentType: 'application/json', body: JSON.stringify(fail ? { detail: 'Test stale appointment' } : { appointment: { status: 'APPROVED' } }) })
    })
    await modal.getByRole('button', { name: 'Return', exact: true }).click()
    await modal.getByRole('alert').filter({ hasText: 'Enter a reason' }).waitFor()
    assert.equal(calls, 0)
    await modal.getByRole('button', { name: 'Approve appointment' }).click()
    await modal.getByRole('alert').filter({ hasText: 'Test stale appointment' }).waitFor()
    fail = false
    await modal.getByRole('button', { name: 'Approve appointment' }).click()
    await modal.waitFor({ state: 'detached' })
    assert.equal(calls, 2)
    console.log('PASS: live AI HOD request appears in Principal My Approvals; review, validation, conflict error and approval callback verified. Decisions intercepted; real appointment remains pending.')
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exit(1) })
