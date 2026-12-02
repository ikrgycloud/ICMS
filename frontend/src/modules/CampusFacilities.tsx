import { useEffect, useState } from 'react'
import { api } from '../api'
import './campus-facilities.css'

const emptyBuilding = { code: '', name: '', floors: 1 }
const emptyRoom = { number: '', floor: 0, kind: 'Classroom', capacity: 0, department_id: '' }

export default function CampusFacilities() {
  const [data, setData] = useState<any>(null)
  const [selected, setSelected] = useState('')
  const [campusId, setCampusId] = useState('')
  const [buildingForm, setBuildingForm] = useState<any>(null)
  const [roomForm, setRoomForm] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [search, setSearch] = useState('')
  async function load(campus = campusId) {
    const result = await api.campusFacilities(campus)
    setCampusId(result.campus_id || '')
    setData(result)
    setSelected(previous => result.buildings.some((b: any) => b.id === previous) ? previous : result.buildings[0]?.id || '')
  }
  useEffect(() => { load().catch(e => setError(e.message)) }, [])
  async function save(action: () => Promise<any>, success: string) {
    setBusy(true); setError(''); setMessage('')
    try { await action(); await load(); setBuildingForm(null); setRoomForm(null); setMessage(success) }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }
  const building = data?.buildings.find((b: any) => b.id === selected)
  const rooms = (data?.rooms || []).filter((r: any) => r.building_id === selected && `${r.number} ${r.kind} ${data.departments.find((d: any) => d.id === r.department_id)?.name || 'Unassigned'}`.toLowerCase().includes(search.toLowerCase()))
  return <div className="fade-in campus-facilities">
    <header className="facilities-header"><div><span className="eyebrow">CAMPUS HEAD · CAMPUS MANAGEMENT</span><h1>Buildings &amp; Rooms</h1><p>{data?.campus || 'Your campus'} · Manage buildings, numbered rooms and department assignments.</p></div><div className="facilities-actions"><button className="btn btn-out" disabled={busy} onClick={() => { setError(''); load().catch(e => setError(e.message)) }}>Refresh</button>{data?.demo_available && <button className="btn btn-out" disabled={busy} onClick={() => save(() => api.loadCampusFacilitiesDemo(campusId), 'Demo buildings and rooms are ready.')}>Load demo data</button>}<button className="btn btn-crimson" disabled={busy || !data} onClick={() => setBuildingForm({ ...emptyBuilding })}>+ Add building</button></div></header>
    {data?.can_select_campus && <label className="facilities-campus-picker">Campus<select aria-label="Facilities campus" className="select" value={campusId} disabled={busy} onChange={async e => {
      const next = e.target.value
      setBusy(true); setError(''); setMessage(''); setBuildingForm(null); setRoomForm(null); setSelected(''); setSearch('')
      try { await load(next) } catch (e: any) { setError(e.message) } finally { setBusy(false) }
    }}>{data.campuses.map((campus: any) => <option key={campus.id} value={campus.id}>{campus.name}</option>)}</select></label>}
    {error && <p className="err-box" role="alert">{error}</p>}{message && <p role="status">{message}</p>}
    {!data ? <p role="status">{error ? 'Facilities could not be loaded. Use Refresh to retry.' : 'Loading campus facilities…'}</p> : <>
      <div className="facilities-stats">{[['Buildings', data.summary.buildings], ['Rooms', data.summary.rooms], ['Assigned rooms', data.summary.assigned_rooms], ['Unassigned rooms', data.summary.rooms - data.summary.assigned_rooms], ['Total seats', data.summary.capacity]].map(([label, value]) => <div className="card" key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
      <div className="facilities-layout"><aside className="card facilities-buildings"><h3>Buildings <small>({data.buildings.length})</small></h3>{data.buildings.map((b: any) => <button type="button" key={b.id} aria-pressed={selected === b.id} className={selected === b.id ? 'selected' : ''} onClick={() => { setSelected(b.id); setSearch('') }}><b>{b.name}</b><span>{b.code} · {b.floors} floors · {b.room_count} rooms</span></button>)}{!data.buildings.length && <p className="hint">Add your first building or load demo data to get started.</p>}</aside>
      <section className="card facilities-rooms">{building ? <><div className="facilities-room-header"><div><h3>{building.name}</h3><p className="hint">{building.code} · {building.room_count} rooms · Ground floor is 0</p></div><div className="facilities-actions"><button className="btn btn-out" disabled={busy} onClick={() => setBuildingForm({ ...building })}>Edit building</button><button className="btn btn-crimson" disabled={busy} onClick={() => setRoomForm({ ...emptyRoom, building_id: selected })}>+ Add room</button></div></div>
        <input className="inp" aria-label="Search rooms" placeholder="Search room number, type or department" value={search} onChange={e => setSearch(e.target.value)} />
        <div className="tbl-scroll"><table className="tbl"><thead><tr><th>Room number</th><th>Floor</th><th>Type</th><th>Seats</th><th>Department</th><th>Actions</th></tr></thead><tbody>{rooms.map((r: any) => <tr key={r.id}><td><b>{r.number}</b></td><td>{r.floor === 0 ? 'Ground' : r.floor}</td><td>{r.kind}</td><td>{r.capacity}</td><td>{data.departments.find((d: any) => d.id === r.department_id)?.name || 'Unassigned'}</td><td><button className="btn btn-out btn-sm" disabled={busy} onClick={() => setRoomForm({ ...r, department_id: r.department_id || '' })}>Edit / Assign</button></td></tr>)}{!rooms.length && <tr><td colSpan={6}>{search ? 'No matching rooms.' : 'No rooms yet. Add a room with its number, floor and department.'}</td></tr>}</tbody></table></div></> : <p>Select or create a building to manage its rooms.</p>}</section></div>
    </>}
    {(buildingForm || roomForm) && <div className="modal-bg"><div className="modal facilities-modal" role="dialog" aria-modal="true" aria-labelledby="facilities-form-title"><form onSubmit={e => { e.preventDefault(); if (buildingForm) void save(() => api.saveCampusBuilding(buildingForm.id || '', { ...buildingForm, campus_id: campusId }), 'Building saved.'); else void save(() => api.saveCampusRoom(roomForm.building_id, roomForm.id || '', { ...roomForm, department_id: roomForm.department_id || null }), 'Room and department assignment saved.') }}><div className="modal-h"><h3 id="facilities-form-title">{buildingForm ? buildingForm.id ? 'Edit building' : 'Add building' : roomForm.id ? 'Edit room and assignment' : 'Add room'}</h3><button type="button" className="modal-x" aria-label="Close" disabled={busy} onClick={() => { setBuildingForm(null); setRoomForm(null) }}>×</button></div><div className="modal-b facilities-form">
    {error && <p className="err-box" role="alert">{error}</p>}
    {buildingForm ? <><label>Building code *<input autoFocus className="inp" required maxLength={30} value={buildingForm.code} onChange={e => setBuildingForm({ ...buildingForm, code: e.target.value })} /></label><label>Building name *<input className="inp" required maxLength={120} value={buildingForm.name} onChange={e => setBuildingForm({ ...buildingForm, name: e.target.value })} /></label><label>Number of floors (including ground) *<input className="inp" type="number" required min={1} max={200} value={buildingForm.floors} onChange={e => setBuildingForm({ ...buildingForm, floors: e.target.value })} /></label></> : <><p className="hint">{building?.name} · {building?.floors} floors, numbered 0 to {(building?.floors || 1) - 1}</p><label>Room number *<input autoFocus className="inp" required maxLength={30} value={roomForm.number} onChange={e => setRoomForm({ ...roomForm, number: e.target.value })} /></label><label>Floor *<input className="inp" type="number" required min={0} max={(building?.floors || 1) - 1} value={roomForm.floor} onChange={e => setRoomForm({ ...roomForm, floor: e.target.value })} /></label><label>Room type<select className="select" value={roomForm.kind} onChange={e => setRoomForm({ ...roomForm, kind: e.target.value })}>{['Classroom', 'Laboratory', 'Office', 'Seminar hall', 'Other'].map(kind => <option key={kind}>{kind}</option>)}</select></label><label>Seating capacity *<input className="inp" type="number" required min={0} max={10000} value={roomForm.capacity} onChange={e => setRoomForm({ ...roomForm, capacity: e.target.value })} /></label><label>Assign to department<select className="select" value={roomForm.department_id} onChange={e => setRoomForm({ ...roomForm, department_id: e.target.value })}><option value="">Unassigned / shared room</option>{data?.departments.map((d: any) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></label>{!data?.departments.length && <p className="hint">No active departments are available in this campus. You can save the room as unassigned.</p>}</>}
    </div><div className="modal-f"><button type="button" className="btn btn-out" disabled={busy} onClick={() => { setBuildingForm(null); setRoomForm(null); setError('') }}>Cancel</button><button className="btn btn-crimson" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button></div></form></div></div>}
  </div>
}
