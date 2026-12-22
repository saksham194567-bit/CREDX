import { useState } from 'react';
import { identityApi } from './cloudIdentity';

type Customer = { id: number; name: string; phone: string; outstanding_paise: number };
const money = (p: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(p / 100);

export default function ShopCustomers({ shopId, customers, reload, open, repay, notify }: {
  shopId: number; customers: Customer[]; reload: () => Promise<void>;
  open: (c: Customer) => void; repay: (c: Customer) => void; notify: (s: string) => void;
}) {
  const [search, setSearch] = useState('');
  const [editing, setEditing] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const rows = customers.filter(c => c.name.toLowerCase().includes(search.toLowerCase()) ||
    c.phone.replace(/\D/g, '').includes(search.replace(/\D/g, '')) && /\d/.test(search));
  function edit(c: Customer) { setEditing(c.id); setName(c.name); setPhone(c.phone); setError(''); }
  function reset() { setEditing(null); setName(''); setPhone(''); setError(''); }
  async function save(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setError('');
    try {
      const path = `/api/shops/${shopId}/credit-customers` + (editing ? `/${editing}` : '');
      await identityApi(path, { method: editing ? 'PATCH' : 'POST', body: JSON.stringify({ name, phone }) });
      await reload(); notify(editing ? 'Customer updated' : 'Customer added'); reset();
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  }
  async function share(c: Customer) {
    const text = `${c.name}: outstanding balance ${money(c.outstanding_paise)}.`;
    try {
      if (navigator.share) await navigator.share({ title: 'Customer balance', text });
      else if (navigator.clipboard) { await navigator.clipboard.writeText(text); notify('Balance copied'); }
      else setError('Sharing is unavailable in this browser.');
    } catch (e: any) { if (e.name !== 'AbortError') setError(e.message); }
  }
  return <section className="panel settings-card">
    <h2>Shop customers</h2>
    {error && <p className="error-banner">{error}</p>}
    <label>Search by name or phone<input value={search} onChange={e => setSearch(e.target.value)} placeholder="Search customers"/></label>
    {!rows.length && <p>No matching customers.</p>}
    {rows.map(c => <article className="shop-bill" key={c.id}>
      <b>{c.name} · {money(c.outstanding_paise)}</b><span>{c.phone}</span>
      <div className="shop-actions">
        <button className="btn secondary" onClick={() => edit(c)}>Edit</button>
        <button className="btn secondary" onClick={() => open(c)}>View ledger and bills</button>
        {c.outstanding_paise > 0 && <button className="btn primary" onClick={() => repay(c)}>Record repayment</button>}
        <button className="btn secondary" onClick={() => void share(c)}>Share balance</button>
      </div>
    </article>)}
    <form className="shop-form" onSubmit={save}>
      <h3>{editing ? 'Edit customer' : 'Add customer'}</h3>
      <label>Name<input required maxLength={120} value={name} onChange={e => setName(e.target.value)}/></label>
      <label>Mobile with country code<input required maxLength={20} placeholder="+919876543210" value={phone} onChange={e => setPhone(e.target.value)}/></label>
      <button className="btn primary" disabled={busy}>{editing ? 'Save customer' : 'Add customer'}</button>
      {editing && <button type="button" className="btn secondary" onClick={reset}>Cancel edit</button>}
    </form>
  </section>;
}
