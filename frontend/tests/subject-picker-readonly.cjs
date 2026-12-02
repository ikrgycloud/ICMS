// Read-only check against the local demo college; never creates or links records.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage()
    const response = await page.request.post('http://localhost:8081/api/auth/login', {
      data: { username: 'demo-academic-coordinator', password: 'Demo@2026!' }
    })
    assert(response.ok())
    const session = await response.json()
    await page.goto('http://localhost:8081')
    await page.evaluate(({ token, user }) => {
      localStorage.setItem('icms_token', token)
      localStorage.setItem('icms_user', JSON.stringify(user))
    }, session)
    await page.goto('http://localhost:8081/#student_sections')
    await page.reload()
    await page.getByText('Student Sections', { exact: true }).first().click()
    await page.locator('.student-section-workspace .academic-side-item').filter({ hasText: 'Bachelor of CSE' }).first().click()
    await page.getByRole('button', { name: 'Add subjects', exact: true }).waitFor({ timeout: 20000 })
    await page.getByRole('button', { name: 'Add subjects', exact: true }).click()
    await page.getByRole('heading', { name: 'Subjects needing a course offering', exact: true }).waitFor()
    const choices = page.locator('.student-section-choices label')
    assert(await choices.count() > 0)
    assert(await page.getByRole('button', { name: 'Add selected subjects', exact: true }).isDisabled())
    await page.getByRole('button', { name: 'Correct section year and term', exact: true }).click()
    assert.equal(await page.getByRole('textbox', { name: 'Academic year', exact: true }).inputValue(), '2027')
    assert(await page.getByRole('button', { name: 'Save year and term', exact: true }).isVisible())
    await page.getByRole('button', { name: 'Cancel', exact: true }).click()
    await page.getByRole('button', { name: 'Add subjects', exact: true }).click()
    await page.getByRole('button', { name: 'Manage course offerings', exact: true }).last().click()
    await page.waitForURL('**/#coordinator_course_offerings')
    console.log('PASS: subject prerequisites visible, section context correction available, add protected, offering navigation works')
  } finally { await browser.close() }
})().catch(error => { console.error(error); process.exitCode = 1 })
