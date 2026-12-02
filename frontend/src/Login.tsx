import { useEffect, useState } from 'react'
import { api, saveSession } from './api'
import './landing.css'

const LEVEL_COLORS: Record<number, string> = {
  1: '#6b4fb0', 2: '#3d5a99', 3: '#0d9488', 4: '#b98a3e',
  5: '#c07a2e', 6: '#2f9e6a', 7: '#3d6fb3', 8: '#8a1f2b',
}

const DEMO_USERNAMES: Record<number, string> = {
  1: "demo-chairman",
  2: "demo-vice-chairman",
  3: "demo-campus-head",
  4: "demo-principal",
  5: "demo-vice-principal",
  6: "demo-dean-academics",
  7: "demo-dean-administration",
  8: "demo-dean-student-affairs",
  9: "demo-dean-rd-iqac",
  10: "demo-hod",
  11: "demo-professor",
  12: "demo-associate-professor",
  13: "demo-assistant-professor",
  14: "demo-lecturer",
  15: "demo-admissions",
  16: "demo-exam-controller",
  17: "demo-academic-coordinator",
  18: "demo-placement",
  19: "demo-librarian",
  20: "demo-grievance",
  21: "demo-discipline",
  22: "demo-finance-manager",
  23: "demo-accounts",
  24: "demo-hr-manager",
  25: "demo-hr-executive",
  26: "demo-admin-manager",
  27: "demo-it-manager",
  28: "demo-system-admin",
  29: "demo-maintenance",
  30: "demo-hostel-warden",
  31: "demo-transport",
  32: "demo-purchase",
  33: "demo-store",
  34: "demo-security",
  35: "demo-front-office",
  36: "demo-student-0001",
  37: "demo-parent",
  38: "demo-alumni",
  39: "demo-external-auditor",
  40: "demo-governing-body",
  41: "demo-program-coordinator",
  42: "demo-academic-office",
  43: "demo-timetable-coordinator",
}
const DEMO_PASSWORD = 'Demo@2026!'
const DEMO_INSTITUTE = 'INST482721F8DA'

export default function Login({ onDone, onBack }: { onDone: (u: any) => void; onBack: () => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [instituteCode, setInstituteCode] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [offices, setOffices] = useState<any[]>([])
  const [filter, setFilter] = useState(0)

  // The login screen is pre-authentication. Load the public catalog rather
  // than the authenticated office directory (which correctly rejects the
  // Front Office after sign-in).
  useEffect(() => { api.catalog().then((catalog: any) => setOffices(catalog.offices || [])).catch(() => {}) }, [])

  async function submit() {
    if (!username || !password) { setErr('Enter a username and password'); return }
    setBusy(true); setErr('')
    try {
      const r = await api.login(username, password, instituteCode.trim())
      saveSession(r.token, r.user)
      onDone(r.user)
    } catch (e: any) {
      setErr(e.message || 'Invalid credentials')
      setBusy(false)
    }
  }

  function pick(n: number) {
    setUsername(DEMO_USERNAMES[n]); setPassword(DEMO_PASSWORD); setInstituteCode(DEMO_INSTITUTE); setErr('')
  }

  const shown = offices.filter(o => DEMO_USERNAMES[o.n] && (filter === 0 || o.level === filter))
  function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    submit()
  }

  return (
    <div className="auth">
      <div className="auth-brandside">
        <button className="auth-back" onClick={onBack}>← Back to home</button>
        <div className="auth-brand">
          <div className="lp-seal">IC</div>
          <div>
            <div className="auth-brand-name">ICMS</div>
            <div className="auth-brand-sub">Management System</div>
          </div>
        </div>
        <div className="auth-hero">
          <h2>Welcome back to<br />your <em>university.</em></h2>
          <p className="lede">
            One sign-in, one workspace — built for exactly what your office does. Every
            role, from the Governing Body to the student portal, runs on a single
            authority engine that always knows who may do what.
          </p>
          <div className="auth-mini">
            <div><div className="num">40</div><div className="lbl">Offices</div></div>
            <div><div className="num">8</div><div className="lbl">Levels</div></div>
            <div><div className="num">268</div><div className="lbl">Roles</div></div>
          </div>
        </div>
      </div>

      <div className="auth-formside">
        <div className="auth-card">
          <h1>Sign in</h1>
          <p className="sub">Use any office account below, or type your credentials.</p>

          {err && <div className="auth-err">{err}</div>}

          <form onSubmit={handleSubmit}>
            <div className="auth-field">
              <label>Employee ID or username</label>
              <input value={username} onChange={e => setUsername(e.target.value)}
                placeholder="e.g. demo-student-0001" autoComplete="username" />
            </div>
            <div className="auth-field">
              <label>Password</label>
              <input type="password" value={password} onChange={e => setPassword(e.target.value)}
                placeholder="••••••••" autoComplete="current-password" />
            </div>
            <div className="auth-field">
              <label>Institute code (if needed for your account)</label>
              <input value={instituteCode} onChange={e => setInstituteCode(e.target.value)} placeholder="Enter your institute code" />
            </div>
            <button className="auth-submit" type="submit" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in →'}
            </button>
          </form>

          <div className="auth-demo-head">
            <span className="t">Demo accounts · {offices.length || 40} offices</span>
            <span className="p">password: {DEMO_PASSWORD}</span>
          </div>
          <p className="sub">1,600 students and linked role workflows ? Institute {DEMO_INSTITUTE}</p>
          <div className="auth-lvlfilter">
            <button className={`auth-lvl ${filter === 0 ? 'on' : ''}`} onClick={() => setFilter(0)}>All</button>
            {[1, 2, 3, 4, 5, 6, 7, 8].map(l => (
              <button key={l} className={`auth-lvl ${filter === l ? 'on' : ''}`} onClick={() => setFilter(l)}>L{l}</button>
            ))}
          </div>
          <div className="auth-grid">
            {shown.map(o => (
              <button key={o.n} className="auth-acct" onClick={() => pick(o.n)}>
                <span className="idx" style={{ background: LEVEL_COLORS[o.level] }}>{o.n}</span>
                <div style={{ minWidth: 0 }}>
                  <div className="u">{DEMO_USERNAMES[o.n]}</div>
                  <div className="r">L{o.level} · {o.name}</div>
                </div>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
