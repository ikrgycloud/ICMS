import { useEffect, useState } from 'react'
import { api } from '../api'
import { Modal } from './kit'

export default function FacultyLeaveReviews({ onChange }: { onChange: () => void }) {
  const [rows, setRows] = useState<any[]>([])
  const [error, setError] = useState('')
  const [selected, setSelected] = useState<any>(null)
  const [comment, setComment] = useState('')
  const [saving, setSaving] = useState(false)
  const load = () => api.facultyLeaveRequests('inbox').then(value => setRows(value.leave_requests || [])).catch(error => setError(error.message))
  useEffect(() => { void load() }, [])
  async function decide(action: string) {
    if (action !== 'approve' && !comment.trim()) { setError('Enter a reason before returning or rejecting leave.'); return }
    setSaving(true); setError('')
    try {
      await api.decideFacultyLeave(selected.id, { action, comment })
      setSelected(null); await load(); onChange()
    } catch (error: any) { setError(error.message) }
    finally { setSaving(false) }
  }
  return <section className="card" style={{ marginBottom: 20 }}>
    <div className="card-h"><div><h2>Faculty leave reviews</h2><p>Department Head → Vice Principal → Principal. Only the current reviewer can decide.</p></div><button className="btn btn-out" onClick={() => void load()}>Refresh leave reviews</button></div>
    {error && <p role="alert" style={{ padding: 12 }}>{error}</p>}
    <div className="tbl-scroll"><table className="tbl"><thead><tr><th>Employee</th><th>Leave type</th><th>Dates</th><th>Days</th><th>Stage</th><th>Action</th></tr></thead><tbody>
      {rows.map(row => <tr key={row.id}><td>{row.staff}</td><td>{row.kind}</td><td>{row.from_date} — {row.to_date}</td><td>{row.days}</td><td>{row.stage_label}</td><td><button className="btn btn-out" onClick={() => { setSelected(row); setComment(''); setError('') }}>Review leave</button></td></tr>)}
      {!rows.length && <tr><td colSpan={6}>No faculty leave requests are waiting for your review.</td></tr>}
    </tbody></table></div>
    {selected && <Modal title="Review faculty leave" onClose={() => !saving && setSelected(null)} footer={<>
      <button className="btn btn-out" disabled={saving} onClick={() => void decide('return')}>Return leave</button>
      <button className="btn btn-out" disabled={saving} onClick={() => void decide('reject')}>Reject leave</button>
      <button className="btn btn-teal" disabled={saving} onClick={() => void decide('approve')}>Approve leave</button>
    </>}>
      <p><b>{selected.staff}</b> · {selected.kind} · {selected.days} days</p><p>{selected.reason}</p>
      <p>{selected.from_date} — {selected.to_date} · {selected.stage_label}</p>
      <label>Decision comment<textarea className="inp" value={comment} onChange={event => setComment(event.target.value)} /></label>
      {error && <p role="alert">{error}</p>}
    </Modal>}
  </section>
}
