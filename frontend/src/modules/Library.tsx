import { useState, useEffect } from 'react'
import { api } from '../api'
import { PageHead, Spinner, DecisionToast, Modal, GatedBtn } from './kit'

export default function Library({ caps }: { caps: any }) {
  const [tab, setTab] = useState<'catalog' | 'loans'>('catalog')
  const [books, setBooks] = useState<any>(null)
  const [loans, setLoans] = useState<any>(null)
  const [q, setQ] = useState('')
  const [decision, setDecision] = useState<any>(null)
  const [issue, setIssue] = useState<any>(null)
  const [borrower, setBorrower] = useState('')
  const [adding, setAdding] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [bookForm, setBookForm] = useState({ title: '', author: '', category: '', isbn: '', copies_total: '1' })

  function load() {
    api.books(q).then(setBooks).catch(() => {})
    api.loans().then(setLoans).catch(() => {})
  }
  useEffect(() => { load() }, [])

  async function doIssue() {
    try {
      const r = await api.issueBook({ book_id: issue.id, borrower, borrower_name: borrower })
      setDecision(r.decision); setIssue(null); setBorrower(''); load()
    } catch (e: any) { setDecision({ outcome: 'DENY', reason: e.message }); setIssue(null) }
  }
  async function ret(id: string) {
    try { const r = await api.returnBook(id); setDecision(r.decision); load() }
    catch (e: any) { setDecision({ outcome: 'DENY', reason: e.message }) }
  }

  async function addBook(e: React.FormEvent) {
    e.preventDefault(); setSaving(true); setError('')
    try {
      await api.addBook({ ...bookForm, copies_total: Number(bookForm.copies_total) })
      setBookForm({ title: '', author: '', category: '', isbn: '', copies_total: '1' })
      setAdding(false); setQ(''); api.books().then(setBooks)
    } catch (e: any) { setError(e.message || 'Unable to add book') }
    finally { setSaving(false) }
  }

  if (!books) return <Spinner />

  return (
    <div className="fade-in">
      <PageHead title="Library" sub="Catalogue and circulation" right={books.can_add ? <button className="btn btn-crimson" onClick={() => { setAdding(true); setError('') }}>+ Add book</button> : undefined} />
      <div className="tabs">
        <button className={`tab ${tab === 'catalog' ? 'on' : ''}`} onClick={() => setTab('catalog')}>Catalogue</button>
        <button className={`tab ${tab === 'loans' ? 'on' : ''}`} onClick={() => setTab('loans')}>Active loans ({loans?.loans.length || 0})</button>
      </div>

      {tab === 'catalog' && (
        <>
          <div style={{ display: 'flex', gap: 10, marginBottom: 14 }}>
            <input className="inp" style={{ maxWidth: 320 }} placeholder="Search title or author…" value={q}
              onChange={e => setQ(e.target.value)} onKeyDown={e => e.key === 'Enter' && load()} />
            <button className="btn btn-out" onClick={load}>Search</button>
          </div>
          <div className="card">
            <div className="tbl-scroll">
              <table className="tbl">
                <thead><tr><th>Title</th><th>Author</th><th>Category</th><th>Available</th><th style={{ textAlign: 'right' }}></th></tr></thead>
                <tbody>
                  {books.books.map((b: any) => (
                    <tr key={b.id}>
                      <td><b>{b.title}</b></td>
                      <td>{b.author}</td>
                      <td><span className="tag">{b.category}</span></td>
                      <td><b style={{ color: b.available > 0 ? 'var(--teal)' : 'var(--rose)' }}>{b.available}</b> / {b.total}</td>
                      <td style={{ textAlign: 'right' }}>
                        <button className="btn btn-sm btn-brass" disabled={!caps.issue || b.available < 1} onClick={() => setIssue(b)}>Issue</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {tab === 'loans' && loans && (
        <div className="card">
          <div className="tbl-scroll">
            <table className="tbl">
              <thead><tr><th>Book</th><th>Borrower</th><th>Issued</th><th>Due</th><th></th></tr></thead>
              <tbody>
                {loans.loans.map((l: any) => (
                  <tr key={l.id}>
                    <td><b>{l.book}</b></td>
                    <td>{l.borrower}</td>
                    <td>{l.issued_on}</td>
                    <td>{l.overdue ? <span className="pill s-overdue">overdue</span> : l.due_on}</td>
                    <td style={{ textAlign: 'right' }}><button className="btn btn-sm btn-out" disabled={!caps.return} onClick={() => ret(l.id)}>Return</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {issue && (
        <Modal title={`Issue: ${issue.title}`} onClose={() => setIssue(null)}
          footer={<><button className="btn btn-out" onClick={() => setIssue(null)}>Cancel</button>
            <button className="btn btn-brass" onClick={doIssue} disabled={!borrower}>Issue book</button></>}>
          <div className="form-row"><label>Borrower (roll no / name)</label>
            <input className="inp" value={borrower} onChange={e => setBorrower(e.target.value)} /></div>
          <p className="hint">Due date is set to 14 days from today.</p>
        </Modal>
      )}
      {adding && <Modal title="Add book" onClose={() => setAdding(false)}>
        <form onSubmit={addBook}>
          {error && <p role="alert">{error}</p>}
          <div className="form-row"><label>Title *</label><input className="inp" required maxLength={200} value={bookForm.title} onChange={e => setBookForm({ ...bookForm, title: e.target.value })} /></div>
          <div className="form-row"><label>Author *</label><input className="inp" required maxLength={200} value={bookForm.author} onChange={e => setBookForm({ ...bookForm, author: e.target.value })} /></div>
          <div className="form-row"><label>Category</label><input className="inp" maxLength={100} value={bookForm.category} onChange={e => setBookForm({ ...bookForm, category: e.target.value })} /></div>
          <div className="form-row"><label>ISBN</label><input className="inp" maxLength={30} value={bookForm.isbn} onChange={e => setBookForm({ ...bookForm, isbn: e.target.value })} /></div>
          <div className="form-row"><label>Number of copies *</label><input className="inp" type="number" required min="1" max="10000" step="1" value={bookForm.copies_total} onChange={e => setBookForm({ ...bookForm, copies_total: e.target.value })} /></div>
          <button className="btn btn-crimson" disabled={saving}>{saving ? 'Saving…' : 'Add book'}</button>
        </form>
      </Modal>}
      {decision && <DecisionToast decision={decision} onClose={() => setDecision(null)} />}
    </div>
  )
}
