import { useEffect, useState } from 'react'
import { api } from '../api'
import { Empty, Modal, PageHead, Spinner } from '../modules/kit'

const dateLabel = (value: string) => value ? new Date(value).toLocaleDateString(undefined, { day: '2-digit', month: 'short', year: 'numeric' }) : '-'
const blank = () => ({ recipient_id: '', title: '', body: '', audience: 'all', expires_at: '' })
const roleOptions = [[1, 'Chairman'], [2, 'Vice Chairman'], [3, 'Campus Head'], [4, 'Principal'], [5, 'Vice Principal'], [6, 'Dean Academics'], [7, 'Dean Administration'], [8, 'Dean Student Affairs'], [9, 'Dean R&D / IQAC'], [10, 'Department Head (HOD)'], [11, 'Professor'], [12, 'Associate Professor'], [13, 'Assistant Professor'], [14, 'Lecturer'], [15, 'Admission Officer'], [16, 'Examination Controller'], [17, 'Academic Coordinator'], [18, 'Placement Officer'], [19, 'Library Officer'], [20, 'Grievance Officer'], [21, 'Discipline Officer'], [22, 'Finance Manager'], [23, 'Accounts Officer'], [24, 'HR Manager'], [25, 'HR Executive'], [26, 'Admin Manager'], [27, 'IT Manager'], [28, 'System Administrator'], [29, 'Maintenance Incharge'], [30, 'Hostel Warden'], [31, 'Transport Incharge'], [32, 'Purchase Officer'], [33, 'Store Keeper'], [34, 'Security Officer'], [35, 'Front Office / Receptionist']]

export default function FacultyCommunication({ mode, user }: { mode: 'messages' | 'announcements', user: any }) {
  const [data, setData] = useState<any>(null)
  const [show, setShow] = useState(false)
  const [form, setForm] = useState<any>(blank())
  const [error, setError] = useState('')
  const superAdmin = user?.role === 'Super Admin' && user?.institute_id
  const load = () => {
    setData(null); setError('')
    const request = mode === 'messages' ? api.messagesWorkspace : api.academicAnnouncements
    request().then(setData).catch((e: any) => setData({ error: e.message || 'This information could not be loaded.' }))
  }
  useEffect(() => { load() }, [mode, user?.institute_id])
  if (!data) return <Spinner />
  if (data.error) return <Empty icon="!" text={data.error} />
  const rows = mode === 'messages' ? (data.messages || data.notifications || []) : (data.announcements || [])
  const title = mode === 'messages' ? 'Messages' : 'Announcements'
  const canManage = mode === 'messages' ? Boolean(data.can_send) : Boolean(data.can_publish)
  async function save() {
    try {
      if (mode === 'messages') await api.sendMessage({ recipient_id: form.recipient_id, title: form.title, body: form.body })
      else await api.publishAnnouncement({ title: form.title, body: form.body, audience: form.audience, expires_at: form.expires_at })
      setShow(false); setForm(blank()); load()
    } catch (e: any) { setError(e.message || 'Could not save this item.') }
  }
  async function remove(id: string) {
    if (!window.confirm('Delete this announcement?')) return
    try { await api.deleteAnnouncement(id); load() } catch (e: any) { setError(e.message || 'Could not delete this announcement.') }
  }
  return <main className="faculty-students fade-in">
    <PageHead title={title} sub={mode === 'messages' ? 'Private messages for this institute.' : 'Published institute announcements. Calendar events automatically create an announcement for the selected audience.'}
      right={canManage ? <button className="btn btn-crimson" type="button" onClick={() => setShow(true)}>{mode === 'messages' ? 'Send message' : 'Create announcement'}</button> : undefined} />
    {error && <div className="calendar-banner warn">{error}</div>}
    <article className="faculty-student-table-card"><header><div><h2>{title}</h2><p>{rows.length ? `${rows.length} item${rows.length === 1 ? '' : 's'}` : 'No current items.'}</p></div></header>
      <div className="faculty-student-table-wrap"><table><thead><tr><th>Title</th><th>Message</th><th>Date</th>{canManage && <th />}</tr></thead><tbody>
        {rows.map((row: any) => <tr key={row.id}><td><b>{row.title}</b></td><td>{row.body || '-'}</td><td>{dateLabel(row.created_at || row.published_at)}</td>{canManage && <td>{(mode === 'messages' || superAdmin || row.created_by === user?.id) && <button className="btn btn-out" type="button" onClick={() => mode === 'messages' ? api.deleteMessage(row.id).then(load) : remove(row.id)}>Delete</button>}</td>}</tr>)}
        {!rows.length && <tr><td colSpan={canManage ? 4 : 3}>No {mode} to display.</td></tr>}
      </tbody></table></div>
    </article>
    {show && <Modal title={mode === 'messages' ? 'Send message' : 'Create announcement'} onClose={() => setShow(false)} footer={<><button className="btn btn-out" type="button" onClick={() => setShow(false)}>Cancel</button><button className="btn btn-crimson" type="button" onClick={save}>{mode === 'messages' ? 'Send' : 'Publish'}</button></>}>
      {mode === 'messages' && <div className="form-row"><label>Recipient</label><select className="inp" value={form.recipient_id} onChange={e => setForm({ ...form, recipient_id: e.target.value })}><option value="">Select employee</option>{(data.recipients || []).map((item: any) => <option key={item.id} value={item.id}>{item.name} — {item.role}</option>)}</select></div>}
      <div className="form-row"><label>Title</label><input className="inp" value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} /></div>
      <div className="form-row"><label>Message</label><textarea className="inp" rows={5} value={form.body} onChange={e => setForm({ ...form, body: e.target.value })} /></div>
      {mode === 'announcements' && <><div className="form-row"><label>Audience</label><select className="inp" value={form.audience} onChange={e => setForm({ ...form, audience: e.target.value })}><option value="all">All roles</option><option value="staff">All staff</option><option value="students">Students</option><option value="parents">Parents</option><option value="leadership">Leadership</option><option value="operations">Operations</option>{roleOptions.map(([id, label]) => <option key={id} value={`role_${id}`}>{label}</option>)}</select></div><div className="form-row"><label>Expires at (optional)</label><input className="inp" type="datetime-local" value={form.expires_at} onChange={e => setForm({ ...form, expires_at: e.target.value })} /></div></>}
    </Modal>}
  </main>
}
