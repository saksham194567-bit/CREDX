import { useEffect, useMemo, useState } from 'react';
import { identityUrl } from './cloudIdentity';

type Variety = { id: number; label: string; unit: string; price_paise: number };
type Product = { id: number; name: string; description?: string; image_url?: string; category_id?: number; varieties: Variety[] };
type ShopData = { shop: { name: string; address?: string; logo_url?: string; tax_bps?: number; discount_bps?: number }; categories: { id: number; name: string }[]; products: Product[] };
const api = (path: string, options?: RequestInit) => fetch(identityUrl(path), { ...options, headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) } });
const inr = (paise: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(paise / 100);

export default function PublicShop({ token }: { token: string }) {
  const [data, setData] = useState<ShopData | null>(null);
  const [error, setError] = useState('');
  const [cart, setCart] = useState<Record<number, number>>({});
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState<number | 'all'>('all');
  const [customerName, setCustomerName] = useState('');
  const [customerPhone, setCustomerPhone] = useState('');
  const [busy, setBusy] = useState(false);
  const [bill, setBill] = useState<any>(null);
  const [modificationBillId, setModificationBillId] = useState<string | null>(null);
  const [payment, setPayment] = useState<any>(null);
  const [method, setMethod] = useState('UPI');
  const [cashReceived, setCashReceived] = useState('');
  const [paymentReference, setPaymentReference] = useState('');
  const [creditName, setCreditName] = useState('');
  const [creditPhone, setCreditPhone] = useState('');
  const [creditConsent, setCreditConsent] = useState(false);
  const [submissionKey, setSubmissionKey] = useState<string|null>(null);
  const [paymentKey, setPaymentKey] = useState<string|null>(null);

  useEffect(() => { api(`/api/public/shops/${encodeURIComponent(token)}`).then(async r => { const d = await r.json(); if (!r.ok) throw new Error(d.detail || 'Shop page is unavailable.'); setData(d); }).catch(e => setError(e.message)); }, [token]);
  useEffect(() => {
    if (!bill?.bill_id || bill.status === 'REJECTED') return;
    const timer = window.setInterval(() => api(`/api/public/bills/${encodeURIComponent(bill.bill_id)}`).then(r => r.ok ? r.json() : null).then(d => { if (d) { setBill(d); if (d.payment) setPayment(d.payment); } }).catch(() => undefined), 5000);
    return () => window.clearInterval(timer);
  }, [bill?.bill_id, bill?.status]);

  const varieties = useMemo(() => data?.products.flatMap(p => p.varieties.map(v => ({ ...v, product: p }))) || [], [data]);
  const visible = useMemo(() => data?.products.filter(p => (category === 'all' || p.category_id === category) && `${p.name} ${p.description || ''}`.toLowerCase().includes(search.toLowerCase())) || [], [data, category, search]);
  const total = varieties.reduce((sum, v) => sum + (cart[v.id] || 0) * v.price_paise, 0);
  const discount = Math.min(Math.max(0, total - 1), Math.round(total * (data?.shop.discount_bps || 0) / 10000));
  const tax = Math.round((total - discount) * (data?.shop.tax_bps || 0) / 10000);
  const estimatedTotal = total - discount + tax;
  function add(id: number, amount: number) { setCart(c => ({ ...c, [id]: Math.max(0, Math.min(10000, (c[id] || 0) + amount)) })); }
  async function submit() {
    const items = varieties.filter(v => cart[v.id] > 0).map(v => ({ product_id: v.product.id, variety_id: v.id, quantity: cart[v.id] }));
    if (!items.length) return;
    setBusy(true); setError('');
    try {
      const requestKey = submissionKey || crypto.randomUUID();
      if (!submissionKey) setSubmissionKey(requestKey);
      const path = modificationBillId ? `/api/public/bills/${encodeURIComponent(modificationBillId)}/modification` : `/api/public/shops/${encodeURIComponent(token)}/bills`;
      const r = await api(path, { method: 'POST', body: JSON.stringify({ items, customer_name: customerName, customer_phone: customerPhone, idempotency_key: requestKey }) });
      const d = await r.json(); if (!r.ok) throw new Error(d.detail || 'Could not submit the bill.'); setBill(d);
      setModificationBillId(null); setSubmissionKey(null);
    } catch (e: any) { setError(e.message); } finally { setBusy(false); }
  }
  async function submitPayment() {
    if (!bill?.bill_id) return;
    setBusy(true); setError('');
    try {
      const requestKey = paymentKey || crypto.randomUUID();
      if (!paymentKey) setPaymentKey(requestKey);
      const payload: any = { method, idempotency_key: requestKey, reference: paymentReference };
      if (method === 'CASH') payload.cash_received_paise = Math.round(Number(cashReceived) * 100);
      if (method === 'UDHAR') Object.assign(payload, { customer_name: creditName, customer_phone: creditPhone, consent: creditConsent });
      const r = await api(`/api/public/bills/${encodeURIComponent(bill.bill_id)}/payments`, { method: 'POST', body: JSON.stringify(payload) });
      const d = await r.json(); if (!r.ok) throw new Error(d.detail || 'Could not record the payment choice.'); setPayment(d); setPaymentKey(null);
    } catch (e: any) { setError(e.message); } finally { setBusy(false); }
  }
  async function cancelBill() {
    if (!bill?.bill_id || !window.confirm('Cancel this bill request?')) return;
    try { const r=await api(`/api/public/bills/${encodeURIComponent(bill.bill_id)}/cancel`,{method:'POST'});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Could not cancel this bill.');setBill(d); } catch(e:any) { setError(e.message); }
  }
  if (error && !data) return <main className="public-shop"><section className="public-card"><h1>Shop unavailable</h1><p>{error}</p></section></main>;
  if (!data) return <main className="public-shop"><section className="public-card">Loading shop…</section></main>;
  if (bill) return <main className="public-shop"><section className="public-card"><p className="public-kicker">{data.shop.name}</p><h1>{bill.status === 'APPROVED' ? (payment ? 'Payment update' : 'Bill approved') : bill.status === 'REJECTED' ? 'Bill not approved' : bill.status === 'CANCELLED' ? 'Bill cancelled' : bill.status === 'MODIFICATION_REQUESTED' ? 'Changes requested' : 'Waiting for shop approval'}</h1><p>Bill reference: {bill.bill_id.slice(0, 12)}</p><div className="public-bill">{bill.items.map((i: any, n: number) => <div key={n}><span>{i.product_name} · {i.variety_label} × {i.quantity}</span><b>{inr(i.line_total_paise)}</b></div>)}<div><span>Subtotal</span><b>{inr(bill.subtotal_paise)}</b></div>{bill.discount_paise>0&&<div><span>Discount</span><b>−{inr(bill.discount_paise)}</b></div>}{bill.tax_paise>0&&<div><span>Tax</span><b>{inr(bill.tax_paise)}</b></div>}<div className="public-total"><span>Total</span><b>{inr(bill.total_paise)}</b></div></div>{bill.decision_note && <p className="public-note">{bill.decision_note}</p>}{bill.status === 'APPROVED'&&(!payment||payment.status==='PARTIALLY_PAID')&&<section className="payment-choice"><h2>{bill.remaining_paise<bill.total_paise?'Remaining due':'Choose payment'} · {inr(bill.remaining_paise)}</h2><div className="public-categories">{['UPI','CASH','UDHAR'].map(m=><button key={m} className={method===m?'selected':''} onClick={()=>setMethod(m)}>{m==='UDHAR'?'Udhar / credit':m}</button>)}</div>{method==='UPI'&&<label>Payment reference (optional)<input maxLength={120} value={paymentReference} onChange={e=>setPaymentReference(e.target.value)}/></label>}{method==='CASH'&&<label>Cash received (₹)<input type="number" min="0" step="0.01" value={cashReceived} onChange={e=>setCashReceived(e.target.value)}/></label>}{method==='UDHAR'&&<><label>Customer name<input value={creditName} onChange={e=>setCreditName(e.target.value)} maxLength={120}/></label><label>Mobile number<input value={creditPhone} onChange={e=>setCreditPhone(e.target.value)} maxLength={16}/></label><label className="credit-consent"><input type="checkbox" checked={creditConsent} onChange={e=>setCreditConsent(e.target.checked)}/> I consent to this shop recording this bill in my credit ledger.</label></>}{error&&<p className="public-error">{error}</p>}<button className="public-button" disabled={busy||(method==='UDHAR'&&!creditConsent)} onClick={submitPayment}>{busy?'Submitting…':method==='UDHAR'?'Confirm udhar':`Continue with ${method}`}</button></section>}{payment&&<div className="payment-result"><h2>{payment.status==='PENDING_VERIFICATION'?'UPI payment needs shop verification':payment.status==='PENDING_OWNER_CONFIRMATION'?'Cash awaiting shop confirmation':payment.status==='CREDITED'?'Udhar recorded':payment.status==='PAID'?'Payment verified':payment.status==='PARTIALLY_PAID'?'Partial cash recorded':payment.status}</h2>{payment.decision_note&&<p className="public-note">{payment.decision_note}</p>}{payment.method==='UPI'&&<div className="upi-instructions"><p>Pay exactly {inr(payment.amount_paise)} to {payment.upi_id||'the shop UPI ID shown by the shopkeeper'}. Your payment is not marked paid until the shop verifies it.</p>{payment.upi_url&&<a className="public-button" href={payment.upi_url}>Open UPI app</a>}<img alt="UPI payment QR" src={identityUrl(`/api/public/bills/${encodeURIComponent(bill.bill_id)}/upi-qr.svg`)}/></div>}{payment.method==='CASH'&&<p>Bill {inr(payment.amount_paise)} · Cash received {inr(payment.received_paise||0)} · Change {inr(payment.change_paise||0)}. {bill.remaining_paise>0?`Remaining balance: ${inr(bill.remaining_paise)}.`:'The shop must confirm receipt.'}</p>}{payment.method==='UDHAR'&&<p>This bill was added to the shop's credit ledger. Contact the shop for your balance and repayment records.</p>}</div>}{['PENDING_OWNER_APPROVAL','MODIFICATION_REQUESTED'].includes(bill.status)&&<button className="public-button secondary" onClick={cancelBill}>Cancel bill request</button>}{bill.status === 'MODIFICATION_REQUESTED' && <button className="public-button" onClick={()=>{setModificationBillId(bill.bill_id);setBill(null);}}>Edit and resubmit bill</button>}{['REJECTED','CANCELLED'].includes(bill.status) && <button className="public-button secondary" onClick={() => { setBill(null); setCart({}); }}>Back to shop</button>}</section></main>;
  return <main className="public-shop"><section className="public-wrap"><div className="public-brand"><img src="/credx-wordmark.png" alt="CredX"/></div><header className="public-header">{data.shop.logo_url && <img src={identityUrl(data.shop.logo_url)} alt=""/>}<div><p className="public-kicker">ORDER FROM</p><h1>{data.shop.name}</h1>{data.shop.address && <p>{data.shop.address}</p>}</div></header>{modificationBillId&&<div className="public-note">Update your selections below, then submit the revised bill for owner approval.</div>}<div className="public-tools"><input aria-label="Search products" placeholder="Search products" value={search} onChange={e => setSearch(e.target.value)}/><div className="public-categories"><button className={category === 'all' ? 'selected' : ''} onClick={() => setCategory('all')}>All</button>{data.categories.map(c => <button key={c.id} className={category === c.id ? 'selected' : ''} onClick={() => setCategory(c.id)}>{c.name}</button>)}</div></div><div className="public-products">{visible.map(p => <article className="public-product" key={p.id}>{p.image_url&&<img className="public-product-image" src={identityUrl(p.image_url)} alt=""/>}<h2>{p.name}</h2>{p.description && <p>{p.description}</p>}{p.varieties.map(v => <div className="public-variety" key={v.id}><div><strong>{v.label}</strong><span>{inr(v.price_paise)} / {v.unit}</span></div><div className="public-stepper"><button aria-label={`Remove one ${v.label}`} onClick={() => add(v.id, -1)}>−</button><b>{cart[v.id] || 0}</b><button aria-label={`Add one ${v.label}`} onClick={() => add(v.id, 1)}>+</button></div></div>)}</article>)}</div>{visible.length===0&&<section className="public-empty"><h2>No products available</h2><p>This shop has not added any available items yet.</p></section>}{error && <p className="public-error">{error}</p>}{total > 0 && <section className="public-checkout"><div className="public-bill"><h2>Bill preview</h2>{varieties.filter(v=>cart[v.id]>0).map(v=><div key={v.id}><span>{v.product.name} · {v.label} × {cart[v.id]} · {inr(v.price_paise)} / {v.unit}</span><b>{inr(v.price_paise*cart[v.id])}</b></div>)}<div><span>Subtotal</span><b>{inr(total)}</b></div>{discount>0&&<div><span>Discount</span><b>−{inr(discount)}</b></div>}{tax>0&&<div><span>Tax</span><b>{inr(tax)}</b></div>}<div className="public-total"><span>Estimated total</span><b>{inr(estimatedTotal)}</b></div></div><details><summary>Add contact details (optional)</summary><input placeholder="Your name" value={customerName} onChange={e => setCustomerName(e.target.value)} maxLength={120}/><input placeholder="Mobile number" value={customerPhone} onChange={e => setCustomerPhone(e.target.value)} maxLength={16}/></details><button className="public-button" disabled={busy} onClick={submit}>{busy ? 'Submitting…' : modificationBillId ? 'Resubmit bill for approval' : 'Submit bill for approval'}</button><small>The shop will review this bill before payment.</small></section>}</section></main>;
}
