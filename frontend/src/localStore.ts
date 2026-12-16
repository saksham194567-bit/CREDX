type Row = Record<string, any>;
const DB_NAME = 'santosh-khata-local';
const DB_VERSION = 2;
const SESSION_KEY = 'santosh_phone_session_expires_at';
const SESSION_IDLE_MS = 20 * 60 * 1000;
let sessionTimer: number | undefined;
const stores = ['customers', 'transactions', 'reminders', 'notifications', 'settings'] as const;
const dailyBackups = 'daily_backups' as const;
type StoreName = typeof stores[number] | typeof dailyBackups;

let dbPromise: Promise<IDBDatabase> | null = null;
function openDb(): Promise<IDBDatabase> {
  if (dbPromise) return dbPromise;
  if (navigator.storage?.persist) void navigator.storage.persist().catch(() => false);
  dbPromise = new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains('customers')) db.createObjectStore('customers', { keyPath: 'id', autoIncrement: true });
      if (!db.objectStoreNames.contains('transactions')) db.createObjectStore('transactions', { keyPath: 'id', autoIncrement: true });
      if (!db.objectStoreNames.contains('reminders')) db.createObjectStore('reminders', { keyPath: 'id', autoIncrement: true });
      if (!db.objectStoreNames.contains('notifications')) db.createObjectStore('notifications', { keyPath: 'id', autoIncrement: true });
      if (!db.objectStoreNames.contains('settings')) db.createObjectStore('settings', { keyPath: 'key' });
      if (!db.objectStoreNames.contains(dailyBackups)) db.createObjectStore(dailyBackups, { keyPath: 'date' });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error('Could not open phone storage.'));
  });
  return dbPromise;
}
function requestResult<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error('Phone storage request failed.'));
  });
}
function transactionDone(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onabort = tx.onerror = () => reject(tx.error || new Error('Could not save changes on this phone.'));
  });
}
async function all<T extends Row = Row>(store: StoreName): Promise<T[]> {
  const db = await openDb(); const tx = db.transaction(store, 'readonly');
  const rows = await requestResult(tx.objectStore(store).getAll()) as T[]; await transactionDone(tx); return rows;
}
async function get<T extends Row = Row>(store: StoreName, key: IDBValidKey): Promise<T | undefined> {
  const db = await openDb(); const tx = db.transaction(store, 'readonly');
  const row = await requestResult(tx.objectStore(store).get(key)) as T | undefined; await transactionDone(tx); return row;
}
async function add<T extends Row = Row>(store: Exclude<StoreName, 'settings'>, row: T): Promise<number> {
  const db = await openDb(); const tx = db.transaction(store, 'readwrite');
  const id = await requestResult(tx.objectStore(store).add(row)); await transactionDone(tx); return Number(id);
}
async function put<T extends Row = Row>(store: StoreName, row: T): Promise<void> {
  const db = await openDb(); const tx = db.transaction(store, 'readwrite');
  await requestResult(tx.objectStore(store).put(row)); await transactionDone(tx);
}
async function clearStore(store: StoreName): Promise<void> {
  const db = await openDb(); const tx = db.transaction(store, 'readwrite');
  await requestResult(tx.objectStore(store).clear()); await transactionDone(tx);
}
async function deleteRow(store: StoreName, key: IDBValidKey): Promise<void> {
  const db = await openDb(); const tx = db.transaction(store, 'readwrite');
  await requestResult(tx.objectStore(store).delete(key)); await transactionDone(tx);
}
const now = () => new Date().toISOString();
function error(message: string, status = 400): never { const e: any = new Error(message); e.status = status; throw e; }
function activeSession() {
  const expiresAt = Number(localStorage.getItem(SESSION_KEY) || 0);
  if (expiresAt <= Date.now()) { localStorage.removeItem(SESSION_KEY); if (sessionTimer) window.clearTimeout(sessionTimer); window.dispatchEvent(new Event('santosh-session-expired')); return false; }
  localStorage.setItem(SESSION_KEY, String(Date.now() + SESSION_IDLE_MS));
  if (sessionTimer) window.clearTimeout(sessionTimer);
  sessionTimer = window.setTimeout(() => { localStorage.removeItem(SESSION_KEY); window.dispatchEvent(new Event('santosh-session-expired')); }, SESSION_IDLE_MS);
  return true;
}
function parseAmount(value: unknown): number {
  const raw = String(value ?? '').trim();
  if (!/^\d{1,10}(?:\.\d{1,2})?$/.test(raw)) return error('Enter a valid positive amount with up to two decimal places.');
  const [whole, fraction = ''] = raw.split('.');
  const paise = Number(whole) * 100 + Number((fraction + '00').slice(0, 2));
  if (!Number.isSafeInteger(paise) || paise <= 0) return error('Amount must be greater than zero.');
  return paise;
}
function amount(paise: number) { return paise / 100; }
function parseBody(options: RequestInit) { return options.body ? JSON.parse(String(options.body)) : {}; }
async function passwordDigest(password: string, salt: Uint8Array) {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', salt, iterations: 180000, hash: 'SHA-256' }, key, 256);
  return Array.from(new Uint8Array(bits));
}
const sameDigest = (a: number[], b: number[]) => a.length === b.length && a.every((value, index) => value === b[index]);
function normalizePhone(value: unknown): string {
  let phone = String(value ?? '').trim().replace(/[\s()-]/g, '');
  if (phone.startsWith('00')) phone = `+${phone.slice(2)}`;
  if (!phone.startsWith('+')) phone = `+${phone}`;
  if (!/^\+[1-9]\d{9,14}$/.test(phone)) return error('Enter a valid phone number with country code, such as +919876543210.');
  return phone;
}
function cleanCustomer(input: Row) {
  const name = String(input.name ?? '').trim().replace(/\s+/g, ' ');
  if (!name || name.length > 120) return error('Enter the customer’s full name.');
  return { name, mobile_number: normalizePhone(input.mobile_number), address: String(input.address ?? '').trim(), notes: String(input.notes ?? '').trim() };
}
function validTransactions(rows: Row[]) { return rows.filter((t) => !t.is_reversed && (t.transaction_type === 'given' || t.transaction_type === 'received')); }
function totals(rows: Row[], customerId?: number) {
  let given = 0, received = 0;
  for (const t of validTransactions(rows)) {
    if (customerId !== undefined && t.customer_id !== customerId) continue;
    if (t.transaction_type === 'given') given += t.amount_paise;
    if (t.transaction_type === 'received') received += t.amount_paise;
  }
  return { given, received, balance: given - received };
}
function txOut(t: Row, customer?: Row) {
  return { id: t.id, customer_id: t.customer_id, customer_name: customer?.name || t.customer_name || '', mobile_number: t.mobile_snapshot, transaction_type: t.transaction_type, amount: amount(t.amount_paise), reason: t.reason, transaction_date: t.transaction_date, payment_method: t.payment_method || null, notes: t.notes || null, created_at: t.created_at, is_reversed: Boolean(t.is_reversed) };
}
async function customerOut(c: Row, txRows?: Row[]) {
  const rows = txRows ?? await all('transactions');
  const sums = totals(rows, c.id);
  const history = rows.filter((t) => t.customer_id === c.id).sort((a, b) => b.transaction_date.localeCompare(a.transaction_date) || b.id - a.id);
  return { ...c, total_given: amount(sums.given), total_received: amount(sums.received), balance: amount(sums.balance), last_transaction_date: history.find((t) => !t.is_reversed)?.transaction_date || null, transactions: history.map((t) => txOut(t, c)) };
}
async function makeNotification(kind: string, title: string, description: string, customerId?: number) {
  await add('notifications', { notification_type: kind, title, description, related_customer_id: customerId ?? null, is_read: false, created_at: now() });
}
function dayString(d = new Date()) {
  const local = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}
function weekBounds(endInput?: string) {
  const end = endInput ? new Date(`${endInput}T12:00:00`) : new Date();
  if (!endInput) end.setDate(end.getDate() + (6 - ((end.getDay() + 6) % 7)));
  const endDay = dayString(end); const start = new Date(`${endDay}T12:00:00`);
  start.setDate(start.getDate() - 6); return { start: dayString(start), end: endDay };
}
async function weeklyData(start: string, end: string) {
  const [txRows, customers] = await Promise.all([all('transactions'), all('customers')]);
  const eligible = validTransactions(txRows).filter((t) => t.transaction_date >= start && t.transaction_date <= end);
  let given = 0, received = 0, givenCount = 0, receivedCount = 0, highestGiven = 0, highestReceived = 0;
  for (const t of eligible) {
    if (t.transaction_type === 'given') { given += t.amount_paise; givenCount++; highestGiven = Math.max(highestGiven, t.amount_paise); }
    else { received += t.amount_paise; receivedCount++; highestReceived = Math.max(highestReceived, t.amount_paise); }
  }
  const byId = new Map(customers.map((c) => [c.id, c]));
  return { start, end, total_given: amount(given), total_received: amount(received), net_cash_movement: amount(received - given), given_count: givenCount, received_count: receivedCount, highest_given: amount(highestGiven), highest_received: amount(highestReceived), transactions: eligible.sort((a, b) => b.transaction_date.localeCompare(a.transaction_date) || b.id - a.id).map((t) => txOut(t, byId.get(t.customer_id))) };
}
async function pendingRows() {
  const [customers, txRows] = await Promise.all([all('customers'), all('transactions')]); const pending: Row[] = [];
  const today = new Date(`${dayString()}T00:00:00`);
  for (const c of customers) {
    if (c.status !== 'active') continue;
    const sums = totals(txRows, c.id); if (sums.balance <= 0) continue;
    const history = validTransactions(txRows.filter((t) => t.customer_id === c.id)).sort((a, b) => b.transaction_date.localeCompare(a.transaction_date));
    const lastGiven = history.find((t) => t.transaction_type === 'given')?.transaction_date;
    const lastReceived = history.find((t) => t.transaction_type === 'received')?.transaction_date;
    const anchor = lastReceived || lastGiven || dayString();
    const age = Math.max(0, Math.floor((today.getTime() - new Date(`${anchor}T00:00:00`).getTime()) / 86400000));
    pending.push({ customer_id: c.id, name: c.name, mobile_number: c.mobile_number, balance: amount(sums.balance), days_pending: age, age_category: age <= 7 ? '0–7 days' : age <= 30 ? '8–30 days' : age <= 60 ? '31–60 days' : 'More than 60 days', last_transaction_date: history[0]?.transaction_date || null, last_repayment_date: lastReceived || null });
  }
  return pending.sort((a, b) => b.days_pending - a.days_pending);
}
async function backupData() {
  const [customers, transactions, reminders, notifications, settings] = await Promise.all(stores.map((s) => all(s)));
  return { format: 'santosh-phone-backup', version: 1, exported_at: now(), customers, transactions, reminders, notifications, settings };
}
const dailyDataStores = ['customers', 'transactions', 'reminders', 'notifications'] as const;
async function saveDailyBackup() {
  const [customers, transactions, reminders, notifications] = await Promise.all(dailyDataStores.map((s) => all(s)));
  const date = dayString();
  const snapshot = { format: 'santosh-daily-phone-backup', version: 1, customers, transactions, reminders, notifications };
  await put(dailyBackups, { date, saved_at: now(), snapshot, customer_count: customers.length, transaction_count: transactions.length });
  const rows = (await all(dailyBackups)).sort((a, b) => b.date.localeCompare(a.date));
  for (const old of rows.slice(14)) await deleteRow(dailyBackups, old.date);
  return { date, saved_at: now(), customer_count: customers.length, transaction_count: transactions.length };
}
async function saveDailyBackupSafely() {
  try { await saveDailyBackup(); }
  catch (e) { console.warn('Daily on-phone backup could not be saved.', e); }
}
async function dailyBackupList() {
  return (await all(dailyBackups)).sort((a, b) => b.date.localeCompare(a.date)).map(({ date, saved_at, customer_count, transaction_count }) => ({ date, saved_at, customer_count, transaction_count }));
}
async function restoreDailyBackup(date: string) {
  const record = await get(dailyBackups, date);
  const snapshot = record?.snapshot;
  if (snapshot?.format !== 'santosh-daily-phone-backup' || snapshot?.version !== 1) return error('That daily backup is not available.');
  for (const store of dailyDataStores) { await clearStore(store); for (const row of snapshot[store] || []) await put(store, row); }
  return { status: 'restored', date };
}

export async function localApi(path: string, options: RequestInit = {}): Promise<any> {
  const url = new URL(path, window.location.origin); const method = (options.method || 'GET').toUpperCase(); const body = parseBody(options); const p = url.pathname;
  if (p === '/api/health') return { status: 'ok', storage: 'this phone' };
  if (p === '/api/auth/status' && method === 'GET') {
    const [password, name] = await Promise.all([get('settings', 'password'), get('settings', 'owner_name')]);
    const authenticated = activeSession(); if (authenticated) await saveDailyBackupSafely();
    return { authenticated, has_password: Boolean(password?.hash), owner_name: name?.value || 'Santosh', storage: 'this phone' };
  }
  if (p === '/api/auth/login' && method === 'POST') {
    const password = String(body.password || ''); if (password.length < 8) return error('Use a password with at least 8 characters.');
    let record = await get('settings', 'password'); let recoveryCode: string | undefined;
    if (!record) {
      const salt = crypto.getRandomValues(new Uint8Array(16));
      record = { key: 'password', salt: Array.from(salt), hash: await passwordDigest(password, salt) }; await put('settings', record);
      recoveryCode = Array.from(crypto.getRandomValues(new Uint8Array(12)), b => 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'[b % 32]).join('').match(/.{1,4}/g)!.join('-');
      const recoverySalt = crypto.getRandomValues(new Uint8Array(16));
      await put('settings', { key: 'recovery', salt: Array.from(recoverySalt), hash: await passwordDigest(recoveryCode.replace(/-/g, ''), recoverySalt) });
      const setupName = String(body.owner_name || '').trim().replace(/\s+/g, ' ').slice(0, 100);
      if (!await get('settings', 'owner_name')) await put('settings', { key: 'owner_name', value: setupName || 'Santosh' });
    } else {
      const actual = await passwordDigest(password, new Uint8Array(record!.salt)); if (!sameDigest(actual, record!.hash)) return error('That password did not match.', 401);
    }
    const submittedName = String(body.owner_name || '').trim().replace(/\s+/g, ' ').slice(0, 100);
    if (submittedName) await put('settings', { key: 'owner_name', value: submittedName });
    localStorage.setItem(SESSION_KEY, String(Date.now() + SESSION_IDLE_MS));
    if (sessionTimer) window.clearTimeout(sessionTimer);
    sessionTimer = window.setTimeout(() => { localStorage.removeItem(SESSION_KEY); window.dispatchEvent(new Event('santosh-session-expired')); }, SESSION_IDLE_MS);
    await saveDailyBackupSafely();
    const name = await get('settings', 'owner_name');
    return { authenticated: true, owner_name: name?.value || 'Santosh', recovery_code: recoveryCode };
  }
  if (p === '/api/auth/password' && method === 'PUT') {
    if (!activeSession()) return error('Unlock your Khata to continue.', 401);
    const current = await get('settings', 'password'); const oldPassword = String(body.current_password || '');
    if (!current || !sameDigest(await passwordDigest(oldPassword, new Uint8Array(current.salt)), current.hash)) return error('Your current password did not match.', 401);
    const next = String(body.new_password || ''); if (next.length < 8) return error('Use a password with at least 8 characters.');
    const salt = crypto.getRandomValues(new Uint8Array(16)); await put('settings', { key: 'password', salt: Array.from(salt), hash: await passwordDigest(next, salt) });
    await saveDailyBackupSafely(); return { status: 'changed' };
  }
  if (p === '/api/auth/recover' && method === 'POST') {
    const recovery = await get('settings', 'recovery'); if (!recovery) return error('No recovery code is set up for this Khata.', 400);
    const code = String(body.recovery_code || '').toUpperCase().replace(/[^A-Z2-9]/g, '');
    const actual = await passwordDigest(code, new Uint8Array(recovery.salt));
    if (!sameDigest(actual, recovery.hash)) return error('That recovery code did not match.', 401);
    const next = String(body.new_password || ''); if (next.length < 8) return error('Use a password with at least 8 characters.');
    const salt = crypto.getRandomValues(new Uint8Array(16)); await put('settings', { key: 'password', salt: Array.from(salt), hash: await passwordDigest(next, salt) });
    localStorage.setItem(SESSION_KEY, String(Date.now() + SESSION_IDLE_MS)); await saveDailyBackupSafely(); return { status: 'recovered' };
  }
  if (p === '/api/auth/logout' && method === 'POST') { localStorage.removeItem(SESSION_KEY); if (sessionTimer) window.clearTimeout(sessionTimer); return { authenticated: false }; }
  if (p === '/api/auth/profile' && method === 'PUT') {
    if (!activeSession()) return error('Unlock your Khata to continue.', 401);
    const value = String(body.owner_name || '').trim().replace(/\s+/g, ' ');
    if (!value || value.length > 100) return error('Enter a name up to 100 characters.');
    await put('settings', { key: 'owner_name', value }); return { owner_name: value };
  }
  if (p === '/api/backup/export' && method === 'GET') { if (!activeSession()) return error('Unlock your Khata to continue.', 401); return backupData(); }
  if (p === '/api/backup/daily' && method === 'GET') { if (!activeSession()) return error('Unlock your Khata to continue.', 401); return dailyBackupList(); }
  if (p === '/api/backup/daily/save' && method === 'POST') { if (!activeSession()) return error('Unlock your Khata to continue.', 401); return saveDailyBackup(); }
  if (p === '/api/backup/daily/restore' && method === 'POST') { if (!activeSession()) return error('Unlock your Khata to continue.', 401); return restoreDailyBackup(String(body.date || '')); }
  if (p === '/api/backup/import' && method === 'POST') {
    if (!activeSession()) return error('Unlock your Khata to continue.', 401);
    const incoming = body;
    if (incoming?.format !== 'santosh-phone-backup' || incoming?.version !== 1 || !Array.isArray(incoming.customers) || !Array.isArray(incoming.transactions) || !Array.isArray(incoming.settings) || incoming.customers.some((c: Row) => !Number.isFinite(c.id) || !String(c.name || '').trim() || !String(c.mobile_number || '').trim()) || incoming.transactions.some((t: Row) => !Number.isFinite(t.id) || !Number.isFinite(t.customer_id) || !Number.isFinite(t.amount_paise) || !['given', 'received', 'reversal'].includes(t.transaction_type))) return error('This backup file is incomplete or not supported. Nothing was changed.');
    await saveDailyBackupSafely();
    for (const s of stores) { await clearStore(s); for (const row of incoming[s] || []) await put(s, row); }
    await clearStore(dailyBackups); await saveDailyBackupSafely();
    return { status: 'restored' };
  }
  if (!activeSession()) return error('Unlock your Khata to continue.', 401);

  if (p === '/api/dashboard' && method === 'GET') {
    const [customers, txRows, pending] = await Promise.all([all('customers'), all('transactions'), pendingRows()]);
    const sums = totals(txRows); const { start, end } = weekBounds(); const week = await weeklyData(start, end);
    const allTx = txRows.filter((t) => !t.is_reversed).sort((a, b) => b.transaction_date.localeCompare(a.transaction_date) || b.id - a.id).slice(0, 8);
    const byId = new Map(customers.map((c) => [c.id, c]));
    return { active_customers: customers.filter((c) => c.status === 'active').length, total_given: amount(sums.given), total_received: amount(sums.received), balance: amount(sums.balance), recent_transactions: allTx.map((t) => txOut(t, byId.get(t.customer_id))), this_week: week, pending_customers: pending };
  }
  if (p === '/api/customers' && method === 'GET') {
    let rows = await all('customers'); const search = (url.searchParams.get('search') || '').toLowerCase();
    if (url.searchParams.get('include_archived') !== 'true') rows = rows.filter((c) => c.status === 'active');
    if (search) rows = rows.filter((c) => `${c.name} ${c.mobile_number}`.toLowerCase().includes(search));
    const txRows = await all('transactions'); return Promise.all(rows.sort((a, b) => a.name.localeCompare(b.name)).map((c) => customerOut(c, txRows)));
  }
  if (p === '/api/customers' && method === 'POST') {
    const data = cleanCustomer(body); const rows = await all('customers');
    if (rows.some((c) => c.mobile_number === data.mobile_number && c.status === 'active')) return error('A customer with this mobile number already exists.', 409);
    const id = await add('customers', { ...data, status: 'active', created_at: now(), updated_at: now() }); await saveDailyBackupSafely(); return customerOut({ id, ...data, status: 'active' });
  }
  const customerMatch = p.match(/^\/api\/customers\/(\d+)$/);
  if (customerMatch && method === 'GET') {
    const customer = await get('customers', Number(customerMatch[1])); if (!customer) return error('Customer not found.', 404);
    const [txRows, reminders] = await Promise.all([all('transactions'), all('reminders')]);
    return { ...await customerOut(customer, txRows), reminders: reminders.filter((r) => r.customer_id === customer.id).sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 30) };
  }
  if (customerMatch && method === 'PUT') {
    const id = Number(customerMatch[1]); const customer = await get('customers', id); if (!customer) return error('Customer not found.', 404);
    const data = cleanCustomer(body); const rows = await all('customers');
    if (rows.some((c) => c.id !== id && c.mobile_number === data.mobile_number && c.status === 'active')) return error('Another customer already uses this mobile number.', 409);
    const updated = { ...customer, ...data, updated_at: now() }; await put('customers', updated); await saveDailyBackupSafely(); return customerOut(updated);
  }
  const archiveMatch = p.match(/^\/api\/customers\/(\d+)\/archive$/);
  if (archiveMatch && method === 'POST') {
    const customer = await get('customers', Number(archiveMatch[1])); if (!customer) return error('Customer not found.', 404);
    await put('customers', { ...customer, status: 'archived', updated_at: now() }); await saveDailyBackupSafely(); return { status: 'archived' };
  }
  if (p === '/api/transactions' && method === 'GET') {
    const customerId = Number(url.searchParams.get('customer_id') || 0); const kind = url.searchParams.get('transaction_type'); const start = url.searchParams.get('start'); const end = url.searchParams.get('end');
    if (start && end && start > end) return error('Start date must be on or before end date.');
    const [txRows, customers] = await Promise.all([all('transactions'), all('customers')]); const byId = new Map(customers.map((c) => [c.id, c]));
    return txRows.filter((t) => (!customerId || t.customer_id === customerId) && (!kind || t.transaction_type === kind) && (!start || t.transaction_date >= start) && (!end || t.transaction_date <= end)).sort((a, b) => b.transaction_date.localeCompare(a.transaction_date) || b.id - a.id).map((t) => txOut(t, byId.get(t.customer_id)));
  }
  if (p === '/api/transactions' && method === 'POST') {
    const c = await get('customers', Number(body.customer_id)); if (!c || c.status !== 'active') return error('Choose an active customer.', 404);
    const rows = await all('transactions'); const existing = rows.find((t) => t.idempotency_key === body.idempotency_key); if (existing) return txOut(existing, c);
    const kind = body.transaction_type; if (!['given', 'received'].includes(kind)) return error('Choose Give or Receive.');
    const reason = String(body.reason || '').trim(); if (!reason) return error('Add a reason for this transaction.');
    const paise = parseAmount(body.amount);
    const row = { customer_id: c.id, mobile_snapshot: c.mobile_number, transaction_type: kind, amount_paise: paise, reason, transaction_date: String(body.transaction_date || dayString()), payment_method: body.payment_method || null, notes: body.notes || null, idempotency_key: body.idempotency_key || crypto.randomUUID(), linked_transaction_id: null, is_reversed: false, created_at: now() };
    const id = await add('transactions', row); await makeNotification(kind === 'received' ? 'customer_repayment' : 'new_transaction', kind === 'received' ? 'Payment received' : 'Money given', `${c.name} · ₹${amount(paise)} · ${reason}`, c.id); await saveDailyBackupSafely();
    return txOut({ ...row, id }, c);
  }
  const reverseMatch = p.match(/^\/api\/transactions\/(\d+)\/reverse$/);
  if (reverseMatch && method === 'POST') {
    const id = Number(reverseMatch[1]); const txRows = await all('transactions'); const original = txRows.find((t) => t.id === id);
    if (!original) return error('Transaction not found.', 404); if (original.is_reversed || original.linked_transaction_id) return error('This transaction has already been reversed.', 409);
    const reason = String(body.reason || '').trim(); if (reason.length < 3) return error('Add a reason for this correction.');
    const c = await get('customers', original.customer_id); if (!c) return error('Customer not found.', 404); const correction = { customer_id: c.id, mobile_snapshot: original.mobile_snapshot, transaction_type: 'reversal', amount_paise: original.amount_paise, reason: `Correction: ${reason}`.slice(0, 240), transaction_date: dayString(), created_at: now(), linked_transaction_id: id, is_reversed: false };
    await put('transactions', { ...original, is_reversed: true, linked_transaction_id: -1 }); const correctionId = await add('transactions', correction); await put('transactions', { ...original, is_reversed: true, linked_transaction_id: correctionId }); await saveDailyBackupSafely();
    return { status: 'reversed', correction: txOut({ ...correction, id: correctionId }, c) };
  }
  if (p === '/api/reports/weekly' && method === 'GET') {
    const start = url.searchParams.get('start'); const end = url.searchParams.get('end'); const bounds = weekBounds(end || undefined); const actualStart = start || bounds.start; const actualEnd = end || bounds.end;
    if (actualStart > actualEnd) return error('Start date must be on or before end date.'); return weeklyData(actualStart, actualEnd);
  }
  if (p === '/api/reports/monthly' && method === 'GET') {
    const today = new Date(); const year = Number(url.searchParams.get('year') || today.getFullYear()); const month = Number(url.searchParams.get('month') || today.getMonth() + 1);
    if (month < 1 || month > 12 || year < 2000 || year > 2100) return error('Choose a valid month and year.');
    const start = `${year}-${String(month).padStart(2, '0')}-01`; const last = new Date(year, month, 0).getDate(); const end = `${year}-${String(month).padStart(2, '0')}-${String(last).padStart(2, '0')}`; return weeklyData(start, end);
  }
  if (p === '/api/reminders/pending' && method === 'GET') { const rows = await pendingRows(); return { customers: rows, total_outstanding: rows.reduce((sum, item) => sum + Number(item.balance), 0) }; }
  if (p === '/api/notifications' && method === 'GET') return (await all('notifications')).sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 100);
  const reviewedMatch = p.match(/^\/api\/notifications\/(\d+)\/reviewed$/);
  if (reviewedMatch && method === 'POST') { const id = Number(reviewedMatch[1]); const n = await get('notifications', id); if (!n) return error('Notification not found.', 404); await put('notifications', { ...n, is_read: true }); await saveDailyBackupSafely(); return { status: 'reviewed' }; }
  if (p === '/api/reminders/log' && method === 'POST') {
    const c = await get('customers', Number(body.customer_id)); if (!c) return error('Customer not found.', 404);
    if (!['drafted', 'opened', 'sent_manual'].includes(body.status)) return error('Choose a supported reminder status.');
    const row = { customer_id: c.id, mobile_number: c.mobile_number, message: String(body.message || '').slice(0, 2000), status: body.status, created_at: now() };
    const id = await add('reminders', row); await saveDailyBackupSafely(); return { id, status: row.status, mobile_number: row.mobile_number };
  }
  if (p.startsWith('/api/reports/export.')) return error('Use Export CSV or the phone’s Print to PDF option for offline reports.', 501);
  return error('This offline app route is not available.', 404);
}
