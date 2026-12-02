import { useEffect, useState } from 'react'
import { api } from '../api'
import { PageHead } from './kit'

export default function CampusColleges() {
  const [data, setData] = useState<any>(null), [detail, setDetail] = useState<any>(null)
  const [selected, setSelected] = useState(''), [institutes, setInstitutes] = useState<any[]>([])
  const [form, setForm] = useState({ code: '', name: '', location: '' })
  const [college, setCollege] = useState(''), [leaderCollege, setLeaderCollege] = useState(''), [employee, setEmployee] = useState('')
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  async function refresh(id = selected) {
    const next = await api.campusGroups(); setData(next)
    if (next.can_manage) setInstitutes((await api.institutes()).institutes || [])
    const target = id || next.campuses[0]?.id || ''
    setSelected(target)
    setDetail(target ? await api.campusGroup(target) : null)
  }
  useEffect(() => { refresh().catch(e => setError(e.message)) }, [])
  async function run(action: () => Promise<any>, message: string) {
    setBusy(true); setError(''); setNotice('')
    try { await action(); await refresh(); setNotice(message) } catch (e: any) { setError(e.message) } finally { setBusy(false) }
  }
  async function chooseCampus(id: string) {
    setSelected(id); setDetail(null); setError(''); setCollege(''); setLeaderCollege(''); setBusy(true)
    try { setDetail(await api.campusGroup(id)) } catch (e: any) { setError(e.message) } finally { setBusy(false) }
  }
  return <div>
    <PageHead title="Campus & Colleges" sub="Group colleges under a campus. Each college keeps its own records; assigned Campus Heads see consolidated counts." />
    {error && <p role="alert" className="institute-error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {!data && !error && <p role="status">Loading campuses…</p>}
    {data?.can_manage && <section className="card card-pad" style={{ marginBottom: 16 }}><h3>Create campus</h3>
      <form onSubmit={e => { e.preventDefault(); void run(() => api.createCampusGroup(form), 'Campus created.') }}>
        <label>Campus code<input className="inp" required minLength={2} maxLength={40} pattern="[A-Za-z0-9_-]+" value={form.code} onChange={e => setForm({ ...form, code: e.target.value })} /></label>
        <label>Campus name<input className="inp" required minLength={2} maxLength={200} value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} /></label>
        <label>Location<input className="inp" required minLength={2} maxLength={200} value={form.location} onChange={e => setForm({ ...form, location: e.target.value })} /></label>
        <button className="btn btn-brass" disabled={busy}>Create campus</button>
      </form></section>}
    {data && !data.campuses.length && <p>No campuses are available. Campus Heads need an explicit campus oversight assignment.</p>}
    {!!data?.campuses.length && <label>Campus<select className="select" disabled={busy} value={selected} onChange={e => void chooseCampus(e.target.value)}>{data.campuses.map((row: any) => <option key={row.id} value={row.id}>{row.name} ({row.code})</option>)}</select></label>}
    {detail && <>
      <section className="card card-pad" style={{ marginTop: 16 }}><h3>{detail.campus.name}</h3>
        {!detail.complete && <p role="alert">Some colleges are unavailable. Totals below include available colleges only.</p>}
        <div className="kpi-row">{Object.entries(detail.totals).map(([key, value]) => <div className="kpi" key={key}><div className="kpi-v">{String(value)}</div><div className="kpi-l">{key}</div></div>)}</div>
        <div className="tbl-scroll"><table className="tbl"><thead><tr><th>College</th><th>Status</th><th>Students</th><th>Employees</th><th>Departments</th><th>Programmes</th></tr></thead>
          <tbody>{detail.colleges.map((row: any) => <tr key={row.id}><td>{row.name}<small>{row.code}</small></td><td>{row.status}</td><td>{row.counts?.students ?? 'Unavailable'}</td><td>{row.counts?.employees ?? 'Unavailable'}</td><td>{row.counts?.departments ?? 'Unavailable'}</td><td>{row.counts?.programmes ?? 'Unavailable'}</td></tr>)}</tbody></table></div>
        {!detail.colleges.length && <p>No colleges linked yet. Create colleges under Institutes, then link them here.</p>}
      </section>
      {data.can_manage && <section className="card card-pad" style={{ marginTop: 16 }}><h3>Link college</h3>
        <p>Existing institutes act as colleges. Linking preserves their databases, users and records.</p>
        <form onSubmit={e => { e.preventDefault(); void run(() => api.linkCampusCollege(selected, college), 'College linked to campus.') }}>
          <label>College<select className="select" required value={college} onChange={e => setCollege(e.target.value)}><option value="">Select ready college</option>{institutes.filter(row => row.status === 'active').map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
          <button className="btn btn-brass" disabled={busy || !college}>Link college</button></form>
        <h3>Assign Campus Head oversight</h3><p>Select an existing Campus Head employee from a linked college. This grants campus reporting access; it does not grant access to individual student or employee records in other colleges.</p>
        <form onSubmit={e => { e.preventDefault(); void run(() => api.grantCampusLeader(selected, { institute_id: leaderCollege, employee_id: employee }), 'Campus oversight assigned.') }}>
          <label>Campus Head's college<select className="select" required value={leaderCollege} onChange={e => setLeaderCollege(e.target.value)}><option value="">Select linked college</option>{detail.colleges.map((row: any) => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
          <label>Campus Head employee ID<input className="inp" required value={employee} onChange={e => setEmployee(e.target.value)} /></label>
          <button className="btn btn-brass" disabled={busy}>Assign oversight</button></form>
        {detail.leaders.map((row: any) => <p key={`${row.institute_id}:${row.user_id}`}>Campus Head from {detail.colleges.find((college: any) => college.id === row.institute_id)?.name || 'linked college'} <button className="btn btn-out" disabled={busy} onClick={() => { if (window.confirm('Revoke this Campus Head’s cross-college oversight?')) void run(() => api.revokeCampusLeader(selected, row.institute_id, row.user_id), 'Campus oversight revoked.') }}>Revoke oversight</button></p>)}
      </section>}
    </>}
  </div>
}
