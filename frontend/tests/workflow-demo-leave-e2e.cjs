const {chromium}=require('playwright')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const base=process.env.ICMS_WEB_URL||'http://localhost:8081'
const password=process.env.ICMS_DEMO_PASSWORD||'Demo@2026!'
async function login(browser,username) {
  const context=await browser.newContext({viewport:{width:1440,height:1000}})
  const page=await context.newPage()
  await page.goto(base)
  await page.getByRole('button',{name:/sign in/i}).first().click()
  await page.locator('input[autocomplete="username"]').fill(username)
  await page.locator('input[autocomplete="current-password"]').fill(password)
  await page.locator('button.auth-submit').click()
  await page.locator('.app').waitFor({timeout:30000})
  return {context,page}
}
async function main(){
  const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL||'msedge'})
  const reason='Demo browser verified unpaid leave '+Date.now()
  const result={reason,steps:[]}
  try{
    if(!process.env.ICMS_DEMO_VERIFY_PAYROLL_ONLY) {
    let {context,page}=await login(browser,'demo-professor')
    await page.locator('.nav-item').filter({hasText:'Leave & Requests'}).click()
    await page.getByRole('button',{name:'Request Leave',exact:true}).click()
    let modal=page.locator('.modal')
    await modal.locator('select').selectOption('Unpaid')
    const leaveDate=process.env.ICMS_DEMO_LEAVE_DATE || '2026-11-28'
    await modal.locator('input[type="date"]').nth(0).fill(leaveDate)
    await modal.locator('input[type="date"]').nth(1).fill(leaveDate)
    await modal.locator('textarea').fill(reason)
    await modal.getByRole('button',{name:'Submit',exact:true}).click()
    await modal.waitFor({state:'hidden'})
    result.steps.push('Professor submitted unpaid leave in portal')
    await context.close()
    for(const username of ['demo-hod','demo-vice-principal','demo-principal']){
      const session=await login(browser,username);context=session.context;page=session.page
      await page.locator('.nav-item').filter({hasText:/^(My Approvals|Approvals)$/}).first().click()
      await page.getByRole('heading',{name:'Faculty leave reviews'}).waitFor()
      const reviewRow=page.locator('section').filter({has:page.getByRole('heading',{name:'Faculty leave reviews'})}).locator('tr').filter({hasText:'Demo Faculty CSE 01'})
      await reviewRow.first().getByRole('button',{name:'Review leave'}).click()
      modal=page.locator('.modal').filter({has:page.getByRole('heading',{name:'Review faculty leave'})})
      assert.match(await modal.innerText(),new RegExp(reason))
      await modal.getByRole('button',{name:'Approve leave',exact:true}).click()
      await modal.waitFor({state:'hidden'})
      result.steps.push(username+' approved the same request')
      await context.close()
    }
    const session=await login(browser,'demo-professor');context=session.context;page=session.page
    await page.locator('.nav-item').filter({hasText:'Leave & Requests'}).click()
    await page.locator('tr').filter({hasText:'Unpaid'}).filter({hasText:'Approved'}).first().waitFor()
    result.steps.push('Employee sees final approved leave')
    await context.close()
    }
    const hr=await login(browser,'demo-hr-manager');let context=hr.context,page=hr.page
    await page.locator('.nav-item').filter({hasText:/HR|Human Resources/}).first().click()
    await page.getByRole('button',{name:'Payroll',exact:true}).click()
    await page.locator('input[type="month"]').fill('2026-11')
    await Promise.all([page.waitForResponse(response=>response.url().endsWith('/api/portal/payroll/runs') && response.request().method()==='POST' && response.status()===200),page.getByRole('button',{name:'Generate monthly payroll',exact:true}).click()])
    await page.getByRole('button',{name:'View',exact:true}).first().click()
    const salary=page.locator('tr').filter({hasText:'Demo Faculty CSE 01'})
    await salary.waitFor()
    assert.match(await salary.innerText(),/[1-9]\d* unpaid days/)
    result.steps.push('HR regenerated November payroll and sees approved unpaid leave deductions')
    await context.close()
    const accounts=await login(browser,'demo-accounts');context=accounts.context;page=accounts.page
    await page.locator('.nav-item').filter({hasText:/^Finance$/}).first().click()
    await page.getByRole('button',{name:'View',exact:true}).first().click()
    const shared=page.locator('tr').filter({hasText:'Demo Faculty CSE 01'})
    await shared.waitFor();assert.match(await shared.innerText(),/[1-9]\d* unpaid days/)
    result.steps.push('Accountant sees the same leave deduction and salary payable; no payout attempted')
    await context.close()
    console.log('PASS: '+result.steps.join(' → '))
  }finally{
    fs.writeFileSync(path.resolve(__dirname,'../../demo-data/workflow-demo-leave-e2e.json'),JSON.stringify(result,null,2))
    await browser.close()
  }
}
main().catch(error=>{console.error(error.message);process.exitCode=1})
