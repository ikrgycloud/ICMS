// Browser-only login/navigation audit against the isolated provision_workflow_demo institute.
const { chromium } = require('playwright')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const base = process.env.ICMS_WEB_URL || 'http://localhost:8081'
const directory = path.resolve(__dirname,'../../demo-data')
const rows = fs.readFileSync(path.join(directory,'workflow-demo-logins.csv'),'utf8').trim().split(/\r?\n/)
function csv(line) { return (line.match(/("(?:[^"]|"")*"|[^,]*)(,|$)/g)||[]).filter((value,index,all)=>value || index<all.length-1).map(value=>value.replace(/,$/,'').replace(/^"|"$/g,'').replace(/""/g,'"')) }
const headers = csv(rows.shift())
const accounts = rows.map(line=>Object.fromEntries(csv(line).map((value,index)=>[headers[index],value])))
const representatives = [...new Map(accounts.map(account=>[Number(account.office),account])).values()]
for (const office of [10,11,12,13,14,17,36]) {
  const preferred = accounts.find(account=>Number(account.office)===office && ({10:'demo-hod',11:'demo-professor',12:'demo-associate-professor',13:'demo-assistant-professor',14:'demo-lecturer',17:'demo-academic-coordinator',36:'demo-student-0001'})[office]===account.username)
  if(preferred) representatives[representatives.findIndex(account=>Number(account.office)===office)]=preferred
}
const targets = {
  3:['Students','Academics','Finance'],4:['Faculty & Staff','Finance','My Approvals'],
  5:['Academic Calendar','Academic Approvals'],6:['Academic Calendar','Faculty Allocation','Timetable Readiness'],
  10:['Course Offerings','Sections & Timetable','Faculty Allocation'],
  11:['My Sections','Attendance','Assessments & Marks','Payroll'],
  12:['My Sections','Payroll'],13:['My Sections','Payroll'],14:['My Sections','Payroll'],
  17:['Course Offerings','Sections & Timetable','Faculty Allocation','Academic Calendar'],
  22:['Finance'],23:['Finance'],24:['Human Resources'],25:['Human Resources'],
  35:['Dashboard','Visitor Management','Appointments','Helpdesk','Telephony / Calls','Directory'],
  36:['Courses','Attendance','Fees'],37:['Fees'],41:['Programme'],42:['Academic'],43:['Academic'],
}
async function main() {
  const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL || 'msedge'})
  const report=[]
  try {
    for(const account of representatives.filter(account=>!process.env.ICMS_DEMO_AUDIT_OFFICE || account.office===process.env.ICMS_DEMO_AUDIT_OFFICE)) {
      const context=await browser.newContext({viewport:{width:1440,height:1000}})
      const page=await context.newPage()
      const issues=[],screens=[]
      page.on('pageerror',error=>issues.push('Browser: '+error.message))
      page.on('response',response=>{if(response.url().includes('/api/') && response.status()>=400)issues.push(`${response.status()} ${new URL(response.url()).pathname}`)})
      try {
        await page.goto(base,{waitUntil:'domcontentloaded'})
        await page.getByRole('button',{name:/sign in/i}).first().click()
        await page.locator('input[autocomplete="username"]').fill(account.username)
        await page.locator('input[autocomplete="current-password"]').fill(account.password)
        await page.locator('button.auth-submit').click()
        await page.locator('.app').waitFor({timeout:30000})
        await page.locator('.nav-item').first().waitFor()
        await page.waitForLoadState('networkidle',{timeout:6000}).catch(()=>{})
        screens.push('Home')
        assert.match(await page.locator('.crumb').innerText(),/ICMS Workflow Demo/,'Role must stay inside the selected institute')
        for(const label of targets[Number(account.office)]||[]) {
          const item=page.locator('.nav-item').filter({hasText:label}).first()
          if(!await item.count())continue
          if(await item.evaluate(node=>node.classList.contains('nav-item-disabled')))continue
          await item.click()
          await page.waitForLoadState('networkidle',{timeout:6000}).catch(()=>{})
          screens.push(label)
        }
        const body=await page.locator('#root').innerText()
        if(/could not be loaded|data could not|failed to load|something went wrong/i.test(body))issues.push('Visible loading error')
      } catch(error) {issues.push(error.message.split('\n').slice(0,5).join(' ')); fs.writeFileSync(path.join(directory,`role-${account.office}-screen.txt`),await page.locator('#root').innerText().catch(()=>''))}
      report.push({office:Number(account.office),role:account.role,username:account.username,screens,issues:[...new Set(issues)]})
      if(!process.env.ICMS_DEMO_AUDIT_OFFICE) fs.writeFileSync(path.join(directory,'workflow-demo-role-audit.json'),JSON.stringify(report,null,2))
      console.log(`${account.username}: ${issues.length ? 'FAIL '+[...new Set(issues)].join('; ') : 'PASS '+screens.join(', ')}`)
      await context.close()
    }
  } finally {await browser.close()}
  const output=path.join(directory,process.env.ICMS_DEMO_AUDIT_OFFICE ? `role-audit-${process.env.ICMS_DEMO_AUDIT_OFFICE}.json` : 'workflow-demo-role-audit.json')
  fs.writeFileSync(output,JSON.stringify(report,null,2))
  assert.equal(report.filter(result=>result.issues.length).length,0,'Some demo roles have navigation errors; see the audit report')
}
main().catch(error=>{console.error(error.message);process.exitCode=1})
