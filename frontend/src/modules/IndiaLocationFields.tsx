import { useEffect, useState } from 'react'

type StateEntry = { name: string, file: string, districts: string[] }
type Localities = Record<string, Array<[string, string]>>

export default function IndiaLocationFields({ values, onChange, prefix = '' }: {
  values: Record<string, any>, onChange: (patch: Record<string, string>) => void, prefix?: string
}) {
  const [states, setStates] = useState<StateEntry[]>([])
  const [places, setPlaces] = useState<Localities>({})
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [search, setSearch] = useState('')
  const [manual, setManual] = useState(false)
  const [manualDistrict, setManualDistrict] = useState(false)
  const state = values[`${prefix}state`] || ''
  const district = values[`${prefix}district`] || ''
  const city = values[`${prefix}city`] || ''
  const pin = values[`${prefix}pin_code`] || ''
  const patch = (data: Record<string, string>) => onChange(Object.fromEntries(Object.entries(data).map(([key, value]) => [`${prefix}${key}`, value])))

  useEffect(() => {
    let active = true
    setError('')
    fetch('/india-locations/index.json').then(r => { if (!r.ok) throw new Error(); return r.json() })
      .then(data => { if (active) setStates(data.states) })
      .catch(() => { if (active) setError('Unable to load Indian locations. Retry to continue.') })
    return () => { active = false }
  }, [retry])

  useEffect(() => {
    let active = true
    setPlaces({})
    const entry = states.find(item => item.name === state)
    if (!entry) return
    setLoading(true); setError('')
    fetch(`/india-locations/${entry.file}`).then(r => { if (!r.ok) throw new Error(); return r.json() })
      .then(data => { if (active) setPlaces(data) })
      .catch(() => { if (active) setError('Unable to load localities. Retry to continue.') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [state, states, retry])

  const localities = places[district] || []
  const filtered = localities.filter(([name, code]) => `${name} ${code}`.toLowerCase().includes(search.toLowerCase()))
  return <div style={{ gridColumn: '1 / -1', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
    <label>State / union territory *<select aria-label="State / union territory *" className="select" required value={state} onChange={e => { setSearch(''); setManual(false); setManualDistrict(false); patch({ state: e.target.value, district: '', city: '', pin_code: '' }) }}><option value="">Select state / UT</option>{states.map(item => <option key={item.name}>{item.name}</option>)}</select></label>
    <label>District *<select aria-label="District *" className="select" required disabled={!state} value={manualDistrict ? '__other' : district} onChange={e => { setSearch(''); setManual(e.target.value === '__other'); setManualDistrict(e.target.value === '__other'); patch({ district: e.target.value === '__other' ? '' : e.target.value, city: '', pin_code: '' }) }}><option value="">Select district</option>{(states.find(item => item.name === state)?.districts || []).map(name => <option key={name}>{name}</option>)}<option value="__other">Other / newly formed district</option></select></label>
    {manualDistrict && <label>District name *<input className="inp" required value={district} onChange={e => patch({ district: e.target.value, city: '', pin_code: '' })} /></label>}
    <label>Search locality or PIN<input className="inp" disabled={!district || loading} value={search} onChange={e => setSearch(e.target.value)} placeholder="Filter city / village / post office" /></label>
    <label>City / village / postal locality *<select aria-label="City / village / postal locality *" className="select" required disabled={!district || loading} value={manual ? '__other' : city ? JSON.stringify([city, pin]) : ''} onChange={e => {
      if (e.target.value === '__other') { setManual(true); patch({ city: '', pin_code: '' }); return }
      setManual(false)
      if (!e.target.value) { patch({ city: '', pin_code: '' }); return }
      const [name, code] = JSON.parse(e.target.value); patch({ city: name, pin_code: code })
    }}><option value="">{loading ? 'Loading localities...' : 'Select locality'}</option>{city && !manual && !filtered.some(([name, code]) => name === city && code === pin) && <option value={JSON.stringify([city, pin])}>{city} ({pin})</option>}{filtered.map(([name, code]) => <option key={`${name}-${code}`} value={JSON.stringify([name, code])}>{name} ({code})</option>)}<option value="__other">Other city / village (enter details)</option></select></label>
    {manual && <label>City / village name *<input className="inp" required value={city} onChange={e => patch({ city: e.target.value })} /></label>}
    <label>PIN code *<input className="inp" required inputMode="numeric" pattern="[1-9][0-9]{5}" maxLength={6} readOnly={!manual} value={pin} onChange={e => patch({ pin_code: e.target.value })} /></label>
    <p className="hint" style={{ gridColumn: '1 / -1' }}>Postal locality suggestions cover all 36 states and union territories. Use Other for a new district, village or locality absent from the postal directory.</p>
    {error && <p role="alert">{error} <button type="button" className="btn btn-out" onClick={() => setRetry(value => value + 1)}>Retry</button></p>}
  </div>
}
