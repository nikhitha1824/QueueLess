/**
 * QueueLess — Frontend Script
 * Handles user token generation, queue polling, and admin dashboard.
 */

// ─── Constants ──────────────────────────────────────────────────────────────
const POLL_MS = 3000;
const API = {
  token:       '/api/token',
  queue:       '/api/queue',
  lookup:      '/api/token/',
  completed:   '/api/completed',
  session:     '/api/admin/session',
  login:       '/api/admin/login',
  logout:      '/api/admin/logout',
  events:      '/api/admin/events',
  next:        '/api/admin/next',
  complete:    '/api/admin/complete',
  reset:       '/api/admin/reset',
  analytics:   '/api/admin/analytics/dashboard',
  exportToday: '/api/admin/analytics/export-today',
  locations:   '/api/admin/locations',
  alerts:      '/api/admin/alerts',
  staffingRec: '/api/admin/staffing-recommendation',
};

let currentTokenLabel = null;
let pollTimer         = null;
let selectedCategory  = 'standard';

// ─── API helper ─────────────────────────────────────────────────────────────
async function apiFetch(url, method = 'GET', data = null) {
  const opts = {
    method,
    headers: { 'Accept': 'application/json', 'Content-Type': 'application/json' },
  };
  if (data && (method === 'POST' || method === 'PUT')) opts.body = JSON.stringify(data);

  try {
    const res = await fetch(url, opts);
    let json = {};
    try { json = await res.json(); } catch (_) {}
    if (!res.ok) {
      if (res.status === 401) return null;   // auth required — callers handle
      return json;
    }
    return json;
  } catch (err) {
    console.error('apiFetch error:', err);
    return null;
  }
}

// ─── Toast ───────────────────────────────────────────────────────────────────
let toastTimer = null;
function showToast(msg) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}

// ─── Helpers ─────────────────────────────────────────────────────────────────
function formatWait(minutes) {
  if (!minutes || minutes <= 0) return 'Now';
  if (minutes < 60) return `~${minutes}m`;
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return m ? `~${h}h ${m}m` : `~${h}h`;
}

function formatTime(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function initials(name) {
  const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return '?';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function catClass(cat) {
  const map = { standard: 'cat-standard', fast: 'cat-fast', express: 'cat-express' };
  return map[cat] || 'cat-standard';
}

// ─── USER PAGE ────────────────────────────────────────────────────────────────

function selectCategory(btn, category) {
  document.querySelectorAll('.category-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  selectedCategory = category;
}

async function generateToken() {
  const nameEl = document.getElementById('customerName');
  const name   = (nameEl?.value || '').trim();
  const errEl  = document.getElementById('formError');

  if (!name) {
    if (errEl) errEl.textContent = 'Please enter your name.';
    nameEl?.focus();
    return;
  }
  if (errEl) errEl.textContent = '';

  const btn = document.getElementById('getTokenBtn');
  btn.disabled = true;
  btn.classList.add('loading');

  const isVIP = document.getElementById('vipCheckbox')?.checked || false;

  try {
    const resp = await apiFetch(API.token, 'POST', {
      name,
      service_category: selectedCategory,
      is_vip: isVIP,
    });

    if (resp?.success && resp?.token) {
      const t = resp.token;
      currentTokenLabel = t.token_label;

      document.getElementById('tokenBadgeBig').textContent      = t.token_label;
      document.getElementById('tokenNameDisplay').textContent   = t.customer_name;
      document.getElementById('tokenPosition').textContent      = t.position ?? '—';
      document.getElementById('tokenWait').textContent          = formatWait(t.estimated_wait_minutes);
      document.getElementById('tokenStatus').textContent        = (t.status || 'waiting').toUpperCase();

      const sub = document.getElementById('tokenSubcopy');
      if (t.is_vip) {
        sub.innerHTML = 'You\'re VIP! <span style="color:var(--amber)">⭐ Skipping non-VIP customers.</span>';
      } else {
        sub.textContent = "You're officially in the queue.";
      }

      document.getElementById('tokenFormCard').style.display = 'none';
      document.getElementById('tokenResult').removeAttribute('hidden');
      document.getElementById('tokenResult').style.display   = 'block';

      startPolling();
    } else {
      if (errEl) errEl.textContent = resp?.error || 'Failed to create token. Try again.';
    }
  } catch (e) {
    if (errEl) errEl.textContent = 'Network error. Please try again.';
    console.error(e);
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
  }
}

function resetForm() {
  const nameEl = document.getElementById('customerName');
  if (nameEl) nameEl.value = '';

  const vip = document.getElementById('vipCheckbox');
  if (vip) vip.checked = false;

  const errEl = document.getElementById('formError');
  if (errEl) errEl.textContent = '';

  document.getElementById('tokenFormCard').style.display = 'block';
  document.getElementById('tokenResult').setAttribute('hidden', '');
  document.getElementById('tokenResult').style.display = 'none';

  stopPolling();
  currentTokenLabel = null;

  // Reset category to standard
  document.querySelectorAll('.category-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.category === 'standard');
  });
  selectedCategory = 'standard';
}

async function lookupToken() {
  const input = document.getElementById('lookupInput');
  const label = (input?.value || '').trim().toUpperCase();
  const el    = document.getElementById('lookupResult');
  if (!label || !el) return;

  el.innerHTML = '<p style="color:var(--text-3);font-size:.84rem">Searching…</p>';

  const resp = await apiFetch(`${API.lookup}${label}`);
  if (resp?.token) {
    const t = resp.token;
    const statusCls = 'status-' + t.status;
    el.innerHTML = `
      <div class="lookup-card">
        <div class="lookup-card-top">
          <span class="lookup-token-label">${t.token_label}</span>
          <span class="status-pill ${statusCls}">${t.status}</span>
        </div>
        <div class="lookup-name">${t.customer_name}${t.priority_level ? ' <span class="cat-tag cat-vip">⭐ VIP</span>' : ''}</div>
        <div class="lookup-details">
          <span class="lookup-tag"><i class="fas fa-layer-group"></i> ${t.service_category}</span>
          ${t.position ? `<span class="lookup-tag"><i class="fas fa-list-ol"></i> Position ${t.position}</span>` : ''}
          ${t.estimated_wait_minutes ? `<span class="lookup-tag"><i class="fas fa-clock"></i> ${formatWait(t.estimated_wait_minutes)}</span>` : ''}
        </div>
      </div>`;
  } else {
    el.innerHTML = '<div class="lookup-error"><i class="fas fa-circle-exclamation"></i> Token not found. Check the label and try again.</div>';
  }
}

// ─── POLLING ──────────────────────────────────────────────────────────────────

function startPolling() {
  stopPolling();
  pollUserQueue();
}

function stopPolling() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
}

async function pollUserQueue() {
  try {
    const resp = await apiFetch(API.queue);
    if (resp) renderUserQueue(resp);

    // Update current token position
    if (currentTokenLabel) {
      const tok = await apiFetch(`${API.lookup}${currentTokenLabel}`);
      if (tok?.token) {
        const t = tok.token;
        document.getElementById('tokenPosition').textContent = t.position ?? '—';
        document.getElementById('tokenWait').textContent     = formatWait(t.estimated_wait_minutes);
        document.getElementById('tokenStatus').textContent   = (t.status || '').toUpperCase();
      }
    }
  } catch (e) {
    console.error('Poll error:', e);
  }

  pollTimer = setTimeout(pollUserQueue, POLL_MS);
}

function renderUserQueue(data) {
  // Spotlight
  const serving = data.serving;
  const servingEl = document.getElementById('servingToken');
  const servingNameEl = document.getElementById('servingName');
  if (servingEl) servingEl.textContent = serving ? serving.token_label : '—';
  if (servingNameEl) servingNameEl.textContent = serving ? serving.customer_name : 'Waiting for the first customer';

  // Stats
  const waiting = data.waiting || [];
  const statW   = document.getElementById('statWaiting');
  const statT   = document.getElementById('statEstTime');
  const statC   = document.getElementById('statCompleted');
  const footC   = document.getElementById('footerCount');

  if (statW) statW.textContent = data.waiting_count ?? waiting.length;
  if (statC) statC.textContent = data.completed_count ?? 0;
  if (statT) {
    const estMin = (data.waiting_count ?? waiting.length) * 5;
    statT.textContent = formatWait(estMin);
  }
  if (footC) {
    const n = data.waiting_count ?? waiting.length;
    footC.textContent = `${n} token${n !== 1 ? 's' : ''}`;
  }

  // List
  const listEl = document.getElementById('waitingList');
  if (!listEl) return;

  if (!waiting.length) {
    listEl.innerHTML = '<div class="empty-state"><i class="fa-regular fa-clock" style="display:block;font-size:1.5rem;margin-bottom:8px;opacity:.4"></i>No one waiting right now.</div>';
    return;
  }

  listEl.innerHTML = waiting.map((t, i) => {
    const vipCls = t.priority_level ? ' vip' : '';
    const badge  = t.priority_level
      ? `<span class="cat-tag cat-vip">⭐ VIP</span>`
      : `<span class="cat-tag ${catClass(t.service_category)}">${t.service_category}</span>`;

    return `
      <div class="queue-row${vipCls}">
        <div class="queue-avatar">${initials(t.customer_name)}</div>
        <div class="queue-info">
          <div class="queue-name">${t.customer_name}</div>
          <div class="queue-sub">${t.token_label} · ${badge}</div>
        </div>
        <div class="queue-wait">${formatWait(t.estimated_wait_minutes)}</div>
      </div>`;
  }).join('');
}

// ─── ADMIN PAGE ───────────────────────────────────────────────────────────────

async function initAdmin() {
  const resp = await apiFetch(API.session);
  if (resp?.authenticated) {
    setAdminView(true);
    const el = document.getElementById('adminUserDisplay');
    if (el) el.textContent = `👤 ${resp.username}`;
    startAdminPolling();
  } else {
    setAdminView(false);
  }
}

function setAdminView(auth) {
  const shell   = document.getElementById('adminAuthShell');
  const ws      = document.getElementById('adminWorkspace');
  const logout  = document.getElementById('adminLogoutButton');
  if (shell)  shell.style.display  = auth ? 'none' : 'flex';
  if (ws)     ws.style.display     = auth ? 'block' : 'none';
  if (logout) logout.style.display = auth ? 'inline-flex' : 'none';
}

async function adminLogin(e) {
  e.preventDefault();
  const btn      = document.getElementById('adminLoginButton');
  const errEl    = document.getElementById('adminLoginError');
  const username = document.getElementById('adminUsername')?.value?.trim();
  const password = document.getElementById('adminPassword')?.value;

  if (!username || !password) return;

  btn.disabled = true;
  btn.classList.add('loading');
  if (errEl) errEl.style.display = 'none';

  const resp = await apiFetch(API.login, 'POST', { username, password });

  btn.disabled = false;
  btn.classList.remove('loading');

  if (resp?.success) {
    setAdminView(true);
    const el = document.getElementById('adminUserDisplay');
    if (el) el.textContent = `👤 ${username}`;
    startAdminPolling();
  } else {
    if (errEl) {
      errEl.textContent  = resp?.error || 'Invalid credentials. Please try again.';
      errEl.style.display = 'block';
    }
  }
}

async function adminLogout() {
  await apiFetch(API.logout, 'POST');
  stopAdminPolling();
  setAdminView(false);
  showToast('Signed out successfully.');
}

let adminPollTimer = null;

function startAdminPolling() {
  stopAdminPolling();
  pollAdmin();
}

function stopAdminPolling() {
  if (adminPollTimer) { clearTimeout(adminPollTimer); adminPollTimer = null; }
}

async function pollAdmin() {
  try {
    const resp = await apiFetch(API.queue);
    if (resp === null) { handleAdminAuthExpired(); return; }
    if (resp) {
      renderAdminDashboard(resp);
      renderAdminBoard(resp);
    }

    const events = await apiFetch(API.events + '?limit=5');
    if (events?.events) renderAdminEvents(events.events);

    const sr = await apiFetch(API.staffingRec);
    if (sr) renderStaffing('dashStaffing', sr);

  } catch (e) {
    console.error('Admin poll error:', e);
  }

  adminPollTimer = setTimeout(pollAdmin, POLL_MS);
}

function handleAdminAuthExpired() {
  stopAdminPolling();
  setAdminView(false);
  showToast('Session expired. Please sign in again.');
}

function renderAdminDashboard(data) {
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };

  set('dashQueueSize',  data.waiting_count ?? (data.waiting || []).length);
  set('dashCompleted',  data.completed_count ?? 0);
  const throughput = data.throughput_per_hour ?? data.throughput_last_hour;
  set('dashThroughput', (throughput != null) ? `${throughput}/h` : '—');

  const avgW = data.avg_wait_minutes;
  set('dashAvgWait', avgW != null ? formatWait(avgW) : '—');

  // Now serving
  const el = document.getElementById('dashServing');
  if (!el) return;

  if (data.serving) {
    const t = data.serving;
    el.innerHTML = `
      <div class="serving-token-badge">${t.token_label}</div>
      <div class="serving-info">
        <div class="serving-name">${t.customer_name}${t.priority_level ? ' ⭐' : ''}</div>
        <div class="serving-meta">${t.service_category} · Started ${formatTime(t.served_at)}</div>
      </div>
      <div class="serving-actions">
        <button class="btn-action btn-complete" onclick="completeToken()"><i class="fas fa-check"></i> Complete</button>
      </div>`;
  } else {
    el.innerHTML = '<p style="color:var(--text-3);font-size:.88rem">No token is currently being served.</p>';
  }
}

function renderAdminBoard(data) {
  const el = document.getElementById('adminTokenBoard');
  if (!el) return;

  const waiting   = data.waiting   || [];
  const serving   = data.serving;
  const completed = data.completed || [];

  const buildCard = (t) => `
    <div class="token-card">
      <div class="token-card-head">
        <span class="token-label">${t.token_label}</span>
        <span class="status-pill status-${t.status}">${t.status}</span>
      </div>
      <div class="token-card-name">${t.customer_name}${t.priority_level ? ' ⭐' : ''}</div>
      <div class="token-card-meta">
        <span class="cat-tag ${catClass(t.service_category)}">${t.service_category}</span>
        ${t.estimated_wait_minutes ? `<span>${formatWait(t.estimated_wait_minutes)}</span>` : ''}
      </div>
    </div>`;

  const empty = '<p style="color:var(--text-3);font-size:.84rem;padding:12px 0">Empty</p>';

  el.innerHTML = `
    <div class="admin-board">
      <div class="token-column">
        <div class="column-head">
          <span class="column-title" style="color:var(--amber)"><i class="fas fa-hourglass-half"></i> Waiting</span>
          <span class="column-count">${waiting.length}</span>
        </div>
        <div class="token-list">${waiting.length ? waiting.slice(0,10).map(buildCard).join('') : empty}</div>
      </div>
      <div class="token-column">
        <div class="column-head">
          <span class="column-title" style="color:var(--emerald)"><i class="fas fa-play"></i> Serving</span>
        </div>
        <div class="token-list">${serving ? buildCard(serving) : empty}</div>
      </div>
      <div class="token-column">
        <div class="column-head">
          <span class="column-title" style="color:var(--text-3)"><i class="fas fa-check"></i> Completed</span>
          <span class="column-count">${data.completed_count ?? 0}</span>
        </div>
        <div class="token-list">${completed.length ? completed.slice(0,5).map(buildCard).join('') : empty}</div>
      </div>
    </div>`;
}

function renderAdminEvents(events) {
  const el = document.getElementById('dashActivityFeed');
  if (!el) return;

  if (!events.length) {
    el.innerHTML = '<p style="color:var(--text-3);font-size:.88rem">No activity yet.</p>';
    return;
  }

  el.innerHTML = events.map(ev => `
    <div class="activity-item">
      <div class="activity-top">
        <span class="activity-action">${(ev.action || '').replace(/_/g,' ')}</span>
        <span class="activity-time">${formatTime(ev.created_at)}</span>
      </div>
      <div class="activity-meta">${ev.detail || ''}</div>
      <div class="activity-by">by ${ev.admin_username}</div>
    </div>`).join('');
}

function renderStaffing(targetId, sr) {
  const el = document.getElementById(targetId);
  if (!el) return;
  const colorMap = { critical:'var(--rose)', high:'var(--amber)', medium:'var(--sky)', normal:'var(--emerald)' };
  const c = colorMap[sr.priority] || 'var(--text-2)';
  el.innerHTML = `
    <div class="staffing-card" style="border-color:${c}">
      <div class="staffing-priority" style="color:${c}">${(sr.priority || '').toUpperCase()}</div>
      <div class="staffing-stats">Queue: ${sr.current_queue} · Throughput: ${sr.throughput_per_hour}/h · Avg: ${sr.avg_service_minutes}m</div>
      <div class="staffing-message">${sr.message}</div>
      <div class="staffing-rec">Recommended staff: <strong>${sr.recommended_staff_count}</strong></div>
    </div>`;
}

// ─── Admin actions ────────────────────────────────────────────────────────────

async function callNext() {
  const resp = await apiFetch(API.next, 'POST');
  if (resp) {
    showToast(`🔔 Now serving ${resp.token?.token_label || 'next token'}`);
    pollAdmin();
  }
}

async function completeToken() {
  const resp = await apiFetch(API.complete, 'POST');
  if (resp) {
    showToast('✅ Token marked complete');
    pollAdmin();
  }
}

async function resetQueue() {
  const resp = await apiFetch(API.reset, 'POST');
  if (resp) {
    showToast('🔄 Queue has been reset');
    pollAdmin();
  }
}

// ─── Boot ─────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  const isAdmin = document.querySelector('.admin-layout') || document.getElementById('adminAuthShell');
  if (isAdmin) {
    initAdmin();
  } else {
    startPolling();
  }
});
