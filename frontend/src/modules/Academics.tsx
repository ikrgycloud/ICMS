import SectionRoomPicker from './SectionRoomPicker'
import { useEffect, useState } from 'react'
import { api } from '../api'
import { DecisionToast, GatedBtn, Modal, PageHead, Spinner, Pill } from './kit'

const DAY_OPTIONS = [
  { value: 0, label: 'Monday' },
  { value: 1, label: 'Tuesday' },
  { value: 2, label: 'Wednesday' },
  { value: 3, label: 'Thursday' },
  { value: 4, label: 'Friday' },
  { value: 5, label: 'Saturday' },
]

export default function Academics({ caps, go, user, initialTab = 'sections', offeringWorkspace = false }: { caps: any, go?: (view: string) => void, user?: any, initialTab?: 'sections' | 'courses' | 'offerings' | 'programmes', offeringWorkspace?: boolean }) {
  const [tab, setTab] = useState<'sections' | 'courses' | 'offerings' | 'programmes'>(initialTab)
  const [sections, setSections] = useState<any>(null)
  const [courses, setCourses] = useState<any>(null)
  const [offerings, setOfferings] = useState<any>({ offerings: [] })
  const [programmes, setProgrammes] = useState<any>(null)
  const [showAdd, setShowAdd] = useState(false)
  const [showProgrammeAdd, setShowProgrammeAdd] = useState(false)
  const [programmeError, setProgrammeError] = useState('')
  const [programmeSaving, setProgrammeSaving] = useState(false)
  const programmeNeedsApproval = [10, 17].includes(Number(user?.office_n))
  const [selectedDepartmentId, setSelectedDepartmentId] = useState('')
  const [showCourseAdd, setShowCourseAdd] = useState(false)
  const [courseForm, setCourseForm] = useState({ code: '', title: '', dept_code: '', credits: 3, semester: 1, description: '', regulation: 'R2023', course_type: 'Theory', category: 'Professional Core', ltp: '3-0-0', prerequisite: '' })
  const [showTimetable, setShowTimetable] = useState(false)
  const [showAnnouncement, setShowAnnouncement] = useState(false)
  const [decision, setDecision] = useState<any>(null)
  const [selectedSection, setSelectedSection] = useState<any>(null)
  const [timetable, setTimetable] = useState<any>({ entries: [] })
  const [editingEntry, setEditingEntry] = useState<any>(null)
  const [form, setForm] = useState({ course_id: '', offering_id: '', section_code: 'A', room_id: '', room: '', schedule: 'Mon/Wed 10:00', capacity: 60 })
  const [programmeForm, setProgrammeForm] = useState({ department_id: '', code: '', name: '', level: 'UG', duration_years: 4, programme_template: '', effective_term: '', rationale: '' })
  const [timetableForm, setTimetableForm] = useState({
    day_of_week: 0,
    start_time: '09:00',
    end_time: '10:00',
    room: 'LH-5',
    building: 'Academic Block',
    effective_from: '',
    effective_to: '',
  })
  const [announcementForm, setAnnouncementForm] = useState({
    title: '',
    body: '',
    audience: 'section',
    expires_at: '',
  })
  const [showHodReview, setShowHodReview] = useState(false)
  const [showFacultyAssignment, setShowFacultyAssignment] = useState(false)
  const [workflowSection, setWorkflowSection] = useState('')
  const [workflowSlots, setWorkflowSlots] = useState<any[]>([])
  const [workflowPlans, setWorkflowPlans] = useState<any[]>([])
  const [workflowSessions, setWorkflowSessions] = useState<any[]>([])
  const [workflowBusy, setWorkflowBusy] = useState(false)
  const [sessionDate, setSessionDate] = useState('')
  const [facultyOptions, setFacultyOptions] = useState<any[]>([])
  const [facultyAssignment, setFacultyAssignment] = useState({ section_id: '', faculty_id: '' })
  const [selectedOffering, setSelectedOffering] = useState<any>(null)
  const [hodReviewForm, setHodReviewForm] = useState({
    required_faculty_count: 0,
    required_sections: 0,
    expected_capacity: 0,
    delivery_type: 'theory',
    remarks: '',
  })
  const [savingHodReview, setSavingHodReview] = useState(false)
  const [submittingHodReview, setSubmittingHodReview] = useState(false)

  function load() {
    api.sections().then(setSections).catch(() => {})
    api.courses().then(setCourses).catch(() => {})
    api.academicProgrammes().then(setProgrammes).catch(() => {})
    api.courseOfferings().then((response) => setOfferings(response ?? { offerings: [] })).catch(() => setOfferings({ offerings: [] }))
    // Some endpoints may return an empty response while the database is still
    // starting.  Keep the view renderable until a later refresh succeeds.
    api.sections().then((response) => setSections(response ?? { sections: [] })).catch(() => setSections({ sections: [] }))
    api.courses().then((response) => setCourses(response ?? { courses: [] })).catch(() => setCourses({ courses: [] }))
  }

  useEffect(() => {
    load()
  }, [])

  useEffect(() => {
    setTab(initialTab)
  }, [initialTab])

  async function submitSection() {
    const offering = (offerings.offerings || []).find((row: any) => row.id === form.offering_id)
    if (!offering) {
      setDecision({ outcome: 'DENY', reason: 'Choose an eligible course offering before creating a section.' })
      return
    }
    const requested = Number(offering.hod_input?.required_sections || 0)
    const created = Number(offering.sections?.length || 0)
    const superAdmin = user?.role === 'Super Admin' && user?.institute_id
    if (!superAdmin && (String(offering.hod_input?.status || '').toLowerCase() !== 'submitted' || requested <= created)) {
      setDecision({ outcome: 'DENY', reason: 'This offering is not ready for another section. Select an offering with submitted HOD requirements and remaining section capacity.' })
      return
    }
    try {
      const response = await api.createSection(form)
      setDecision(response.decision)
      setShowAdd(false)
      load()
    } catch (error: any) {
      setDecision({ outcome: 'DENY', reason: error.message })
    }
  }

  async function submitProgramme() {
    if (!programmeForm.department_id || !programmeForm.code.trim() || !programmeForm.name.trim()) {
      setProgrammeError('Choose a department and enter the programme code and name.')
      return
    }
    if (programmeNeedsApproval && (!programmeForm.effective_term.trim() || !programmeForm.rationale.trim())) { setProgrammeError('Enter the effective term and academic rationale for Dean approval.'); return }
    setProgrammeSaving(true); setProgrammeError('')
    try {
      const response = await api.createAcademicProgramme(programmeForm)
      setDecision(response.decision)
      setShowProgrammeAdd(false)
      setProgrammeForm({ department_id: '', code: '', name: '', level: 'UG', duration_years: 4, programme_template: '', effective_term: '', rationale: '' })
      load()
      if (response.proposal) go?.('program_proposals')
    } catch (error: any) {
      setProgrammeError(error.message || 'Unable to submit the programme.')
    } finally { setProgrammeSaving(false) }
  }
  async function submitCourse() {
    try { const result = await api.createCourse(courseForm); setDecision(result.decision); setShowCourseAdd(false); setCourseForm({ ...courseForm, code: '', title: '', description: '', prerequisite: '' }); load() }
    catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
  }

  async function openTimetable(section: any) {
    setSelectedSection(section)
    setEditingEntry(null)
    setTimetableForm({
      day_of_week: 0,
      start_time: '09:00',
      end_time: '10:00',
      room: section.room || 'LH-1',
      building: 'Academic Block',
      effective_from: '',
      effective_to: '',
    })
    try {
      const response = await api.sectionTimetable(section.id)
      setTimetable(response)
    } catch {
      setTimetable({ entries: [] })
    }
    setShowTimetable(true)
  }

  function startEditEntry(entry: any) {
    setEditingEntry(entry)
    setTimetableForm({
      day_of_week: entry.day_of_week,
      start_time: entry.start_time,
      end_time: entry.end_time,
      room: entry.room || selectedSection?.room || '',
      building: entry.building || 'Academic Block',
      effective_from: entry.effective_from || '',
      effective_to: entry.effective_to || '',
    })
  }

  async function saveTimetable() {
    if (!selectedSection) return
    if (!timetableForm.start_time || !timetableForm.end_time || timetableForm.end_time <= timetableForm.start_time) {
      setDecision({ outcome: 'DENY', reason: 'End time must be later than start time.' })
      return
    }
    if (timetableForm.effective_from && timetableForm.effective_to && timetableForm.effective_to < timetableForm.effective_from) {
      setDecision({ outcome: 'DENY', reason: 'Effective end date cannot be earlier than the start date.' })
      return
    }
    try {
      const response = editingEntry
        ? await api.updateTimetableEntry(editingEntry.id, timetableForm)
        : await api.createTimetableEntry(selectedSection.id, timetableForm)
      setDecision(response.decision)
      await openTimetable(selectedSection)
    } catch (error: any) {
      setDecision({ outcome: 'DENY', reason: error.message })
    }
  }

  async function deactivateEntry(entryId: string) {
    try {
      const response = await api.deactivateTimetableEntry(entryId)
      setDecision(response.decision)
      if (selectedSection) await openTimetable(selectedSection)
    } catch (error: any) {
      setDecision({ outcome: 'DENY', reason: error.message })
    }
  }

  async function publishAnnouncement() {
    if (!selectedSection) return
    try {
      const response = await api.publishAnnouncement({
        ...announcementForm,
        section_id: selectedSection.id,
      })
      setDecision(response.decision)
      setShowAnnouncement(false)
      setAnnouncementForm({ title: '', body: '', audience: 'section', expires_at: '' })
    } catch (error: any) {
      setDecision({ outcome: 'DENY', reason: error.message })
    }
  }

  async function openHodReview(offering: any) {
    if (user?.role === 'Super Admin' && user?.institute_id) {
      const sectionId = offering.sections?.[0]?.id || ''
      setWorkflowSection(sectionId)
      await loadWorkflowDetails(offering.id, sectionId)
    }
    try {
      const response = await api.hodInput(offering.id)
      const hod = response.hod_input || null
      setSelectedOffering(offering)
      setHodReviewForm({
        required_faculty_count: hod?.required_faculty_count ?? 0,
        required_sections: hod?.required_sections ?? 0,
        expected_capacity: hod?.expected_capacity ?? 0,
        delivery_type: hod?.delivery_type ?? 'theory',
        remarks: hod?.remarks ?? '',
      })
      setShowHodReview(true)
    } catch (error: any) {
      setSelectedOffering(offering)
      setHodReviewForm({
        required_faculty_count: 0,
        required_sections: 0,
        expected_capacity: 0,
        delivery_type: 'theory',
        remarks: '',
      })
      setShowHodReview(true)
    }
  }

  async function loadWorkflowDetails(offeringId: string, sectionId: string) {
    try {
      const [plans, sessions, slots] = await Promise.all([api.timetablePlans(), api.classSessions(), sectionId ? api.sectionTimetable(sectionId) : Promise.resolve({ entries: [] })])
      setWorkflowPlans((plans.plans || []).filter((plan: any) => plan.offering_id === offeringId))
      setWorkflowSessions((sessions.sessions || []).filter((session: any) => (sectionId ? session.section_id === sectionId : false)))
      setWorkflowSlots((slots.entries || []).filter((slot: any) => slot.status === 'active'))
    } catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
  }

  async function runWorkflow(action: () => Promise<any>) {
    if (!selectedOffering) return
    setWorkflowBusy(true)
    try {
      await action()
      await loadWorkflowDetails(selectedOffering.id, workflowSection)
      const response = await api.courseOfferings()
      const refreshed = (response.offerings || []).find((offering: any) => offering.id === selectedOffering.id)
      if (refreshed) setSelectedOffering(refreshed)
      setOfferings(response)
      setDecision({ outcome: 'ALLOW', reason: 'Workflow action completed.' })
    } catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
    finally { setWorkflowBusy(false) }
  }

  async function saveHodReview() {
    if (!selectedOffering) return
    setSavingHodReview(true)
    try {
      const response = await api.saveHodInput(selectedOffering.id, hodReviewForm)
      setDecision(response.decision)
      setShowHodReview(false)
      await load()
    } catch (error: any) {
      setDecision({ outcome: 'DENY', reason: error.message })
    } finally {
      setSavingHodReview(false)
    }
  }

  async function submitHodReview() {
    if (!selectedOffering) return
    setSubmittingHodReview(true)
    try {
      // Submit is the primary action in this modal. Persist the values first
      // so a newly opened offering does not fail because it has no HODInput
      // row yet (the API submit route deliberately only transitions a saved
      // input record).
      await api.saveHodInput(selectedOffering.id, hodReviewForm)
      const response = await api.submitHodInput(selectedOffering.id)
      setDecision(response.decision)
      setShowHodReview(false)
      await load()
    } catch (error: any) {
      setDecision({ outcome: 'DENY', reason: error.message })
    } finally {
      setSubmittingHodReview(false)
    }
  }

  async function openFacultyAssignment(offering = selectedOffering, sectionId = '') {
    if (!offering) return
    if (!offering.sections?.length) {
      setDecision({ outcome: 'DENY', reason: 'Create a section first, then assign faculty to it.' })
      return
    }
    try {
      const result = await api.superadminOfferingFaculty(offering.id)
      setFacultyOptions(result.faculty || [])
      setSelectedOffering(offering)
      setFacultyAssignment({ section_id: sectionId || offering.sections[0].id, faculty_id: '' })
      setShowFacultyAssignment(true)
    } catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
  }

  async function assignFaculty() {
    if (!selectedOffering || !facultyAssignment.section_id || !facultyAssignment.faculty_id) {
      setDecision({ outcome: 'DENY', reason: 'Choose a section and faculty member.' })
      return
    }
    try {
      await api.superadminAssignFaculty(selectedOffering.id, facultyAssignment)
      setShowFacultyAssignment(false)
      setShowHodReview(false)
      setDecision({ outcome: 'ALLOW', reason: 'Faculty assigned to the section.' })
      load()
    } catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
  }

  function hodStatusText(offering: any) {
    const raw = String(offering?.hod_input?.status || '')
    const normalized = raw.toLowerCase()
    if (normalized === 'submitted') return 'Reviewed'
    if (normalized === 'reviewed' || normalized === 'completed' || normalized === 'approved') return 'Reviewed'
    return raw || 'Pending'
  }

  function workflowForOffering(offering: any) {
    if (Array.isArray(offering?.workflow) && offering.workflow.length) {
      return offering.workflow.map((step: any) => ({ key: step.key, label: step.label, detail: step.state === 'active' ? 'Current workflow stage' : step.completed ? 'Completed from live workflow state' : 'Waiting for the owning office', done: Boolean(step.completed), active: step.state === 'active' }))
    }
    const hodDone = String(offering?.hod_input?.status || '').toLowerCase() === 'submitted'
    return [
      { label: 'Offering', detail: 'Academic Coordinator created the offering', done: true },
      { label: 'HOD Review', detail: hodDone ? 'HOD reviewed and submitted input' : 'HOD input awaits submission', done: hodDone },
      { label: 'Faculty Allocation', detail: 'Faculty allocation can start after HOD review', done: hodDone },
      { label: 'Sections', detail: 'Sections are created from HOD requirements', done: Boolean(offering?.sections?.length) },
      { label: 'Timetable', detail: 'Timetable slots are linked to section readiness', done: Boolean(offering?.sections?.length) },
      { label: 'Dean Academics', detail: 'Dean review checks the downstream chain', done: false },
    ]
  }

  if (!sections || !courses || !programmes) return <Spinner />

  const allDepartments = programmes.departments || []
  const selectedDepartmentCard = allDepartments.find((department: any) => department.id === selectedDepartmentId)
  const selectedProgrammeIds = new Set((programmes.programmes || []).filter((programme: any) => !selectedDepartmentId || programme.department_id === selectedDepartmentId).map((programme: any) => programme.id))
  const sectionRows = (Array.isArray(sections.sections) ? sections.sections : []).filter((section: any) => !selectedDepartmentId || section.department_id === selectedDepartmentId)
  const courseRows = (Array.isArray(courses.courses) ? courses.courses : []).filter((course: any) => !selectedDepartmentId || course.dept === selectedDepartmentCard?.code)
  const offeringRows = (Array.isArray(offerings.offerings) ? offerings.offerings : []).filter((offering: any) => !selectedDepartmentId || selectedProgrammeIds.has(offering.program_id))
  // The HOD workspace is an action queue. Historical offerings that have
  // already entered timetable review or been published cannot accept HOD
  // changes, so showing them as "Pending" would be misleading.
  const visibleOfferingRows = offeringWorkspace
    ? offeringRows.filter((offering: any) => ['Draft', 'HOD Input Pending', 'Ready'].includes(String(offering.status || '')))
    : offeringRows
  const isSuperAdmin = user?.role === 'Super Admin' && user?.institute_id
  const eligibleSectionOfferings = offeringRows.filter((offering: any) => {
    if (isSuperAdmin) return true
    const requested = Number(offering.hod_input?.required_sections || 0)
    const created = Number(offering.sections?.length || 0)
    return String(offering.hod_input?.status || '').toLowerCase() === 'submitted' && requested > created
  })
  const nextSectionCode = (offering: any) => {
    const used = new Set((offering?.sections || []).map((section: any) => String(section.section || '').trim().toUpperCase()))
    for (let index = 0; index < 26; index += 1) {
      const candidate = String.fromCharCode(65 + index)
      if (!used.has(candidate)) return candidate
    }
    return `S${used.size + 1}`
  }
  const openSectionCreate = (preferredOffering?: any) => {
    const offering = preferredOffering && eligibleSectionOfferings.some((row: any) => row.id === preferredOffering.id)
      ? preferredOffering
      : eligibleSectionOfferings[0]
    if (!offering) {
      setTab('offerings')
      setDecision({ outcome: 'DENY', reason: 'No offering is ready for a section yet. Submit HOD requirements and ensure its requested section count has not already been reached.' })
      return
    }
    setForm({ course_id: offering.course_id, offering_id: offering.id, section_code: nextSectionCode(offering), room_id: '', room: '', schedule: 'Mon/Wed 10:00', capacity: 60 })
    setShowAdd(true)
  }
  const selectedSectionOffering = eligibleSectionOfferings.find((offering: any) => offering.id === form.offering_id)
  const hodRequirementsSubmitted = String(selectedOffering?.hod_input?.status || '').toLowerCase() === 'submitted'
  const selectedDepartment = (programmes?.departments || []).find((department: any) => department.id === programmeForm.department_id)
  const departmentProgrammes = (programmes?.programmes || []).filter((programme: any) => !programmeForm.department_id || programme.department_id === programmeForm.department_id)

  const handleDepartmentChange = (value: string) => {
    const nextDepartment = value
    setProgrammeForm({
      ...programmeForm,
      department_id: nextDepartment,
      programme_template: '',
      code: '',
      name: '',
    })
  }

  const handleTemplateChange = (value: string) => {
    const template = (programmes?.programmes || []).find((programme: any) => programme.id === value)
    setProgrammeForm({
      ...programmeForm,
      programme_template: value,
      code: template?.code || programmeForm.code,
      name: template?.name || programmeForm.name,
      level: template?.level || programmeForm.level,
    })
  }
  async function deleteMaster(kind: 'programme' | 'course' | 'section', id: string) {
    if (!window.confirm(`Delete this ${kind}? This cannot be undone.`)) return
    try {
      if (kind === 'programme') await api.deleteAcademicProgramme(id)
      if (kind === 'course') await api.deleteAcademicCourse(id)
      if (kind === 'section') await api.deleteAcademicSection(id)
      load()
    } catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
  }
  async function deleteOffering(id: string) {
    if (!window.confirm('Delete this course offering? Delete its sections first, if any exist.')) return
    try {
      await api.deleteCourseOffering(id)
      load()
    } catch (error: any) { setDecision({ outcome: 'DENY', reason: error.message }) }
  }

  return (
    <div className="fade-in">
      <PageHead
        title={offeringWorkspace ? 'Course Offerings — HOD Requests' : 'Academics'}
        sub={offeringWorkspace ? 'Set department delivery requirements that unlock governed section planning.' : selectedDepartmentCard ? `${selectedDepartmentCard.name} workspace — manage its branches, courses, offerings and sections.` : 'Choose a department below to open its academic workspace.'}
        right={offeringWorkspace ? undefined : (tab === 'programmes' ? <GatedBtn can={!!caps.create_program} onClick={() => { setProgrammeForm({ ...programmeForm, department_id: selectedDepartmentId || programmes.departments[0]?.id || '' }); setProgrammeError(''); setShowProgrammeAdd(true) }}>{programmeNeedsApproval ? '+ Propose programme' : '+ Create programme'}</GatedBtn> : tab === 'courses' ? <GatedBtn can={isSuperAdmin} onClick={() => { setCourseForm({ ...courseForm, dept_code: selectedDepartmentCard?.code || programmes.departments[0]?.code || '' }); setShowCourseAdd(true) }}>+ Create course</GatedBtn> : tab === 'offerings' ? <GatedBtn can={isSuperAdmin} onClick={() => go?.('coordinator_course_offerings')}>+ Create course offering</GatedBtn> : <GatedBtn can={!!caps.create_section} onClick={() => openSectionCreate()}>+ Create section</GatedBtn>)}
      />

      {!offeringWorkspace && <div className="card" style={{ marginBottom: 18 }}><div className="card-pad"><div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, marginBottom: 14 }}><div><b>Choose department</b><div className="hint">Open one department to manage its academic branches and records.</div></div><button type="button" className={`btn btn-sm ${!selectedDepartmentId ? 'btn-brass' : 'btn-out'}`} onClick={() => setSelectedDepartmentId('')}>All departments</button></div><div style={{ display: 'flex', flexWrap: 'wrap', gap: 12 }}>{allDepartments.map((department: any) => { const active = department.id === selectedDepartmentId; const branchCount = (programmes.programmes || []).filter((programme: any) => programme.department_id === department.id).length; return <button key={department.id} type="button" onClick={() => setSelectedDepartmentId(department.id)} style={{ width: 164, minHeight: 112, textAlign: 'left', borderRadius: 14, padding: '16px', cursor: 'pointer', border: active ? '2px solid #b7791f' : '1px solid #d8dee8', color: active ? '#4a220c' : '#1e293b', background: active ? 'linear-gradient(135deg,#fff5d8,#f5dfaa)' : '#fff', boxShadow: active ? '0 6px 16px rgba(183,121,31,.16)' : 'none' }}><span style={{ display: 'block', fontSize: 11, fontWeight: 800, letterSpacing: '.08em', color: '#9a6a25' }}>{department.code}</span><b style={{ display: 'block', marginTop: 8, fontSize: 14, lineHeight: 1.3 }}>{department.name}</b><small style={{ display: 'block', marginTop: 10, color: '#64748b' }}>{branchCount} branch{branchCount === 1 ? '' : 'es'}</small></button> })}</div></div></div>}

      {!offeringWorkspace && <div className="tabs">
        <button className={`tab ${tab === 'programmes' ? 'on' : ''}`} onClick={() => setTab('programmes')} type="button">Branches / Programmes ({[...selectedProgrammeIds].length})</button>
        <button className={`tab ${tab === 'sections' ? 'on' : ''}`} onClick={() => setTab('sections')} type="button">Sections ({sectionRows.length})</button>
        <button className={`tab ${tab === 'courses' ? 'on' : ''}`} onClick={() => setTab('courses')} type="button">Course catalog ({courseRows.length})</button>
        <button className={`tab ${tab === 'offerings' ? 'on' : ''}`} onClick={() => setTab('offerings')} type="button">Course offerings ({offeringRows.length})</button>
      </div>}

      {tab === 'programmes' && <div className="card"><div className="card-pad"><p className="hint">Create the programme master here, then the Admissions Office can add it to an admission cycle.</p></div><div className="tbl-scroll"><table className="tbl"><thead><tr><th>Code</th><th>Programme</th><th>Department</th><th>Level</th><th>Duration</th>{isSuperAdmin && <th />}</tr></thead><tbody>{programmes.programmes.filter((programme: any) => !selectedDepartmentId || programme.department_id === selectedDepartmentId).map((programme: any) => <tr key={programme.id}><td className="mono"><b>{programme.code}</b></td><td>{programme.name}</td><td>{programme.department}</td><td>{programme.level}</td><td>{programme.duration_years} years</td>{isSuperAdmin && <td><button className="btn btn-sm btn-out" onClick={() => deleteMaster('programme', programme.id)}>Delete</button></td>}</tr>)}</tbody></table></div></div>}

      {tab === 'sections' && (
        <div className="card">
          <div className="tbl-scroll">
            <table className="tbl">
              <thead><tr><th>Course</th><th>Sec</th><th>Faculty</th><th>Schedule</th><th>Room</th><th>Enrolled</th><th>Manage</th>{isSuperAdmin && <th />}</tr></thead>
              <tbody>
                {sectionRows.map((section: any) => (
                  <tr key={section.id}>
                    <td><b className="mono">{section.course_code}</b> • {section.course_title}</td>
                    <td>{section.section}</td>
                    <td>{section.faculty}</td>
                    <td>{section.schedule}</td>
                    <td>{section.room}</td>
                    <td><span className="fill-bar"><span style={{ width: `${section.capacity ? Math.min(100, ((section.enrolled + (section.provisional || 0)) / section.capacity) * 100) : 0}%` }} /></span> {section.enrolled} confirmed{section.provisional > 0 && <> + {section.provisional} provisional</>} / {section.capacity}</td>
                    <td>
                      <div className="row-actions">
                        {caps.manage_timetable && <button className="btn btn-sm btn-out" onClick={() => openTimetable(section)} type="button">Timetable</button>}
                        {isSuperAdmin && section.offering_id && <button className="btn btn-sm btn-brass" type="button" onClick={() => { const offering = (offerings.offerings || []).find((item: any) => item.id === section.offering_id); if (offering) void openFacultyAssignment(offering, section.id); else setDecision({ outcome: 'DENY', reason: 'Course offering is unavailable. Refresh the page and try again.' }) }}>Assign faculty</button>}
                        {caps.publish_announcement && <button className="btn btn-sm btn-out" onClick={() => { setSelectedSection(section); setShowAnnouncement(true) }} type="button">Notice</button>}
                      </div>
                    </td>
                    {isSuperAdmin && <td><button className="btn btn-sm btn-out" onClick={() => deleteMaster('section', section.id)}>Delete</button></td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'courses' && (
        <div className="card">
          <div className="tbl-scroll">
            <table className="tbl">
              <thead><tr><th>Code</th><th>Title</th><th>Dept</th><th>Credits</th><th>Semester</th>{isSuperAdmin && <th />}</tr></thead>
              <tbody>
                {courseRows.map((course: any) => (
                  <tr key={course.id}>
                    <td className="mono"><b>{course.code}</b></td>
                    <td>{course.title}</td>
                    <td>{course.dept}</td>
                    <td>{course.credits}</td>
                    <td>Sem {course.semester}</td>
                    {isSuperAdmin && <td><button className="btn btn-sm btn-out" onClick={() => deleteMaster('course', course.id)}>Delete</button></td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'offerings' && (
        <div className={`card ${offeringWorkspace ? 'hod-offering-register' : ''}`}>
          {offeringWorkspace && <div className="hod-offering-hero">
            <div><span>DEPARTMENT DELIVERY CONTROL</span><h3>Review new course offerings</h3><p>New offerings for your department appear here. Select “Provide HOD input”, enter the requirements, and submit them for section planning.</p></div>
            <div className="hod-offering-count"><b>{visibleOfferingRows.filter((row: any) => String(row.hod_input?.status || '').toLowerCase() !== 'submitted').length}</b><small>awaiting your input</small></div>
          </div>}
          <div className="card-pad">
            <p className="hint">{offeringWorkspace ? 'Only offerings within your department are listed. Creating or changing an offering remains with the Academic Coordinator.' : 'Coordinator-created offerings within your department scope. Operational changes remain with the Academic Coordinator.'}</p>
          </div>
          <div className="tbl-scroll">
            <table className="tbl">
              <thead><tr><th>Course</th><th>Program</th><th>Academic year / term</th><th>Status</th><th>HOD input</th><th>Sections</th><th>Readiness</th>{isSuperAdmin && <th />}</tr></thead>
              <tbody>
                {visibleOfferingRows.map((offering: any) => (
                  <tr key={offering.id}>
                    <td><b className="mono">{offering.course_code}</b><br />{offering.course_title}</td>
                    <td>{offering.program_code || offering.program}</td>
                    <td>{offering.academic_year}<br /><span className="hint">{offering.term}</span></td>
                    <td><span className="state-pill">{offering.status}</span></td>
                    <td><span className="state-pill" onClick={() => openHodReview(offering)} style={{ cursor: 'pointer' }}>{hodStatusText(offering)}</span></td>
                    <td>{offering.sections?.length || 0} / {offering.hod_input?.required_sections || 0}</td>
                    <td>
                      <div className="row-actions">
                        <button className={`btn btn-sm ${offeringWorkspace && String(offering.hod_input?.status || '').toLowerCase() !== 'submitted' ? 'btn-brass' : 'btn-out'}`} onClick={() => openHodReview(offering)} type="button">{offeringWorkspace && String(offering.hod_input?.status || '').toLowerCase() !== 'submitted' ? 'Provide HOD input' : 'View requirements'}</button>
                        {isSuperAdmin && <button className="btn btn-sm btn-brass" type="button" onClick={() => void openFacultyAssignment(offering)}>Assign faculty</button>}
                        {eligibleSectionOfferings.some((row: any) => row.id === offering.id) && caps.create_section && <button className="btn btn-sm btn-brass" onClick={() => openSectionCreate(offering)} type="button">Add section</button>}
                      </div>
                      <div className="hint">{offering.readiness?.ready ? 'Ready' : 'In preparation'}</div>
                    </td>
                    {isSuperAdmin && <td><button className="btn btn-sm btn-out" onClick={() => deleteOffering(offering.id)} type="button">Delete</button></td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!visibleOfferingRows.length && <div className="card-pad"><p className="hint">{offeringWorkspace ? 'There are no offerings awaiting department requirements.' : 'No course offerings are currently visible in your department scope.'}</p></div>}
          {offeringWorkspace && <style>{`.hod-offering-register{overflow:hidden}.hod-offering-hero{display:flex;justify-content:space-between;gap:24px;padding:22px 24px;background:linear-gradient(120deg,#3d1722 0%,#6f2438 58%,#9a6a25 160%);color:#fff}.hod-offering-hero span{font-size:10px;font-weight:800;letter-spacing:.12em;color:#efcf92}.hod-offering-hero h3{margin:6px 0;font-size:21px}.hod-offering-hero p{max-width:620px;margin:0;color:#f7e9ec;font-size:13px;line-height:1.55}.hod-offering-count{min-width:126px;align-self:center;padding:13px 17px;border:1px solid rgba(255,255,255,.3);border-radius:13px;background:rgba(255,255,255,.1);text-align:center}.hod-offering-count b{display:block;font-size:28px}.hod-offering-count small{text-transform:uppercase;font-size:9px;letter-spacing:.08em;color:#f6dfb8}@media(max-width:640px){.hod-offering-hero{padding:18px;flex-direction:column}.hod-offering-count{align-self:flex-start}}`}</style>}
        </div>
      )}

      {showAdd && (
        <Modal
          title="Create a course section"
          onClose={() => setShowAdd(false)}
          footer={<><button className="btn btn-out" onClick={() => setShowAdd(false)} type="button">Cancel</button><button className="btn btn-brass" onClick={submitSection} disabled={!selectedSectionOffering} type="button">Create section</button></>}
        >
          <div className="card-pad" style={{ marginBottom: 14, borderRadius: 12, background: 'linear-gradient(135deg, #f8f3f5, #fff)' }}>
            <b>Section planning</b><p className="hint" style={{ margin: '5px 0 0' }}>Only offerings with submitted HOD requirements and remaining section capacity are available.</p>
          </div>
          <div className="form-row"><label>Eligible course offering</label>
            <select className="select" value={form.offering_id} onChange={e => { const offering = eligibleSectionOfferings.find((row: any) => row.id === e.target.value); if (offering) setForm({ ...form, offering_id: offering.id, course_id: offering.course_id, section_code: nextSectionCode(offering), room_id: '', room: '' }) }}>
              {eligibleSectionOfferings.map((offering: any) => <option key={offering.id} value={offering.id}>{offering.course_code} — {offering.course_title} · {offering.program_code || offering.program}</option>)}
            </select>
          </div>
          {selectedSectionOffering && <div className="grid-2" style={{ marginBottom: 14 }}><div className="form-row"><label>HOD-approved sections</label><div className="inp" style={{ background: '#f8f9fb' }}>{selectedSectionOffering.sections?.length || 0} created of {selectedSectionOffering.hod_input?.required_sections || 0} requested</div></div><div className="form-row"><label>Department capacity target</label><div className="inp" style={{ background: '#f8f9fb' }}>{selectedSectionOffering.hod_input?.expected_capacity || 'Not specified'} students</div></div></div>}
          <div className="grid-2">
            <div className="form-row"><label>Section code</label><input className="inp" value={form.section_code} maxLength={12} onChange={e => setForm({ ...form, section_code: e.target.value.toUpperCase() })} /></div>
            <div className="form-row"><label>Section capacity</label><input className="inp" type="number" min="1" max="1000" value={form.capacity} onChange={e => setForm({ ...form, capacity: Number(e.target.value || 1) })} /></div>
          </div>
          <div className="grid-2">
            <SectionRoomPicker offeringId={form.offering_id} value={form.room_id} onChange={(room_id, room) => setForm(previous => ({ ...previous, room_id, room }))} />
            <div className="form-row"><label>Schedule</label><input className="inp" value={form.schedule} onChange={e => setForm({ ...form, schedule: e.target.value })} /></div>
          </div>
        </Modal>
      )}

      {showProgrammeAdd && <Modal title={programmeNeedsApproval ? "Submit programme for Dean approval" : "Create academic programme"} onClose={() => { if (!programmeSaving) setShowProgrammeAdd(false) }} footer={<><button className="btn btn-out" disabled={programmeSaving} onClick={() => setShowProgrammeAdd(false)} type="button">Cancel</button><button className="btn btn-brass" disabled={programmeSaving} onClick={submitProgramme} type="button">{programmeSaving ? "Submitting?" : programmeNeedsApproval ? "Submit to Dean Academic" : "Create programme"}</button></>}>
        {programmeError && <div className="calendar-banner warn" role="alert">{programmeError}</div>}
        {programmeNeedsApproval && <><p className="hint">This sends a request to Dean Academic. The programme is created after approval.</p><div className="form-row"><label>Effective term</label><input aria-label="Effective term" className="inp" value={programmeForm.effective_term} placeholder="Example: 2026-Odd" onChange={e => setProgrammeForm({ ...programmeForm, effective_term: e.target.value })} /></div><div className="form-row"><label>Academic rationale</label><textarea aria-label="Academic rationale" className="inp" rows={3} value={programmeForm.rationale} onChange={e => setProgrammeForm({ ...programmeForm, rationale: e.target.value })} /></div></>}
        <div style={{ display: 'grid', gap: 18 }}>
          <div style={{ background: 'linear-gradient(135deg, rgba(19,74,124,0.12), rgba(255,255,255,0.9))', border: '1px solid rgba(19,74,124,0.12)', borderRadius: 16, padding: 16 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
              <div>
                <div className="eyebrow" style={{ letterSpacing: '0.12em', textTransform: 'uppercase', color: '#55718f', fontSize: 11, fontWeight: 700 }}>Academic structure</div>
                <h3 style={{ margin: '4px 0 0', fontSize: 20 }}>{selectedDepartment ? selectedDepartment.name : 'Select department'}</h3>
              </div>
              <div style={{ borderRadius: 999, background: '#eff6ff', color: '#1d4ed8', padding: '8px 12px', fontWeight: 700, fontSize: 12 }}>{selectedDepartment?.code || 'Dept'}</div>
            </div>
            <div className="grid-2">
              <div className="form-row"><label>Department</label><select className="select" value={programmeForm.department_id} onChange={e => handleDepartmentChange(e.target.value)}><option value="">Choose department</option>{programmes.departments.map((department: any) => <option key={department.id} value={department.id}>{department.code} - {department.name}</option>)}</select></div>
              <div className="form-row"><label>Programme catalog</label><select className="select" value={programmeForm.programme_template} onChange={e => handleTemplateChange(e.target.value)}><option value="">Select existing programme</option>{departmentProgrammes.map((programme: any) => <option key={programme.id} value={programme.id}>{programme.code} - {programme.name}</option>)}</select></div>
            </div>
          </div>

          <div className="grid-2">
            <div className="form-row"><label>Programme code</label><input className="inp" value={programmeForm.code} onChange={e => setProgrammeForm({ ...programmeForm, code: e.target.value.toUpperCase() })} placeholder="BTECH-AI" /></div>
            <div className="form-row"><label>Level</label><select className="select" value={programmeForm.level} onChange={e => setProgrammeForm({ ...programmeForm, level: e.target.value })}>{['UG', 'PG', 'DIPLOMA', 'PHD', 'CERTIFICATE'].map(level => <option key={level}>{level}</option>)}</select></div>
          </div>

          <div className="grid-2">
            <div className="form-row"><label>Programme name</label><input className="inp" value={programmeForm.name} onChange={e => setProgrammeForm({ ...programmeForm, name: e.target.value })} placeholder="B.Tech Artificial Intelligence" /></div>
            <div className="form-row"><label>Duration in years</label><input className="inp" type="number" min="1" max="10" value={programmeForm.duration_years} onChange={e => setProgrammeForm({ ...programmeForm, duration_years: Number(e.target.value) })} /></div>
          </div>

          {departmentProgrammes.length > 0 && (
            <div style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 14, background: '#f8fafc', padding: 12 }}>
              <div style={{ fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.12em', color: '#64748b', fontWeight: 700, marginBottom: 8 }}>Department shortlist</div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {departmentProgrammes.slice(0, 6).map((programme: any) => (
                  <span key={programme.id} style={{ background: '#e2e8f0', color: '#0f172a', borderRadius: 999, padding: '6px 10px', fontSize: 12, fontWeight: 600 }}>{programme.code}</span>
                ))}
              </div>
            </div>
          )}
        </div>
      </Modal>}

      {showCourseAdd && <Modal title="Create course catalog entry" onClose={() => setShowCourseAdd(false)} footer={<><button className="btn btn-out" onClick={() => setShowCourseAdd(false)} type="button">Cancel</button><button className="btn btn-brass" onClick={submitCourse} type="button">Create course</button></>}><div className="grid-2"><div className="form-row"><label>Course code</label><input className="inp" value={courseForm.code} onChange={e => setCourseForm({ ...courseForm, code: e.target.value.toUpperCase() })} /></div><div className="form-row"><label>Department</label><select className="select" value={courseForm.dept_code} onChange={e => setCourseForm({ ...courseForm, dept_code: e.target.value })}>{programmes.departments.map((department: any) => <option key={department.id} value={department.code}>{department.name}</option>)}</select></div><div className="form-row"><label>Course title</label><input className="inp" value={courseForm.title} onChange={e => setCourseForm({ ...courseForm, title: e.target.value })} /></div><div className="form-row"><label>Credits</label><input className="inp" type="number" min="1" value={courseForm.credits} onChange={e => setCourseForm({ ...courseForm, credits: Number(e.target.value) })} /></div><div className="form-row"><label>Semester</label><input className="inp" type="number" min="1" max="8" value={courseForm.semester} onChange={e => setCourseForm({ ...courseForm, semester: Number(e.target.value) })} /></div><div className="form-row"><label>L-T-P</label><input className="inp" value={courseForm.ltp} onChange={e => setCourseForm({ ...courseForm, ltp: e.target.value })} /></div></div></Modal>}

      {showTimetable && (
        <Modal
          title={`Timetable • ${selectedSection?.course_code || ''} ${selectedSection?.section || ''}`}
          onClose={() => setShowTimetable(false)}
          className="modal-wide"
          footer={<><button className="btn btn-out" onClick={() => setShowTimetable(false)} type="button">Close</button><button className="btn btn-brass" onClick={saveTimetable} type="button">{editingEntry ? 'Update slot' : 'Add slot'}</button></>}
        >
          <div className="grid-2">
            <div>
              <div className="form-row"><label>Day</label>
                <select className="select" value={timetableForm.day_of_week} onChange={e => setTimetableForm({ ...timetableForm, day_of_week: Number(e.target.value) })}>
                  {DAY_OPTIONS.map(day => <option key={day.value} value={day.value}>{day.label}</option>)}
                </select>
              </div>
              <div className="grid-2">
                <div className="form-row"><label>Start time</label><input className="inp" type="time" value={timetableForm.start_time} onChange={e => setTimetableForm({ ...timetableForm, start_time: e.target.value })} /></div>
                <div className="form-row"><label>End time</label><input className="inp" type="time" value={timetableForm.end_time} onChange={e => setTimetableForm({ ...timetableForm, end_time: e.target.value })} /></div>
              </div>
              <div className="grid-2">
                <div className="form-row"><label>Room</label><input className="inp" value={timetableForm.room} onChange={e => setTimetableForm({ ...timetableForm, room: e.target.value })} /></div>
                <div className="form-row"><label>Building</label><input className="inp" value={timetableForm.building} onChange={e => setTimetableForm({ ...timetableForm, building: e.target.value })} /></div>
              </div>
              <div className="grid-2"><div className="form-row"><label>Effective from</label><input className="inp" type="date" value={timetableForm.effective_from} onChange={e => setTimetableForm({ ...timetableForm, effective_from: e.target.value })} /></div><div className="form-row"><label>Effective to</label><input className="inp" type="date" value={timetableForm.effective_to} onChange={e => setTimetableForm({ ...timetableForm, effective_to: e.target.value })} /></div></div>
            </div>

            <div className="card timetable-week-grid">
              <div className="card-h"><h3>Weekly timetable</h3><span className="hint">{(timetable.entries || []).length} active slots</span></div>
              <div className="card-pad">
                <div className="timetable-grid-head"><span>Day</span><span>Slots</span></div>
                {DAY_OPTIONS.map(day => {
                  const dayEntries = (timetable.entries || []).filter((entry: any) => entry.day_of_week === day.value)
                  return <div className="timetable-grid-row" key={day.value}><strong>{day.label}</strong><div>{dayEntries.length ? dayEntries.map((entry: any) => <div className="timetable-slot" key={entry.id}><span><b>{entry.slot}</b> · {entry.room || 'Room TBD'}</span><span className="row-actions"><button className="btn btn-sm btn-out" onClick={() => startEditEntry(entry)} type="button">Edit</button><button className="btn btn-sm btn-rose" onClick={() => deactivateEntry(entry.id)} type="button">Deactivate</button></span></div>) : <span className="hint">No class scheduled</span>}</div></div>
                })}
                {(!timetable.entries || timetable.entries.length === 0) && <div className="empty">No timetable entries yet</div>}
              </div>
            </div>
          </div>
        </Modal>
      )}

      {showHodReview && selectedOffering && (
        <Modal
          title={`HOD Review • ${selectedOffering.course_code || selectedOffering.course_title || 'Course offering'}`}
          className="hod-workflow-modal"
          onClose={() => setShowHodReview(false)}
          footer={<>
            <button className="btn btn-out" onClick={() => setShowHodReview(false)} type="button">Close</button>
            {!hodRequirementsSubmitted && <><button className="btn btn-out" onClick={saveHodReview} disabled={savingHodReview} type="button">{savingHodReview ? 'Saving...' : 'Save HOD input'}</button>
            <button className="btn btn-brass" onClick={submitHodReview} disabled={submittingHodReview} type="button">{submittingHodReview ? 'Submitting...' : 'Submit HOD input'}</button></>}
          </>}
        >
          <style>{`
            .hod-workflow { display: grid; gap: 18px; color: #24262c; }
            .hod-workflow-hero { padding: 22px; border-radius: 16px; color: #fff; background: linear-gradient(135deg,#4a1630,#812b4a 62%,#b98b42); display:flex; justify-content:space-between; gap:16px; align-items:flex-start; }
            .hod-workflow-kicker { font-size:10px; letter-spacing:.12em; font-weight:800; opacity:.75; text-transform:uppercase; }
            .hod-workflow-hero h3 { margin:6px 0; font-size:22px; color:#fff; }.hod-workflow-hero p { margin:0; opacity:.85; font-size:13px; }
            .hod-workflow-stage { background:rgba(255,255,255,.14); border:1px solid rgba(255,255,255,.25); border-radius:10px; padding:8px 11px; text-align:right; font-size:11px; }.hod-workflow-stage b{display:block;font-size:13px;margin-top:3px;}
            .hod-timeline { border:1px solid #e8e9ed; border-radius:16px; padding:18px; background:#fff; }.hod-timeline-head{display:flex;justify-content:space-between;gap:12px;align-items:center;margin-bottom:14px;}.hod-timeline-head h4{margin:0;font-size:14px;}.hod-timeline-head span{font-size:12px;color:#727780;}
            .hod-timeline-steps { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; }.hod-step{min-height:80px;padding:11px;border:1px solid #e8e9ed;border-radius:12px;background:#fafafb;}.hod-step-dot{width:23px;height:23px;border-radius:50%;display:grid;place-items:center;background:#d9dce1;color:#68707b;font-size:12px;font-weight:800;margin-bottom:7px;}.hod-step.done{background:#f1faf4;border-color:#cce8d5;}.hod-step.done .hod-step-dot{background:#25834d;color:#fff}.hod-step.active{background:#fff8ea;border-color:#eed69c;box-shadow:0 3px 12px rgba(154,112,24,.12)}.hod-step.active .hod-step-dot{background:#a56d14;color:#fff}.hod-step b{display:block;font-size:12px;line-height:1.3}.hod-step small{display:block;margin-top:4px;color:#767b84;font-size:10px;text-transform:uppercase;font-weight:700;letter-spacing:.04em}.hod-input-panel{border:1px solid #e8e9ed;border-radius:16px;padding:18px;background:linear-gradient(135deg,#fff,#faf9fb)}.hod-input-panel h4{margin:0 0 4px}.hod-input-panel p{margin:0 0 16px;color:#737881;font-size:12px}.hod-submitted-note{display:flex;flex-direction:column;gap:3px;margin:0 0 15px;padding:11px 13px;border:1px solid #c8e4d1;border-radius:10px;background:#f0faf3;color:#276540;font-size:12px}.hod-submitted-note span{color:#568067}.hod-input-panel .inp:disabled,.hod-input-panel .select:disabled{background:#f4f5f6;color:#596068;cursor:not-allowed}@media(max-width:650px){.hod-workflow-hero{flex-direction:column}.hod-timeline-steps{grid-template-columns:repeat(2,minmax(0,1fr))}}
          `}</style>
          <div className="hod-workflow">
          <section className="hod-workflow-hero">
            <div><span className="hod-workflow-kicker">HOD academic review</span><h3>{selectedOffering.course_code} · {selectedOffering.course_title}</h3><p>{selectedOffering.program_code || selectedOffering.program} · {selectedOffering.academic_year} · {selectedOffering.term}</p></div>
            <div className="hod-workflow-stage">Current offering state<b>{selectedOffering.status || 'Draft'}</b></div>
          </section>
          <section className="hod-timeline"><div className="hod-timeline-head"><h4>Live workflow timeline</h4><span>Next: {selectedOffering.next_expected_action || 'Review HOD requirements'}</span></div><div className="hod-timeline-steps">
            {workflowForOffering(selectedOffering).map((step: any, index: number) => <div key={step.label} className={`hod-step ${step.done ? 'done' : step.active ? 'active' : ''}`}><div className="hod-step-dot">{step.done ? '✓' : index + 1}</div><b>{step.label}</b><small>{step.done ? 'Completed' : step.active ? 'In progress' : 'Waiting'}</small>{isSuperAdmin && !step.done && step.key === 'section' && <button className="btn btn-sm btn-out" type="button" style={{ marginTop: 8 }} onClick={() => { setShowHodReview(false); openSectionCreate(selectedOffering) }}>Create section</button>}{isSuperAdmin && !step.done && step.key === 'faculty_allocation' && <button className="btn btn-sm btn-out" type="button" style={{ marginTop: 8 }} onClick={() => void openFacultyAssignment()}>Assign faculty</button>}</div>)}
          </div></section>
          {isSuperAdmin && <section className="hod-input-panel"><h4>Manage timetable and class sessions</h4><p>Choose a section, create a timetable slot and complete each review in order. Publishing generates class sessions for the slot.</p>
            <div className="form-row"><label>Section</label><select className="select" value={workflowSection} onChange={e => { const id = e.target.value; setWorkflowSection(id); loadWorkflowDetails(selectedOffering.id, id) }}><option value="">Choose a section</option>{(selectedOffering.sections || []).map((section: any) => <option key={section.id} value={section.id}>{section.section} — {section.faculty}</option>)}</select></div>
            {workflowSection && <button className="btn btn-out" type="button" onClick={() => { const section = sectionRows.find((row: any) => row.id === workflowSection); if (section) { setShowHodReview(false); openTimetable(section) } else setDecision({ outcome: 'DENY', reason: 'Section details are not available. Refresh and try again.' }) }}>Create or edit timetable slot</button>}
            {workflowSlots.map((slot: any) => { const plan = workflowPlans.find((item: any) => item.timetable_entry_id === slot.id); return <div key={slot.id} style={{ padding: '12px 0', borderBottom: '1px solid #e5e7eb' }}><b>{DAY_OPTIONS.find(day => day.value === slot.day_of_week)?.label || `Day ${slot.day_of_week + 1}`} · {slot.start_time}–{slot.end_time} · {slot.room}</b><p className="hint">{plan ? `Status: ${plan.status}` : 'Not yet submitted for review'}</p><div className="row-actions">{(!plan || ['Draft', 'HOD Returned', 'Dean Returned', 'VP Returned'].includes(plan.status)) && <button className="btn btn-sm btn-brass" disabled={workflowBusy} type="button" onClick={() => runWorkflow(() => api.submitTimetablePlan({ offering_id: selectedOffering.id, section_id: workflowSection, timetable_entry_id: slot.id }))}>Submit timetable</button>}{plan?.status === 'HOD Review' && <button className="btn btn-sm btn-brass" disabled={workflowBusy} type="button" onClick={() => runWorkflow(() => api.timetableHodDecision(plan.id, 'approve', '', plan.version_no))}>Approve HOD review</button>}{plan?.status === 'Dean Review' && <button className="btn btn-sm btn-brass" disabled={workflowBusy} type="button" onClick={() => runWorkflow(() => api.timetableDeanDecision(plan.id, 'approve', '', plan.version_no))}>Approve Dean review</button>}{plan?.status === 'VP Review' && <button className="btn btn-sm btn-brass" disabled={workflowBusy} type="button" onClick={() => runWorkflow(() => api.timetableVpDecision(plan.id, 'approve', '', plan.version_no))}>Approve VP review</button>}{plan?.status === 'Approved' && <button className="btn btn-sm btn-brass" disabled={workflowBusy} type="button" onClick={() => { if (window.confirm('Publish this timetable and create its class sessions?')) runWorkflow(() => api.publishTimetablePlan(plan.id)) }}>Publish timetable</button>}</div>{plan?.status === 'Published' && <div className="row-actions" style={{ marginTop: 10 }}><input className="inp" type="date" aria-label="Class session date" value={sessionDate} onChange={e => setSessionDate(e.target.value)} /><button className="btn btn-sm btn-out" disabled={workflowBusy || !sessionDate} type="button" onClick={() => runWorkflow(() => api.generateClassSession({ timetable_plan_id: plan.id, session_date: sessionDate }))}>Create session for date</button></div>}</div> })}
            {workflowSection && !workflowSlots.length && <p className="hint">No active timetable slots yet. Create one to begin review.</p>}
            {workflowSessions.length > 0 && <div style={{ marginTop: 16 }}><b>Class sessions</b>{workflowSessions.map((session: any) => { const next = ['scheduled', 'Planned'].includes(session.status) ? 'Open' : session.status === 'Open' ? 'In Progress' : session.status === 'In Progress' ? 'Completed' : ''; return <div key={session.id} className="row-actions" style={{ padding: '8px 0', justifyContent: 'space-between' }}><span>{session.session_date} · {session.room} · {session.status}</span>{next && <button className="btn btn-sm btn-out" disabled={workflowBusy} type="button" onClick={() => { if (next !== 'Completed' || window.confirm(`Mark the class on ${session.session_date} as completed?`)) runWorkflow(() => api.transitionClassSession(session.id, next)) }}>{next === 'Open' ? 'Open session' : next === 'In Progress' ? 'Start session' : 'Complete session'}</button>}</div> })}</div>}
          </section>}
          <section className="hod-input-panel"><h4>Department delivery requirements</h4><p>{hodRequirementsSubmitted ? 'Requirements submitted and locked for downstream section planning.' : 'Save a draft while planning. Submit only when the department requirements are complete.'}</p>
          {hodRequirementsSubmitted && <div className="hod-submitted-note"><b>✓ Requirements submitted</b><span>This record is read-only. A revision must be formally returned before it can change.</span></div>}
          <div className="grid-2">
            <div className="form-row">
              <label>Required faculty count</label>
              <input className="inp" disabled={hodRequirementsSubmitted} type="number" min="0" value={hodReviewForm.required_faculty_count} onChange={e => setHodReviewForm({ ...hodReviewForm, required_faculty_count: Number(e.target.value || 0) })} />
            </div>
            <div className="form-row">
              <label>Required sections</label>
              <input className="inp" disabled={hodRequirementsSubmitted} type="number" min="0" value={hodReviewForm.required_sections} onChange={e => setHodReviewForm({ ...hodReviewForm, required_sections: Number(e.target.value || 0) })} />
            </div>
            <div className="form-row">
              <label>Expected capacity</label>
              <input className="inp" disabled={hodRequirementsSubmitted} type="number" min="0" value={hodReviewForm.expected_capacity} onChange={e => setHodReviewForm({ ...hodReviewForm, expected_capacity: Number(e.target.value || 0) })} />
            </div>
            <div className="form-row">
              <label>Delivery type</label>
              <select className="select" disabled={hodRequirementsSubmitted} value={hodReviewForm.delivery_type} onChange={e => setHodReviewForm({ ...hodReviewForm, delivery_type: e.target.value })}>
                <option value="theory">Theory</option>
                <option value="lab">Lab</option>
                <option value="hybrid">Hybrid</option>
                <option value="blended">Blended</option>
              </select>
            </div>
          </div>
          <div className="form-row">
            <label>HOD remarks</label>
            <textarea className="inp" disabled={hodRequirementsSubmitted} rows={5} value={hodReviewForm.remarks} onChange={e => setHodReviewForm({ ...hodReviewForm, remarks: e.target.value })} />
          </div>
          </section>
          </div>
        </Modal>
      )}

      {showAnnouncement && (
        <Modal
          title={`Publish announcement • ${selectedSection?.course_code || 'Section'}`}
          onClose={() => setShowAnnouncement(false)}
          footer={<><button className="btn btn-out" onClick={() => setShowAnnouncement(false)} type="button">Cancel</button><button className="btn btn-brass" onClick={publishAnnouncement} type="button">Publish</button></>}
        >
          <div className="form-row"><label>Title</label><input className="inp" value={announcementForm.title} onChange={e => setAnnouncementForm({ ...announcementForm, title: e.target.value })} /></div>
          <div className="form-row"><label>Message</label><textarea className="inp" rows={5} value={announcementForm.body} onChange={e => setAnnouncementForm({ ...announcementForm, body: e.target.value })} /></div>
          <div className="grid-2">
            <div className="form-row"><label>Audience</label><input className="inp" value="Selected section" disabled /></div>
            <div className="form-row"><label>Expires at</label><input className="inp" type="datetime-local" value={announcementForm.expires_at} onChange={e => setAnnouncementForm({ ...announcementForm, expires_at: e.target.value })} /></div>
          </div>
        </Modal>
      )}

      {showFacultyAssignment && <Modal title="Assign faculty to section" onClose={() => setShowFacultyAssignment(false)} footer={<><button className="btn btn-out" type="button" onClick={() => setShowFacultyAssignment(false)}>Cancel</button><button className="btn btn-brass" type="button" onClick={assignFaculty}>Assign faculty</button></>}><p className="hint">Assigning a faculty member replaces the current primary faculty for the selected section.</p><div className="form-row"><label>Section</label><select className="select" value={facultyAssignment.section_id} onChange={e => setFacultyAssignment({ ...facultyAssignment, section_id: e.target.value })}>{(selectedOffering?.sections || []).map((section: any) => <option key={section.id} value={section.id}>{section.section} — {section.faculty}</option>)}</select></div><div className="form-row"><label>Faculty member</label><select className="select" value={facultyAssignment.faculty_id} onChange={e => setFacultyAssignment({ ...facultyAssignment, faculty_id: e.target.value })}><option value="">Choose faculty</option>{facultyOptions.map((faculty: any) => <option key={faculty.id} value={faculty.id}>{faculty.name} ({faculty.employee_id})</option>)}</select>{!facultyOptions.length && <p className="hint">No active teaching faculty are assigned to this department.</p>}</div></Modal>}
      {decision && <DecisionToast decision={decision} onClose={() => setDecision(null)} />}
    </div>
  )
}
