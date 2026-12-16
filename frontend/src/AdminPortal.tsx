import { useEffect, useState } from 'react';
import { ArrowUpRight, LockKeyhole, LogOut, ShieldCheck } from 'lucide-react';
import AdminUsersPage from './AdminUsersPage';
import { cloudIdentityEnabled, identityApi } from './cloudIdentity';

export default function AdminPortal() {
  const [admin, setAdmin] = useState<any>(null);
  const [checking, setChecking] = useState(true);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [users, setUsers] = useState<any[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [showPassword, setShowPassword] = useState(false);

  async function loadUsers() { setUsers(await identityApi('/api/admin/users')); }
  useEffect(() => {
    if (!cloudIdentityEnabled) { setChecking(false); return; }
    identityApi('/api/identity/status').then((account: any) => {
      if (account.authenticated && account.role === 'admin') setAdmin(account);
    }).catch(() => undefined).finally(() => setChecking(false));
  }, []);
  useEffect(() => {
    if (!admin) return;
    const update = () => {
      if (document.visibilityState === 'visible') {
        void identityApi('/api/identity/heartbeat', { method: 'POST' }).catch(() => undefined);
        void loadUsers().catch((e: any) => setError(e.message));
      }
    };
    update();
    const timer = window.setInterval(update, 60000);
    return () => window.clearInterval(timer);
  }, [admin]);
  async function signIn(e: React.FormEvent) {
    e.preventDefault(); setError('');
    try {
      const account = await identityApi('/api/identity/login', { method: 'POST', body: JSON.stringify({ username, password }) });
      if (account.role !== 'admin') {
        await identityApi('/api/identity/logout', { method: 'POST' });
        throw new Error('This account is not an administrator.');
      }
      setAdmin(account); setPassword('');
    } catch (e: any) { setError(e.message); }
  }
  async function signOut() {
    try { await identityApi('/api/identity/logout', { method: 'POST' }); } catch { /* clear the local view either way */ }
    setAdmin(null); setUsers([]);
  }

  if (checking) return <div className="loading-screen"><div className="brand-mark">C</div><span>Checking admin access…</span></div>;
  if (!cloudIdentityEnabled) return <div className="login-page"><div className="login-card"><div className="brand-mark">C</div><p className="eyebrow">PRIVATE ADMIN PORTAL</p><h1>Admin service not connected</h1><p className="muted">Set VITE_API_URL for this frontend deployment and connect the CREDX backend.</p></div></div>;
  if (!admin) return <div className="login-page"><div className="login-card"><div className="brand-mark">C</div><p className="eyebrow">PRIVATE ADMIN PORTAL</p><h1>Admin sign in</h1><p className="muted">Only the configured CREDX admin account can open this dashboard.</p><form onSubmit={signIn}><label>Admin username<input value={username} onChange={e => setUsername(e.target.value)} autoComplete="username" required /></label><label>Admin password<span className="password-field"><input type={showPassword ? 'text' : 'password'} value={password} onChange={e => setPassword(e.target.value)} autoComplete="current-password" required /><button type="button" className="password-toggle" onClick={() => setShowPassword(v => !v)} aria-label={showPassword ? 'Hide password' : 'Show password'}>{showPassword ? 'Hide' : 'Show'}</button></span></label>{error && <div className="error-box">{error}</div>}<button className="btn primary full">Open admin dashboard <ArrowUpRight size={16}/></button></form><div className="safe-note"><LockKeyhole size={16}/> Protected by admin role checks and an HttpOnly session cookie.</div></div></div>;

  return <div className="admin-portal"><header className="admin-portal-bar"><a className="brand" href="/"><span className="brand-mark">C</span><span><strong>CREDX ADMIN</strong><small>Private account dashboard</small></span></a><div><span className="admin-name"><ShieldCheck size={16}/> {admin.display_name}</span><button className="btn secondary" onClick={signOut}><LogOut size={15}/> Sign out</button></div></header><main className="admin-portal-content"><AdminUsersPage users={users} refresh={loadUsers} notify={setNotice}/>{notice && <div className="toast"><ShieldCheck size={16}/>{notice}<button onClick={() => setNotice('')}>×</button></div>}</main></div>;
}
