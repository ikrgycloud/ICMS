import TeacherAttendanceRegister from './TeacherAttendanceRegister'
import { useState, useEffect } from 'react'
import { api } from '../api'
import { PageHead, Spinner, DecisionToast } from './kit'
import PayrollPanel from './PayrollPanel'
import IndiaLocationFields from './IndiaLocationFields'
import './employee-onboarding.css'

const fixedTermTypes = ['Contract', 'Temporary', 'Visiting', 'Adjunct', 'Guest', 'Outsourced', 'Consultant', 'Apprentice', 'Intern']
const categoryFields: Record<string, Array<[string, string, string, boolean]>> = {
  'Library': [['library_qualification', 'Library qualification', 'text', false], ['library_systems', 'Library systems experience', 'text', false]],
  'IT and technical services': [['technical_skills', 'Technical / lab skills', 'text', false], ['certifications', 'Technical certifications', 'text', false], ['lab_capability', 'Lab / equipment handling', 'text', false]],
  'Finance and accounts': [['accounting_qualification', 'Accounting qualification', 'text', false], ['accounting_systems', 'Accounting software expertise', 'text', false]],
  'Human resources': [['hr_specialization', 'HR / payroll specialization', 'text', false]],
  'Facilities and maintenance': [['trade', 'Trade / skill', 'text', false], ['trade_license', 'Trade licence / certification', 'text', false], ['assigned_area', 'Assigned facility', 'text', false]],
  'Hostel and residential services': [['assigned_hostel', 'Assigned hostel', 'text', false], ['shift', 'Duty shift', 'text', false]],
  'Transport': [['driving_license', 'Driving licence number (drivers)', 'text', false], ['license_expiry', 'Driving licence expiry', 'date', false], ['vehicle_class', 'Permitted vehicle class', 'text', false], ['assigned_route', 'Assigned route', 'text', false]],
  'Procurement and stores': [['stores_specialization', 'Procurement / inventory specialization', 'text', false]],
  'Security': [['security_training', 'Security training / certification', 'text', false], ['assigned_area', 'Assigned area', 'text', false], ['shift', 'Duty shift', 'text', false]],
  'Academic leadership and administration': [['administrative_responsibilities', 'Administrative responsibilities', 'text', false]],
}

const facultySections: Array<[string, Array<[string, string, string, boolean]>]> = [
  ['Personal details', [['father_name', "Father's name", 'text', true], ['mother_name', "Mother's name", 'text', true], ['date_of_birth', 'Date of birth', 'date', true], ['gender', 'Gender', 'text', true], ['blood_group', 'Blood group', 'text', false], ['marital_status', 'Marital status', 'text', false], ['nationality', 'Nationality', 'text', true], ['alternate_phone', 'Alternate mobile number', 'tel', false]]],
  ['Address and emergency contact', [['permanent_address', 'Permanent address', 'text', true], ['present_address', 'Present address', 'text', true], ['state', 'State', 'text', true], ['district', 'District', 'text', true], ['city', 'City / village', 'text', true], ['pin_code', 'PIN code', 'text', true], ['emergency_name', 'Emergency contact name', 'text', true], ['emergency_phone', 'Emergency contact number', 'tel', true], ['emergency_relationship', 'Relationship', 'text', true]]],
  ['Employment', [['employment_type', 'Employee type', 'text', true], ['employee_category', 'Employee category', 'text', false], ['employment_status', 'Employment status', 'text', false], ['specialization', 'Specialization', 'text', false], ['joining_date', 'Date of joining', 'date', true], ['reporting_manager', 'Reporting manager', 'text', false], ['probation', 'Probation period', 'text', false], ['offer_terms', 'Additional offer terms', 'text', false], ['work_location', 'Work location', 'text', true]]],
  ['Salary and bank details', [['salary_structure', 'Salary structure', 'text', true], ['basic_salary', 'Basic salary', 'number', true], ['hra', 'HRA', 'number', false], ['allowances', 'Allowances', 'number', false], ['gross_salary', 'Gross salary', 'number', true], ['pf_applicable', 'PF applicable', 'text', false], ['esi_applicable', 'ESI applicable', 'text', false], ['pan', 'PAN number', 'text', false], ['bank_holder', 'Bank account holder', 'text', true], ['bank_account', 'Bank account number', 'text', true], ['ifsc', 'IFSC code', 'text', true], ['bank_name', 'Bank name', 'text', true]]],
  ['Teaching and academic information', [['subjects_expertise', 'Subject expertise', 'text', false], ['teaching_experience', 'Teaching experience (years)', 'number', false], ['research_interests', 'Research interests', 'text', false], ['publications', 'Publications', 'text', false], ['professional_memberships', 'Professional memberships', 'text', false], ['lab_capability', 'Lab handling capability', 'text', false], ['academic_mentor', 'Academic mentor', 'text', false], ['net_set_gate', 'NET / SET / GATE', 'text', false], ['certifications', 'Professional certifications', 'text', false]]],
]
const documentKinds = [['photograph','Photograph'], ['aadhaar','Aadhaar'], ['pan_card','PAN card'], ['qualification','Educational certificates'], ['experience','Experience certificates'], ['relieving','Relieving letter'], ['resume','Resume / CV'], ['bank_proof','Bank proof'], ['appointment','Appointment letter'], ['medical','Medical fitness certificate']]

export default function HR({ caps, initialTab = 'leave', user }: { caps: any, initialTab?: 'leave' | 'jobs' | 'payroll', user?: any }) {
  const [tab, setTab] = useState<'leave' | 'jobs' | 'payroll'>(initialTab)
  const [leave, setLeave] = useState<any>(null)
  const [jobs, setJobs] = useState<any>(null)
  const [payrollRuns, setPayrollRuns] = useState<any>(null)
  const [payrollDetail, setPayrollDetail] = useState<any>(null)
  const [payrollMonth, setPayrollMonth] = useState(() => { const now = new Date(); return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}` })
  const [generating, setGenerating] = useState(false)
  const [payrollRefresh, setPayrollRefresh] = useState(0)
  const [decision, setDecision] = useState<any>(null)
  const [facultyOptions, setFacultyOptions] = useState<any>(null)
  const [facultyForm, setFacultyForm] = useState({ name: '', email: '', phone: '', department_id: '', office_n: 13, password: '' })
  const [facultyResult, setFacultyResult] = useState('')
  const [facultySaving, setFacultySaving] = useState(false)
  const [facultyDetails, setFacultyDetails] = useState<Record<string, any>>({ qualifications: [], previous_employment: [] })
  const [facultyFiles, setFacultyFiles] = useState<Record<string, File[]>>({})
  const [facultyLookup, setFacultyLookup] = useState('')
  const [facultyProfile, setFacultyProfile] = useState<any>(null)
  const canOnboard = !!user?.institute_id && (Number(user?.office_n) === 24 || user?.role === 'Super Admin')
  const canManagePayroll = [24, 25].includes(Number(user?.office_n)) || (user?.role === 'Super Admin' && !!user?.institute_id)
  const category = facultyDetails.employee_category || ''
  const teaching = category === 'Teaching and research'
  const roleOptions = (facultyOptions?.employee_categories || []).find((item: any) => item.name === category)?.roles || []
  const appointmentFields: Array<[string, string, string, boolean]> = [
    ...(fixedTermTypes.includes(facultyDetails.employment_type) ? [['contract_end_date', 'Contract / appointment end date', 'date', true] as [string, string, string, boolean]] : []),
    ...(facultyDetails.employment_type === 'Outsourced' ? [['agency_name', 'Agency / contractor name', 'text', true] as [string, string, string, boolean], ['agency_contact', 'Agency contact', 'text', false] as [string, string, string, boolean]] : []),
    ...(['Part-time', 'Visiting', 'Adjunct', 'Guest', 'Consultant'].includes(facultyDetails.employment_type) ? [['working_hours', 'Working hours / teaching load', 'text', false] as [string, string, string, boolean]] : []),
  ]

  function renderFacultyField([key, label, type, required]: [string, string, string, boolean]) {
    if (['employee_category', 'employment_type', 'district', 'city', 'pin_code'].includes(key)) return null
    if (key === 'state') return <IndiaLocationFields key={key} values={facultyDetails} onChange={patch => setFacultyDetails(previous => ({ ...previous, ...patch }))} />
    if (key === 'specialization' && !teaching) return null
    if (key === 'probation' && !['Permanent', 'Probationary'].includes(facultyDetails.employment_type)) return null
    if (key === 'work_location') return <div key={key} style={{ gridColumn: '1 / -1' }}><h4>Work location *</h4><IndiaLocationFields prefix="work_" values={facultyDetails} onChange={patch => setFacultyDetails(previous => {
      const next = { ...previous, ...patch }
      next.work_location = [next.work_city, next.work_district, next.work_state, next.work_pin_code].filter(Boolean).join(', ')
      return next
    })} /><label>Campus / building / office<input className="inp" value={facultyDetails.work_site || ''} onChange={e => updateFacultyDetail('work_site', e.target.value)} /></label></div>
    if (['basic_salary', 'hra', 'allowances'].includes(key)) {
      const componentLabel = facultyDetails.salary_component_labels?.[key] ?? label
      return <div key={key} className="onboarding-salary-component">
        <label>{label} component name<input className="inp" required maxLength={60} value={componentLabel} onChange={e => setFacultyDetails(previous => ({ ...previous, salary_component_labels: { ...previous.salary_component_labels, [key]: e.target.value } }))} /></label>
        <label>{componentLabel || 'Component'} amount (INR){required ? ' *' : ''}<input className="inp" type="number" min="0" step="0.01" required={required} value={facultyDetails[key] ?? ''} onChange={e => updateFacultyDetail(key, e.target.value)} /></label>
      </div>
    }
    const choices: Record<string, string[]> = { employment_status: ['Active', 'On probation', 'On notice'], salary_structure: ['Monthly salary', 'Consolidated monthly pay', 'Monthly retainer', 'Monthly stipend'], pf_applicable: ['Yes', 'No'], esi_applicable: ['Yes', 'No'], gender: ['Female', 'Male', 'Other', 'Prefer not to say'], marital_status: ['Single', 'Married', 'Divorced', 'Widowed', 'Prefer not to say'], blood_group: ['A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-'] }
    return <label key={key}>{label}{required ? ' *' : ''}{choices[key] ? <select className="select" required={required} value={facultyDetails[key] || ''} onChange={e => updateFacultyDetail(key, e.target.value)}><option value="">Select {label.toLowerCase()}</option>{choices[key].map(value => <option key={value}>{value}</option>)}</select> : <input className="inp" type={type} min={type === 'number' ? 0 : key === 'contract_end_date' ? facultyDetails.joining_date : undefined} step={type === 'number' ? '0.01' : undefined} required={required} value={facultyDetails[key] ?? ''} onChange={e => updateFacultyDetail(key, e.target.value)} />}</label>
  }

  function updateFacultyDetail(key: string, value: string) {
    setFacultyDetails(previous => {
      const next = { ...previous, [key]: value }
      if (key === 'employment_type') {
        for (const field of ['contract_end_date', 'agency_name', 'agency_contact', 'working_hours', 'probation']) delete next[field]
      }
      if (['basic_salary', 'hra', 'allowances'].includes(key)) {
        const total = Number(next.basic_salary || 0) + Number(next.hra || 0) + Number(next.allowances || 0)
        next.gross_salary = Number.isFinite(total) && total > 0 ? String(Math.round(total * 100) / 100) : ''
      }
      return next
    })
  }

  function load() {
    api.leave().then(setLeave).catch(() => setLeave({ leave: [] }))
    api.jobs().then(setJobs).catch(() => {})
    // Payroll run data is restricted to HR payroll officers.  Do not issue a
    // known-forbidden request merely because a Principal opened Leave/HR.
    if (canManagePayroll) api.payrollRuns().then(setPayrollRuns).catch(() => setPayrollRuns({ runs: [] }))
  }
  useEffect(() => { setTab(initialTab === 'payroll' && !canManagePayroll ? 'leave' : initialTab) }, [initialTab, canManagePayroll])
  useEffect(() => { load() }, [])
  useEffect(() => { if (canOnboard) api.facultyOnboardingOptions().then(setFacultyOptions).catch((e: any) => setFacultyResult(e.message || 'Unable to load departments')) }, [canOnboard])

  async function createFaculty(e: React.FormEvent) {
    e.preventDefault(); setFacultySaving(true); setFacultyResult('')
    try {
      const ifsc = String(facultyDetails.ifsc || '').trim().toUpperCase()
      if (!/^[A-Z]{4}0[A-Z0-9]{6}$/.test(ifsc)) {
        throw new Error('Enter an 11-character IFSC: four letters, the digit 0, then six letters or digits (example format: SBIN0001234). Use the actual code from the faculty member’s bank details.')
      }
      const bankAccount = String(facultyDetails.bank_account || '').trim()
      if (!/^[A-Za-z0-9]{5,35}$/.test(bankAccount)) {
        throw new Error('Bank account number must contain 5–35 letters or digits, without spaces or punctuation.')
      }
      const basic = Number(facultyDetails.basic_salary || 0)
      const hra = Number(facultyDetails.hra || 0)
      const allowances = Number(facultyDetails.allowances || 0)
      const gross = Number(facultyDetails.gross_salary || 0)
      if (Math.abs(gross - (basic + hra + allowances)) > 0.01) {
        throw new Error('Gross salary must equal the total of all salary components. Please check the Salary and bank details section.')
      }
      const selectedFiles = Object.values(facultyFiles).flat()
      if (selectedFiles.length > 20) throw new Error('Upload no more than 20 documents.')
      for (const file of selectedFiles) {
        if (!file.size || file.size > 5 * 1024 * 1024) throw new Error(`Document ${file.name} must be between 1 byte and 5 MB.`)
        if (!['application/pdf', 'image/jpeg', 'image/png'].includes(file.type)) throw new Error(`Document ${file.name} must be a PDF, JPG, or PNG.`)
      }
      const documents = await Promise.all(Object.entries(facultyFiles).flatMap(([kind, files]) => files.map(file => new Promise<any>((resolve, reject) => {
        const reader = new FileReader(); reader.onerror = () => reject(new Error('Could not read document'))
        reader.onload = () => resolve({ kind, filename: file.name, content_type: file.type, data: String(reader.result).split(',')[1] })
        reader.readAsDataURL(file)
      }))))
      const result = await api.createFacultyAccount({ ...facultyForm, details: { ...facultyDetails, ifsc, bank_account: bankAccount }, documents })
      setFacultyResult(`Employee account created. Employee ID / username: ${result.employee.employee_id}. Offer letter and login details queued for email delivery. Download the offer through View registration; credentials are excluded from the PDF.`)
      setFacultyForm({ name: '', email: '', phone: '', department_id: '', office_n: 13, password: '' })
      setFacultyDetails({ qualifications: [], previous_employment: [] }); setFacultyFiles({})
    } catch (e: any) { setFacultyResult(e.message || 'Unable to create employee account') }
    finally { setFacultySaving(false) }
  }

  async function decide(id: string, action: string) {
    try { const r = await api.decideLeave(id, action); setDecision(r.decision); load() }
    catch (e: any) { setDecision({ outcome: 'DENY', reason: e.message }) }
  }

  async function generatePayroll() {
    setGenerating(true)
    try {
      const r = await api.createPayrollRun({
        payroll_month: payrollMonth,
        run_name: `${payrollMonth} Payroll Run`,
      })
      setDecision({ outcome: 'ALLOW', reason: `Payroll ready for Accounts: ${r.employee_count} employees, INR ${Number(r.net_total || 0).toLocaleString('en-IN')} total payable.` })
      setPayrollRefresh(value => value + 1)
      load()
      setTab('payroll')
    } catch (e: any) {
      setDecision({ outcome: 'DENY', reason: e.message })
    } finally {
      setGenerating(false)
    }
  }

  async function loadPayrollDetail(runId: string) {
    try {
      const r = await api.payrollRunDetails(runId)
      setPayrollDetail(r)
    } catch (e: any) {
      setDecision({ outcome: 'DENY', reason: e.message })
    }
  }

  async function updatePayrollEntry(entryId: string, status: string) {
    try {
      const r = await api.updatePayrollEntryStatus(entryId, status)
      setDecision({ outcome: 'ALLOW', reason: `Payroll entry updated to ${r.status}` })
      if (payrollDetail) {
        const next = { ...payrollDetail, entries: (payrollDetail.entries || []).map((entry: any) => entry.id === entryId ? { ...entry, payment_status: r.status } : entry) }
        setPayrollDetail(next)
      }
      load()
    } catch (e: any) {
      setDecision({ outcome: 'DENY', reason: e.message })
    }
  }

  if (!leave) return <Spinner />

  const pageTitle = tab === 'jobs' ? 'Recruitment & Vacancies' : tab === 'payroll' ? 'Payroll' : 'Leave Management'
  const pageSub = tab === 'jobs' ? 'Open positions, hiring status, and vacancy pipeline.' : tab === 'payroll' ? 'Payroll runs, payments, and status updates.' : 'Leave lifecycle, approvals, and team availability.'

  return (
    <div className="fade-in">
      <PageHead title={pageTitle} sub={pageSub} />
      {canManagePayroll && <TeacherAttendanceRegister />}
      {canOnboard && <section className="card employee-onboarding" style={{ padding: 20, marginBottom: 20 }}>
        <div className="onboarding-heading"><div><span className="onboarding-eyebrow">PEOPLE &amp; HR</span><h3>Employee onboarding</h3></div><span className="onboarding-required">* Required fields</span></div>
        <p className="hint">Create an employee login for {facultyOptions?.institute || 'this institute'}. Choose a staff category, role and employment type to show the relevant fields. Employee IDs are generated automatically. Offer letters and login details are sent by email when delivery is configured. Salary amounts are monthly gross earnings before deductions.</p>
        <div className="onboarding-lookup"><b>Find an existing employee</b><p className="hint">Enter an existing employee ID to view their registration. New employee IDs are generated after you submit the form below.</p><div style={{display:'flex',gap:8}}><input className="inp" aria-label="Existing employee ID" placeholder="Existing employee ID" value={facultyLookup} onChange={e => setFacultyLookup(e.target.value)} /><button type="button" className="btn btn-out" onClick={async () => { try { setFacultyProfile(await api.facultyRegistration(facultyLookup)); setFacultyResult('') } catch (e:any) { setFacultyResult(e.message); setFacultyProfile(null) } }}>View registration</button></div></div>
        {facultyProfile && <div className="card" style={{padding:16,marginBottom:16}}><b>{facultyProfile.name} · {facultyProfile.employee_id}</b><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{JSON.stringify(facultyProfile.details, null, 2)}</pre>{facultyProfile.documents.map((doc:any) => <div key={doc.id}><button type="button" className="btn btn-out" onClick={async () => { try { const response = await fetch(`/api/institutes/faculty-onboarding/${encodeURIComponent(facultyProfile.employee_id)}/documents/${encodeURIComponent(doc.id)}`, {headers:{Authorization:`Bearer ${localStorage.getItem('icms_token')}`}}); if (!response.ok) throw new Error('Unable to download document'); const url = URL.createObjectURL(await response.blob()); const link = document.createElement('a'); link.href=url; link.download=doc.filename; link.click(); URL.revokeObjectURL(url) } catch(e:any) { setFacultyResult(e.message) } }}>{doc.kind}: {doc.filename}</button></div>)}<button type="button" className="btn btn-out" onClick={() => setFacultyProfile(null)}>Close</button></div>}
        {facultyResult && <p role="status">{facultyResult}</p>}
        <nav className="onboarding-nav" aria-label="Onboarding sections"><button type="button" onClick={() => document.getElementById('onboarding-account')?.scrollIntoView({ behavior: 'smooth' })}>Account &amp; role</button>{facultySections.filter(([title]) => title !== 'Teaching and academic information' || teaching).map(([title]) => <button type="button" key={title} onClick={() => document.getElementById(`onboarding-${title.toLowerCase().replaceAll(' ', '-')}`)?.scrollIntoView({ behavior: 'smooth' })}>{title}</button>)}<button type="button" onClick={() => document.getElementById('onboarding-documents')?.scrollIntoView({ behavior: 'smooth' })}>Documents</button></nav>
        <form onSubmit={createFaculty} className="onboarding-form">
          <section id="onboarding-account" className="onboarding-section"><h4>Account and role</h4><p className="hint">Set up the employee login, staff category and appointment.</p><div className="onboarding-grid">
          <label>Employee ID<input className="inp" value="Generated automatically after submission" readOnly /></label>
          <label>Full name *<input className="inp" required minLength={2} value={facultyForm.name} onChange={e => setFacultyForm({ ...facultyForm, name: e.target.value })} /></label>
          <label>Personal email *<input className="inp" type="email" required value={facultyForm.email} onChange={e => setFacultyForm({ ...facultyForm, email: e.target.value })} /></label>
          <label>Mobile number *<input className="inp" required value={facultyForm.phone} onChange={e => setFacultyForm({ ...facultyForm, phone: e.target.value })} /></label>
          <label>Employee category *<select aria-label="Employee category *" className="select" required value={category} onChange={e => {
            const selected = facultyOptions.employee_categories.find((item: any) => item.name === e.target.value)
            setFacultyForm(previous => ({ ...previous, office_n: selected?.roles[0]?.office_n || 13, department_id: '' }))
            setFacultyDetails(previous => {
              const next: Record<string, any> = { ...previous, employee_category: e.target.value }
              for (const fields of [...Object.values(categoryFields), facultySections.find(([title]) => title === 'Teaching and academic information')![1]]) for (const [key] of fields) delete next[key]
              delete next.specialization; delete next.designation
              return next
            })
          }}><option value="">Select employee category</option>{(facultyOptions?.employee_categories || []).map((item: any) => <option key={item.name}>{item.name}</option>)}</select></label>
          <label>Employee role *<select aria-label="Employee role *" className="select" required disabled={!category} value={category ? facultyForm.office_n : ''} onChange={e => setFacultyForm({ ...facultyForm, office_n: Number(e.target.value) })}><option value="">Select role</option>{roleOptions.map((role: any) => <option key={role.office_n} value={role.office_n}>{role.name}</option>)}</select></label>
          <label>Designation / job title<input className="inp" placeholder="e.g. Lab technician, Driver, Housekeeping attendant" value={facultyDetails.designation || ''} onChange={e => updateFacultyDetail('designation', e.target.value)} /></label>
          <label>Employment type *<select aria-label="Employment type *" className="select" required value={facultyDetails.employment_type || ''} onChange={e => updateFacultyDetail('employment_type', e.target.value)}><option value="">Select employment type</option>{(facultyOptions?.employment_types || []).map((type: string) => <option key={type}>{type}</option>)}</select></label>
          <label>Department{teaching ? ' *' : ''}<select aria-label={teaching ? 'Department *' : 'Department'} className="select" required={teaching} value={facultyForm.department_id} onChange={e => setFacultyForm({ ...facultyForm, department_id: e.target.value })}><option value="">{teaching ? 'Select department' : 'Institute-wide / no department'}</option>{(facultyOptions?.departments || []).map((d: any) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></label>
          <label>Temporary password *<input className="inp" type="password" required minLength={8} autoComplete="new-password" value={facultyForm.password} onChange={e => setFacultyForm({ ...facultyForm, password: e.target.value })} /></label>
          </div></section>
          {facultySections.filter(([title]) => title !== 'Teaching and academic information' || teaching).map(([title, fields]) => <section key={title} id={`onboarding-${title.toLowerCase().replaceAll(' ', '-')}`} className="onboarding-section"><h4>{title}</h4>{title === 'Salary and bank details' && <p className="onboarding-salary-note">Rename each salary component for this employee, for example change HRA to Travel allowance. Enter monthly amounts in INR. Gross salary must equal the total of the components. Names are saved with the employee and used in the offer letter.</p>}<div className="onboarding-grid">{[...fields, ...(title === 'Employment' ? appointmentFields : [])].map(renderFacultyField)}</div></section>)}
          {categoryFields[category] && <div className="onboarding-section"><h4>{category} details</h4><div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>{categoryFields[category].map(renderFacultyField)}</div></div>}
          {([['qualifications','Educational qualifications', ['Qualification','University / board','Passing year','Percentage','Specialization','Registration number']], ['previous_employment','Previous employment', ['Institution','Designation','Department','Experience','Joining date','Relieving date','Last drawn salary']]] as Array<[string,string,string[]]>).map(([key, title, fields]) => <div key={key} style={{gridColumn:'1 / -1'}}><h4>{title}</h4>{(facultyDetails[key] || []).map((row: any, index: number) => <div key={index} style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(180px,1fr))',gap:8,marginBottom:12}}>{fields.map(field => <label key={field}>{field}<input className="inp" value={row[field] || ''} onChange={e => { const rows = [...facultyDetails[key]]; rows[index] = {...rows[index], [field]: e.target.value}; setFacultyDetails({...facultyDetails, [key]: rows}) }} /></label>)}<button type="button" className="btn btn-out" onClick={() => setFacultyDetails({...facultyDetails, [key]: facultyDetails[key].filter((_: any, i: number) => i !== index)})}>Remove</button></div>)}<button type="button" className="btn btn-out" onClick={() => setFacultyDetails({...facultyDetails, [key]: [...facultyDetails[key], {}]})}>+ Add {title === 'Educational qualifications' ? 'qualification' : 'employment'}</button></div>)}
          <div id="onboarding-documents" className="onboarding-section"><h4>Documents</h4><p className="hint">Photograph is required. PDF, JPG or PNG; maximum 5 MB per file.</p><div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(220px,1fr))',gap:12}}>{documentKinds.map(([key,label]) => <label key={key}>{label}{key === 'photograph' ? ' *' : ''}<input className="inp" type="file" accept={key === 'photograph' ? 'image/jpeg,image/png' : 'application/pdf,image/jpeg,image/png'} required={key === 'photograph'} multiple={key === 'qualification' || key === 'experience'} onChange={e => setFacultyFiles({...facultyFiles,[key]: Array.from(e.target.files || [])})} /></label>)}</div></div>
          <div className="onboarding-actions"><p className="hint">Salary amounts are editable. Gross salary updates automatically when component amounts change, and must equal their total before submission. Documents must be no larger than 5 MB each.</p>{facultyResult && <p role="alert" style={{color:'var(--rose)', whiteSpace:'pre-wrap'}}>{facultyResult}</p>}<button className="btn btn-crimson" disabled={facultySaving || !facultyOptions}>{facultySaving ? 'Creating…' : 'Create employee account'}</button></div>
        </form>
      </section>}
      <div className="tabs">
        <button className={`tab ${tab === 'leave' ? 'on' : ''}`} onClick={() => setTab('leave')}>Leave requests</button>
        <button className={`tab ${tab === 'jobs' ? 'on' : ''}`} onClick={() => setTab('jobs')}>Openings</button>
        {canManagePayroll && <button className={`tab ${tab === 'payroll' ? 'on' : ''}`} onClick={() => setTab('payroll')}>Payroll</button>}
      </div>

      {tab === 'leave' && (
        <div className="card">
          <div className="tbl-scroll">
            <table className="tbl">
              <thead><tr><th>Staff</th><th>Type</th><th>Dates</th><th>Days</th><th>Reason</th><th>Status</th><th style={{ textAlign: 'right' }}>Decision</th></tr></thead>
              <tbody>
                {leave.leave.map((l: any) => (
                  <tr key={l.id}>
                    <td><b>{l.staff}</b></td>
                    <td><span className="tag">{l.kind}</span></td>
                    <td>{l.from} → {l.to}</td>
                    <td>{l.days}</td>
                    <td>{l.reason}</td>
                    <td><span className={`pill s-${l.status}`}>{l.status}</span></td>
                    <td style={{ textAlign: 'right' }}>
                      {l.status === 'pending' ? (
                        <div className="row-actions">
                          <button className="btn btn-sm btn-teal" disabled={!caps.approve_leave} onClick={() => decide(l.id, 'approve')}>Approve</button>
                          <button className="btn btn-sm btn-rose" disabled={!caps.approve_leave} onClick={() => decide(l.id, 'reject')}>Reject</button>
                        </div>
                      ) : <span className="hint">closed</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'jobs' && jobs && (
        <div className="card">
          <div className="tbl-scroll">
            <table className="tbl">
              <thead><tr><th>Title</th><th>Dept</th><th>Type</th><th>Openings</th><th>Status</th></tr></thead>
              <tbody>
                {jobs.jobs.map((j: any) => (
                  <tr key={j.id}><td><b>{j.title}</b></td><td>{j.dept}</td><td><span className="tag">{j.kind}</span></td><td>{j.openings}</td><td><span className="pill s-open">{j.status}</span></td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'payroll' && canManagePayroll && (
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', marginBottom: '16px' }}>
            <h3 style={{ margin: 0 }}>Payroll runs</h3>
            <label>Payroll month <input className="inp" type="month" value={payrollMonth} onChange={event => setPayrollMonth(event.target.value)} /></label>
            <button className="btn btn-teal" disabled={generating || !payrollMonth} onClick={generatePayroll}>{generating ? 'Generating…' : 'Generate monthly payroll'}</button>
          </div>
          <p className="hint">Generated payroll is shared automatically with Accounts and institute Super Admin for salary payment.</p>
          <p className="hint">Approved unpaid leave and past scheduled working days without teacher attendance or approved paid leave reduce salary. The daily rate is gross salary divided by calendar days in the month. Today, future days and published holidays are not marked absent. Regenerate the month after attendance or leave changes; paid payroll entries stay unchanged.</p>
          {user?.role === 'Super Admin' && user?.institute_id ? <PayrollPanel refreshKey={payrollRefresh} showAttendance={false} /> : <>

          {!payrollRuns ? <Spinner /> : (
            <div className="tbl-scroll">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Run</th>
                    <th>Month</th>
                    <th>Employees</th>
                    <th>Total payable</th>
                    <th>Remaining</th>
                    <th>Status</th>
                    <th>Payment date</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {(payrollRuns.runs || []).map((run: any) => (
                    <tr key={run.id}>
                      <td><b>{run.run_name}</b></td>
                      <td>{run.payroll_month}</td>
                      <td>{run.employee_count}</td>
                      <td>INR {Number(run.net_total || 0).toLocaleString('en-IN')}</td>
                      <td>INR {Number(run.outstanding_total || 0).toLocaleString('en-IN')}</td>
                      <td><span className={`pill s-${run.status}`}>{run.status}</span></td>
                      <td>{run.payment_date || '—'}</td>
                      <td><button className="btn btn-sm btn-primary" onClick={() => loadPayrollDetail(run.id)}>View</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {payrollDetail && (
            <div style={{ marginTop: '24px' }}>
              <h3 style={{ marginBottom: '12px' }}>Payroll details — {payrollDetail.run.run_name}</h3>
              <div className="tbl-scroll">
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Employee</th>
                      <th>Gross</th>
                      <th>Deductions</th>
                      <th>Net</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(payrollDetail.entries || []).map((entry: any) => (
                      <tr key={entry.id}>
                        <td>
                          <div><b>{entry.employee_name}</b></div>
                          <small>{entry.employee_code || entry.employee_id}</small>
                        </td>
                        <td>₹{Number(entry.gross_salary || 0).toLocaleString('en-IN')}</td>
                        <td>₹{Number(entry.total_deductions || 0).toLocaleString('en-IN')}<small style={{ display: 'block' }}>{entry.unpaid_leave_days || 0} unpaid leave days / {entry.absence_days || 0} absent days / INR {Number(entry.leave_deduction || 0).toLocaleString('en-IN')} attendance and leave deduction</small></td>
                        <td>₹{Number(entry.net_salary || 0).toLocaleString('en-IN')}</td>
                        <td>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', alignItems: 'flex-start' }}>
                            <span className={`pill s-${entry.payment_status}`}>{entry.payment_status}</span>
                            {entry.payment_status !== 'paid' && <span className="hint">Accounts payment pending</span>}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          </>}
        </div>
      )}
      {decision && <DecisionToast decision={decision} onClose={() => setDecision(null)} />}
    </div>
  )
}
