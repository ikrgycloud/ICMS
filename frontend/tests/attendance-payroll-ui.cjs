// Isolated UI fixtures. No real attendance, leave or payment records are changed.
const {chromium}=require('playwright')
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict')
const root=path.resolve(__dirname,'..'),html=path.join(root,'.attendance-flow.html'),jsx=path.join(root,'.attendance-flow.tsx')
;(async()=>{
 const {createServer}=await import('vite');let server,browser
 fs.writeFileSync(html,'<div id="root"></div><script type="module" src="/.attendance-flow.tsx"></script>')
 fs.writeFileSync(jsx,`import React from 'react';import{createRoot}from'react-dom/client';import TeacherAttendanceRegister,{TeacherDailyAttendance}from'./src/modules/TeacherAttendanceRegister';import{StudentAttendanceView}from'./src/personas/StudentViews';import'./src/styles.css';createRoot(document.getElementById('root')!).render(location.search.includes('student')?<StudentAttendanceView/>:<><TeacherDailyAttendance/><TeacherAttendanceRegister/></>);`)
 try{
  server=await createServer({root,configFile:false,esbuild:{jsx:'automatic'},server:{host:'127.0.0.1',port:5200,strictPort:true}});await server.listen()
  browser=await chromium.launch({headless:true,channel:'msedge'});const page=await browser.newPage();const errors=[]
  page.on('pageerror',e=>errors.push(e.message));let checked=false,improved=false,studentReads=0
  function month(){return{month:'2026-12',name:'Teacher',scheduled_work_days:4,present_work_days:checked?3:2,absence_days:checked?0:1,unpaid_leave_days:1,approved_paid_leave_days:1,pending_work_days:0,days:[{date:'2026-12-01',scheduled:true,present:false,status:'absent',paid_leave:0,unpaid_leave:0,absence:1}]}}
  await page.route('**/api/**',route=>{
   const req=route.request(),url=new URL(req.url())
   if(url.pathname.endsWith('/faculty/self-check-in')){if(req.method()==='POST')checked=true;return route.fulfill({json:{checked_in:checked,on_date:'2026-12-02',checked_in_at:checked?'2026-12-02T09:00:00':''}})}
   if(url.pathname.endsWith('/faculty/attendance'))return route.fulfill({json:month()})
   if(url.pathname.endsWith('/hr/staff-attendance'))return route.fulfill({json:{month:'2026-12',policy:'Missing scheduled working days reduce salary.',teachers:[{id:'t1',name:'Teacher',employee_code:'T1',...month()}]}})
   if(url.pathname.endsWith('/student/attendance')){studentReads++;return route.fulfill({json:{student:{name:'Student',roll_no:'S1',semester:1,section:'A'},policy:{minimum_attendance_pct:75,low_attendance_pct:80},filters:{current_semester:1,available_semesters:[1],available_months:['2026-12']},courses:[{section_id:'s1',course_id:'c1',course_code:'C1',course_title:'Test course',faculty:'Teacher',semester:1,section:'A',attended:improved?4:3,total:4,attendance_pct:improved?100:75,status:{key:'good',label:'Good',tone:'good'}}],records:[],today:{date:'2026-12-02',items:[]},refreshed_at:'2026-12-02T12:00:00',last_synced_at:'2026-12-02T12:00:00'}})}
   return route.fulfill({json:{}})
  })
  await page.goto('http://127.0.0.1:5200/.attendance-flow.html')
  await page.getByRole('button',{name:'Check in for today',exact:true}).click()
  await page.getByRole('button',{name:'Checked in today',exact:true}).waitFor()
  assert.ok(await page.getByRole('button',{name:'Checked in today',exact:true}).isDisabled())
  await page.getByRole('button',{name:'View days',exact:true}).click()
  await page.getByRole('cell',{name:'absent',exact:true}).waitFor()
  await page.goto('http://127.0.0.1:5200/.attendance-flow.html?student')
  await page.getByText('75%',{exact:true}).first().waitFor()
  improved=true
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await page.getByText('100%',{exact:true}).first().waitFor()
  assert.ok(studentReads>=2,'Returning to portal should fetch teacher updates')
  assert.deepEqual(errors,[])
  console.log('PASS: teacher daily check-in, HR absence-day register, student attendance percentage refresh on focus')
 }finally{if(browser)await browser.close();if(server)await server.close();for(const file of[html,jsx])if(fs.existsSync(file))fs.unlinkSync(file)}
})().catch(e=>{console.error(e);process.exitCode=1})
