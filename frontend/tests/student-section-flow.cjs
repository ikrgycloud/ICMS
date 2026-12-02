// Real role logins and navigation; academic mutations are intercepted so no demo data changes.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const base = process.env.ICMS_WEB_URL || 'http://localhost:8081'
const group = { id: 'verify-group', program_id: 'verify-program', program: 'Verification AI', department_id: 'verify-dept', academic_year: '2026-27', term: '2026-Odd', semester: 1, code: 'A', capacity: 60, student_count: 0, subject_count: 0 }
const offerings = [0, 1].map(i => ({ id: `offer-${i}`, code: `AI10${i}`, title: ['Mathematics', 'Python'][i], requirements_ready: true }))
const faculty = [{ id: 'faculty-0', name: 'Verification Professor', designation: 'Professor' }]
const students = [{ id: 'student-0', name: 'Verification Student', roll_no: 'AI001' }]
let created = false, subjects = [], members = [], proposal, plan, version = 1
const detail = () => ({ section: { ...group, subject_count: subjects.length, student_count: members.length }, subjects, offerings: offerings.filter(o => !subjects.some(s => s.offering_id === o.id)), faculty, members, student_options: students })
const list = () => ({ sections: created ? [detail().section] : [], programs: [{ id: group.program_id, code: 'BTECH-AI', name: group.program }], can_manage: true })

async function main() {
  const browser = await chromium.launch({ headless: true, channel: 'msedge' })
  const contexts = []
  try {
    async function login(alias) {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } }); contexts.push(context)
      const page = await context.newPage(); page.setDefaultTimeout(15000); console.log('Checking', alias)
      await page.goto(base)
      await page.getByRole('button', { name: /sign in/i }).first().click()
      await page.locator('input[autocomplete="username"]').fill(alias)
      await page.locator('input[autocomplete="current-password"]').fill('Demo@2026!')
      await page.locator('button.auth-submit').click()
      await page.locator('.app').waitFor()
      // The actual API must authorize this role before UI fixtures are installed.
      const actual = await page.request.get(`${base}/api/academics/student-sections`, { headers: { Authorization: `Bearer ${await page.evaluate(() => localStorage.getItem('icms_token'))}` } })
      assert.equal(actual.status(), 200, await actual.text())
      await page.route('**/api/academics/student-sections**', async route => {
        const request = route.request(), path = new URL(request.url()).pathname
        if (request.method() === 'GET') return route.fulfill({ json: path.endsWith(group.id) ? detail() : list() })
        const body = request.postDataJSON()
        if (path.endsWith('/subjects')) {
          assert.equal(body.offering_ids.length, 2)
          subjects = body.offering_ids.map((id, index) => ({ offering_id: id, ...offerings.find(o => o.id === id), id: `subject-${index}`, faculty_id: '', faculty: 'Not assigned', credits: 3, proposals: [], timetable: [] }))
        } else if (path.endsWith('/members')) {
          assert.deepEqual(body.student_ids, ['student-0']); members = students
        } else { assert.equal(body.program_id, group.program_id); created = true }
        await route.fulfill({ json: { section: detail().section } })
      })
      await page.route('**/api/academics/allocation/proposals**', async route => {
        const request = route.request(), path = new URL(request.url()).pathname, body = request.postDataJSON()
        if (path.endsWith('/proposals')) {
          assert.equal(body.faculty_person_id, faculty[0].id)
          proposal = { id: 'proposal-0', state: 'DRAFT', status_version: 1, submitted_by: 'coordinator', rationale: body.rationale, allocation: { faculty_name: faculty[0].name } }
        } else if (path.endsWith('/submit')) { assert.equal(body.expected_status_version, 1); proposal.state = 'SUBMITTED'; proposal.status_version++ }
        else { assert.equal(body.expected_status_version, proposal.status_version); proposal.state = 'APPROVED'; proposal.status_version++; subjects[0].faculty = faculty[0].name; subjects[0].faculty_id = faculty[0].id }
        subjects[0].proposals = [proposal]
        await route.fulfill({ json: { proposal } })
      })
      await page.route('**/api/academics/section/*/timetable', async route => {
        const body = route.request().postDataJSON()
        assert.equal(body.room, 'AI Lab')
        subjects[0].timetable = [{ id: 'slot-0', ...body, plan: null }]
        await route.fulfill({ json: { id: 'slot-0' } })
      })
      await page.route('**/api/academics/timetable-plans/**', async route => {
        const request = route.request(), path = new URL(request.url()).pathname, body = request.postDataJSON()
        if (path.endsWith('/submit')) { assert.equal(body.section_id, subjects[0].id); plan = { id: 'plan-0', status: 'HOD Review', version_no: version } }
        else if (path.endsWith('/publish')) { assert.equal(plan.status, 'Approved'); plan.status = 'Published' }
        else {
          assert.equal(body.expected_version, version); assert.equal(body.action, 'approve')
          plan.status = path.endsWith('/hod-decision') ? 'Dean Review' : path.endsWith('/dean-decision') ? 'VP Review' : 'Approved'
          plan.version_no = ++version
        }
        subjects[0].timetable[0].plan = plan
        await route.fulfill({ json: { plan } })
      })
      await page.locator('.nav-item').filter({ hasText: /^Student Sections$/ }).click()
      if (created) await page.getByRole('button', { name: /Verification AI · A/ }).click()
      return page
    }
    const coordinator = await login('demo-academic-coordinator')
    console.log('Coordinator workspace loaded'); await coordinator.getByRole('button', { name: 'Create student section' }).click()
    await coordinator.getByRole('textbox', { name: 'Academic year', exact: true }).fill(group.academic_year)
    await coordinator.getByRole('textbox', { name: 'Term', exact: true }).fill(group.term)
    await coordinator.getByRole('button', { name: 'Create section', exact: true }).click()
    console.log('Section created'); await coordinator.getByRole('button', { name: 'Add subjects', exact: true }).click()
    await coordinator.getByRole('checkbox').nth(0).check(); await coordinator.getByRole('checkbox').nth(1).check()
    await coordinator.getByRole('button', { name: 'Add selected subjects' }).click()
    await coordinator.getByRole('row').filter({ hasText: 'Mathematics' }).waitFor()
    await coordinator.getByRole('row').filter({ hasText: 'Python' }).waitFor()
    console.log('Subjects linked'); await coordinator.getByRole('button', { name: 'Add students', exact: true }).click()
    await coordinator.getByRole('checkbox').check()
    await coordinator.getByRole('button', { name: 'Enroll selected students' }).click()
    await coordinator.getByRole('row').filter({ hasText: 'Verification Student' }).waitFor()
    await coordinator.getByRole('row').filter({ hasText: 'Mathematics' }).getByRole('button', { name: 'Nominate teacher' }).click()
    await coordinator.getByRole('combobox', { name: 'Faculty', exact: true }).selectOption(faculty[0].id)
    await coordinator.getByRole('textbox', { name: 'Allocation rationale' }).fill('Subject expertise and workload reviewed.')
    await coordinator.getByRole('button', { name: 'Submit to Dean' }).click()
    await coordinator.getByRole('cell', { name: /^SUBMITTED/ }).waitFor()
    const dean = await login('demo-dean-academics')
    await dean.getByRole('button', { name: 'Review allocation' }).click()
    await dean.locator('.modal').getByRole('button', { name: 'Approve', exact: true }).click()
    await dean.getByRole('cell', { name: 'Approved', exact: true }).waitFor()
    await coordinator.getByRole('button', { name: 'Refresh', exact: true }).click()
    await coordinator.getByRole('button', { name: 'Add timetable slot' }).first().click()
    await coordinator.getByRole('textbox', { name: 'Room', exact: true }).fill('AI Lab')
    await coordinator.getByRole('button', { name: 'Save slot' }).click()
    await coordinator.getByRole('button', { name: 'Submit for review', exact: true }).click()
    await coordinator.getByText('HOD Review', { exact: true }).waitFor()
    const hod = await login('demo-hod')
    assert.equal(await hod.getByRole('button', { name: 'Create student section' }).count(), 0)
    await hod.getByRole('button', { name: 'Review timetable' }).click()
    await hod.locator('.modal').getByRole('button', { name: 'Approve', exact: true }).click()
    await hod.getByText('Dean Review', { exact: true }).waitFor()
    await dean.getByRole('button', { name: 'Refresh', exact: true }).click()
    await dean.getByRole('button', { name: 'Review timetable' }).click()
    await dean.locator('.modal').getByRole('button', { name: 'Approve', exact: true }).click()
    await dean.getByText('VP Review', { exact: true }).waitFor()
    const vp = await login('demo-vice-principal')
    await vp.getByRole('button', { name: 'Review timetable' }).click()
    await vp.locator('.modal').getByRole('button', { name: 'Approve', exact: true }).click()
    await coordinator.getByRole('button', { name: 'Refresh', exact: true }).click()
    await coordinator.getByRole('button', { name: 'Publish', exact: true }).click()
    await coordinator.getByText('Published', { exact: true }).waitFor()
    assert.equal(plan.status, 'Published')
    console.log('PASS: real role access/navigation; section creation, multiple subjects, shared students, teacher nomination, Dean approval, timetable creation, HOD/Dean/VP reviews and publishing. Mutations intercepted; no real records changed.')
  } finally { for (const context of contexts) await context.close(); await browser.close() }
}
main().catch(error => { console.error(error); process.exit(1) })
