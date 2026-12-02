// Live HOD/Dean navigation and the recovered request; new submissions are intercepted.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const base = process.env.ICMS_WEB_URL || 'http://localhost:8081'
async function main() {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' })
  try {
    async function login(username) {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
      const page = await context.newPage(); page.setDefaultTimeout(15000)
      await page.goto(base)
      await page.getByRole('button', { name: /sign in/i }).first().click()
      await page.locator('input[autocomplete="username"]').fill(username)
      await page.locator('input[autocomplete="current-password"]').fill('Demo@2026!')
      await page.locator('button.auth-submit').click()
      await page.locator('.app').waitFor()
      return page
    }
    const dean = await login('demo-dean-academics')
    await dean.locator('.nav-item').filter({ hasText: /^Programs$/ }).click()
    const restored = dean.locator('.program-table-row').filter({ hasText: 'CYBERS' })
    await restored.getByText('SUBMITTED', { exact: true }).waitFor()
    assert.match(await restored.innerText(), /CYBER/)
    await restored.getByRole('button', { name: 'Review', exact: true }).click()
    await dean.locator('.modal').getByText(/B.Tech CYber/).first().waitFor()
    console.log('PASS: recovered CYBERS request is visible to Dean Academic as SUBMITTED and opens for review.')
    const hod = await login('demo-professor')
    await hod.locator('.nav-item').filter({ hasText: /Programme (Proposals|Requests)/ }).click()
    await hod.locator('.program-table-row').filter({ hasText: 'CYBERS' }).getByText('SUBMITTED', { exact: true }).waitFor()
    console.log('HOD navigation:', await hod.locator('.nav-item').allTextContents())
    await hod.locator('.nav-item').filter({ hasText: /^Academics$/ }).click()
    await hod.getByRole('button', { name: /Branches \/ Programmes/ }).click()
    await hod.getByRole('button', { name: '+ Propose programme', exact: true }).click()
    const form = hod.locator('.modal')
    const department = form.locator('select').first()
    const options = await department.locator('option').allTextContents()
    assert.equal(options.length, 2)
    assert.match(options[1], /CYBER/)
    await form.getByRole('button', { name: 'Submit to Dean Academic' }).click()
    await form.getByRole('alert').waitFor()
    await form.locator('input[placeholder="BTECH-AI"]').fill('VERIFY-UI-PROGRAM')
    await form.locator('input[placeholder="B.Tech Artificial Intelligence"]').fill('Verification Programme')
    await form.getByRole('textbox', { name: 'Effective term' }).fill('2027-Odd')
    await form.getByRole('textbox', { name: 'Academic rationale' }).fill('Verification of governed program routing.')
    let submitted = false
    await hod.route('**/api/academics/programmes', async route => {
      assert.equal(route.request().method(), 'POST')
      const body = route.request().postDataJSON()
      assert.equal(body.effective_term, '2027-Odd')
      assert.ok(body.rationale)
      assert.equal(body.department_id, await department.inputValue())
      submitted = true
      await route.fulfill({ json: { proposal: { id: 'intercepted', state: 'SUBMITTED' }, decision: { outcome: 'ALLOW', reason: 'Submitted to Dean Academic' } } })
    })
    await form.getByRole('button', { name: 'Submit to Dean Academic' }).click()
    await form.waitFor({ state: 'detached' })
    assert.ok(submitted)
    await hod.waitForURL('**/#program_proposals')
    console.log('PASS: HOD sees recovered request, can select only CYBER, has visible validation, and submits through Dean approval routing. New submission intercepted; no program or approval was created by this test.')
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exit(1) })
