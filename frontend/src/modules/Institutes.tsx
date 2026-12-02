import { useEffect, useState } from 'react'
import { api } from '../api'
import { PageHead } from './kit'
import './institutes.css'

type Institute = { id: string; code: string; name: string; location: string; address: string; email: string; phone: string; status: string; email_status?: string }
const emailLabels: Record<string, string> = { queued: 'Queued', sending: 'Sending', sent: 'Sent', retrying: 'Retrying automatically', failed: 'Needs attention', not_provided: 'No email provided', not_queued: 'Not queued' }
const emptyInstitute = { name: '', location: '', address: '', email: '', phone: '' }
const emptyEmployee = { name: '', email: '', phone: '', office_n: 4, department_id: '', password: '' }
const emptyDepartment = { name: '', code: '' }
const roles = [[1, 'Chairman'], [2, 'Vice Chairman'], [3, 'Campus Head'], [4, 'Principal'], [5, 'Vice Principal'], [6, 'Dean Academics'], [7, 'Dean Administration'], [8, 'Dean Student Affairs'], [9, 'Dean R&D / IQAC'], [10, 'Department Head (HOD)'], [11, 'Professor'], [12, 'Associate Professor'], [13, 'Assistant Professor'], [14, 'Lecturer'], [15, 'Admission Officer'], [16, 'Examination Controller'], [17, 'Academic Coordinator'], [18, 'Placement Officer'], [19, 'Library Officer'], [20, 'Grievance Officer'], [21, 'Discipline Officer'], [22, 'Finance Manager'], [23, 'Accounts Officer'], [24, 'HR Manager'], [25, 'HR Executive'], [26, 'Admin Manager'], [27, 'IT Manager'], [28, 'System Administrator'], [29, 'Maintenance Incharge'], [30, 'Hostel Warden'], [31, 'Transport Incharge'], [32, 'Purchase Officer'], [33, 'Store Keeper'], [34, 'Security Officer'], [35, 'Front Office / Receptionist']] as const

export default function Institutes({ section = 'institutes', onOpenWorkspace }: { section?: string, onOpenWorkspace?: (institute: any) => void }) {
  const [institutes, setInstitutes] = useState<Institute[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [employees, setEmployees] = useState<any[]>([])
  const [departments, setDepartments] = useState<any[]>([])
  const [form, setForm] = useState(emptyInstitute)
  const [employee, setEmployee] = useState(emptyEmployee)
  const [department, setDepartment] = useState(emptyDepartment)
  const [hod, setHod] = useState({ department_id: '', new_employee_id: '', previous_hod_office_n: 11, previous_hod_department_id: '' })
  const [showCreate, setShowCreate] = useState(false)
  const [loading, setLoading] = useState(true)
  const [employeeLoading, setEmployeeLoading] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [created, setCreated] = useState<any>(null)
  const [mail, setMail] = useState<any>(null)
  const selected = institutes.find(item => item.id === selectedId)

  async function load() {
    try { setInstitutes((await api.institutes()).institutes) }
    catch (e: any) { setError(e.message) }
    finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [])
  useEffect(() => {
    let active = true
    async function refresh() {
      if (document.visibilityState === 'hidden') return
      try {
        const status = await api.emailNotificationStatus()
        if (active) setMail(status)
        if (selectedId && selected?.status === 'active') {
          const result = await api.instituteEmployees(selectedId)
          if (active) setEmployees(result.employees)
          const departmentResult = await api.instituteDepartments(selectedId)
          if (active) setDepartments(departmentResult.departments)
        }
        const result = await api.institutes()
        if (active) setInstitutes(result.institutes)
      } catch (e: any) { if (active) setError(e.message) }
    }
    void refresh()
    const timer = setInterval(refresh, 20000)
    return () => { active = false; clearInterval(timer) }
  }, [selectedId, selected?.status])
  useEffect(() => {
    let active = true
    setEmployees([]); setDepartments([]); setCreated(null); setEmployee(emptyEmployee)
    if (!selectedId || selected?.status !== 'active') { setEmployeeLoading(false); return }
    setEmployeeLoading(true)
    Promise.all([api.instituteEmployees(selectedId), api.instituteDepartments(selectedId)])
      .then(([result, departmentResult]) => { if (active) { setEmployees(result.employees); setDepartments(departmentResult.departments) } })
      .catch((e: any) => { if (active) setError(e.message) })
      .finally(() => { if (active) setEmployeeLoading(false) })
    return () => { active = false }
  }, [selectedId, selected?.status])

  async function createInstitute(event: React.FormEvent) {
    event.preventDefault(); setError(''); setBusy('institute')
    try {
      const result = await api.createInstitute(form)
      setInstitutes(items => [...items, result.institute]); setSelectedId(result.institute.id)
      setShowCreate(false); setForm(emptyInstitute)
      if (result.institute.status !== 'active') setError('Institute saved, but database setup failed. Use Retry setup below. Your administrator can check database provisioning permissions.')
    } catch (e: any) { setError(`${e.message} Check the institute list before submitting again.`); await load() }
    finally { setBusy('') }
  }
  async function retry() {
    if (!selected) return
    setError(''); setBusy('retry')
    try {
      const result = await api.retryInstitute(selected.id)
      setInstitutes(items => items.map(item => item.id === selected.id ? result.institute : item))
      if (result.institute.status !== 'active') setError('Database setup failed. Ask your administrator to check the backend logs and database creation permission, then retry.')
    } catch (e: any) { setError(e.message) }
    finally { setBusy('') }
  }
  async function createEmployee(event: React.FormEvent) {
    event.preventDefault()
    if (!selected) return
    setBusy('employee'); setError(''); setCreated(null)
    try {
      const result = await api.createInstituteEmployee(selected.id, employee)
      setCreated(result.employee); setEmployee(emptyEmployee)
      setEmployees((await api.instituteEmployees(selected.id)).employees)
    } catch (e: any) { setError(e.message) }
    finally { setBusy('') }
  }
  async function createDepartment(event: React.FormEvent) {
    event.preventDefault(); if (!selected) return
    setBusy('department'); setError('')
    try { await api.createInstituteDepartment(selected.id, department); setDepartment(emptyDepartment); setDepartments((await api.instituteDepartments(selected.id)).departments) }
    catch (e: any) { setError(e.message) } finally { setBusy('') }
  }
  async function deactivateDepartment(id: string) {
    if (!selected) return
    setBusy('department'); setError('')
    try { await api.deactivateInstituteDepartment(selected.id, id); setDepartments((await api.instituteDepartments(selected.id)).departments) }
    catch (e: any) { setError(e.message) } finally { setBusy('') }
  }
  async function reassignHod(event: React.FormEvent) {
    event.preventDefault(); if (!selected || !hod.department_id) return
    setBusy('hod'); setError('')
    try { await api.reassignInstituteHod(selected.id, hod.department_id, { new_employee_id: hod.new_employee_id, previous_hod_office_n: hod.previous_hod_office_n, previous_hod_department_id: hod.previous_hod_department_id }); const [staff, depts] = await Promise.all([api.instituteEmployees(selected.id), api.instituteDepartments(selected.id)]); setEmployees(staff.employees); setDepartments(depts.departments); setHod({ department_id: '', new_employee_id: '', previous_hod_office_n: 11, previous_hod_department_id: '' }) }
    catch (e: any) { setError(e.message) } finally { setBusy('') }
  }
  async function deactivateEmployee(employeeId: string) {
    if (!selected || !window.confirm(`Deactivate ${employeeId}?`)) return
    setBusy('employee-action'); setError('')
    try { await api.deactivateInstituteEmployee(selected.id, employeeId); setEmployees((await api.instituteEmployees(selected.id)).employees) }
    catch (e: any) { setError(e.message) } finally { setBusy('') }
  }
  async function retryEmail(employeeId?: string) {
    if (!selected) return
    setBusy('email'); setError('')
    try {
      await api.retryInstituteEmail(selected.id, employeeId)
      await load()
      setEmployees((await api.instituteEmployees(selected.id)).employees)
    } catch (e: any) { setError(e.message) }
    finally { setBusy('') }
  }

  return <div className={`institutes-page section-${section}`}>
    <PageHead title={section === 'institutes' ? 'Institutes' : section === 'institute_departments' ? 'Departments' : section === 'institute_add_employee' ? 'Add Employee' : 'Employees'} sub="Super Admin institute management. Select an institute to view and manage its private data."
      right={section === 'institutes' ? <button className="btn brass" type="button" disabled={!!busy} onClick={() => { setShowCreate(!showCreate); setError('') }}>{showCreate ? 'Close form' : '+ Create institute'}</button> : undefined} />
    <div className="institute-steps" aria-label="Setup steps"><span>1. Create institute</span><span>2. Create departments</span><span>3. Add department heads and leadership</span></div>
    {mail && <div className="institute-mail-note" role="status"><strong>Email notifications</strong><span>{mail.message}</span></div>}
    {error && <div className="institute-error" role="alert">{error}</div>}
    {section === 'institutes' && showCreate && <section className="institute-panel">
      <h2>Create institute</h2><p>Enter basic details. Each institute receives its own private workspace.</p>
      <form onSubmit={createInstitute} className="institute-form">
        <label>Institute name<input required minLength={2} maxLength={200} value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} placeholder="e.g. Sunrise Engineering College" /></label>
        <label>Location<input required minLength={2} maxLength={200} value={form.location} onChange={e => setForm({ ...form, location: e.target.value })} placeholder="City, State" /></label>
        <label className="institute-wide">Address<input maxLength={500} value={form.address} onChange={e => setForm({ ...form, address: e.target.value })} /></label>
        <label>Email<input type="email" maxLength={200} value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} /></label>
        <label>Phone<input type="tel" maxLength={40} value={form.phone} onChange={e => setForm({ ...form, phone: e.target.value })} /></label>
        <div className="institute-wide"><button className="btn brass" disabled={!!busy}>{busy === 'institute' ? 'Creating institute…' : 'Create institute'}</button></div>
      </form>
    </section>}
    {!loading && institutes.length > 0 && <section className="institute-panel institute-picker"><label>Selected institute<select value={selectedId} onChange={e => setSelectedId(e.target.value)}><option value="">Select institute</option>{institutes.map(item => <option key={item.id} value={item.id}>{item.name} — {item.code}</option>)}</select></label></section>}
    {loading ? <p role="status">Loading institutes…</p> : institutes.length === 0 ? <section className="institute-panel"><h2>No institutes yet</h2><p>Create an institute first.</p></section> : <div className="institute-layout">
      <section className="institute-panel institute-list"><h2>Your institutes <small>({institutes.length})</small></h2>
        {institutes.map(item => <button key={item.id} className={`institute-card ${item.id === selectedId ? 'selected' : ''}`} type="button" disabled={!!busy} onClick={() => { setSelectedId(item.id); setError('') }}>
          <strong>{item.name}</strong><span>{item.location}</span><small>{item.code} · {item.status === 'active' ? 'Ready' : item.status === 'failed' ? 'Setup needs attention' : 'Setting up'}</small>
        </button>)}
      </section>
      <div>{!selected ? <section className="institute-panel"><p>Select an institute to manage its employees.</p></section> : <>
        <section className="institute-panel"><h2>{selected.name}</h2><p>{selected.location}{selected.address ? ` · ${selected.address}` : ''}</p>
          <p>{[selected.email, selected.phone].filter(Boolean).join(' · ')}</p><p>Institute code: <strong>{selected.code}</strong></p>
          <p>Setup email: <strong>{emailLabels[selected.email_status || 'not_queued']}</strong>{selected.email_status === 'failed' && <button className="btn" type="button" disabled={!!busy} onClick={() => retryEmail()}>Retry email</button>}</p>
          <span className="institute-status">{selected.status === 'active' ? 'Ready for employees' : 'Setup incomplete'}</span>
          {section === 'institutes' && selected.status === 'active' && <p><button className="btn brass" type="button" disabled={!!busy} onClick={() => onOpenWorkspace?.(selected)}>Open full institute workspace</button></p>}
          {selected.status !== 'active' && <p><button className="btn brass" type="button" disabled={!!busy} onClick={retry}>{busy === 'retry' ? 'Setting up…' : 'Retry setup'}</button>{selected.status === 'provisioning' && ' Interrupted setup can be retried after 10 minutes.'}</p>}
        </section>
        {selected.status === 'active' && <>
          <section className="institute-panel"><h2>Departments</h2><p>Create academic and service departments such as Admissions, Finance, Transport, HR, Library, Hostel, IT, Examinations, or any department your institute needs.</p>
            <form onSubmit={createDepartment} className="institute-form"><label>Department name<input required minLength={2} maxLength={160} value={department.name} onChange={e => setDepartment({ ...department, name: e.target.value })} placeholder="e.g. Admissions" /></label><label>Department code<input required minLength={2} maxLength={30} value={department.code} onChange={e => setDepartment({ ...department, code: e.target.value })} placeholder="ADM" /></label><div className="institute-wide"><button className="btn brass" disabled={!!busy}>{busy === 'department' ? 'Saving…' : 'Create department'}</button></div></form>
            {departments.length > 0 && <><div className="institute-table"><table><thead><tr><th>Department</th><th>Code</th><th>Department Head</th><th>Status</th><th /></tr></thead><tbody>{departments.map(item => <tr key={item.id}><td>{item.name}</td><td><code>{item.code}</code></td><td>{item.hod_name || 'Not assigned'}</td><td>{item.status}</td><td>{item.status === 'active' && <button className="btn" disabled={!!busy} onClick={() => deactivateDepartment(item.id)}>Deactivate</button>}</td></tr>)}</tbody></table></div><form onSubmit={reassignHod} className="institute-form"><label>Department<select required value={hod.department_id} onChange={e => setHod({ ...hod, department_id: e.target.value })}><option value="">Select department</option>{departments.filter(item => item.status === 'active').map(item => <option value={item.id} key={item.id}>{item.name}{item.hod_name ? ` — current HOD: ${item.hod_name}` : ''}</option>)}</select></label><label>New Department Head<select required value={hod.new_employee_id} onChange={e => setHod({ ...hod, new_employee_id: e.target.value })}><option value="">Select existing employee</option>{employees.filter(item => item.status === 'active').map(item => <option value={item.employee_id} key={item.employee_id}>{item.name} — {item.employee_id}</option>)}</select></label>{departments.find(item => item.id === hod.department_id)?.hod_name && <><label>Previous HOD’s new role<select value={hod.previous_hod_office_n} onChange={e => setHod({ ...hod, previous_hod_office_n: Number(e.target.value) })}>{roles.filter(([n]) => n !== 10).map(([n, label]) => <option value={n} key={n}>{label}</option>)}</select></label><label>Previous HOD’s department<select value={hod.previous_hod_department_id} onChange={e => setHod({ ...hod, previous_hod_department_id: e.target.value })}><option value="">No department assignment</option>{departments.filter(item => item.status === 'active').map(item => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label></>}<div className="institute-wide"><button className="btn brass" disabled={!!busy}>{busy === 'hod' ? 'Saving…' : departments.find(item => item.id === hod.department_id)?.hod_name ? 'Reassign Department Head' : 'Assign Department Head'}</button></div></form></>}</section>
          <section className="institute-panel"><h2>Add employee</h2><p>The employee ID is generated automatically. Assign a password with at least 8 characters. Add an email address to send their account confirmation automatically.</p>
            {created && <div className="institute-success" role="status"><strong>{created.name} can now sign in.</strong><p>Employee ID: <code>{created.employee_id}</code></p><p>Role: {created.role} · {created.institute}</p><p>{created.email ? `An account confirmation is queued for ${created.email}. ${!mail?.configured ? 'Delivery will begin after SMTP is configured. ' : ''}` : ''}Share this ID and the password you assigned with the employee. They can use the regular sign-in screen.</p></div>}
            <form onSubmit={createEmployee} className="institute-form">
              <label>Full name<input required minLength={2} maxLength={200} value={employee.name} onChange={e => setEmployee({ ...employee, name: e.target.value })} /></label>
              <label>Role<select value={employee.office_n} onChange={e => setEmployee({ ...employee, office_n: Number(e.target.value) })}>{roles.map(([n, label]) => <option value={n} key={n}>{label}</option>)}</select></label>
              <label>Department<select required={employee.office_n === 10} value={employee.department_id} onChange={e => setEmployee({ ...employee, department_id: e.target.value })}><option value="">{employee.office_n === 10 ? 'Select department' : 'No department assignment'}</option>{departments.filter(item => item.status === 'active').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
              <label>Email<input type="email" maxLength={200} value={employee.email} onChange={e => setEmployee({ ...employee, email: e.target.value })} /></label>
              <label>Phone<input type="tel" maxLength={40} value={employee.phone} onChange={e => setEmployee({ ...employee, phone: e.target.value })} /></label>
              <label className="institute-wide">Assigned password<input type="password" required minLength={8} maxLength={128} autoComplete="new-password" value={employee.password} onChange={e => setEmployee({ ...employee, password: e.target.value })} /></label>
              <div className="institute-wide"><button className="btn brass" disabled={!!busy}>{busy === 'employee' ? 'Creating employee…' : 'Create employee & generate ID'}</button></div>
            </form>
          </section>
          <section className="institute-panel"><h2>Employees</h2>{employeeLoading ? <p>Loading employees…</p> : employees.length === 0 ? <p>No employees yet. Add the first employee above.</p> : <div className="institute-table"><table><thead><tr><th>Employee ID</th><th>Name</th><th>Role</th><th>Department</th><th>Status</th><th>Welcome email</th><th /></tr></thead><tbody>{employees.map(item => <tr key={item.employee_id}><td><code>{item.employee_id}</code></td><td>{item.name}<small>{item.email}</small></td><td>{item.role}</td><td>{item.department_name || 'Not assigned'}</td><td>{item.status}</td><td>{emailLabels[item.email_status || 'not_queued']}{item.email_status === 'failed' && <button className="btn" type="button" disabled={!!busy} onClick={() => retryEmail(item.employee_id)}>Retry email</button>}</td><td>{item.status === 'active' && <button className="btn" disabled={!!busy} onClick={() => deactivateEmployee(item.employee_id)}>Deactivate</button>}</td></tr>)}</tbody></table></div>}</section>
        </>}
      </>}</div>
    </div>}
  </div>
}
