import { useEffect, useState } from 'react';
import { identityApi } from './cloudIdentity';

const money = (p: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(p / 100);
type Shop = { id: number; tax_bps: number; discount_bps: number; logo_url?: string | null };

export function BillingSettings({ shop, onSaved, notify }: { shop: Shop; onSaved: (shop: Shop) => void; notify: (s: string) => void }) {
  const [tax, setTax] = useState(String((shop.tax_bps || 0) / 100));
  const [discount, setDiscount] = useState(String((shop.discount_bps || 0) / 100));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function save(values: object, message: string) {
    setError(''); setBusy(true);
    try {
      const updated = await identityApi(`/api/shops/${shop.id}`, { method: 'PATCH', body: JSON.stringify(values) });
      onSaved(updated); notify(message);
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  }
  function submit(e: React.FormEvent) {
    e.preventDefault();
    const taxBps = Math.round(Number(tax) * 100), discountBps = Math.round(Number(discount) * 100);
    if (!Number.isSafeInteger(taxBps) || taxBps < 0 || taxBps > 10000 ||
        !Number.isSafeInteger(discountBps) || discountBps < 0 || discountBps > 9999) {
      setError('Tax must be from 0 to 100% and discount from 0 to 99.99%.'); return;
    }
    void save({ tax_bps: taxBps, discount_bps: discountBps }, 'Billing settings saved');
  }
  return <section className="panel settings-card">
    <h2>Billing adjustments</h2>
    <p>These percentages apply to new and revised bills. The discount is applied before tax.</p>
    {error && <p className="error-banner">{error}</p>}
    <form className="shop-form" onSubmit={submit}>
      <label>Tax (%)<input type="number" min="0" max="100" step="0.01" required value={tax} onChange={e => setTax(e.target.value)}/></label>
      <label>Shop discount (%)<input type="number" min="0" max="99.99" step="0.01" required value={discount} onChange={e => setDiscount(e.target.value)}/></label>
      <button className="btn secondary" disabled={busy}>Save billing settings</button>
    </form>
    {shop.logo_url && <button className="text-btn" disabled={busy} onClick={() => {
      if (window.confirm('Remove the shop logo?')) void save({ remove_logo: true }, 'Shop logo removed');
    }}>Remove logo</button>}
  </section>;
}

type Breakdown = {
  bills: number; subtotal_paise: number; discount_paise: number; tax_paise: number; total_paise: number;
  months: { month: string; bills: number; total_paise: number }[];
  categories: { name: string; quantity: number; gross_paise: number }[];
};
const today = () => new Date(Date.now() + 330 * 60 * 1000).toISOString().slice(0, 10);

export function DashboardDetails({ analytics, bills }: { analytics: any; bills: any[] }) {
  if (!analytics) return null;
  const recent = [...bills].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()).slice(0, 10);
  return <section className="panel settings-card">
    <h2>Today's payment breakdown</h2>
    <div className="shop-row"><b>Verified UPI</b><span>{money(analytics.verified_upi_paise)}</span></div>
    <div className="shop-row"><b>Pending UPI</b><span>{money(analytics.pending_upi_paise)}</span></div>
    <div className="shop-row"><b>Cash received</b><span>{money(analytics.cash_received_paise)}</span></div>
    <div className="shop-row"><b>Cash change returned</b><span>{money(analytics.cash_change_paise)}</span></div>
    <div className="shop-row"><b>Net cash collected</b><span>{money(analytics.net_cash_paise)}</span></div>
    <div className="shop-row"><b>New udhar</b><span>{money(analytics.udhar_generated_paise)}</span></div>
    <div className="shop-row"><b>Credit repayments</b><span>{money(analytics.credit_repayments_paise)}</span></div>
    <div className="shop-row"><b>Outstanding credit</b><span>{money(analytics.outstanding_credit_paise)}</span></div>
    <h3>Recent bills</h3>
    {!recent.length && <p>No bills yet.</p>}
    {recent.map(b => <div className="shop-row" key={b.id}>
      <b>{b.bill_id.slice(0, 10)} · {money(b.total_paise)}</b>
      <span>{b.status} · {new Date(b.created_at).toLocaleString('en-IN')}</span>
    </div>)}
  </section>;
}

export function SalesBreakdown({ shopId }: { shopId: number }) {
  const [start, setStart] = useState(today().slice(0, 8) + '01');
  const [end, setEnd] = useState(today());
  const [range, setRange] = useState({ start, end });
  const [data, setData] = useState<Breakdown | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    let active = true;
    setLoading(true); setError('');
    identityApi(`/api/shops/${shopId}/analytics/breakdown?start=${range.start}&end=${range.end}`)
      .then(result => { if (active) setData(result); })
      .catch(e => { if (active) { setError(e.message); setData(null); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [shopId, range]);
  return <section className="panel settings-card">
    <h2>Sales breakdown</h2>
    <form className="shop-form" onSubmit={e => { e.preventDefault(); setRange({ start, end }); }}>
      <label>From<input type="date" required value={start} onChange={e => setStart(e.target.value)}/></label>
      <label>To<input type="date" required value={end} onChange={e => setEnd(e.target.value)}/></label>
      <button className="btn secondary" disabled={loading}>Show report</button>
    </form>
    {error && <p className="error-banner">{error}</p>}
    {loading && <p>Loading report…</p>}
    {!loading && data && <>
      <p>{data.bills} approved bills · Total {money(data.total_paise)}</p>
      <p>Subtotal {money(data.subtotal_paise)} · Discount {money(data.discount_paise)} · Tax {money(data.tax_paise)}</p>
      <h3>By month</h3>
      {data.months.length ? data.months.map(m => <div className="shop-row" key={m.month}><b>{m.month}</b><span>{m.bills} bills · {money(m.total_paise)}</span></div>) : <p>No approved bills in this range.</p>}
      <h3>By category</h3>
      <small>Item totals before bill discounts and tax.</small>
      {data.categories.map(c => <div className="shop-row" key={c.name}><b>{c.name}</b><span>{c.quantity} items · {money(c.gross_paise)}</span></div>)}
    </>}
  </section>;
}
