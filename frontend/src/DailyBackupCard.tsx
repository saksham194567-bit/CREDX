import { useEffect, useState } from 'react';
import { Clock3, RotateCcw } from 'lucide-react';
import { localApi } from './localStore';

const dateLabel = (date: string) => new Date(`${date.slice(0, 10)}T00:00:00`).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });

export default function DailyBackupCard({ notify }: { notify: (message: string) => void }) {
  const [backups, setBackups] = useState<Array<{ date: string; saved_at: string; customer_count: number; transaction_count: number }>>([]);

  async function loadBackups() {
    try { setBackups(await localApi('/api/backup/daily')); }
    catch (error: any) { notify(error.message || 'Could not load phone backups'); }
  }

  useEffect(() => { loadBackups(); }, []);

  async function restoreLatest() {
    const latest = backups[0];
    if (!latest || !window.confirm(`Restore the phone snapshot from ${dateLabel(latest.date)}? It will replace the current customer and transaction records.`)) return;
    try {
      await localApi('/api/backup/daily/restore', { method: 'POST', body: JSON.stringify({ date: latest.date }) });
      notify('Phone snapshot restored');
      window.location.reload();
    } catch (error: any) { notify(error.message || 'Could not restore phone backup'); }
  }

  return <section className="panel settings-card">
    <div className="settings-icon"><Clock3 size={19}/></div>
    <h2>Automatic phone backup</h2>
    <p>A snapshot is saved when you open the app and after records change. The latest 14 days are kept on this phone.</p>
    <div className="settings-value"><span>Latest snapshot</span><b>{backups[0] ? `${dateLabel(backups[0].date)} · ${backups[0].customer_count} customers · ${backups[0].transaction_count} entries` : 'Not saved yet'}</b></div>
    <button className="btn secondary" disabled={!backups.length} onClick={restoreLatest}><RotateCcw size={16}/> Restore latest snapshot</button>
  </section>;
}
