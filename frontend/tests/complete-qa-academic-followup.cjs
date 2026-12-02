const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
const out = path.resolve('../docs/qa-evidence/ICMS-QA-2026-1129')
const checks = [], contexts = []
const record = (feature, result, evidence) => { checks.push({ feature, result, evidence }); fs.writeFileSync(path.join(out, process.env.QA_PROGRAM_ONLY ? 'academic-final.json' : process.env.QA_RESUME_HOD ? 'academic-followup-resumed.json' : 'academic-followup.json'), JSON.stringify(checks, null, 2)); console.log(`${result}: ${feature}`) }
async function login(browser, username) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } }); contexts.push(context)
  const page = await context.newPage(); page.setDefaultTimeout(15000)
  await page.route('**/*', route => ['127.0.0.1','localhost'].includes(new URL(route.request().url()).hostname) ? route.continue() : route.abort())
  await page.goto('http://127.0.0.1:5199')
  await page.getByRole('button', { name: /sign in/i }).first().click()
  await page.locator('input[autocomplete="username"]').fill(username)
  await page.locator('input[autocomplete="current-password"]').fill('Demo@2026!')
  await page.locator('button.auth-submit').click(); await page.locator('.app').waitFor()
  return page
}
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    // Each independent stage records its own blocker so other checks continue.
    try {
      const dean = await login(browser, 'demo-dean-academics')
      if (!process.env.QA_RESUME_HOD) {
      await dean.getByText('Departments', { exact: true }).first().click()
      await dean.getByRole('row').filter({ hasText: 'CSE-QA-001' }).getByRole('button', { name: 'Assign HOD', exact: true }).click()
      const modal = dean.locator('.modal')
      const options = await modal.getByRole('combobox', { name: 'Eligible faculty' }).locator('option').allTextContents()
      await modal.getByRole('combobox', { name: 'Eligible faculty' }).selectOption({ label: options.find(value => value.includes('Demo Faculty CSE 05')) })
      await modal.getByRole('textbox', { name: 'Appointment rationale' }).fill('ICMS-QA-2026-1129: eligible existing synthetic professor nominated to head the QA department.')
      const submitted = dean.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/hod-appointments'))
      await modal.getByRole('button', { name: 'Submit for Principal approval', exact: true }).click()
      const response = await submitted
      record('HOD appointment submitted by Dean', response.ok() ? 'PASS' : 'FAIL', { status: response.status(), record: await response.json() })
      }
      if (!process.env.QA_PROGRAM_ONLY) {
      const principal = await login(browser, 'demo-principal')
      await principal.getByText('My Approvals', { exact: true }).first().click()
      const row = principal.getByRole('row').filter({ hasText: 'Demo Faculty CSE 05' })
      await row.getByRole('button', { name: 'Review', exact: true }).click()
      const reviewed = principal.waitForResponse(r => r.request().method() === 'POST' && /hod-appointments.*decision/.test(r.url()))
      await principal.locator('.modal').getByRole('button', { name: 'Approve appointment', exact: true }).click()
      const decision = await reviewed
      record('Independent Principal HOD approval', decision.ok() ? 'PASS' : 'FAIL', { status: decision.status(), record: await decision.json() })
      }
      const hod = await login(browser, 'demo-faculty-cse-05')
      const identity = await hod.evaluate(() => { const user = JSON.parse(localStorage.getItem('icms_user')); return { office_n: user.office_n, scope_level: user.scope_level, scope_ref: user.scope_ref } })
      record('Approved HOD receives new role and department scope', identity.office_n === 10 ? 'PASS' : 'FAIL', identity)
      await hod.locator('.nav-item').filter({ hasText: /^Programme (Requests|Proposals)$/ }).click()
      await hod.getByRole('button', { name: 'New program proposal', exact: true }).click()
      const form = hod.locator('.dean-proposal-form-modal')
      await form.locator('input').nth(0).fill('BT-CSE-QA-001')
      await form.locator('input').nth(1).fill('B.Tech Computer Science and Engineering - QA')
      await form.locator('select').nth(0).selectOption('CSE-QA-001')
      if (await form.getByRole('textbox', { name: 'Effective term', exact: true }).count()) {
        await form.getByRole('textbox', { name: 'Effective term', exact: true }).fill('2026-Odd')
      } else { await form.locator('select').nth(1).selectOption({ index: 1 }) }
      await form.locator('textarea').fill('ICMS-QA-2026-1129 synthetic programme; semester 3 section capacity 30; independent academic review required.')
      const drafted = hod.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/programs/proposals'))
      await form.getByRole('button', { name: 'Save draft', exact: true }).click()
      const draft = await drafted
      record('New department HOD creates programme draft', draft.ok() ? 'PASS' : 'FAIL', { status: draft.status(), record: await draft.json() })
      const proposal = hod.locator('.program-table-row').filter({ hasText: 'BT-CSE-QA-001' })
      await proposal.getByRole('button', { name: 'Submit', exact: true }).click()
      await proposal.getByText('SUBMITTED', { exact: true }).waitFor()
      record('Programme draft submits for independent review', 'PASS', 'Source row shows SUBMITTED')
      await dean.getByText('Programs', { exact: true }).first().click()
      await dean.getByRole('button', { name: 'Refresh', exact: true }).click()
      await dean.locator('.program-table-row').filter({ hasText: 'BT-CSE-QA-001' }).getByRole('button', { name: 'Review', exact: true }).click()
      await dean.screenshot({ path: path.join(out, 'programme-independent-review.png'), fullPage: true })
      record('Dean receives original programme and feasibility review', 'PASS', 'Independent source proposal opens; evidence screenshot retained')
      record('Programme approval prerequisites', 'NEEDS REVIEW', 'Feasibility, faculty and infrastructure readiness need substantiation; not checked simply to force approval. Programme remains unapproved.')
    } catch (error) { record('HOD/programme browser continuation', 'BLOCKED', error.message.split('\n').slice(0, 4).join('\n')) }

    try {
      const hr = await login(browser, 'demo-hr-manager')
      await hr.getByText('Human Resources', { exact: true }).first().click()
      await hr.getByLabel('Full name', { exact: true }).fill('hackerpratap')
      await hr.getByLabel('Personal email', { exact: true }).fill('hackerpratap7@gmail.com')
      const departments = hr.locator('form select').first()
      const option = (await departments.locator('option').allTextContents()).find(value => value.includes('Computer Science and Engineering - QA'))
      await departments.selectOption({ label: option })
      let createCalls = 0
      hr.on('request', request => { if (request.method() === 'POST' && request.url().endsWith('/faculty-onboarding')) createCalls++ })
      await hr.getByRole('button', { name: 'Create faculty account', exact: true }).click()
      const missing = await hr.locator('form input:required, form select:required').evaluateAll(elements => elements.filter(element => !element.checkValidity()).map(element => element.closest('label')?.innerText.trim() || element.type))
      assert.equal(createCalls, 0)
      assert(missing.length > 0)
      record('Named faculty minimal-input validation without side effects', 'PASS', { creation_requests: createCalls, missing_required_fields: missing })
      record('Create requested faculty profile', 'BLOCKED', 'Missing required personal, contact, salary and bank details; required login password conflicts with no real login access instruction. No account submitted, no email sent.')
      await hr.screenshot({ path: path.join(out, 'faculty-missing-fields.png'), fullPage: true, mask: [hr.getByLabel('Personal email', { exact: true })] })
    } catch (error) { record('HR browser continuation', 'BLOCKED', error.message.split('\n').slice(0, 4).join('\n')) }

    try {
      const coordinator = await login(browser, 'demo-academic-coordinator')
      await coordinator.getByText('Student Sections', { exact: true }).first().click()
      await coordinator.getByRole('button', { name: 'Create student section', exact: true }).click()
      await coordinator.getByRole('textbox', { name: 'Academic year', exact: true }).fill('2027')
      await coordinator.getByRole('textbox', { name: 'Term', exact: true }).fill('ICMS-QA-2026-1129')
      await coordinator.getByRole('textbox', { name: 'Section code', exact: true }).fill('QA-INVALID')
      const pending = coordinator.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/student-sections'))
      await coordinator.getByRole('button', { name: 'Create section', exact: true }).click()
      const response = await pending
      record('Section invalid year validation through UI', response.status() === 422 ? 'PASS' : 'FAIL', { status: response.status() })
      await coordinator.getByRole('button', { name: 'Cancel', exact: true }).click()
    } catch (error) { record('Section browser continuation', 'BLOCKED', error.message.split('\n').slice(0, 4).join('\n')) }
  } finally { for (const context of contexts) await context.close(); await browser.close() }
})().catch(error => { console.error(error.message); process.exitCode = 1 })
