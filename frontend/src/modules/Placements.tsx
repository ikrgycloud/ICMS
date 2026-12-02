import { useState, useEffect } from 'react'
import { api } from '../api'
import { PageHead, Spinner, Kpis } from './kit'

export default function Placements({ caps }: { caps: any }) {
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [showForm, setShowForm] = useState(false)
  const [form, setForm] = useState({ company: '', role: '', ctc: '', eligible_cgpa: '', date: '' })
  const load = () => api.placements().then(setData).catch((e: any) => setError(e.message || 'Unable to load placements'))
  useEffect(() => { void load() }, [])
  async function createDrive(e: React.FormEvent) {
    e.preventDefault()
    setSaving(true); setError('')
    try {
      await api.createPlacement({ ...form, ctc: Number(form.ctc), eligible_cgpa: Number(form.eligible_cgpa) })
      setForm({ company: '', role: '', ctc: '', eligible_cgpa: '', date: '' }); setShowForm(false)
      await load()
    } catch (e: any) { setError(e.message || 'Unable to create placement drive') }
    finally { setSaving(false) }
  }
  if (!data && error) return <div className="empty">{error}</div>
  if (!data) return <Spinner />
  if (data.data_status === 'unavailable') return <div className="fade-in campus-placement-page"><PageHead title="Placements" sub="Recruiter drives and offers" /><section className="campus-placement-empty"><div className="campus-placement-empty-mark">P</div><div><b>Placement data is awaiting campus ownership verification</b><p>{data.reason || 'Campus-scoped placement data is unavailable.'} Drives are shown only after they are assigned to the authenticated campus.</p></div></section></div>
  const s = data.summary
  return (
    <div className="fade-in campus-placement-page">
      <PageHead title="Placements" sub={data.student_view ? 'Upcoming drives matching your recorded CGPA' : 'Recruiter drives and offers'}
        right={data.can_add ? <button className="btn btn-crimson" type="button" onClick={() => setShowForm(!showForm)}>{showForm ? 'Cancel' : '+ Add placement drive'}</button> : undefined} />
      {error && <p role="alert">{error}</p>}
      {showForm && data.can_add && <form className="card" style={{ padding: 20, marginTop: 16 }} onSubmit={createDrive}>
        <h3>Add placement drive</h3>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
          <label>Company<input className="inp" required maxLength={200} value={form.company} onChange={e => setForm({ ...form, company: e.target.value })} /></label>
          <label>Job role<input className="inp" required maxLength={200} value={form.role} onChange={e => setForm({ ...form, role: e.target.value })} /></label>
          <label>CTC (LPA)<input className="inp" type="number" min="0" max="10000" step="0.01" required value={form.ctc} onChange={e => setForm({ ...form, ctc: e.target.value })} /></label>
          <label>Minimum CGPA (out of 10)<input className="inp" type="number" min="0" max="10" step="0.01" required value={form.eligible_cgpa} onChange={e => setForm({ ...form, eligible_cgpa: e.target.value })} /></label>
          <label>Drive date<input className="inp" type="date" required value={form.date} onChange={e => setForm({ ...form, date: e.target.value })} /></label>
        </div>
        <button className="btn btn-crimson" style={{ marginTop: 16 }} disabled={saving}>{saving ? 'Saving…' : 'Create drive'}</button>
      </form>}
      {data.student_view && <p>Your recorded CGPA: {data.student_cgpa == null ? 'Not available' : data.student_cgpa}</p>}
      <Kpis items={[
        ...(!data.student_view ? [{ label: 'Total offers', value: s.offers, tone: 'var(--teal)' }] : []),
        { label: 'Highest CTC', value: `${s.top_ctc} LPA` },
        { label: 'Drives', value: s.drives },
      ]} />
      <div className="card" style={{ marginTop: 20 }}>
        <div className="tbl-scroll">
          <table className="tbl">
            <thead><tr><th>Company</th><th>Role</th><th>CTC (LPA)</th><th>Eligible CGPA</th><th>Date</th><th>Status</th><th>Offers</th></tr></thead>
            <tbody>
              {data.drives.map((d: any) => (
                <tr key={d.id}>
                  <td><b>{d.company}</b></td><td>{d.role}</td><td><b>{d.ctc}</b></td>
                  <td>{d.eligible_cgpa}</td><td>{d.date}</td>
                  <td><span className={`pill s-${d.status}`}>{d.status}</span></td><td>{d.offers}</td>
                </tr>
              ))}{!data.drives.length && <tr><td colSpan={7}><div className="empty">{data.student_view ? 'No upcoming placement drives currently match your CGPA.' : 'No placement drives are available.'}</div></td></tr>}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
