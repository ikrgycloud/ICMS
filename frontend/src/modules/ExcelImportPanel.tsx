import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import './excel-import.css'

type ResultRow = { row: number; path?: string; body?: any; errors: string[]; status?: 'created' | 'failed' | 'uncertain'; message?: string }
const groupForView = (view: string) => {
  if (/institute/.test(view)) return 'Institute setup & employees'
  if (/campus_groups/.test(view)) return 'Campus & colleges'
  if (/campus_facilities|infrastructure/.test(view)) return 'Buildings & rooms'
  if (/admission|seat_pool|counselling|eligibility/.test(view)) return 'Admissions'
  if (/frontdesk|visitor|appointment|reception/.test(view)) return 'Front office'
  if (/administrat|requirement|specialist/.test(view)) return 'Administration'
  if (/library/.test(view)) return 'Library'
  if (/transport/.test(view)) return 'Transport'
  if (/placement/.test(view)) return 'Placements'
  if (/payroll/.test(view)) return 'HR & payroll'
  if (/finance|fee/.test(view)) return 'Finance'
  if (/hr|payroll|employee_onboard|recruit|^leave$/.test(view)) return 'Institute setup & employees'
  if (/research/.test(view)) return 'Research'
  if (/attendance/.test(view)) return 'Attendance'
  if (/exam|assessment|marks/.test(view)) return 'Examinations'
  if (/calendar/.test(view)) return 'Calendar'
  if (/academic|dean_|hod_|coordinator_|curriculum|student_sections|program/.test(view)) return 'Academics'
  if (/faculty|mentoring|material|assignment/.test(view)) return 'Faculty'
  return ''
}

export default function ExcelImportPanel({ view = '', onComplete }: { view?: string; onComplete?: () => void }) {
  const [resources, setResources] = useState<any[]>([])
  const [open, setOpen] = useState(false)
  const [group, setGroup] = useState(groupForView(view))
  const [resourceId, setResourceId] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [attachments, setAttachments] = useState<File[]>([])
  const [rows, setRows] = useState<ResultRow[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const stop = useRef(false)
  const mounted = useRef(true)
  const batchRef = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; stop.current = true }
  }, [])
  useEffect(() => {
    if (!open || resources.length) return
    let active = true
    setBusy('catalog'); setError('')
    api.excelImportCatalog().then(result => { if (active) setResources(result.resources) }).catch(e => { if (active) setError(e.message) }).finally(() => { if (active) setBusy('') })
    return () => { active = false }
  }, [open])
  const groups = useMemo(() => [...new Set(resources.map(r => r.group))], [resources])
  const available = resources.filter(r => !group || r.group === group)
  const selected = available.find(r => r.id === resourceId)
    || (/payroll/.test(view) && group === 'HR & payroll' ? available.find(r => r.path === '/portal/payroll/runs') : undefined)
    || (/^(hr|employee_onboarding|employee_onboard|recruitment|leave)$/.test(view) && group === 'Institute setup & employees' ? available.find(r => r.path === '/institutes/faculty-onboarding') : undefined)
    || (available.length === 1 ? available[0] : undefined)
  const eligible = rows.filter(row => !row.errors.length && !row.status)
  const created = rows.filter(row => row.status === 'created').length
  function reset() { setRows([]); setFile(null); setAttachments([]); setError('') }
  async function preview() {
    if (!selected || !file || batchRef.current) return
    setBusy('preview'); setError(''); setRows([])
    try { const result = await api.previewExcelImport(selected.id, file, attachments); if (mounted.current) setRows(result.rows) }
    catch (e: any) { if (mounted.current) setError(e.message) }
    finally { if (mounted.current) setBusy('') }
  }
  async function create() {
    if (batchRef.current || !eligible.length) return
    batchRef.current = true; stop.current = false; setBusy('create'); setError('')
    let changed = false
    try {
      for (const row of eligible) {
        if (stop.current || !mounted.current) break
        let update: Partial<ResultRow>
        try {
          const result = await api.createExcelImportRow(row.path!, row.body)
          if (result?.decision?.outcome === 'DENY') throw new Error(result.decision.reason || 'Creation denied')
          update = { status: 'created', message: 'Created through the normal approval workflow' }; changed = true
        } catch (e: any) {
          const uncertain = !e.status || e.status >= 500
          update = { status: uncertain ? 'uncertain' : 'failed', message: uncertain ? `Check the records before retrying: ${e.message}` : e.message }
          // A service or authorization failure should not repeat for every row.
          if (uncertain || [401, 403].includes(e.status)) stop.current = true
        }
        if (mounted.current) setRows(previous => previous.map(item => item.row === row.row ? { ...item, ...update } : item))
      }
    } finally {
      batchRef.current = false
      if (mounted.current) { setBusy(''); if (changed) onComplete?.() }
    }
  }
  return <section className="excel-import-panel" aria-label="Excel creation imports">
    <div className="excel-import-heading"><div><b>Excel templates &amp; upload</b><span>Create records from a filled Excel template.</span></div><button className="btn btn-out btn-sm" type="button" disabled={!!busy} aria-expanded={open} onClick={() => setOpen(value => !value)}>{open ? 'Close Excel import' : 'Open Excel import'}</button></div>
    {open && <div className="excel-import-body">
      <ol className="excel-import-steps"><li>Choose a creation form</li><li>Download and fill its template</li><li>Upload and preview</li><li>Create valid rows</li></ol>
      {error && <p role="alert" className="err-box">{error}</p>}
      {busy === 'catalog' && <p role="status">Loading creation templates…</p>}
      {!resources.length && !busy && <button type="button" className="btn btn-out" onClick={() => { setOpen(false); setTimeout(() => setOpen(true), 0) }}>Retry templates</button>}
      {!!resources.length && <><div className="excel-import-controls">
        <label>Workspace<select aria-label="Workspace" className="select" disabled={!!busy} value={group} onChange={e => { setGroup(e.target.value); setResourceId(''); reset() }}><option value="">All creation workspaces</option>{groups.map(value => <option key={value}>{value}</option>)}</select></label>
        <label>Creation form<select aria-label="Creation form" className="select" disabled={!!busy} value={selected?.id || ''} onChange={e => { setResourceId(e.target.value); reset() }}><option value="">Select creation form</option>{available.map(resource => <option key={resource.id} value={resource.id}>{resource.label}{!group ? ` — ${resource.group}` : ''}</option>)}</select></label>
        <button className="btn btn-out" disabled={!!busy || !selected} type="button" onClick={async () => { setBusy('template'); setError(''); try { await api.downloadExcelTemplate(selected.id) } catch (e: any) { setError(e.message) } finally { setBusy('') } }}>Download Excel template</button>
      </div>
      {selected && <>{selected.description && <p className="excel-import-context" role="note">{selected.description}</p>}<p className="hint">The workbook includes all request fields, a Fields guide and nested data formats. Keep IDs and numbers with leading zeros as Text. Your current role and institute permissions apply. Uploading only previews; records are created when you choose Create valid rows.</p>
      <details className="excel-import-fields"><summary>View {selected.columns.length} template fields</summary><div className="tbl-scroll"><table className="tbl"><thead><tr><th>Field</th><th>Required</th><th>Format</th></tr></thead><tbody>{selected.columns.map((field: any) => <tr key={field.key}><td>{field.label || field.key}<small style={{display:'block', color:'var(--txt-mute)'}}>{field.label ? field.key : ''}</small></td><td>{field.required ? 'Yes' : 'Optional / conditional'}</td><td>{field.type}{field.format ? ` / ${field.format}` : ''}{field.choices?.length ? `: ${field.choices.join(', ')}` : ''}</td></tr>)}</tbody></table></div></details>
      {!!selected.repeating_sections?.length && <div className="excel-import-fields"><b>Repeating form rows</b>{selected.repeating_sections.map((section: any) => <p className="hint" key={section.key}><b>{section.label}</b> ? Excel worksheet <b>{section.sheet}</b>: {section.columns.map((field: any) => field.label).join(', ')}. Enter the parent Data row number in data_row.</p>)}</div>}
      <p className="hint">The same field definitions generate this parameter table, the Excel headings and upload validation. Read-only table totals, generated IDs and payment/workflow results are filled by ICMS.</p>
      <div className="excel-import-controls"><label>Filled Excel file (.xlsx)<input key={selected.id} type="file" aria-label="Filled Excel file (.xlsx)" accept=".xlsx" disabled={!!busy} onChange={e => { setFile(e.target.files?.[0] || null); setRows([]); setError('') }} /></label>
      {selected.attachments && <label>Employee photographs and documents<input key={`${selected.id}-files`} type="file" aria-label="Employee photographs and documents" multiple accept=".pdf,.jpg,.jpeg,.png" disabled={!!busy} onChange={e => { setAttachments(Array.from(e.target.files || [])); setRows([]) }} /><small>Match filenames to the files.* columns. Maximum 20 files, 5 MB each.</small></label>}
      <button type="button" className="btn btn-out" disabled={!!busy || !file} onClick={preview}>{busy === 'preview' ? 'Checking Excel…' : 'Upload & preview'}</button></div></>}
      {!!rows.length && <><div className="excel-import-results" role="status"><b>{rows.length} rows · {eligible.length} ready · {created} created · {rows.filter(r => r.errors.length || r.status === 'failed').length} errors</b><div className="excel-import-controls"><button type="button" className="btn btn-crimson" disabled={!!busy || !eligible.length} onClick={create}>{busy === 'create' ? 'Creating records…' : `Create ${eligible.length} valid rows`}</button>{busy === 'create' && <button type="button" className="btn btn-out" onClick={() => { stop.current = true }}>Stop after current row</button>}</div></div>
      <div className="tbl-scroll excel-import-preview"><table className="tbl"><thead><tr><th>Excel row</th><th>Status</th><th>Details</th></tr></thead><tbody>{rows.map(row => <tr key={row.row}><td>{row.row}</td><td>{row.errors.length ? 'Needs correction' : row.status === 'created' ? 'Created' : row.status === 'failed' ? 'Rejected' : row.status === 'uncertain' ? 'Check records' : 'Ready'}</td><td>{row.errors.join('; ') || row.message || Object.entries(row.body || {}).filter(([key, value]) => !/password|bank|token|secret|document|details/i.test(key) && ['string', 'number'].includes(typeof value)).slice(0, 4).map(([key, value]) => `${key}: ${value}`).join(' · ') || 'Validated against the creation form fields'}</td></tr>)}</tbody></table></div>
      <p className="hint">Domain rules and duplicates are checked during creation. Successful rows are skipped if you continue this batch. Correct rejected rows in Excel; do not re-upload rows already created. Rows marked Check records require checking the destination before a new upload.</p></>}
      </>}
    </div>}
  </section>
}
