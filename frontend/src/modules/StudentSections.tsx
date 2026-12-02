import SectionRoomPicker from './SectionRoomPicker'
import { useEffect, useState } from 'react'
import { api } from '../api'
import { Empty, Modal, PageHead, Spinner } from './kit'
import './student-sections.css'

const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const blank = { room_id: '', program_id: '', academic_year: '', term: '', semester: 1, code: 'A', capacity: 60 }

export default function StudentSections({ user, go }: { user: any; go: (view: string) => void }) {
  const [data, setData] = useState<any>(null), [detail, setDetail] = useState<any>(null)
  const [selected, setSelected] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false), [loadingDetail, setLoadingDetail] = useState(false)
  const [modal, setModal] = useState(''), [form, setForm] = useState(blank)
  const [context, setContext] = useState({ academic_year: '', term: '' })
  const [choices, setChoices] = useState<string[]>([]), [search, setSearch] = useState('')
  const [subject, setSubject] = useState<any>(null), [facultyId, setFacultyId] = useState(''), [rationale, setRationale] = useState('')
  const [decision, setDecision] = useState<any>(null), [remarks, setRemarks] = useState('')
  const [slot, setSlot] = useState({ day_of_week: 0, start_time: '09:00', end_time: '10:00', room: '', building: '', effective_from: '', effective_to: '' })
  const office = Number(user.office_n), canManage = office === 17 || (user.role === 'Super Admin' && !!user.institute_id)
  const canSchedule = canManage || office === 43
  const canPropose = [10, 17].includes(office)
  async function load(id = selected) {
    const result = await api.studentSections()
    setData(result)
    if (id) setDetail(await api.studentSection(id))
  }
  useEffect(() => { load().catch(e => setError(e.message)) }, [])
  useEffect(() => {
    if (!selected) return
    let active = true
    setLoadingDetail(true); setDetail(null); setError('')
    api.studentSection(selected).then(result => { if (active) setDetail(result) }).catch(e => { if (active) setError(e.message) }).finally(() => { if (active) setLoadingDetail(false) })
    return () => { active = false }
  }, [selected])
  async function run(action: () => Promise<any>, message: string, close = true) {
    setBusy(true); setError(''); setNotice('')
    try { await action(); if (close) { setModal(''); setDecision(null) }; setNotice(message); await load() }
    catch (e: any) { setError(e.message || 'Unable to complete this action.') }
    finally { setBusy(false) }
  }
  function open(kind: string, item: any = null) {
    setError(''); setNotice(''); setSearch(''); setChoices([]); setSubject(item); setFacultyId(''); setRationale(''); setModal(kind)
    if (kind === 'create') setForm({ ...blank, program_id: data?.programs?.[0]?.id || '' })
    if (kind === 'context') setContext({ academic_year: detail.section.academic_year, term: detail.section.term })
    if (kind === 'slot') setSlot({ day_of_week: 0, start_time: '09:00', end_time: '10:00', room: '', building: '', effective_from: '', effective_to: '' })
  }
  const toggle = (id: string) => setChoices(current => current.includes(id) ? current.filter(value => value !== id) : [...current, id])
  const subjects = detail?.subjects || []
  const slots = subjects.flatMap((item: any) => item.timetable.map((entry: any) => ({ ...entry, subject: item }))).sort((a: any, b: any) => a.day_of_week - b.day_of_week || a.start_time.localeCompare(b.start_time))
  const matches = (item: any) => JSON.stringify(item).toLowerCase().includes(search.trim().toLowerCase())
  const pendingProposal = (item: any) => item.proposals.find((p: any) => ['DRAFT', 'SUBMITTED', 'RESUBMITTED', 'RETURNED'].includes(p.state))
  async function nominate() {
    if (!facultyId || !rationale.trim()) { setError('Choose a faculty member and enter the allocation rationale.'); return }
    await run(async () => {
      // Save first. A failed submit leaves a visible draft that can be retried.
      const result = await api.createAllocationProposal({ section_id: subject.id, faculty_person_id: facultyId, rationale })
      try { await api.submitAllocationProposal(result.proposal.id, result.proposal.status_version) }
      catch (e) { setModal(''); await load(); throw e }
    }, 'Faculty nomination submitted to Dean Academic. The teacher becomes active after approval.')
  }
  function review(target: any) { setDecision(target); setRemarks(''); setError(''); setModal('decision') }
  async function recordDecision(action: string) {
    if (action !== 'approve' && !remarks.trim()) { setError('Enter remarks when returning or rejecting.'); return }
    await run(() => {
      if (decision.kind === 'allocation') return api.decideAllocationProposal(decision.proposal.id, action, decision.proposal.status_version, remarks)
      const plan = decision.plan
      if (plan.status === 'HOD Review') return api.timetableHodDecision(plan.id, action, remarks, plan.version_no)
      if (plan.status === 'Dean Review') return api.timetableDeanDecision(plan.id, action, remarks, plan.version_no)
      return api.timetableVpDecision(plan.id, action, remarks, plan.version_no)
    }, 'Decision recorded.')
  }
  if (!data) return error ? <div className="calendar-banner warn" role="alert">{error}<button className="btn btn-out" onClick={() => void load().catch(e => setError(e.message))}>Retry</button></div> : <Spinner />
  return <div className="fade-in student-section-workspace">
    <PageHead title="Student Sections" sub="One student section, multiple subjects, assigned teachers, and a combined timetable." right={<><button className="btn btn-out" disabled={busy} onClick={() => void run(() => Promise.resolve(), 'Refreshed.', false)}>Refresh</button>{canManage && <button className="btn btn-crimson" onClick={() => open('create')}>Create student section</button>}</>} />
    {error && !modal && <div className="calendar-banner warn" role="alert">{error}</div>}
    {notice && <div className="calendar-banner" role="status">{notice}</div>}
    <div className="student-section-layout">
      <aside className="card card-pad"><h3>Sections</h3>{data.sections.map((item: any) => <button className={`academic-side-item ${selected === item.id ? 'active' : ''}`} key={item.id} disabled={busy} onClick={() => setSelected(item.id)}><strong>{item.program} · {item.code}</strong><span>Semester {item.semester} · {item.academic_year} · {item.term}</span><small>{item.subject_count} subjects · {item.student_count}/{item.capacity} students</small></button>)}{!data.sections.length && <Empty text="No student sections yet. Create a section after its program and term offerings are ready." />}</aside>
      <main>{loadingDetail ? <Spinner /> : detail ? <>
        <section className="card card-pad"><div className="card-h"><div><h3>{detail.section.program} — Section {detail.section.code}</h3><p className="hint">Semester {detail.section.semester} · {detail.section.academic_year} · {detail.section.term}</p></div><div>{detail.section.room && <p className="hint">Room: {detail.section.room}</p>}<span className="tag">{detail.section.student_count}/{detail.section.capacity} students</span></div></div>
          <p className="hint">Offerings → HOD requirements → add subjects → nominate teachers → Dean approval → timetable → HOD, Dean and Vice Principal reviews → publish.</p>
          <div className="student-section-actions"><button className="btn btn-out" onClick={() => go(office === 10 ? 'hod_course_offerings' : office === 17 ? 'coordinator_course_offerings' : 'dean_programs')}>{office === 10 ? 'HOD requirements' : office === 17 ? 'Manage course offerings' : 'Programs'}</button>{canManage && <><button className="btn btn-crimson" onClick={() => open('subjects')}>Add subjects</button><button className="btn btn-out" onClick={() => open('students')}>Add students</button></>}</div>
        </section>
        <section className="card"><div className="card-h"><h3>Subjects & Teachers</h3><span className="hint">{subjects.length} subjects</span></div><div className="tbl-scroll"><table className="tbl"><thead><tr><th>Subject</th><th>Teacher</th><th>Allocation</th><th>Actions</th></tr></thead><tbody>{subjects.map((item: any) => {
          const pending = pendingProposal(item)
          return <tr key={item.id}><td><b>{item.code}</b><small>{item.title} · {item.credits} credits</small></td><td>{item.faculty}{pending && <small>Proposed: {pending.allocation?.faculty_name || 'Open proposal'}</small>}</td><td>{pending ? pending.state : item.faculty_id ? 'Approved' : 'Not nominated'}{pending?.rationale && <small>{pending.rationale}</small>}</td><td><div className="student-section-actions">
            {canPropose && !pending && <button className="btn btn-out btn-sm" onClick={() => open('faculty', item)}>Nominate teacher</button>}
            {canPropose && pending?.submitted_by === user.id && ['DRAFT', 'RETURNED'].includes(pending.state) && <button className="btn btn-out btn-sm" disabled={busy} onClick={() => void run(() => api.submitAllocationProposal(pending.id, pending.status_version), 'Allocation submitted.')}>Submit allocation</button>}
            {office === 6 && pending && ['SUBMITTED', 'RESUBMITTED'].includes(pending.state) && <button className="btn btn-crimson btn-sm" onClick={() => review({ kind: 'allocation', proposal: pending, title: `${item.code} — teacher allocation` })}>Review allocation</button>}
            {canSchedule && <button className="btn btn-out btn-sm" disabled={!item.faculty_id} onClick={() => open('slot', item)}>Add timetable slot</button>}
          </div></td></tr>
        })}</tbody></table>{!subjects.length && <Empty text="Add the semester's subject offerings to this student section." />}</div></section>
        <section className="card"><div className="card-h"><h3>Combined timetable</h3><span className="hint">All subjects for Section {detail.section.code}</span></div><div className="tbl-scroll"><table className="tbl"><thead><tr><th>Day / time</th><th>Subject</th><th>Teacher / room</th><th>Review stage</th><th>Actions</th></tr></thead><tbody>{slots.map((entry: any) => {
          const plan = entry.plan, status = plan?.status || 'Draft'
          const mayReview = (office === 10 && status === 'HOD Review') || (office === 6 && status === 'Dean Review') || (office === 5 && status === 'VP Review')
          return <tr key={entry.id}><td>{days[entry.day_of_week]}<small>{entry.start_time}–{entry.end_time}</small></td><td><b>{entry.subject.code}</b><small>{entry.subject.title}</small></td><td>{entry.subject.faculty}<small>{entry.room}</small></td><td>{status}{plan?.reason && <small>{plan.reason}</small>}</td><td><div className="student-section-actions">
            {canSchedule && (!plan || ['Draft', 'HOD Returned', 'Dean Returned', 'VP Returned'].includes(status)) && <><button className="btn btn-crimson btn-sm" disabled={busy} onClick={() => void run(() => api.submitTimetablePlan({ offering_id: entry.subject.offering_id, section_id: entry.subject.id, timetable_entry_id: entry.id }), 'Timetable submitted for HOD review.')}>Submit for review</button><button className="btn btn-out btn-sm" disabled={busy} onClick={() => void run(() => api.deactivateTimetableEntry(entry.id), 'Draft timetable slot removed.')}>Remove slot</button></>}
            {mayReview && <button className="btn btn-crimson btn-sm" onClick={() => review({ kind: 'timetable', plan, title: `${entry.subject.code} — ${days[entry.day_of_week]} ${entry.start_time}` })}>Review timetable</button>}
            {canManage && status === 'Approved' && <button className="btn btn-crimson btn-sm" disabled={busy} onClick={() => void run(() => api.publishTimetablePlan(plan.id), 'Approved timetable published.')}>Publish</button>}
          </div></td></tr>
        })}</tbody></table>{!slots.length && <Empty text="Approve subject teachers, then add timetable slots. Overlapping classes for this student section are blocked." />}</div></section>
        <section className="card card-pad"><h3>Student roster</h3><p className="hint">Adding students enrolls them in every linked subject. Subjects added later receive the same roster.</p><div className="tbl-scroll"><table className="tbl"><thead><tr><th>Roll number</th><th>Name</th></tr></thead><tbody>{detail.members.map((student: any) => <tr key={student.id}><td>{student.roll_no}</td><td>{student.name}</td></tr>)}</tbody></table>{!detail.members.length && <Empty text="No students added yet." />}</div></section>
      </> : <section className="card card-pad"><Empty text="Select a student section to manage its subjects, teachers, roster, and timetable." /></section>}</main>
    </div>
    {modal && <Modal title={modal === 'create' ? 'Create student section' : modal === 'subjects' ? 'Add multiple subjects' : modal === 'students' ? 'Add students to all subjects' : modal === 'faculty' ? 'Nominate subject teacher' : modal === 'slot' ? 'Add timetable slot' : 'Review decision'} onClose={() => { if (!busy) { setModal(''); setDecision(null) } }} footer={<><button className="btn btn-out" disabled={busy} onClick={() => { setModal(''); setDecision(null) }}>Cancel</button>
      {modal === 'create' && <button className="btn btn-crimson" disabled={busy} onClick={() => {
        if (!form.program_id || !form.academic_year.trim() || !form.term.trim() || !form.code.trim()) { setError('Complete the program, academic year, term, and section code.'); return }
        void run(async () => { const result = await api.createStudentSection(form); setSelected(result.section.id) }, 'Student section created.')
      }}>Create section</button>}
      {modal === 'subjects' && <button className="btn btn-crimson" disabled={busy || !choices.length} onClick={() => void run(() => api.addStudentSectionSubjects(selected, choices), 'Subjects linked and student enrollments synchronized.')}>Add selected subjects</button>}
      {modal === 'students' && <button className="btn btn-crimson" disabled={busy || !choices.length} onClick={() => void run(() => api.addStudentSectionMembers(selected, choices), 'Students added to the section and all its subjects.')}>Enroll selected students</button>}
      {modal === 'faculty' && <button className="btn btn-crimson" disabled={busy} onClick={() => void nominate()}>Submit to Dean</button>}
      {modal === 'slot' && <button className="btn btn-crimson" disabled={busy} onClick={() => void run(() => api.createTimetableEntry(subject.id, slot), 'Timetable slot saved as a draft. Submit it for review next.')}>Save slot</button>}
      {modal === 'decision' && <><button className="btn btn-out" disabled={busy} onClick={() => void recordDecision('return')}>Return</button>{decision?.kind === 'allocation' && <button className="btn btn-out" disabled={busy} onClick={() => void recordDecision('reject')}>Reject</button>}<button className="btn btn-crimson" disabled={busy} onClick={() => void recordDecision('approve')}>Approve</button></>}
    </>}>
      {error && <div className="calendar-banner warn" role="alert">{error}</div>}{busy && <p role="status">Saving…</p>}
      {modal === 'context' && <><h3>Correct section year and term</h3><p>Use the same academic year and term as the course offerings. This is allowed only before adding subjects or students.</p><Field label="Academic year"><input aria-label="Academic year" className="inp" placeholder="2026-27" value={context.academic_year} onChange={e => setContext({ ...context, academic_year: e.target.value })} /></Field><Field label="Term"><input aria-label="Term" className="inp" value={context.term} onChange={e => setContext({ ...context, term: e.target.value })} /></Field><button className="btn btn-crimson" disabled={busy} onClick={() => void run(() => api.correctStudentSectionContext(selected, context), 'Section year and term corrected.')}>Save year and term</button></>}
      {modal === 'create' && <><Field label="Program"><select aria-label="Program" className="select" value={form.program_id} onChange={e => setForm({ ...form, program_id: e.target.value, room_id: '' })}><option value="">Select program</option>{data.programs.map((p: any) => <option key={p.id} value={p.id}>{p.code} — {p.name}</option>)}</select></Field><Field label="Academic year"><input aria-label="Academic year" className="inp" placeholder="2026-27" value={form.academic_year} onChange={e => setForm({ ...form, academic_year: e.target.value })} /></Field><Field label="Term"><input aria-label="Term" className="inp" placeholder="Match the course offering term" value={form.term} onChange={e => setForm({ ...form, term: e.target.value })} /></Field><Field label="Semester"><input aria-label="Semester" className="inp" type="number" min={1} max={20} value={form.semester} onChange={e => setForm({ ...form, semester: Number(e.target.value) })} /></Field><SectionRoomPicker programId={form.program_id} value={form.room_id} onChange={room_id => setForm(previous => ({ ...previous, room_id }))} /><Field label="Section code"><input aria-label="Section code" className="inp" maxLength={12} value={form.code} onChange={e => setForm({ ...form, code: e.target.value.toUpperCase() })} /></Field><Field label="Capacity"><input aria-label="Capacity" className="inp" type="number" min={1} max={1000} value={form.capacity} onChange={e => setForm({ ...form, capacity: Number(e.target.value) })} /></Field></>}
      {['subjects', 'students', 'faculty'].includes(modal) && <Field label="Search"><input aria-label="Search choices" type="search" className="inp" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search by name or code" /></Field>}
      {modal === 'subjects' && <>
        <p><b>{detail.section.program}</b> · Year {detail.section.academic_year} · Term {detail.section.term} · Semester {detail.section.semester}</p>
        {!detail.section.subject_count && !detail.section.student_count && <button className="btn btn-out" onClick={() => open('context')}>Correct section year and term</button>}
        {!detail.section.subject_count && !detail.section.student_count && !!detail.other_offering_contexts?.length && <div className="calendar-banner warn"><p>Your section has no offerings for its current year and term. Choose an existing offering schedule to align this empty section:</p>{detail.other_offering_contexts.map((item: any) => <button key={`${item.academic_year}:${item.term}`} className="btn btn-out" disabled={busy} onClick={() => void run(() => api.correctStudentSectionContext(selected, item), 'Section aligned with existing offerings. Open Add subjects again.')}>Use {item.academic_year} / {item.term}</button>)}</div>}
        <p className="hint">Select subjects with a matching course offering and submitted HOD requirements. Linking an existing subject class also includes its enrolled students.</p>
        <div className="student-section-choices">{detail.offerings.filter(matches).map((item: any) => <label key={item.id}><input type="checkbox" checked={choices.includes(item.id)} disabled={!item.requirements_ready || busy} onChange={() => toggle(item.id)} /><span><b>{item.code}</b> {item.title}<small>{item.requirements_ready ? 'Ready to add' : 'Waiting for HOD requirements'}</small></span></label>)}</div>
        {!!detail.unoffered_subjects?.length && <><h4>Subjects needing a course offering</h4><div className="student-section-choices">{detail.unoffered_subjects.filter(matches).map((item: any) => <label key={item.id}><input type="checkbox" disabled /><span><b>{item.code}</b> {item.title}<small>Create an offering for year {detail.section.academic_year}, term {detail.section.term}, semester {detail.section.semester}, then submit HOD requirements.</small></span></label>)}</div></>}
        {![...detail.offerings, ...(detail.unoffered_subjects || [])].filter(matches).length && <Empty text={search.trim() ? 'No subjects match your search.' : 'No additional subjects are configured for this programme and semester. Check Courses and the effective curriculum.'} />}
        {!!detail.other_offering_contexts?.length && <p className="hint">Existing offerings for this programme and semester use: {detail.other_offering_contexts.map((item: any) => `${item.academic_year} / ${item.term}`).join(', ')}. They cannot be linked to a section with a different year or term.</p>}
        <button className="btn btn-out" disabled={busy} onClick={() => { setModal(''); go('coordinator_course_offerings') }}>Manage course offerings</button>
      </>}
      {modal === 'students' && <div className="student-section-choices">{detail.student_options.filter((item: any) => !detail.members.some((member: any) => member.id === item.id)).filter(matches).map((item: any) => <label key={item.id}><input type="checkbox" checked={choices.includes(item.id)} disabled={busy} onChange={() => toggle(item.id)} /><span>{item.roll_no} — {item.name}</span></label>)}</div>}
      {modal === 'faculty' && <><p>{subject.code} — {subject.title}</p><Field label="Faculty"><select aria-label="Faculty" className="select" value={facultyId} onChange={e => setFacultyId(e.target.value)}><option value="">Select teaching faculty</option>{detail.faculty.filter(item => item.id === facultyId || matches(item)).map((item: any) => <option key={item.id} value={item.id}>{item.name} — {item.designation}</option>)}</select></Field>{!detail.faculty.length && <p className="hint">No teaching faculty are assigned to this department. Register or transfer staff through HR first.</p>}<Field label="Allocation rationale"><textarea aria-label="Allocation rationale" className="inp" rows={3} value={rationale} onChange={e => setRationale(e.target.value)} /></Field></>}
      {modal === 'slot' && <><p>{subject.code} — {subject.title} · {subject.faculty}</p><Field label="Day"><select aria-label="Day" className="select" value={slot.day_of_week} onChange={e => setSlot({ ...slot, day_of_week: Number(e.target.value) })}>{days.map((day, index) => <option key={day} value={index}>{day}</option>)}</select></Field><Field label="Start time"><input aria-label="Start time" className="inp" type="time" value={slot.start_time} onChange={e => setSlot({ ...slot, start_time: e.target.value })} /></Field><Field label="End time"><input aria-label="End time" className="inp" type="time" value={slot.end_time} onChange={e => setSlot({ ...slot, end_time: e.target.value })} /></Field><Field label="Room"><input aria-label="Room" className="inp" value={slot.room} onChange={e => setSlot({ ...slot, room: e.target.value })} /></Field><Field label="Effective from"><input aria-label="Effective from" className="inp" type="date" value={slot.effective_from} onChange={e => setSlot({ ...slot, effective_from: e.target.value })} /></Field><Field label="Effective to"><input aria-label="Effective to" className="inp" type="date" value={slot.effective_to} onChange={e => setSlot({ ...slot, effective_to: e.target.value })} /></Field></>}
      {modal === 'decision' && <><p>{decision.title}</p>{decision.kind === 'allocation' && <><p>Proposed teacher: {decision.proposal.allocation?.faculty_name}</p><p>{decision.proposal.rationale || decision.proposal.latest_rationale}</p></>}<Field label="Decision remarks"><textarea aria-label="Decision remarks" className="inp" rows={3} value={remarks} onChange={e => setRemarks(e.target.value)} /></Field></>}
    </Modal>}
  </div>
}

function Field({ label, children }: any) { return <div className="form-row"><label>{label}</label>{children}</div> }
