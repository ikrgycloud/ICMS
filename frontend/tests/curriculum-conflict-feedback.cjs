const { chromium } = require('playwright')
const assert = require('node:assert/strict')
async function main() {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' })
  try {
    const page = await browser.newPage(); page.setDefaultTimeout(15000)
    await page.goto(process.env.ICMS_WEB_URL || 'http://localhost:8081')
    await page.getByRole('button', { name: /sign in/i }).first().click()
    await page.locator('input[autocomplete="username"]').fill('demo-professor')
    await page.locator('input[autocomplete="current-password"]').fill('Demo@2026!')
    await page.locator('button.auth-submit').click()
    await page.locator('.app').waitFor()
    await page.locator('.nav-item').filter({ hasText: /^Curriculum$/ }).click()
    await page.getByRole('button', { name: /Propose|New.*proposal|curriculum change/i }).first().click()
    const modal = page.locator('.curriculum-proposal-form-modal')
    await modal.getByRole('button', { name: 'Submit for approval' }).click()
    await modal.getByRole('alert').filter({ hasText: 'Complete the subject code' }).waitFor()
    await modal.locator('input[placeholder="Example: CSAI301"]').fill('VERIFY-CONFLICT')
    await modal.locator('input[placeholder="Example: Machine Learning Fundamentals"]').fill('Verification Subject')
    await modal.locator('select').nth(0).selectOption({ label: 'CYBER - Cyber' }).catch(async () => { await modal.locator('select').nth(0).selectOption({ index: 1 }) })
    await modal.locator('select').nth(1).selectOption({ index: 1 })
    await modal.locator('input[placeholder="Example: 2026-27 / Semester 1"]').fill('2027-Odd')
    await modal.locator('textarea').fill('Verification of subject conflict feedback.')
    let calls = 0
    await page.route('**/api/curriculum/proposals', async route => {
      if (route.request().method() !== 'POST') return route.continue()
      calls++
      const code = route.request().postDataJSON().code
      if (calls === 1) await route.fulfill({ status: 409, json: { detail: `Subject code '${code}' already exists in this institute. Choose a different code for a new subject.` } })
      else { assert.equal(code, 'VERIFY-NEW-SUBJECT'); await route.fulfill({ json: { proposal: { id: 'intercepted', status_version: 1 } } }) }
    })
    await page.route('**/api/curriculum/proposals/intercepted/submit', route => route.fulfill({ json: { proposal: { title: 'Verification Subject', state: 'SUBMITTED' } } }))
    await modal.getByRole('button', { name: 'Submit for approval' }).click()
    await modal.getByRole('alert').filter({ hasText: "Subject code 'VERIFY-CONFLICT' already exists" }).waitFor()
    assert.equal(await modal.locator('input[placeholder="Example: Machine Learning Fundamentals"]').inputValue(), 'Verification Subject')
    await modal.locator('input[placeholder="Example: CSAI301"]').fill('VERIFY-NEW-SUBJECT')
    await modal.getByRole('button', { name: 'Submit for approval' }).click()
    await modal.waitFor({ state: 'detached' })
    await page.getByText('Verification Subject was submitted to Dean Academics for review.', { exact: true }).waitFor()
    assert.equal(calls, 2)
    console.log('PASS: required fields, visible 409 error inside the modal, preserved input, and corrected-code retry. All submissions intercepted; no curriculum records created.')
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exit(1) })
