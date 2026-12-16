import { useState } from 'react';
import { ShieldCheck, Users } from 'lucide-react';
import { identityApi } from './cloudIdentity';

function Metric({ title, value, note }: { title: string; value: number; note: string }) {
  return <section className="panel admin-metric"><span>{title}</span><strong>{value}</strong><small>{note}</small></section>;
}

export default function AdminUsersPage({ users, refresh, notify }: any) {
  const [busy, setBusy] = useState<number | null>(null);
  const active = users.filter((user: any) => user.presence === 'active' && user.is_active).length;
  async function toggle(user: any) {
    setBusy(user.id);
    try {
      await identityApi(`/api/admin/users/${user.id}`, { method: 'PATCH', body: JSON.stringify({ is_active: !user.is_active }) });
      await refresh();
      notify(user.is_active ? 'Account disabled' : 'Account enabled');
    } catch (error: any) { notify(error.message); }
    finally { setBusy(null); }
  }
  return <>
    <div className="page-heading"><div><p className="eyebrow">ACCOUNT OVERSIGHT</p><h1>Admin users</h1><p className="muted">Names and recent account activity. Shop records are not shared here.</p></div></div>
    <div className="admin-metrics"><Metric title="Registered users" value={users.length} note="Cloud accounts"/><Metric title="Active now" value={active} note="Seen within the last 5 minutes"/><Metric title="Disabled accounts" value={users.filter((user: any) => !user.is_active).length} note="Sign-in is blocked"/></div>
    <section className="panel admin-users"><div className="panel-head"><div><h2>User accounts</h2><p>Active means the app contacted the server within 5 minutes.</p></div><button className="btn secondary" onClick={() => void refresh()}>Refresh</button></div>
      <div className="table-wrap"><table><thead><tr><th>Name</th><th>Username</th><th>Role</th><th>Recent activity</th><th>Account</th><th>Access</th></tr></thead><tbody>{users.map((user: any) => <tr key={user.id}><td><strong>{user.display_name}</strong></td><td>{user.username}</td><td>{user.role}</td><td><span className={`presence ${user.presence}`}>{user.presence === 'active' ? 'Active' : 'Inactive'}</span><small className="admin-last-seen">{user.last_seen_at ? new Date(user.last_seen_at).toLocaleString() : 'Never'}</small></td><td>{user.is_active ? 'Enabled' : 'Disabled'}</td><td><button className="btn secondary" disabled={busy === user.id || user.role === 'admin'} onClick={() => void toggle(user)}>{user.role === 'admin' ? 'Admin' : user.is_active ? 'Disable' : 'Enable'}</button></td></tr>)}</tbody></table></div>
      {!users.length && <div className="empty"><div><Users size={19}/></div><strong>No accounts yet</strong><span>Registered accounts will appear here.</span></div>}
    </section>
    <div className="info-note"><ShieldCheck size={17}/><span>Only account name, username, role, enabled status, and last-seen time are stored in the account service. Customer and transaction data stays on each phone.</span></div>
  </>;
}
