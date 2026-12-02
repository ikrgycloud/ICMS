// Read existing payroll and open its setup/confirmation dialog. Never confirm a transfer.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
async function main() {
  if (!process.env.ICMS_TEST_USER || !process.env.ICMS_TEST_PASSWORD) throw new Error('Set ICMS_TEST_USER and ICMS_TEST_PASSWORD to run the live UI check with an authorized test login.')
  const browser = await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL || 'msedge'})
  try {
    const page = await browser.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('**/api/portal/payroll/entries/*/pay', route => route.abort())
    await page.goto(process.env.ICMS_TEST_URL || 'http://localhost:8081')
    await page.getByRole('button',{name:/sign in/i}).first().click()
    await page.locator('input[autocomplete="username"]').fill(process.env.ICMS_TEST_USER)
    await page.locator('input[autocomplete="current-password"]').fill(process.env.ICMS_TEST_PASSWORD)
    await page.locator('button.auth-submit').click()
    await page.locator('.app').waitFor({timeout:30000})
    const picker = page.getByLabel('Selected institute')
    await picker.waitFor()
    const options = await picker.locator('option').evaluateAll(options => options.map(option => option.value).filter(Boolean))
    let checked = false
    for (const option of options) {
      await picker.selectOption(option)
      await page.getByRole('button',{name:'Open full institute workspace',exact:true}).click()
      await Promise.all([
        page.waitForResponse(response => response.url().endsWith('/api/portal/payroll/runs') && response.status() === 200),
        page.getByRole('button',{name:'Salary payments',exact:true}).click(),
      ])
      const view = page.getByRole('button',{name:'View',exact:true})
      await page.getByRole('heading',{name:'Monthly salary payments'}).waitFor()
      // A real read response resolves whether the institute has any payroll runs.
      await page.locator('.payroll-panel .spinner').waitFor({state:'hidden'})
      if (await view.count()) {
        await view.first().click()
        const pay = page.getByRole('button',{name:'Pay via RazorpayX',exact:true})
        if (await pay.count()) {
          await pay.first().click()
          const dialog = page.getByRole('dialog')
          await dialog.waitFor()
          assert.ok(await dialog.isVisible())
          const title = await dialog.getAttribute('aria-label')
          assert.match(title,/RazorpayX salary payment needs setup|Confirm salary payment|Employee bank details are missing/)
          assert.deepEqual(errors,[])
          console.log('PASS: live Super Admin payroll button opens visible dialog: ' + title + '. No transfer submitted.')
          checked = true
          break
        }
      }
      await page.getByRole('button',{name:/Change institute/}).click()
    }
    assert.ok(checked,'No existing payable payroll found to verify the live button')
  } finally { await browser.close() }
}
main().catch(error => {console.error(error.message);process.exitCode=1})
