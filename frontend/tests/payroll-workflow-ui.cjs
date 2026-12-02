// Run with Vite listening on 5195. All API calls are mocked; no money is sent.
const { chromium } = require('playwright')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const root = path.resolve(__dirname, '..')
const htmlPath = path.join(root, '.payroll-check.html')
const jsxPath = path.join(root, '.payroll-check.tsx')

async function main() {
  fs.writeFileSync(htmlPath, '<div id="root"></div><script type="module" src="/.payroll-check.tsx"></script>')
  fs.writeFileSync(jsxPath, `import React from 'react'; import {createRoot} from 'react-dom/client';
    import HR from './src/modules/HR'; import PayrollPanel from './src/modules/PayrollPanel'; import FacultyPayroll from './src/personas/FacultyPayroll'; import './src/styles.css';
    const role = new URLSearchParams(location.search).get('role');
    createRoot(document.getElementById('root')!).render(role === 'employee' ? <FacultyPayroll /> : role === 'accountant' ? <PayrollPanel /> :
      <HR caps={{}} initialTab="payroll" user={role === 'admin' ? {office_n:28,role:'Super Admin',institute_id:'test'} : {office_n:24,role:'HR Manager'}} />);`)
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  try {
    let generated = false, paid = false, paymentCalls = 0, gatewayAvailable = true
    const run = () => ({ id: 'r', run_name: 'November payroll', payroll_month: '2026-11', status: paid ? 'paid' : 'generated', employee_count: 1, net_total: 19000, paid_total: paid ? 19000 : 0, outstanding_total: paid ? 0 : 19000 })
    const errors = []
    const context = await browser.newContext()
    await context.route('**/api/**', async route => {
      const url = new URL(route.request().url()).pathname
      let data = {leave: [], jobs: []}
      if (url.endsWith('/payroll/runs') && route.request().method() === 'POST') {
        assert.equal(route.request().postDataJSON().payroll_month, '2026-11')
        generated = true; data = {run_id:'r',employee_count:1,net_total:19000}
      } else if (url.endsWith('/payroll/runs')) data = {gateway_available:gatewayAvailable,runs:generated ? [run()] : []}
      else if (url.endsWith('/payroll/runs/r')) data = {run:run(),summary:{...run(),gross_total:20000,deductions_total:1000},entries:[{id:'e',employee_name:'Employee Name',net_salary:19000,gross_salary:20000,total_deductions:1000,payment_status:paid?'paid':'pending',bank_account_masked:'****7890',bank_ifsc:'SBIN0001234',gateway_payment:paid}]}
      else if (url.endsWith('/entries/e/pay')) { paid = true; paymentCalls++; data = {status:'paid',gateway_status:'processed',reference:'pout_test'} }
      else if (url.endsWith('/payroll/me')) data = {payroll_configured:true,profile:{name:'Employee Name'},run:run(),entry:{gross_salary:20000,total_deductions:1000,net_salary:19000,payment_status:paid?'paid':'pending'},payment:{payment_method:'razorpayx',bank_ref_no:paid?'pout_test':'',amount_paid:paid?19000:0,amount_remaining:paid?0:19000},last_paid_receipt:paid?{payroll_month:'2026-11',net_salary:19000,bank_ref_no:'pout_test',payment_method:'razorpayx'}:null}
      await route.fulfill({json:data})
    })
    const page = await context.newPage()
    page.on('pageerror', error => errors.push(error.message))
    await page.goto('http://127.0.0.1:5195/.payroll-check.html?role=hr')
    await page.locator('input[type="month"]').fill('2026-11')
    await page.getByRole('button', {name:'Generate monthly payroll'}).click()
    await page.getByText('November payroll', {exact:true}).waitFor()
    assert.equal(await page.getByRole('button', {name:'Pay via RazorpayX',exact:true}).count(),0)
    for (const role of ['admin','accountant']) {
      await page.goto(`http://127.0.0.1:5195/.payroll-check.html?role=${role}`)
      await page.getByText('November payroll',{exact:true}).waitFor()
      await page.getByRole('button',{name:'View',exact:true}).click()
      await page.getByLabel('Monthly payroll totals').waitFor()
      assert.match(await page.getByLabel('Monthly payroll totals').innerText(), /19,000/)
      if (role === 'admin') {
        for (const [width, columns] of [[1440,6],[900,3],[480,2],[320,1]]) {
          await page.setViewportSize({width,height:1000})
          const layout = await page.getByLabel('Monthly payroll totals').evaluate(summary => {
            const cards = Array.from(summary.children)
            return {
              columns: getComputedStyle(summary).gridTemplateColumns.split(' ').length,
              aligned: cards.every(card => {
                const label = card.querySelector('dt').getBoundingClientRect()
                const value = card.querySelector('dd').getBoundingClientRect()
                const box = card.getBoundingClientRect()
                return value.top >= label.bottom + 10 && Math.abs(label.left-value.left)<1 && value.right <= box.right
              }),
            }
          })
          assert.equal(layout.columns,columns,`Summary columns at ${width}px`)
          assert.ok(layout.aligned,`Summary label/value alignment at ${width}px`)
        }
        await page.setViewportSize({width:1280,height:900})
      }
      await page.getByRole('button',{name:'Pay via RazorpayX',exact:true}).waitFor()
    }
    await page.getByRole('button',{name:'Pay via RazorpayX',exact:true}).click()
    await page.getByRole('dialog', {name:'Confirm salary payment'}).waitFor()
    await page.getByRole('button', {name:'Cancel',exact:true}).click()
    assert.equal(paymentCalls,0)
    await page.getByRole('button',{name:'Pay via RazorpayX',exact:true}).click()
    await page.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).click()
    await page.getByRole('button',{name:'Check payment',exact:true}).waitFor()
    await page.goto('http://127.0.0.1:5195/.payroll-check.html?role=admin')
    await page.getByRole('button',{name:'View',exact:true}).click()
    await page.getByRole('button',{name:'Check payment',exact:true}).waitFor()
    assert.equal(await page.getByRole('button',{name:'Pay via RazorpayX',exact:true}).count(),0)
    assert.equal(paymentCalls,1)
    await page.goto('http://127.0.0.1:5195/.payroll-check.html?role=employee')
    await page.getByText('Net salary credited',{exact:true}).waitFor()
    await page.getByText('Last paid payroll receipt',{exact:true}).waitFor()
    assert.match(await page.locator('body').innerText(),/pout_test/)
    await page.getByRole('button',{name:'Refresh payment'}).click()
    paid = false; gatewayAvailable = false
    await page.goto('http://127.0.0.1:5195/.payroll-check.html?role=admin')
    await page.getByRole('button',{name:'View',exact:true}).click()
    await page.getByRole('button',{name:'Pay via RazorpayX',exact:true}).click()
    await page.getByRole('alert').filter({hasText:'RAZORPAYX_KEY_ID'}).waitFor()
    await page.getByRole('dialog',{name:'RazorpayX salary payment needs setup'}).waitFor()
    const visibleOverlay = await page.getByRole('dialog').evaluate(dialog => {
      const box = dialog.getBoundingClientRect()
      return getComputedStyle(dialog.parentElement).position === 'fixed' && box.top >= 0 && box.bottom <= innerHeight
    })
    assert.ok(visibleOverlay,'Setup dialog is fixed inside the visible viewport')
    await page.getByRole('dialog').getByRole('button',{name:'Close',exact:true}).click()
    assert.equal(paymentCalls,1)
    assert.deepEqual(errors,[])
    console.log('PASS: HR generation, admin/accountant totals and payment controls, shared paid status; mocked APIs only.')
  } finally {
    await browser.close()
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 }).finally(() => {
  for (const file of [htmlPath,jsxPath]) if (fs.existsSync(file)) fs.unlinkSync(file)
})

