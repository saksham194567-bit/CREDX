import { useEffect, useRef, useState } from 'react';
import { ClipboardList, X } from 'lucide-react';
import { identityApi } from './cloudIdentity';

type Approval = {
  id: number; shop_id: number; shop_name: string; bill_id: string; revision: number;
  customer_name?: string | null; total_paise: number; created_at: string;
};
const keyOf = (bill: Approval) => `${bill.id}:${bill.revision}`;
const money = (paise: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(paise / 100);

export default function BillApprovalNotice({ onReview }: { onReview: (shopId: number, billId: number) => void }) {
  const seen = useRef(new Set<string>());
  const [queue, setQueue] = useState<Approval[]>([]);
  useEffect(() => {
    let active = true, loading = false;
    async function refresh() {
      if (loading || document.visibilityState === 'hidden') return;
      loading = true;
      try {
        const pending: Approval[] = await identityApi('/api/shops/pending-approvals');
        if (!active) return;
        const current = new Set(pending.map(keyOf));
        const fresh = pending.filter(bill => !seen.current.has(keyOf(bill)));
        fresh.forEach(bill => seen.current.add(keyOf(bill)));
        setQueue(previous => [...previous.filter(bill => current.has(keyOf(bill))), ...fresh]);
      } catch {
        // The workspace will show account or connection errors when opened.
      } finally { loading = false; }
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15000);
    const onVisible = () => { if (document.visibilityState === 'visible') void refresh(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => { active = false; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible); };
  }, []);
  const bill = queue[0];
  if (!bill) return null;
  const dismiss = () => setQueue(previous => previous.slice(1));
  return <aside className="approval-notice" role="status" aria-live="polite">
    <div className="approval-notice-head">
      <img src="/credx-wordmark.png" alt="CredX"/>
      <span className="approval-notice-icon"><ClipboardList size={21}/></span>
      <div><span className="approval-notice-label">BILL APPROVAL</span><h2>New bill to review</h2></div>
      <button className="approval-close" onClick={dismiss} aria-label="Dismiss bill notification"><X size={17}/></button>
    </div>
    <p>{bill.shop_name}{bill.customer_name ? ` · ${bill.customer_name}` : ''}</p>
    <div className="approval-notice-total"><span>Bill {bill.bill_id.slice(0, 10)}</span><strong>{money(bill.total_paise)}</strong></div>
    <div className="approval-notice-actions">
      <button className="btn primary" onClick={() => { onReview(bill.shop_id, bill.id); dismiss(); }}>Review bill</button>
      <button className="btn secondary" onClick={dismiss}>Later</button>
    </div>
    {queue.length > 1 && <small>{queue.length - 1} more waiting</small>}
  </aside>;
}
