import { useEffect, useState } from 'react'
import { api } from '../api'

export default function SectionRoomPicker({ programId = '', offeringId = '', value, onChange }: {
  programId?: string; offeringId?: string; value: string; onChange: (id: string, label: string) => void
}) {
  const [rooms, setRooms] = useState<any[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setRooms([]); setError('')
    if (!programId && !offeringId) { setLoading(false); return }
    setLoading(true)
    api.sectionRoomOptions(programId, offeringId).then(result => { if (active) setRooms(result.rooms || []) })
      .catch(e => { if (active) setError(e.message || 'Unable to load rooms') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [programId, offeringId, retry])
  return <div className="form-row"><label htmlFor="section-room-picker">Room number</label>
    <select id="section-room-picker" className="select" disabled={loading || (!programId && !offeringId) || !!error} value={value} onChange={e => { const room = rooms.find(r => r.id === e.target.value); onChange(e.target.value, room?.label || '') }}>
      <option value="">{loading ? 'Loading rooms…' : 'Select room (optional)'}</option>
      {rooms.map(room => <option key={room.id} value={room.id}>{room.building} ({room.building_code}) / Room {room.number} · Floor {room.floor} · {room.capacity} seats{room.shared ? ' · Shared' : ''}</option>)}
    </select>
    {error ? <p role="alert">{error} <button type="button" className="btn btn-out btn-sm" onClick={() => setRetry(n => n + 1)}>Retry rooms</button></p> : <p className="hint">{!programId && !offeringId ? 'Choose a program or course offering to see its rooms.' : !loading && !rooms.length ? 'No registered rooms are available. Ask Campus Head to add rooms and assign them to this department, or leave them shared.' : 'Rooms assigned to this department and shared rooms in its campus are shown.'}</p>}
  </div>
}
