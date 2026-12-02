import { useEffect, useState } from 'react'
import { api } from '../api'
import { Empty, Modal, Spinner } from '../modules/kit'

export default function FacultyMarks({ adminMode = false }: { adminMode?: boolean }) {
  const marksRoster = (id: string) => adminMode ? api.adminAssessmentMarks(id) : api.facultyAssessmentMarks(id)
  const [year, setYear] = useState('all'), [department, setDepartment] = useState('all')
  const [home, setHome] = useState<any>(null), [rows, setRows] = useState<any[]>([]), [sheet, setSheet] = useState<any>(null), [scores, setScores] = useState<Record<string, string | number>>({}), [saving, setSaving] = useState(false), [draftSaved, setDraftSaved] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState('')
  const editable = !sheet || (!sheet.locked && ['draft', 'returned'].includes(String(sheet.marks_state || sheet.state || 'draft').toLowerCase()))
  const [term, setTerm] = useState('all'), [semester, setSemester] = useState('all'), [course, setCourse] = useState('all'), [section, setSection] = useState('all')
  const load = () => (adminMode ? api.adminMarksOptions() : api.facultyHome()).then(async homeData => { setHome(homeData); const groups = await Promise.all((homeData.sections || []).map(async (item: any) => { try { const data = await api.examAssessments(item.id); return (data.assessments || []).map((assessment: any) => ({ ...assessment, section: item })) } catch { return [] } })); setRows(groups.flat()) }).catch(() => setHome({ error: true }))
  useEffect(() => { load() }, [])
  const open = async (assessment: any) => {
    setError(''); setNotice('')
    try { const data = await marksRoster(assessment.id); setScores(Object.fromEntries(data.roster.map((student: any) => [student.student_id, student.score ?? '']))); setSheet({ ...assessment, ...data }); setDraftSaved(false) }
    catch (e: any) { setError(e.message || 'Could not open marks') }
  }
  const handleMarksError = async (e: any, fallback: string) => {
    setError(e.message || fallback)
    if (e.status === 409 && sheet) {
      try {
        const current = await marksRoster(sheet.id)
        setSheet((previous: any) => previous ? { ...previous, ...current } : previous)
        setScores(Object.fromEntries(current.roster.map((student: any) => [student.student_id, student.score ?? ''])))
      } catch { /* Preserve the original conflict message. */ }
    }
  }
  const saveScores = async () => {
    if (!editable) throw new Error('Marks are already submitted. Ask the current reviewer to return them for correction.')
    const marks: Record<string, number> = {}
    for (const [id, value] of Object.entries(scores)) {
      if (value === '') continue
      const score = Number(value)
      if (!Number.isFinite(score) || score < 0 || score > sheet.max_marks) throw new Error(`Marks must be between 0 and ${sheet.max_marks}. Correct the highlighted values before saving.`)
      marks[id] = score
    }
    await api.enterMarks({ assessment_id: sheet.id, marks })
    setDraftSaved(true)
  }
  const save = async () => { setSaving(true); setError(''); try { await saveScores(); await load() } catch(e: any) { await handleMarksError(e, 'Could not save marks') } finally { setSaving(false) } }
  const publish = async () => {
    if (sheet.roster.some((student: any) => scores[student.student_id] === '' || scores[student.student_id] == null)) { setError('Enter marks for every student before submitting for review. Use Save Draft for an incomplete register.'); return }
    setSaving(true); setError('')
    try { await saveScores(); await api.submitMarksForReview(sheet.id); setSheet(null); setNotice('Marks submitted for Academic Coordinator, HOD and Examination Controller review. Students see marks after publication.'); await load() }
    catch (e: any) { await handleMarksError(e, 'Could not submit marks for review') }
    finally { setSaving(false) }
  }
  if (!home) return <Spinner />
  if (home.error) return <Empty icon="!" text="Marks could not be loaded." />
  const scopedRows = rows.filter(row => (year === 'all' || row.section.academic_year === year) && (department === 'all' || row.section.department_id === department))
  const years = [...new Set(rows.map(row => row.section.academic_year).filter(Boolean))].sort()
  const departments = [...new Map(rows.filter(row => row.section.department_id).map(row => [row.section.department_id, row.section.department])).entries()]
  const terms = Array.from(new Set(scopedRows.map(row => row.section.term).filter(Boolean))).sort(), termRows = scopedRows.filter(row => term === 'all' || row.section.term === term)
  const semesters = Array.from(new Set(termRows.map(row => row.section.course_semester).filter((value: any) => value != null))).sort((a: any, b: any) => Number(a) - Number(b)), semesterRows = termRows.filter(row => semester === 'all' || String(row.section.course_semester) === semester)
  const courses = Array.from(new Map(semesterRows.map(row => [row.section.course_code, row.section.title])).entries()).sort(([a], [b]) => a.localeCompare(b)), courseRows = semesterRows.filter(row => course === 'all' || row.section.course_code === course)
  const sections = Array.from(new Map(courseRows.map(row => [row.section.id, row.section])).entries()), filtered = courseRows.filter(row => section === 'all' || row.section.id === section)
  return <main className="assess-workspace fade-in"><section className="assess-heading"><h1>Marks</h1><p>Select the academic details first, then open the correct assessment to enter marks.</p></section>{error && !sheet && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}<div className="assess-notice">ⓘ Choose the term, semester, course, and section before selecting an assessment.</div><section className="assess-filters marks-filters">{adminMode && <><label>Academic year<select aria-label="Academic year" value={year} onChange={e=>{setYear(e.target.value);setTerm('all');setSemester('all');setCourse('all');setSection('all')}}><option value="all">All academic years</option>{years.map(value=><option key={value}>{value}</option>)}</select></label><label>Department<select aria-label="Department" value={department} onChange={e=>{setDepartment(e.target.value);setCourse('all');setSection('all')}}><option value="all">All departments</option>{departments.map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label></>}<label>Academic Year / Term<select value={term} onChange={event => { setTerm(event.target.value); setSemester('all'); setCourse('all'); setSection('all') }}><option value="all">All assigned terms</option>{terms.map(value => <option value={value} key={value}>{value}</option>)}</select></label><label>Semester<select value={semester} onChange={event => { setSemester(event.target.value); setCourse('all'); setSection('all') }}><option value="all">All semesters</option>{semesters.map(value => <option value={String(value)} key={String(value)}>Semester {value}</option>)}</select></label><label>Course<select value={course} onChange={event => { setCourse(event.target.value); setSection('all') }}><option value="all">All assigned courses</option>{courses.map(([code, title]) => <option value={code} key={code}>{code} · {title}</option>)}</select></label><label>Section<select value={section} onChange={event => setSection(event.target.value)}><option value="all">All sections</option>{sections.map(([id, item]) => <option value={id} key={id}>{item.course_code} · Section {item.section}</option>)}</select></label></section><article className="assess-register"><header><h2>Select Assessment</h2></header><div className="assess-table-wrap"><table className="assess-table"><thead><tr><th>Course</th><th>Term</th><th>Section</th><th>Assessment</th><th>Max Marks</th><th>Evaluated</th><th>Action</th></tr></thead><tbody>{filtered.map(row => <tr key={row.id}><td><b>{row.section.course_code}</b><span>{row.section.title}</span></td><td>{row.section.term || '—'}</td><td>{row.section.section}</td><td>{row.name}</td><td>{row.max_marks}</td><td>{row.entered}/{row.section.enrolled || 0}</td><td><button onClick={() => open(row)} type="button">Enter Marks</button></td></tr>)}{!filtered.length && <tr><td colSpan={7}>No assessments match the selected filters.</td></tr>}</tbody></table></div><footer>Showing {filtered.length} of {rows.length} assessments</footer></article>{sheet && <Modal className="modal-wide marks-entry-modal" title={`Enter Marks — ${sheet.name}`} onClose={() => setSheet(null)} footer={<><button className="btn btn-out" onClick={() => setSheet(null)} type="button">Close</button><button className="btn btn-out" disabled={saving || !editable} onClick={save} type="button">{saving ? 'Saving…' : draftSaved ? 'Update Draft' : 'Save Draft'}</button><button className="btn btn-crimson" disabled={saving || !editable} onClick={publish} type="button">Submit for review</button></>}>{error && <p role="alert">{error}</p>}{!editable && <p role="status">Marks status: {sheet.marks_state || 'under review'}. The assigned lecturer can edit draft or returned marks. Ask the current reviewer to return submitted marks for correction.</p>}<div className="marks-sheet-summary"><span>Maximum marks: <b>{sheet.max_marks}</b></span><span>{sheet.roster.length} students</span></div>{draftSaved && <p className="marks-draft-message">Draft saved. You can continue editing or submit the marks for review.</p>}<div className="marks-sheet-table"><table><thead><tr><th>#</th><th>Roll No.</th><th>Student name</th><th>Marks <small>out of {sheet.max_marks}</small></th></tr></thead><tbody>{sheet.roster.map((student: any, index: number) => <tr key={student.student_id}><td>{index + 1}</td><td>{student.roll_no}</td><td><b>{student.name}</b></td><td><input className="inp" aria-label={`Marks for ${student.name}`} disabled={saving || !editable} type="number" placeholder="Enter marks" min="0" max={sheet.max_marks} value={scores[student.student_id]} onChange={event => { setScores({ ...scores, [student.student_id]: event.target.value }); setDraftSaved(false) }} /></td></tr>)}</tbody></table></div></Modal>}</main>
}
