const { chromium } = require('playwright')
const assert = require('node:assert/strict')

// Validate the real Dean form while intercepting submissions; no appointments are created.
async function main() {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' })
  try {
    const page = await browser.newPage()
    await page.goto(process.env.ICMS_WEB_URL || 'http://localhost:8081')
    await page.getByRole('button', { name: /sign in/i }).first().click()
    await page.locator('input[autocomplete="username"]').fill('demo-dean-academics')
    await page.locator('input[autocomplete="current-password"]').fill('Demo@2026!')
    await page.locator('button.auth-submit').click()
    await page.locator('.app').waitFor()
    await page.locator('.nav-item').filter({ hasText: /^Departments$/ }).click()
    await page.getByRole('row').filter({ hasText: 'CYBER' }).getByRole('button', { name: 'Assign HOD' }).click()
    let submissions = 0
    let fail = true
    await page.route('**/api/academics/hod-appointments', async route => {
      submissions++
      assert.ok(route.request().postDataJSON().rationale.length >= 10)
      await route.fulfill({ status: fail ? 409 : 200, contentType: 'application/json', body: JSON.stringify(fail ? { detail: 'Test appointment conflict' } : { appointment: { status: 'SUBMITTED' } }) })
    })
    const submit = page.getByRole('button', { name: 'Submit for Principal approval' })
    await submit.click()
    await page.getByRole('alert').filter({ hasText: 'Select a faculty member.' }).waitFor()
    await page.getByRole('alert').filter({ hasText: 'Enter at least 10 characters' }).waitFor()
    assert.equal(submissions, 0)
    const faculty = page.getByRole('combobox', { name: 'Eligible faculty' })
    const professor = faculty.locator('option').filter({ hasText: 'Demo Faculty CSE 01' })
    await faculty.selectOption(await professor.getAttribute('value'))
    await page.getByRole('textbox', { name: 'Appointment rationale' }).fill('Proposed leadership of the new CYBER department.')
    await submit.click()
    await page.locator('.modal').getByRole('alert').filter({ hasText: 'Test appointment conflict' }).waitFor()
    fail = false
    await submit.click()
    await page.getByRole('status').filter({ hasText: 'HOD appointment submitted.' }).waitFor()
    assert.equal(await page.locator('.modal').count(), 0)
    assert.equal(submissions, 2)
    console.log('PASS: field validation, visible API errors, retry, and submission confirmation; no appointments created.')
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exit(1) })
