/* PostPilot single-page app. No build step. All paid checks live on the server. */
(function () {
  'use strict';

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const pName = p => ({ tiktok: 'TikTok', instagram: 'Instagram', youtube: 'YouTube', x: 'X' }[p] || p);
  const PLATFORMS = ['tiktok', 'instagram', 'youtube'];
  const statusLabel = s => ({ ready: 'Video ready', scheduled: 'Scheduled', due: 'Due now', published: 'Published', ready_to_post: 'Ready to post', posted_manual: 'Posted by hand', failed: 'Failed' }[s] || s);

  const state = {
    me: null, meta: null, trayCount: 0, clients: [], trends: null, plan: null,
    picked: null, makerCopy: null, makerPost: null, makerRender: '', bootMessage: '',
  };
  let renderSeq = 0;

  // ------------------------------------------------------------ helpers
  async function api(path, opts = {}) {
    const init = { method: opts.method || 'GET', headers: {}, credentials: 'same-origin' };
    if (opts.body instanceof FormData) init.body = opts.body;
    else if (opts.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
    let res;
    try { res = await fetch(path, init); }
    catch (e) { throw Object.assign(new Error('Network error. Check your connection.'), { status: 0, detail: 'Network error. Check your connection.' }); }
    let data = null;
    try { data = await res.json(); } catch (e) { /* empty */ }
    if (!res.ok) {
      const raw = data && (data.detail || data.message);
      const detail = typeof raw === 'string' ? raw : (raw ? JSON.stringify(raw) : `Request failed (${res.status})`);
      const err = Object.assign(new Error(detail), { status: res.status, detail });
      if (res.status === 401 && state.me) { state.me = null; toast('Session ended. Please log in again.', 'err'); }
      if (res.status === 402) openPaywall(detail);
      throw err;
    }
    return data;
  }

  let toastTimer = null;
  function toast(msg, kind) {
    const el = $('#toast');
    el.textContent = msg;
    el.className = 'show ' + (kind || '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = ''; }, 4200);
  }

  function openPaywall(detail) {
    const ov = $('#overlay');
    ov.innerHTML = `<div class="overlay"><div class="modal">
      <div style="font-size:2rem">📋</div>
      <h2>Plan limit reached</h2>
      <p class="muted">${esc(detail || 'This needs a bigger plan.')}</p>
      <div class="row" style="margin-top:14px">
        <a class="btn" href="#/pricing" id="pwGo">See plans</a>
        <button class="btn ghost" id="pwClose">Not now</button>
      </div>
      <p class="hint" style="margin-top:10px">This limit is checked on the server. Editing the page in your browser does not change it. Your saved data is never deleted.</p>
    </div></div>`;
    $('#pwClose').onclick = () => { ov.innerHTML = ''; };
    $('#pwGo').onclick = () => { ov.innerHTML = ''; };
  }

  function planBanner(plan) {
    if (!plan) return '';
    if (plan.unlimited) return `<div class="banner ok"><b>Owner account:</b> unlimited clients, videos and AI scripts.</div>`;
    const l = plan.limits || {}, u = plan.usage || {};
    const full = [];
    if (l.clients && u.clients >= l.clients) full.push('clients');
    if (l.videos && u.videos >= l.videos) full.push('videos');
    if (l.ai && u.ai >= l.ai) full.push('AI scripts');
    return `<div class="banner ${full.length ? 'warn' : 'info'}">
      <b>${esc(plan.name)} plan</b> · Clients ${u.clients}/${l.clients} · Videos this month ${u.videos}/${l.videos} · AI scripts this month ${u.ai}/${l.ai}.${full.length ? ` <b>Limit reached: ${full.join(', ')}.</b> Upgrade for more.` : ''}
      <a href="#/pricing"><b>See plans →</b></a>
    </div>`;
  }

  function fmtNum(n) { n = Number(n || 0); return n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e4 ? (n / 1e3).toFixed(1) + 'K' : n.toLocaleString(); }
  function fmtDT(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d)) return iso;
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ', ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }
  function toLocalInput(date) {
    const p = n => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}T${p(date.getHours())}:${p(date.getMinutes())}`;
  }
  function nextPostTime(times) {
    const list = String(times || '09:00').split(',').map(t => t.trim()).filter(t => /^\d{1,2}:\d{2}$/.test(t));
    const now = new Date();
    for (const t of list) {
      const [h, m] = t.split(':').map(Number);
      const d = new Date(now); d.setHours(h, m || 0, 0, 0);
      if (d > now) return d;
    }
    const [h, m] = (list[0] || '09:00').split(':').map(Number);
    const d = new Date(now); d.setDate(d.getDate() + 1); d.setHours(h, m || 0, 0, 0);
    return d;
  }
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
      else {
        const ta = document.createElement('textarea');
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
      }
      toast('Copied to clipboard', 'ok');
    } catch (e) { toast('Could not copy. Long-press the text to copy it.', 'err'); }
  }
  function bindCopy(root) { $$('[data-copy]', root).forEach(b => { b.onclick = () => copyText(b.dataset.copy); }); }
  function platformCopyText(p, plat) {
    const pc = ((p.copy || {}).platforms || {})[plat] || {};
    const cap = pc.caption || (plat === p.platform ? p.caption : '') || '';
    const desc = pc.description && pc.description !== cap ? pc.description : '';
    const tags = pc.hashtags || (plat === p.platform ? p.hashtags : '') || '';
    const titleLine = (plat === 'youtube' && pc.title) ? pc.title : '';
    return [titleLine, cap || (plat === 'youtube' ? (p.title || '') : ''), desc, tags].filter(Boolean).join('\n\n');
  }
  function copyBlockHtml(p, plat) {
    const text = platformCopyText(p, plat);
    if (!text) return '';
    return `<div style="margin-top:10px"><div class="row between"><b>${pName(plat)}</b><button class="btn ghost small" data-copy="${esc(text)}">Copy</button></div><div class="copybox">${esc(text)}</div></div>`;
  }
  function renderCopyDetails(p, open) {
    const plats = new Set([...Object.keys((p.copy || {}).platforms || {}), ...PLATFORMS]);
    const blocks = [...plats].map(pl => copyBlockHtml(p, pl)).join('');
    if (!blocks) return '';
    return `<details ${open ? 'open' : ''} style="margin-top:8px"><summary class="small">Captions & hashtags per platform</summary>${blocks}</details>`;
  }

  async function refreshTrayCount() {
    try { const r = await api('/api/tray'); state.trayCount = r.posts.length; } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------ shell
  function renderTop() {
    const me = state.me;
    const planClass = !me ? '' : me.unlimited ? 'owner' : (me.plan_tier === 'creator' || me.plan_tier === 'business') ? 'pro' : 'locked';
    $('#top').innerHTML = `
      <a class="brand" href="${me ? '#/clients' : '/'}"><img class="logo" src="/static/img/logo.png" alt="PostPilot logo"><span>PostPilot</span></a>
      <div class="top-right">
        ${me ? `<a class="pill ${planClass}" href="#/pricing" title="Your plan">${esc(me.plan_label)}</a>
               <button class="btn ghost small" id="logoutBtn">Log out</button>`
            : `<a class="btn ghost small" href="/">Home</a><a class="btn small" href="#/login">Log in</a>`}
      </div>`;
    const b = $('#logoutBtn');
    if (b) b.onclick = async () => {
      try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
      state.me = null; state.clients = []; state.makerPost = null; state.makerCopy = null; state.makerRender = ''; state.picked = null; state.trayCount = 0;
      location.hash = '#/login'; render();
    };
  }

  const TABS = [
    { id: 'clients', href: '#/clients', label: 'Clients', icon: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>' },
    { id: 'tray', href: '#/tray', label: 'Tray', icon: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>' },
    { id: 'pricing', href: '#/pricing', label: 'Pricing', icon: '<path d="M20.59 13.41 11 3.83A2 2 0 0 0 9.59 3H4a1 1 0 0 0-1 1v5.59A2 2 0 0 0 3.59 11l9.58 9.59a2 2 0 0 0 2.83 0l4.59-4.59a2 2 0 0 0 0-2.59z"/><circle cx="7.5" cy="7.5" r=".6" fill="currentColor"/>' },
    { id: 'settings', href: '#/settings', label: 'Settings', icon: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/>' },
  ];
  function renderTabs(active) {
    const el = $('#tabs');
    if (!state.me) { el.classList.add('hidden'); el.innerHTML = ''; document.body.classList.remove('has-tabs'); return; }
    el.classList.remove('hidden');
    document.body.classList.add('has-tabs');
    el.innerHTML = TABS.map(t => `<a href="${t.href}" class="${active === t.id ? 'active' : ''}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">${t.icon}</svg>${t.label}${t.id === 'tray' && state.trayCount ? `<span class="dot">${state.trayCount}</span>` : ''}</a>`).join('');
  }

  // ------------------------------------------------------------ auth
  function renderAuth(view, mode) {
    renderTop(); renderTabs(null);
    const isSignup = mode === 'signup';
    view.innerHTML = `
      <div class="auth-wrap"><div class="card auth-card">
        <img class="logo-big" src="/static/img/icon-192.png" alt="PostPilot">
        <h1>${isSignup ? 'Create your PostPilot account' : 'Welcome back'}</h1>
        <p class="muted small">${isSignup ? 'New accounts start on the Free plan: 1 client, 3 videos a month and 10 AI scripts a month. Upgrade to Creator or Business anytime.' : 'Log in to manage your clients.'}</p>
        <form id="authForm">
          ${isSignup ? `<div class="field"><label for="a_name">Your name</label><input id="a_name" type="text" autocomplete="name" placeholder="e.g. Max"></div>` : ''}
          <div class="field"><label for="a_email">Email</label><input id="a_email" type="email" required autocomplete="email" placeholder="you@business.com"></div>
          <div class="field"><label for="a_pass">Password</label><input id="a_pass" type="password" required minlength="6" autocomplete="${isSignup ? 'new-password' : 'current-password'}" placeholder="At least 6 characters"></div>
          <div id="authErr" class="banner err hidden"></div>
          <button class="btn block" id="authBtn" type="submit">${isSignup ? 'Create account' : 'Log in'}</button>
        </form>
        <p class="small muted" style="margin:12px 0 0;text-align:center">${isSignup ? 'Already have an account? <a href="#/login">Log in</a>' : 'New to PostPilot? <a href="#/signup">Create an account</a>'} · <a href="/">About PostPilot</a></p>
        <p class="small muted" style="margin:8px 0 0;text-align:center"><a href="/terms">Terms</a> · <a href="/privacy">Privacy</a> · <a href="/data-deletion">Data deletion</a></p>
      </div></div>`;
    $('#authForm').onsubmit = async (ev) => {
      ev.preventDefault();
      const btn = $('#authBtn'), err = $('#authErr');
      btn.disabled = true; btn.textContent = 'Please wait…'; err.classList.add('hidden');
      try {
        const body = { email: $('#a_email').value.trim(), password: $('#a_pass').value };
        if (isSignup) body.name = $('#a_name').value.trim();
        const r = await api(isSignup ? '/api/auth/signup' : '/api/auth/login', { method: 'POST', body });
        state.me = r.user; await refreshTrayCount();
        toast(r.message || 'Logged in', 'ok');
        if (location.hash === '#/clients') render(); else location.hash = '#/clients';
      } catch (e) {
        err.textContent = e.detail || e.message; err.classList.remove('hidden');
        btn.disabled = false; btn.textContent = isSignup ? 'Create account' : 'Log in';
      }
    };
  }

  // ------------------------------------------------------------ clients list
  async function renderClients(view, seq) {
    const r = await api('/api/clients');
    if (seq !== renderSeq) return;
    state.clients = r.clients;
    state.plan = r.plan || state.plan;
    view.innerHTML = `
      <div class="page-head"><div><h1>Your clients</h1><p class="muted small">One profile per business you manage.</p></div>
        <a class="btn" href="#/client/new">+ Add client</a></div>
      ${planBanner(r.plan || state.plan)}
      ${r.clients.length
        ? `<div class="grid">${r.clients.map(clientCard).join('')}</div>`
        : `<div class="card empty"><div class="big">🏢</div><h3>No clients yet</h3><p>Add your first business profile to start finding trends and making videos.</p><a class="btn" href="#/client/new">+ Add your first client</a></div>`}`;
  }
  function clientCard(c) {
    const conns = Object.entries(c.connections || {}).filter(([, v]) => v.connected).map(([k]) => pName(k));
    const desc = c.business_desc || '';
    return `<article class="card">
      <div class="row between"><h3 style="margin:0">${esc(c.name)}</h3><a class="btn soft small" href="#/client/${c.id}/trends">Open →</a></div>
      ${c.niche ? `<div class="row" style="margin-top:6px"><span class="chip brand">${esc(c.niche)}</span></div>` : ''}
      <p class="muted small" style="margin:8px 0">${esc(desc.slice(0, 110))}${desc.length > 110 ? '…' : ''}</p>
      <div class="row small">${(c.platforms || []).map(p => `<span class="chip">${pName(p)}</span>`).join('')}</div>
      <div class="row between small muted" style="margin-top:10px">
        <span>${c.post_count} post${c.post_count === 1 ? '' : 's'}${c.pending_count ? ` · ${c.pending_count} scheduled` : ''}</span>
        ${conns.length ? `<span class="chip ok">Connected: ${conns.join(', ')}</span>` : `<span class="chip off">Tray mode</span>`}
      </div>
    </article>`;
  }

  function ytConnectHtml(c, btnId) {
    const yt = (c && c.connections && c.connections.youtube) || {};
    if (!yt.connectable) return '';
    return yt.oauth
      ? `<div class="row" style="margin-top:8px"><span class="chip ok">YouTube connected</span><button class="btn ghost small" type="button" id="${btnId}">Disconnect YouTube</button></div>`
      : `<div class="row" style="margin-top:8px"><span class="chip off">YouTube not connected</span><a class="btn soft small" href="/api/oauth/youtube/start?client_id=${c.id}">Connect YouTube</a></div>`;
  }
  function bindYtDisconnect(c, btnId) {
    const b = document.getElementById(btnId);
    if (!b || !c) return;
    b.onclick = async () => {
      if (!confirm('Disconnect YouTube for this client?')) return;
      b.disabled = true;
      try {
        const res = await api('/api/oauth/youtube/disconnect', { method: 'POST', body: { client_id: c.id } });
        toast(res.message || 'YouTube disconnected.', 'ok');
        render();
      } catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); b.disabled = false; }
    };
  }

  // ------------------------------------------------------------ client editor
  async function renderClientEdit(view, id, seq) {
    let c = null;
    if (id) { const r = await api('/api/clients/' + id); if (seq !== renderSeq) return; c = r.client; }
    const acc = c ? (c.accounts || {}) : {};
    const plats = c ? (c.platforms || []) : PLATFORMS;
    view.innerHTML = `
      <div class="client-head">
        <a class="back" href="${c ? `#/client/${c.id}/trends` : '#/clients'}">← ${c ? 'Back to ' + esc(c.name) : 'Clients'}</a>
        <h1 style="margin-top:6px">${c ? 'Edit client' : 'Add a client'}</h1>
        <p class="muted small">${c ? 'Update the business profile, voice and accounts.' : 'One profile per business. Any topic or niche works.'}</p>
      </div>
      <form id="clientForm" class="stack">
        <div class="card">
          <div class="field"><label for="f_name">Business name *</label><input id="f_name" type="text" required maxlength="100" value="${esc(c ? c.name : '')}" placeholder="e.g. Ada's Hair Studio"></div>
          <div class="field"><label for="f_desc">What does the business sell?</label><textarea id="f_desc" maxlength="800" placeholder="e.g. Hair styling, braids and natural hair products for women in Lagos">${esc(c ? c.business_desc : '')}</textarea></div>
          <div class="field"><label for="f_niche">Topic / niche *</label><input id="f_niche" type="text" maxlength="120" value="${esc(c ? c.niche : '')}" placeholder="e.g. skincare, anime figures, phone repair, real estate, cooking"><span class="hint">Any topic works. Trends, video ideas and captions are built around this.</span></div>
          <div class="field"><label for="f_style">Writing style and voice</label><textarea id="f_style" maxlength="600" placeholder="e.g. Friendly, bold, short sentences, a little humour, simple English">${esc(c ? c.style : '')}</textarea></div>
        </div>
        <div class="card">
          <div class="row">
            <div class="field grow"><label for="f_tz">Timezone</label><input id="f_tz" type="text" value="${esc(c ? c.timezone : 'Africa/Lagos')}" placeholder="Africa/Lagos"></div>
            <div class="field grow"><label for="f_country">Trend country code</label><input id="f_country" type="text" maxlength="2" value="${esc(c ? c.country : 'NG')}" placeholder="NG"><span class="hint">NG, US, GB, GH, KE…</span></div>
          </div>
          <div class="field"><label for="f_times">Posting times (24h, comma separated)</label><input id="f_times" type="text" value="${esc(c ? c.posting_times : '09:00,18:00')}" placeholder="09:00,18:00"><span class="hint">Used as the default schedule time for new posts.</span></div>
          <div class="field"><label>Platforms</label><div class="checks">${PLATFORMS.map(p => `<label><input type="checkbox" class="f_plat" value="${p}" ${plats.includes(p) ? 'checked' : ''}> ${pName(p)}</label>`).join('')}</div></div>
        </div>
        <div class="card">
          <details>
            <summary>Connected social accounts (optional — leave empty to use the Ready to post tray)</summary>
            <p class="small muted">Paste account IDs and access tokens for this client. Tokens stay on the server, are masked when shown, and are never committed to git. The README explains how to get each one.</p>
            ${c ? ytConnectHtml(c, 'ytDisconnectEdit') : ''}
            <div class="field"><label for="f_ytc">YouTube channel ID</label><input id="f_ytc" type="text" value="${esc(acc.youtube_channel_id || '')}" placeholder="UC…"></div>
            <div class="field"><label for="f_ytt">YouTube access token</label><input id="f_ytt" type="text" value="" placeholder="${esc(acc.youtube_access_token || 'Not set')}" autocomplete="off"></div>
            <div class="field"><label for="f_igu">Instagram business account ID</label><input id="f_igu" type="text" value="${esc(acc.instagram_user_id || '')}" placeholder="1784…"></div>
            <div class="field"><label for="f_igt">Instagram access token</label><input id="f_igt" type="text" value="" placeholder="${esc(acc.instagram_access_token || 'Not set')}" autocomplete="off"></div>
            <div class="field"><label for="f_tto">TikTok open ID</label><input id="f_tto" type="text" value="${esc(acc.tiktok_open_id || '')}" placeholder="Open ID from TikTok login"></div>
            <div class="field"><label for="f_ttt">TikTok access token</label><input id="f_ttt" type="text" value="" placeholder="${esc(acc.tiktok_access_token || 'Not set')}" autocomplete="off"></div>
            <p class="hint">To clear a saved value, type a single dash <b>-</b> in the field and save.</p>
          </details>
        </div>
        <div class="row">
          <button class="btn" type="submit" id="saveClientBtn">${c ? 'Save changes' : 'Create client'}</button>
          <a class="btn ghost" href="${c ? `#/client/${c.id}/trends` : '#/clients'}">Cancel</a>
          ${c ? `<button class="btn danger" type="button" id="delClientBtn" style="margin-left:auto">Delete client</button>` : ''}
        </div>
      </form>`;

    $('#clientForm').onsubmit = async (ev) => {
      ev.preventDefault();
      const btn = $('#saveClientBtn'); btn.disabled = true; btn.textContent = 'Saving…';
      const body = {
        name: $('#f_name').value.trim(), business_desc: $('#f_desc').value.trim(), niche: $('#f_niche').value.trim(),
        style: $('#f_style').value.trim(), timezone: $('#f_tz').value.trim() || 'Africa/Lagos',
        country: ($('#f_country').value.trim() || 'NG').toUpperCase(), posting_times: $('#f_times').value.trim(),
        platforms: $$('.f_plat:checked').map(x => x.value),
        accounts: {
          youtube_channel_id: $('#f_ytc').value.trim(), youtube_access_token: $('#f_ytt').value.trim(),
          instagram_user_id: $('#f_igu').value.trim(), instagram_access_token: $('#f_igt').value.trim(),
          tiktok_open_id: $('#f_tto').value.trim(), tiktok_access_token: $('#f_ttt').value.trim(),
        },
      };
      try {
        const r = c ? await api('/api/clients/' + c.id, { method: 'PUT', body }) : await api('/api/clients', { method: 'POST', body });
        toast(c ? 'Client saved.' : 'Client added. Find trends next.', 'ok');
        state.picked = null; state.makerCopy = null; state.makerPost = null;
        location.hash = `#/client/${r.client.id}/trends`;
      } catch (e) {
        if (e.status !== 402) toast(e.detail || e.message, 'err');
        btn.disabled = false; btn.textContent = c ? 'Save changes' : 'Create client';
      }
    };
    bindYtDisconnect(c, 'ytDisconnectEdit');
    const del = $('#delClientBtn');
    if (del) del.onclick = async () => {
      if (!confirm(`Delete "${c.name}" and all of its posts and videos? This cannot be undone.`)) return;
      try { await api('/api/clients/' + c.id, { method: 'DELETE' }); toast('Client deleted.', 'ok'); state.picked = null; state.makerPost = null; location.hash = '#/clients'; }
      catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); }
    };
  }

  // ------------------------------------------------------------ client page with tabs
  async function renderClient(view, id, tab, seq) {
    const r = await api('/api/clients/' + id);
    if (seq !== renderSeq) return;
    const c = r.client;
    const tabs = [['trends', 'Trends'], ['maker', 'Maker'], ['posts', 'Posts & results'], ['calendar', 'Calendar'], ['report', 'Report']];
    view.innerHTML = `
      <div class="client-head">
        <a class="back" href="#/clients">← Clients</a>
        <h1 style="margin-top:6px">${esc(c.name)}</h1>
        <div class="row">
          ${c.niche ? `<span class="chip brand">${esc(c.niche)}</span>` : ''}
          <span class="chip">Trends: ${esc(c.country)}</span>
          <span class="chip">${esc(c.posting_times)}</span>
          ${Object.entries(c.connections || {}).map(([k, v]) => `<span class="chip ${v.connected ? 'ok' : 'off'}">${pName(k)}: ${v.connected ? 'connected' : 'tray'}</span>`).join('')}
        </div>
        ${ytConnectHtml(c, 'ytDisconnect')}
      </div>
      <div class="subtabs">
        ${tabs.map(([k, l]) => `<a class="subtab ${k === tab ? 'active' : ''}" href="#/client/${c.id}/${k}">${l}</a>`).join('')}
        <a class="subtab" href="#/client/${c.id}/edit">Edit</a>
      </div>
      <div id="tabBody"><div class="card empty">Loading…</div></div>`;
    bindYtDisconnect(c, 'ytDisconnect');
    const body = $('#tabBody');
    if (tab === 'trends') return renderTrends(body, c, seq);
    if (tab === 'maker') return renderMaker(body, c, seq);
    if (tab === 'posts') return renderClientPosts(body, c, seq);
    if (tab === 'calendar') return renderCalendar(body, c, seq);
    if (tab === 'report') return renderReport(body, c, seq);
    location.hash = `#/client/${c.id}/trends`;
  }

  // ------------------------------------------------------------ trends tab
  function trendCard(t, i) {
    const m = t.music || {};
    return `<article class="card trend">
      <div class="row between"><span class="chip brand">${esc(t.source_label)}</span><span class="heat">🔥 ${esc(t.heat || '')}</span></div>
      <h3>${esc(t.title)}</h3>
      <p class="why"><b>Why it's rising:</b> ${esc(t.why_rising)}</p>
      <p class="idea"><b>Video idea:</b> ${esc(t.video_idea)}</p>
      <div class="music"><span>🎵</span><span><b>${esc(m.title || '')}</b> · ${esc(m.artist || '')} · ${esc(m.bpm || 120)} BPM · ${esc(t.mood || '')}${m.url ? ` · <a href="${esc(m.url)}" target="_blank" rel="noopener">audio</a>` : ''}${m.search_url ? ` · <a href="${esc(m.search_url)}" target="_blank" rel="noopener">free library</a>` : ''}</span></div>
      <div class="row between"><button class="btn small" data-pick="${i}">Use in Maker →</button>${t.link ? `<a class="small" href="${esc(t.link)}" target="_blank" rel="noopener">Source ↗</a>` : ''}</div>
    </article>`;
  }
  async function renderTrends(body, c, seq, refresh) {
    body.innerHTML = `<div class="card empty"><span class="spinner" style="border-color:#ddd;border-top-color:#4f46e5"></span> Finding trends for “${esc(c.niche || 'your topic')}”…</div>`;
    let data;
    try { data = await api(`/api/clients/${c.id}/trends${refresh ? '?refresh=1' : ''}`); }
    catch (e) { if (seq === renderSeq) body.innerHTML = `<div class="banner err">${esc(e.detail || e.message)}</div>`; return; }
    if (seq !== renderSeq) return;
    state.trends = data.trends;
    body.innerHTML = `
      <div class="row between" style="margin-bottom:8px">
        <div class="small muted">Topic: <b>${esc(data.niche)}</b> · Region: <b>${esc(data.geo)}</b> · ${data.cached ? 'cached' : 'fresh'} ${esc(fmtDT(data.fetched_at))}</div>
        <button class="btn ghost small" id="refreshTrends">↻ Refresh</button>
      </div>
      <div class="sources">
        ${data.sources.map(s => `<span class="chip ${s.ok ? 'ok' : 'off'}" title="${esc(s.note || '')}">${s.ok ? '✓' : '–'} ${esc(s.name)}${s.ok ? ` (${s.count})` : ''}</span>`).join('')}
        <span class="chip ok" title="Always available, any niche">✓ Curated ideas (4)</span>
      </div>
      <div class="stack">${data.trends.map(trendCard).join('')}</div>`;
    const rb = $('#refreshTrends');
    if (rb) rb.onclick = () => { rb.disabled = true; rb.textContent = 'Refreshing…'; renderTrends(body, c, seq, 1); };
    $$('[data-pick]', body).forEach(b => {
      b.onclick = () => {
        state.picked = Object.assign({}, data.trends[Number(b.dataset.pick)], { client_id: c.id });
        state.makerCopy = null; state.makerPost = null;
        location.hash = `#/client/${c.id}/maker`;
      };
    });
  }

  // ------------------------------------------------------------ maker tab
  function radioSource() { const r = $('input[name=msrc]:checked'); return r ? r.value : 'upload'; }

  function renderMaker(body, c, seq) {
    const post = state.makerPost && state.makerPost.client_id === c.id ? state.makerPost : null;
    if (post) return renderMakerResult(body, c, post, seq);
    const picked = state.picked && state.picked.client_id === c.id ? state.picked : null;
    const copy = state.makerCopy;
    const plats = (c.platforms && c.platforms.length) ? c.platforms : PLATFORMS;
    const bpm = (picked && picked.music && picked.music.bpm) || 120;
    const initTitle = (copy && copy.title) || (picked && picked.title) || '';
    let initCaption = (picked && picked.title) || '';
    if (copy && copy.platforms && copy.platforms.tiktok && copy.platforms.tiktok.caption) {
      initCaption = copy.platforms.tiktok.caption.split(/\n/)[0].slice(0, 120);
    }
    body.innerHTML = `
      ${picked
        ? `<div class="banner info"><b>Trend picked:</b> ${esc(picked.title)}<br><span class="small">${esc(picked.video_idea || '')}</span> <button class="btn ghost small" id="clearPick" style="margin-left:6px">Clear</button></div>`
        : `<div class="banner info">Tip: pick a trend in the <a href="#/client/${c.id}/trends"><b>Trends</b> tab</a> first to fill the idea and music for you. You can also make a video without one.</div>`}
      <div class="card">
        <h3>1 · Idea &amp; captions</h3>
        <div class="field"><label for="m_title">Video title *</label><input id="m_title" type="text" maxlength="140" value="${esc(initTitle)}" placeholder="e.g. 3 mistakes people make when buying ${esc(c.niche || 'this')}"></div>
        <div class="field"><label for="m_caption">On-screen caption (text over the video)</label><textarea id="m_caption" maxlength="240" placeholder="Short line shown at the bottom of the video">${esc(initCaption)}</textarea></div>
        <div class="field"><label for="m_template">Template</label>
          <select id="m_template">
            <option value="">Auto (by niche)</option>
            <option value="repair">Phone / computer repair</option>
            <option value="salon">Salon / beauty</option>
            <option value="food">Food / restaurant</option>
            <option value="faceless">Faceless explainer</option>
          </select></div>
        <div class="field"><label><input type="checkbox" id="m_voiceover" style="width:auto;accent-color:var(--brand)"> Add AI voiceover (Kokoro) + word-timed captions</label></div>
        <div class="row"><button class="btn soft" id="autoCopy" type="button">✨ Auto-write captions &amp; hashtags</button><span class="small muted" id="copySrc">${copy ? `Copy by: ${esc(copy.source)}` : 'Plain template works without any key.'}</span></div>
        <div id="copyFields" class="${copy ? '' : 'hidden'}" style="margin-top:12px">
          ${plats.map(p => `<div class="field"><label for="cp_${p}">${pName(p)} caption + hashtags</label><textarea id="cp_${p}" data-copyplat="${p}"></textarea></div>`).join('')}
        </div>
      </div>
      <div class="card">
        <h3>2 · Video source &amp; music</h3>
        <div class="checks" style="margin-bottom:12px">
          <label><input type="radio" name="msrc" value="upload" checked> Upload a clip</label>
          <label><input type="radio" name="msrc" value="sample"> Use the free sample clip</label>
        </div>
        <div class="field" id="uploadField"><label for="m_file">Clip file (MP4/MOV/WebM, up to 200 MB)</label><input id="m_file" type="file" accept="video/*"></div>
        <div class="field"><label>Length: <b id="durOut">20</b> seconds (15–30)</label>
          <div class="range-row"><span class="small muted">15s</span><input id="m_dur" type="range" min="15" max="30" step="1" value="20"><span class="small muted">30s</span></div></div>
        <div class="field"><label><input type="checkbox" id="m_beat" checked style="width:auto;accent-color:var(--brand)"> Beat-synced cuts (flash cuts on the beat)</label></div>
        <div class="field"><label for="m_music">Music</label>
          <select id="m_music">
            <option value="auto">Auto — ${picked && picked.music ? esc(picked.music.title + ' · ' + picked.music.artist + ' · ' + picked.music.bpm + ' BPM') : 'built-in beat ' + bpm + ' BPM'}</option>
            <option value="beat">Built-in beat ${bpm} BPM (generated locally, always free)</option>
            <option value="original">Keep the clip's original audio</option>
          </select></div>
        <button class="btn block" id="makeBtn">🎬 Make video (15–30s vertical)</button>
        <p class="hint" style="margin-top:8px">Rendering takes about 20–30 seconds. Output: 1080×1920 MP4 with title card, caption, music and beat cuts.</p>
        <p class="hint" id="renderHint">Renderer: ${((state.meta && state.meta.render) || {}).browser_worker ? 'browser render worker' : 'server ffmpeg (BROWSER_RENDER_URL is not set)'}.</p>
      </div>`;

    if (copy) plats.forEach(p => {
      const v = (copy.platforms || {})[p] || {};
      const el = $(`#cp_${p}`);
      if (el) el.value = [v.caption || v.description || '', v.hashtags || ''].filter(Boolean).join('\n\n');
    });
    const dur = $('#m_dur');
    if (dur) dur.oninput = () => { $('#durOut').textContent = dur.value; };
    $$('input[name=msrc]', body).forEach(r => { r.onchange = () => { $('#uploadField').classList.toggle('hidden', radioSource() === 'sample'); }; });
    const cp = $('#clearPick');
    if (cp) cp.onclick = () => { state.picked = null; state.makerCopy = null; renderMaker(body, c, seq); };

    function collectCopy() {
      const base = state.makerCopy ? JSON.parse(JSON.stringify(state.makerCopy)) : { title: $('#m_title').value.trim(), platforms: {} };
      base.platforms = base.platforms || {};
      let any = false;
      for (const p of plats) {
        const el = $(`#cp_${p}`);
        if (!el || !el.value.trim()) continue;
        any = true;
        const lines = el.value.split('\n').map(s => s.trim()).filter(Boolean);
        let hashtags = '';
        const rest = lines.slice();
        if (rest.length && /^#\S+(\s+#\S+)*$/.test(rest[rest.length - 1])) hashtags = rest.pop();
        const text = rest.join('\n\n');
        const prev = base.platforms[p] || {};
        base.platforms[p] = {
          title: prev.title || (p === 'youtube' ? $('#m_title').value.trim() : ''),
          caption: text,
          description: p === 'youtube' ? text : (prev.description || text),
          hashtags,
        };
      }
      if (!base.title) base.title = $('#m_title').value.trim();
      return any ? base : null;
    }

    $('#autoCopy').onclick = async () => {
      const btn = $('#autoCopy');
      btn.disabled = true; btn.innerHTML = '<span class="spinner" style="border-color:#ccc;border-top-color:#4f46e5"></span> Writing…';
      try {
        const title = $('#m_title').value.trim() || (picked && picked.title) || '';
        const r = await api('/api/copy', { method: 'POST', body: { client_id: c.id, trend: (picked && picked.title) || '', title, video_idea: (picked && picked.video_idea) || '', template: $('#m_template').value } });
        if (seq !== renderSeq) return;
        state.makerCopy = r;
        if (!$('#m_title').value.trim()) $('#m_title').value = r.title || title;
        $('#copyFields').classList.remove('hidden');
        $('#copySrc').textContent = 'Copy by: ' + r.source;
        plats.forEach(p => {
          const v = (r.platforms || {})[p] || {};
          const el = $(`#cp_${p}`);
          if (el) el.value = [v.caption || v.description || '', v.hashtags || ''].filter(Boolean).join('\n\n');
        });
        if (!$('#m_caption').value.trim()) {
          const first = ((r.platforms || {}).tiktok || {}).caption || title;
          $('#m_caption').value = first.split(/\n/)[0].split(/(?<=[.!?])\s/)[0].slice(0, 140);
        }
        toast('Captions written. Edit them if you like.', 'ok');
      } catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); }
      finally { btn.disabled = false; btn.innerHTML = '✨ Auto-write captions &amp; hashtags'; }
    };

    $('#makeBtn').onclick = async () => {
      const title = $('#m_title').value.trim();
      if (!title) return toast('Add a video title first.', 'err');
      const srcMode = radioSource();
      const fi = $('#m_file');
      if (srcMode === 'upload' && (!fi.files || !fi.files.length)) return toast('Choose a clip file or pick the free sample clip.', 'err');
      const copyData = collectCopy();
      const fd = new FormData();
      fd.append('client_id', c.id);
      fd.append('title', title);
      fd.append('caption', $('#m_caption').value.trim() || title);
      fd.append('duration', dur.value);
      fd.append('beat_cuts', $('#m_beat').checked ? 'true' : 'false');
      const mm = $('#m_music').value;
      fd.append('music_mode', mm === 'original' ? 'original' : 'auto');
      fd.append('music_url', (mm === 'auto' && picked && picked.music && picked.music.url) ? picked.music.url : '');
      fd.append('bpm', String(bpm));
      fd.append('trend', (picked && picked.title) || '');
      fd.append('copy_json', JSON.stringify(copyData || {}));
      fd.append('source', srcMode);
      fd.append('template', $('#m_template').value);
      fd.append('voiceover', $('#m_voiceover').checked ? 'true' : 'false');
      fd.append('voiceover_text', $('#m_caption').value.trim() || title);
      if (srcMode === 'upload') fd.append('file', fi.files[0]);
      const btn = $('#makeBtn');
      btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Making video… about 25 seconds';
      try {
        const r = await api('/api/maker', { method: 'POST', body: fd });
        if (seq !== renderSeq) return;
        state.makerPost = r.post;
        state.makerRender = r.renderer || '';
        if (r.post.copy && r.post.copy.platforms) state.makerCopy = r.post.copy;
        toast('Video is ready. ' + (r.renderer === 'browser' ? 'Rendered by the browser worker.' : 'Rendered by server ffmpeg.'), 'ok');
        renderMakerResult(body, c, r.post, seq);
      } catch (e) {
        if (e.status !== 402) toast(e.detail || e.message, 'err');
        btn.disabled = false; btn.innerHTML = '🎬 Make video (15–30s vertical)';
      }
    };
  }

  function renderMakerResult(body, c, post, seq) {
    const plats = (c.platforms && c.platforms.length) ? c.platforms : PLATFORMS;
    const canPost = ['ready', 'scheduled', 'due', 'failed'].includes(post.status);
    body.innerHTML = `
      <div class="card">
        <div class="row between"><h3 style="margin:0">Video ready 🎉</h3><span class="badge st-${post.status}">${statusLabel(post.status)}</span></div>
        <div class="video-frame" style="margin:12px 0"><video controls playsinline preload="metadata" poster="${post.thumb_url || ''}" src="${post.media_url}"></video></div>
        <p class="small muted">${esc(post.title)}<br>${Math.round(post.duration || 0)}s · 1080×1920 · ${esc(post.music || '')}${post.bpm ? ` · ${post.bpm} BPM beat sync` : ''}${state.makerRender ? ` · rendered by ${state.makerRender === 'browser' ? 'browser worker' : 'server ffmpeg'}` : ''}${post.scheduled_at ? `<br><b>Scheduled:</b> ${esc(fmtDT(post.scheduled_at))} on ${pName(post.platform)}` : ''}${post.published_at ? `<br><b>Posted:</b> ${esc(fmtDT(post.published_at))}` : ''}</p>
        <div class="row"><a class="btn" href="${post.download_url}" download>⬇ Download MP4</a><button class="btn ghost" id="makeAnother">Make another</button><a class="btn ghost" href="#/client/${c.id}/posts">All posts</a></div>
        ${post.error ? `<p class="small" style="color:var(--warn);margin:10px 0 0">${esc(post.error)}</p>` : ''}
      </div>
      ${canPost ? `
      <div class="card">
        <h3>Post it</h3>
        <div class="row">
          <div class="field grow"><label for="p_platform">Platform</label><select id="p_platform">${plats.map(p => `<option value="${p}" ${p === post.platform ? 'selected' : ''}>${pName(p)}${(c.connections || {})[p] && c.connections[p].connected ? ' (connected)' : ' (tray)'}</option>`).join('')}</select></div>
          <div class="field grow"><label for="p_when">Schedule time</label><input id="p_when" type="datetime-local" value="${toLocalInput(nextPostTime(c.posting_times))}"></div>
        </div>
        <div class="row">
          <button class="btn" id="schedBtn">🗓 Schedule</button>
          <button class="btn soft" id="publishBtn">🚀 Publish now</button>
        </div>
        <p class="hint" style="margin-top:8px">Not connected yet? “Publish now” puts the post in the <b>Ready to post tray</b> with a download link and captions to copy.</p>
      </div>` : post.status === 'ready_to_post'
        ? `<div class="banner warn"><b>In the Ready to post tray.</b> The account is not connected. <a href="#/tray"><b>Open the tray →</b></a></div>`
        : post.status === 'published' ? `<div class="banner ok"><b>Published.</b> See stats in Posts &amp; results.</div>` : ''}
      ${renderCopyDetails(post, false)}`;
    bindCopy(body);
    const ma = $('#makeAnother');
    if (ma) ma.onclick = () => { state.makerPost = null; state.makerCopy = null; state.makerRender = ''; state.picked = null; renderMaker(body, c, seq); };
    const sb = $('#schedBtn');
    if (sb) sb.onclick = async () => {
      const platform = $('#p_platform').value, when = $('#p_when').value;
      if (!when) return toast('Pick a date and time.', 'err');
      sb.disabled = true; sb.textContent = 'Scheduling…';
      try {
        const r = await api(`/api/posts/${post.id}/schedule`, { method: 'POST', body: { platform, scheduled_at: new Date(when).toISOString() } });
        state.makerPost = r.post;
        toast(`Scheduled for ${fmtDT(r.post.scheduled_at)} on ${pName(r.post.platform)}. The scheduler marks it due at that time.`, 'ok');
        renderMakerResult(body, c, r.post, seq);
      } catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); sb.disabled = false; sb.textContent = '🗓 Schedule'; }
    };
    const pb = $('#publishBtn');
    if (pb) pb.onclick = async () => {
      const platform = $('#p_platform').value;
      pb.disabled = true; pb.innerHTML = '<span class="spinner"></span> Publishing…';
      try {
        const r = await api(`/api/posts/${post.id}/publish`, { method: 'POST', body: { platform } });
        state.makerPost = r.post;
        if (r.tray) { await refreshTrayCount(); toast('Moved to the Ready to post tray. Download it and copy the captions there.', 'ok'); renderTabs('clients'); }
        else toast(r.message, r.ok ? 'ok' : 'err');
        renderMakerResult(body, c, r.post, seq);
      } catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); pb.disabled = false; pb.textContent = '🚀 Publish now'; }
    };
  }

  // ------------------------------------------------------------ calendar tab
  function monthLabel(month) {
    const [y, m] = month.split('-').map(Number);
    return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' });
  }
  function shiftMonth(month, delta) {
    const [y, m] = month.split('-').map(Number);
    const d = new Date(Date.UTC(y, m - 1 + delta, 1));
    return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}`;
  }
  async function renderCalendar(body, c, seq, month, selectedDay) {
    const nowMonth = new Date().toISOString().slice(0, 7);
    month = month || nowMonth;
    let data;
    try { data = await api(`/api/calendar?client_id=${c.id}&month=${encodeURIComponent(month)}`); }
    catch (e) { if (seq === renderSeq) body.innerHTML = `<div class="banner err">${esc(e.detail || e.message)}</div>`; return; }
    if (seq !== renderSeq) return;
    const [y, m] = month.split('-').map(Number);
    const firstDow = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7; // Monday first
    const daysInMonth = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const today = new Date().toISOString().slice(0, 10);
    const dayKeys = Object.keys(data.days || {}).sort();
    let sel = selectedDay || (dayKeys.includes(today) ? today : dayKeys[0]) || '';
    const cells = [];
    for (let i = 0; i < firstDow; i++) cells.push('<span class="cal-blank"></span>');
    for (let d = 1; d <= daysInMonth; d++) {
      const key = `${month}-${String(d).padStart(2, '0')}`;
      const items = (data.days || {})[key] || [];
      const count = b => items.filter(x => x.bucket === b).length;
      const s = count('scheduled'), p = count('posted'), f = count('failed');
      const dots = [
        s ? `<span class="cal-dot scheduled">${s}</span>` : '',
        p ? `<span class="cal-dot posted">${p}</span>` : '',
        f ? `<span class="cal-dot failed">${f}</span>` : '',
      ].join('');
      cells.push(`<button type="button" class="cal-cell ${key === today ? 'today' : ''} ${key === sel ? 'sel' : ''}" data-day="${key}"><span class="cal-num">${d}</span><span class="cal-dots">${dots}</span></button>`);
    }
    body.innerHTML = `
      <div class="card">
        <div class="row between">
          <button class="btn ghost small" id="calPrev">←</button>
          <b>${esc(monthLabel(month))}</b>
          <button class="btn ghost small" id="calNext">→</button>
        </div>
        <div class="cal-week">${['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map(x => `<span>${x}</span>`).join('')}</div>
        <div class="cal-grid">${cells.join('')}</div>
        <div class="row small muted" style="margin-top:8px">
          <span><span class="cal-dot scheduled">•</span> Scheduled</span>
          <span><span class="cal-dot posted">•</span> Posted</span>
          <span><span class="cal-dot failed">•</span> Failed</span>
          <span style="margin-left:auto">${data.total} post${data.total === 1 ? '' : 's'} this month</span>
        </div>
      </div>
      <div class="card" id="calDay"></div>`;
    const dayEl = $('#calDay');
    function paintDay() {
      $$('.cal-cell', body).forEach(b => b.classList.toggle('sel', b.dataset.day === sel));
      if (!sel) { dayEl.innerHTML = '<p class="small muted" style="margin:0">Tap a day to see its posts.</p>'; return; }
      const items = (data.days || {})[sel] || [];
      const niceDate = new Date(sel + 'T00:00:00Z').toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
      dayEl.innerHTML = `<h3>${esc(niceDate)}</h3>` + (items.length
        ? `<div class="stack">${items.map(x => `<div class="cal-item">
            <div class="row between"><b class="small">${esc(x.title || 'Untitled')}</b><span class="badge st-${x.bucket === 'posted' ? 'published' : x.bucket === 'failed' ? 'failed' : 'scheduled'}">${esc(statusLabel(x.status))}</span></div>
            <div class="row small muted" style="margin-top:4px"><span>${pName(x.platform)}</span><span>${esc(x.client_name || '')}</span><span>${esc(fmtDT(x.at))}</span></div>
            ${x.error ? `<p class="small" style="color:var(--warn);margin:4px 0 0">${esc(x.error)}</p>` : ''}
          </div>`).join('')}</div>`
        : '<p class="small muted" style="margin:0">No posts on this day.</p>');
    }
    paintDay();
    $$('.cal-cell', body).forEach(b => { b.onclick = () => { sel = b.dataset.day; paintDay(); }; });
    $('#calPrev').onclick = () => renderCalendar(body, c, seq, shiftMonth(month, -1));
    $('#calNext').onclick = () => renderCalendar(body, c, seq, shiftMonth(month, 1));
  }

  // ------------------------------------------------------------ weekly report tab
  function shiftYmd(ymd, deltaDays) {
    const d = new Date(ymd + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() + deltaDays);
    return d.toISOString().slice(0, 10);
  }
  async function renderReport(body, c, seq, start) {
    let r;
    try { r = await api(`/api/clients/${c.id}/report${start ? '?start=' + encodeURIComponent(start) : ''}`); }
    catch (e) { if (seq === renderSeq) body.innerHTML = `<div class="banner err">${esc(e.detail || e.message)}</div>`; return; }
    if (seq !== renderSeq) return;
    const top = r.top_post;
    body.innerHTML = `
      <div class="card">
        <div class="row between">
          <div><b>${esc(r.start)} to ${esc(r.end)}</b><br><span class="small muted">Weekly report for ${esc(r.client_name)}.</span></div>
        </div>
        <div class="row" style="margin-top:10px">
          <button class="btn ghost small" id="repPrev">← Previous week</button>
          <button class="btn ghost small" id="repNext">Next week →</button>
        </div>
      </div>
      <div class="tiles" style="margin:12px 0">
        <div class="tile"><b>${r.posts_made}</b><span>Posts made</span></div>
        <div class="tile"><b>${r.videos_made}</b><span>Videos made</span></div>
        <div class="tile"><b>${r.posts_failed}</b><span>Posts failed</span></div>
        <div class="tile"><b>${top ? fmtNum(top.views) : '—'}</b><span>Top post views</span></div>
      </div>
      <div class="card"><h3>Summary</h3><p style="margin:0">${esc(r.summary)}</p></div>
      <div class="card"><h3>Top post by views</h3>${top
        ? `<p style="margin:0"><b>${esc(top.title || 'Untitled')}</b> · ${pName(top.platform)}<br><span class="small muted">${fmtNum(top.views)} views · ${fmtNum(top.likes)} likes · ${fmtNum(top.comments)} comments${top.published_at ? ' · ' + esc(fmtDT(top.published_at)) : ''}</span></p>`
        : '<p class="small muted" style="margin:0">Views data is not available yet. Post a video and tap Refresh stats in Posts &amp; results to fill this in.</p>'}</div>`;
    $('#repPrev').onclick = () => renderReport(body, c, seq, shiftYmd(r.start, -7));
    $('#repNext').onclick = () => renderReport(body, c, seq, shiftYmd(r.start, 7));
  }

  // ------------------------------------------------------------ posts & results tab
  function approvalBlock(p) {
    const a = p.approval || {};
    const active = !!a.link_active;
    if (!active && !a.status) {
      return `<div class="row" style="margin-top:8px"><button class="btn soft small" data-act="approval-new" data-id="${p.id}">🔗 Approval link</button></div>`;
    }
    const chip = a.status === 'approved' ? '<span class="chip ok">Client approved</span>'
      : a.status === 'changes' ? '<span class="chip warn">Changes requested</span>'
        : (active ? '<span class="chip">Waiting for client</span>' : '<span class="chip off">Link revoked</span>');
    const url = active && a.token ? `${location.origin}/approve/${a.token}` : '';
    return `<div class="approval-box">
      <div class="row between"><b class="small">Client approval</b>${chip}</div>
      ${a.note ? `<p class="small" style="margin:6px 0 0"><b>Client note:</b> ${esc(a.note)}</p>` : ''}
      ${a.decided_at ? `<p class="small muted" style="margin:4px 0 0">Answered ${esc(fmtDT(a.decided_at))}</p>` : ''}
      ${url ? `<div class="copybox" style="margin:6px 0">${esc(url)}</div>
        <div class="row"><button class="btn ghost small" data-copy="${esc(url)}">Copy link</button>
          <a class="btn ghost small" href="${esc(url)}" target="_blank" rel="noopener">Open page</a>
          <button class="btn soft small" data-act="approval-new" data-id="${p.id}">New link</button>
          <button class="btn danger small" data-act="approval-revoke" data-id="${p.id}">Revoke</button></div>`
        : `<div class="row" style="margin-top:6px"><button class="btn soft small" data-act="approval-new" data-id="${p.id}">Create new link</button></div>`}
    </div>`;
  }
  function postCard(p) {
    const st = p.stats || {};
    const hasStats = p.status === 'published' || p.status === 'posted_manual';
    return `<article class="card post-card">
      ${p.thumb_url ? `<img class="post-thumb" src="${p.thumb_url}" alt="">` : `<div class="post-thumb"></div>`}
      <div class="post-body">
        <div class="title">${esc(p.title)}</div>
        <div class="row" style="margin-top:4px">
          <span class="chip">${pName(p.platform)}</span>
          <span class="badge st-${p.status}">${statusLabel(p.status)}</span>
          ${p.status === 'scheduled' && p.scheduled_at ? `<span class="small muted">${esc(fmtDT(p.scheduled_at))}</span>` : ''}
          ${p.published_at ? `<span class="small muted">${esc(fmtDT(p.published_at))}</span>` : ''}
        </div>
        ${p.error ? `<p class="small" style="color:var(--warn);margin:6px 0 0">${esc(p.error)}</p>` : ''}
        ${hasStats ? `<div class="stats-line"><span>👁 <b>${fmtNum(st.views || 0)}</b> views</span><span>❤ <b>${fmtNum(st.likes || 0)}</b> likes</span><span>💬 <b>${fmtNum(st.comments || 0)}</b> comments</span></div>` : ''}
        <div class="row" style="margin-top:8px">
          ${p.download_url ? `<a class="btn ghost small" href="${p.download_url}" download>⬇ Download</a>` : ''}
          ${['scheduled', 'due', 'ready', 'failed'].includes(p.status) ? `<button class="btn soft small" data-act="publish" data-id="${p.id}">Publish now</button>` : ''}
          <button class="btn danger small" data-act="delete" data-id="${p.id}">Delete</button>
        </div>
        ${approvalBlock(p)}
        ${renderCopyDetails(p, false)}
      </div>
    </article>`;
  }

  async function renderClientPosts(body, c, seq) {
    let r;
    try { r = await api(`/api/clients/${c.id}/results`); }
    catch (e) { if (seq === renderSeq) body.innerHTML = `<div class="banner err">${esc(e.detail || e.message)}</div>`; return; }
    if (seq !== renderSeq) return;
    const s = r.summary;
    const failed = r.posts.filter(p => p.status === 'failed').length;
    body.innerHTML = `
      <div class="tiles" style="margin-bottom:12px">
        <div class="tile"><b>${s.total}</b><span>Total posts</span></div>
        <div class="tile"><b>${s.published}</b><span>Published</span></div>
        <div class="tile"><b>${s.scheduled + s.due}</b><span>Scheduled / due</span></div>
        <div class="tile"><b>${s.tray + s.ready}</b><span>Ready to post</span></div>
        <div class="tile"><b>${fmtNum(s.views)}</b><span>Views</span></div>
        <div class="tile"><b>${fmtNum(s.likes)}</b><span>Likes</span></div>
        <div class="tile"><b>${fmtNum(s.comments)}</b><span>Comments</span></div>
        <div class="tile"><b>${failed}</b><span>Failed</span></div>
      </div>
      <div class="row between" style="margin-bottom:10px">
        <div class="small muted" style="flex:1 1 220px">Results: what was posted and the views, likes and comments the platform API returns. Stats appear after a post is published.</div>
        <button class="btn ghost small" id="refreshStats">↻ Refresh stats</button>
      </div>
      ${r.posts.length
        ? `<div class="stack">${r.posts.map(postCard).join('')}</div>`
        : `<div class="card empty"><div class="big">🎬</div><h3>No posts yet</h3><p>Make your first video in the Maker tab.</p><a class="btn" href="#/client/${c.id}/maker">Open Maker</a></div>`}`;
    bindCopy(body);
    $('#refreshStats').onclick = async () => {
      const btn = $('#refreshStats'); btn.disabled = true; btn.textContent = 'Refreshing…';
      try { const res = await api(`/api/clients/${c.id}/results/refresh`, { method: 'POST' }); toast(res.message, 'ok'); renderClientPosts(body, c, seq); }
      catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); btn.disabled = false; btn.textContent = '↻ Refresh stats'; }
    };
    body.onclick = async (ev) => {
      const btn = ev.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act, id = Number(btn.dataset.id);
      const p = r.posts.find(x => x.id === id);
      if (act === 'approval-new' || act === 'approval-revoke') {
        btn.disabled = true;
        try {
          const res = await api(`/api/posts/${id}/approval-link`, { method: act === 'approval-revoke' ? 'DELETE' : 'POST' });
          toast(res.message, 'ok');
          renderClientPosts(body, c, seq);
        } catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); btn.disabled = false; }
        return;
      }
      if (act === 'publish' && p) {
        btn.disabled = true; btn.textContent = 'Publishing…';
        try {
          const res = await api(`/api/posts/${id}/publish`, { method: 'POST', body: { platform: p.platform } });
          if (res.tray) { await refreshTrayCount(); toast('Moved to the Ready to post tray.', 'ok'); renderTabs('clients'); }
          else toast(res.message, res.ok ? 'ok' : 'err');
          renderClientPosts(body, c, seq);
        } catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); btn.disabled = false; btn.textContent = 'Publish now'; }
      } else if (act === 'delete') {
        if (!confirm('Delete this post and its video file?')) return;
        try { await api(`/api/posts/${id}`, { method: 'DELETE' }); toast('Post deleted.', 'ok'); renderClientPosts(body, c, seq); }
        catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); }
      }
    };
  }

  // ------------------------------------------------------------ tray
  function trayCard(p) {
    return `<article class="card">
      <div class="row between">
        <div><b>${esc(p.title)}</b><br><span class="small muted">${esc(p.client_name || '')} · ${Math.round(p.duration || 0)}s · ${esc(p.music || '')}</span></div>
        <div class="row"><span class="chip">${pName(p.platform)}</span><span class="badge st-${p.status}">${statusLabel(p.status)}</span></div>
      </div>
      ${p.error ? `<p class="small" style="color:var(--warn);margin:8px 0 0">${esc(p.error)}</p>` : ''}
      <div class="row" style="margin-top:10px">
        ${p.download_url ? `<a class="btn small" href="${p.download_url}" download>⬇ Download MP4</a>` : ''}
        <button class="btn soft small" data-act="mark" data-id="${p.id}">✓ Mark as posted</button>
        <button class="btn danger small" data-act="delete" data-id="${p.id}">Delete</button>
      </div>
      <details style="margin-top:10px"><summary class="small">Preview video</summary>
        <div class="video-frame" style="margin-top:8px"><video controls playsinline preload="metadata" poster="${p.thumb_url || ''}" src="${p.media_url}"></video></div></details>
      ${renderCopyDetails(p, true)}`;
  }
  async function renderTray(view, seq) {
    const r = await api('/api/tray');
    if (seq !== renderSeq) return;
    state.trayCount = r.posts.length;
    renderTabs('tray');
    const posts = r.posts;
    view.innerHTML = `
      <div class="page-head"><div><h1>Ready to post tray</h1><p class="muted small">Posts waiting for a connected account. Download the video, copy a caption, post it by hand, then mark it as posted.</p></div></div>
      ${posts.length
        ? `<div class="stack">${posts.map(trayCard).join('')}</div>`
        : `<div class="card empty"><div class="big">📥</div><h3>The tray is empty</h3><p>When you publish a post and the client's account is not connected yet, it lands here with a download link and captions to copy.</p><a class="btn" href="#/clients">Go to clients</a></div>`}`;
    bindCopy(view);
    view.onclick = async (ev) => {
      const btn = ev.target.closest('[data-act]');
      if (!btn) return;
      const id = Number(btn.dataset.id);
      if (btn.dataset.act === 'mark') {
        btn.disabled = true;
        try { await api(`/api/posts/${id}/mark-posted`, { method: 'POST' }); toast('Marked as posted by hand.', 'ok'); state.trayCount = Math.max(0, state.trayCount - 1); renderTray(view, seq); }
        catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); btn.disabled = false; }
      } else if (btn.dataset.act === 'delete') {
        if (!confirm('Delete this post and its video file?')) return;
        try { await api(`/api/posts/${id}`, { method: 'DELETE' }); toast('Post deleted.', 'ok'); state.trayCount = Math.max(0, state.trayCount - 1); renderTray(view, seq); }
        catch (e) { if (e.status !== 402) toast(e.detail || e.message, 'err'); }
      }
    };
  }

  // ------------------------------------------------------------ pricing
  function planCard(plan, current, unlimited, testMode, canSim, codeOk) {
    const isCurrent = current === plan.slug;
    const price = plan.price_ngn
      ? `₦${Number(plan.price_ngn).toLocaleString()}<span class="muted" style="font-size:.95rem;font-weight:600"> / month</span>`
      : `₦0<span class="muted" style="font-size:.95rem;font-weight:600"> / month</span>`;
    let action = '';
    if (unlimited) action = `<button class="btn ghost block" disabled>Owner: unlimited</button>`;
    else if (isCurrent) action = `<button class="btn ghost block" disabled>Current plan</button>`;
    else if (plan.slug === 'free') action = `<p class="small muted" style="margin:0">Your paid plan includes more than Free.</p>`;
    else if (testMode && canSim) action = `<button class="btn block" data-sim="${plan.slug}">Simulate ${esc(plan.name)} payment</button>`;
    else if (testMode) action = `<button class="btn ghost block" disabled>Payments not set up yet</button>`;
    else if (!codeOk) action = `<button class="btn ghost block" disabled>Plan code not set yet</button><p class="hint" style="margin-top:6px">Set PAYSTACK_PLAN_${plan.slug.toUpperCase()} on the server, then reload.</p>`;
    else action = `<button class="btn block" data-buy="${plan.slug}">${current === 'free' ? 'Upgrade' : 'Switch'} to ${esc(plan.name)}</button>`;
    return `<div class="card plan ${isCurrent ? 'current' : ''}">
      <div class="row between"><span class="cur">${esc(plan.name)}</span>${isCurrent ? '<span class="chip brand">Your plan</span>' : ''}</div>
      <div class="price">${price}</div>
      <ul>
        <li><b>${plan.clients}</b> client${plan.clients === 1 ? '' : 's'}</li>
        <li><b>${plan.videos}</b> videos a month</li>
        <li><b>${plan.ai}</b> AI scripts a month</li>
        <li>Trends, video maker, captions</li>
        <li>Scheduling, tray and results</li>
        <li>Approval links, calendar, weekly report</li>
      </ul>
      <p class="hint" style="margin:0 0 10px">${plan.price_ngn ? 'Billed monthly with Paystack. Pay in Naira.' : 'No card needed.'}</p>
      ${action}
    </div>`;
  }
  async function renderPricing(view, seq) {
    const [pl, meR] = await Promise.all([api('/api/plan'), api('/api/auth/me')]);
    if (seq !== renderSeq) return;
    state.me = meR.user;
    state.plan = pl.plan;
    renderTop();
    const me = state.me;
    const plan = pl.plan || {};
    const plans = pl.plans || [];
    const testMode = !!pl.test_mode;
    const canSim = !!pl.simulate;
    const codes = pl.plan_codes || {};
    const current = plan.slug || 'free';
    const unlimited = !!me.unlimited;
    const expiry = me.plan_expires_at ? fmtDT(me.plan_expires_at) : '';
    const u = plan.usage || {}, l = plan.limits || {};
    view.innerHTML = `
      <div class="page-head"><div><h1>Plans</h1><p class="muted small">Pick the plan that fits. Limits are checked on the server. Changing plan never deletes your data.</p></div></div>
      <div class="card" style="margin-bottom:12px">
        <div class="row between">
          <div><b>${esc(me.email)}</b><br><span class="small muted">${esc(me.plan_label)}${expiry ? ` · access until ${esc(expiry)}` : ''}</span></div>
          <span class="pill ${unlimited ? 'owner' : (current === 'creator' || current === 'business') ? 'pro' : 'locked'}">${esc(me.plan_label)}</span>
        </div>
        ${!unlimited && plan.limits ? `<div class="small muted" style="margin-top:8px">This month: clients ${u.clients}/${l.clients} · videos ${u.videos}/${l.videos} · AI scripts ${u.ai}/${l.ai}</div>` : ''}
      </div>
      ${testMode ? `<div class="banner warn"><b>TEST MODE.</b> Paystack keys are not set on this server yet. ${canSim ? 'Local dev mode is on: use <b>Simulate payment</b> below to try the paid flow. No real money moves.' : 'Payments are not available right now.'}</div>` : ''}
      ${unlimited ? `<div class="banner ok">🎉 This account has <b>unlimited access</b> (owner account). You do not need to pay.</div>` : ''}
      ${!unlimited && current !== 'free' && expiry ? `<div class="banner ok">Your ${esc(me.plan_name || '')} plan is active until <b>${esc(expiry)}</b>. Paying again adds 30 more days from the end date.</div>` : ''}
      <div class="plans">
        ${plans.map(p => planCard(p, current, unlimited, testMode, canSim, !!codes[p.slug])).join('')}
      </div>
      <div class="card" style="margin-top:12px"><b>All plans include</b>
        <ul class="small muted" style="margin:8px 0 0;padding-left:18px">
          <li>Trends, vertical 1080×1920 video maker and per-platform captions</li>
          <li>Scheduling, publish now, ready-to-post tray and results</li>
          <li>Read-only client approval links (Approve / Request changes)</li>
          <li>Monthly calendar and a simple weekly report per client</li>
        </ul>
      </div>
      <p class="small muted" style="text-align:center;margin:14px 0 0"><a href="/terms">Terms</a> · <a href="/privacy">Privacy</a> · <a href="/data-deletion">Data deletion</a></p>`;
    $$('[data-sim]', view).forEach(b => {
      b.onclick = async () => {
        b.disabled = true;
        try {
          const res = await api('/api/billing/simulate', { method: 'POST', body: { plan: b.dataset.sim, currency: 'NGN' } });
          state.me = res.user; toast(res.message, 'ok'); render();
        } catch (e) { toast(e.detail || e.message, 'err'); b.disabled = false; }
      };
    });
    $$('[data-buy]', view).forEach(b => {
      b.onclick = async () => {
        b.disabled = true; b.textContent = 'Opening Paystack…';
        const name = (plans.find(p => p.slug === b.dataset.buy) || {}).name || b.dataset.buy;
        try {
          const res = await api('/api/billing/checkout', { method: 'POST', body: { plan: b.dataset.buy, currency: 'NGN' } });
          if (res.authorization_url) { window.location.href = res.authorization_url; return; }
          if (res.already_unlimited) toast(res.message, 'ok');
          else if (res.test_mode) toast(res.message, 'ok');
          render();
        } catch (e) { toast(e.detail || e.message, 'err'); b.disabled = false; b.textContent = 'Upgrade to ' + name; }
      };
    });
  }

  // ------------------------------------------------------------ settings
  const SETTING_GROUPS = [
    { title: 'Payments — Paystack (Creator ₦3,000 · Business ₦10,000)', note: 'Secret key stays on the server. Create two recurring monthly plans in Paystack (NGN 3,000 for Creator and NGN 10,000 for Business) and paste the plan codes here, or set PAYSTACK_PLAN_CREATOR and PAYSTACK_PLAN_BUSINESS in the server environment. Leave the secret key empty to stay in test mode.', fields: [
      ['paystack_secret_key', 'Paystack secret key', 'sk_live_… or sk_test_…'],
      ['paystack_public_key', 'Paystack public key', 'pk_live_… or pk_test_…'],
      ['paystack_plan_creator', 'Creator monthly plan code (NGN 3,000)', 'PLN_…'],
      ['paystack_plan_business', 'Business monthly plan code (NGN 10,000)', 'PLN_…'],
    ] },
    { title: 'AI script writer — Gemini (primary)', note: 'Uses the existing AI_* settings as Gemini. Groq fallback is in its own group below.', fields: [
      ['ai_api_key', 'API key', 'AIza… or sk-…'], ['ai_base_url', 'Base URL', 'https://generativelanguage.googleapis.com/v1beta/openai'], ['ai_model', 'Model', 'gemini-2.0-flash'],
    ] },
    { title: 'AI script writer — Groq fallback (optional)', note: 'Used only when Gemini is unavailable. Free tier: 10 req/min, 100 req/day per model.', fields: [
      ['groq_api_key', 'Groq API key', 'gsk_…'],
    ] },
    { title: 'Pexels stock footage (optional)', note: 'Stays off without a key. New Pexels keys paused as of 19 Dec 2026.', fields: [
      ['pexels_api_key', 'Pexels API key', ''],
    ] },
    { title: 'YouTube Data API (trends, upload, stats)', note: 'The Connect YouTube button on a client uses GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET from the server environment (Google Cloud OAuth client, redirect URL https://YOUR-DOMAIN/api/oauth/youtube/callback). The API key is for trending and stats. The access token field is for owner-only manual use.', fields: [
      ['youtube_api_key', 'API key', 'AIza…'], ['youtube_client_id', 'OAuth client ID', '…apps.googleusercontent.com'], ['youtube_client_secret', 'OAuth client secret', 'GOCSPX-…'], ['youtube_access_token', 'Default upload access token', 'ya29…'],
    ] },
    { title: 'Instagram Graph API (Meta, business account)', note: 'Needs an Instagram professional account linked to a Facebook Page, and a long-lived token with instagram_content_publish + instagram_manage_insights. Your server must have a public HTTPS URL (POSTPILOT_PUBLIC_URL).', fields: [
      ['meta_app_id', 'Meta app ID', ''], ['meta_app_secret', 'Meta app secret', ''], ['instagram_user_id', 'Instagram business account ID', '1784…'], ['instagram_access_token', 'Long-lived access token', 'EAAG…'],
    ] },
    { title: 'TikTok Content Posting API', note: 'Needs an approved TikTok developer app with the video.publish scope. Add the access token and open ID from the TikTok login kit.', fields: [
      ['tiktok_client_key', 'Client key', ''], ['tiktok_client_secret', 'Client secret', ''], ['tiktok_access_token', 'Access token', 'act.…'], ['tiktok_open_id', 'Open ID', ''],
    ] },
    { title: 'Paddle (GBP / EUR) — future', note: 'Reserved for the Paddle provider. Checkout and webhook routes already dispatch by provider name.', fields: [
      ['paddle_api_key', 'Paddle API key', ''], ['paddle_webhook_secret', 'Paddle webhook secret', ''],
    ] },
  ];
  const PLAIN_KEYS = ['price_ngn', 'price_usd', 'ai_base_url', 'ai_model'];

  function renderOwnerSettings(r) {
    const f = r.fields;
    const priceDefaults = (state.meta && state.meta.billing && state.meta.billing.prices) || {};
    return `<form id="ownerSettings" class="stack">
      ${SETTING_GROUPS.map(g => `<div class="card">
        <h3>${esc(g.title)}</h3>
        <p class="small muted">${esc(g.note)}</p>
        ${g.fields.map(([key, label, ph]) => {
          const info = f[key] || { set: false, value: '', from_env: false };
          const plain = PLAIN_KEYS.includes(key);
          const value = plain ? esc(info.value) : '';
          const example = key === 'price_ngn' ? priceDefaults.NGN : key === 'price_usd' ? priceDefaults.USD : ph;
          const placeholder = info.from_env ? `Set by environment variable (${info.value})` : info.set ? `Saved: ${info.value} — type to replace` : `Not set (e.g. ${example || '…'})`;
          return `<div class="field"><label for="set_${key}">${esc(label)}${info.from_env ? ' <span class="chip ok">from env</span>' : info.set ? ' <span class="chip ok">saved</span>' : ''}</label>
            <input id="set_${key}" data-key="${key}" type="text" value="${value}" placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false" ${info.from_env ? 'disabled' : ''}></div>`;
        }).join('')}
      </div>`).join('')}
      <div class="row"><button class="btn" type="submit" id="saveSettingsBtn">Save server settings</button><span class="small muted">Leave a field blank to keep it. Type <b>-</b> to clear.</span></div>
    </form>`;
  }

  function bindOwnerSettings(view) {
    $('#ownerSettings').onsubmit = async (ev) => {
      ev.preventDefault();
      const btn = $('#saveSettingsBtn'); btn.disabled = true; btn.textContent = 'Saving…';
      const body = {};
      $$('[data-key]', view).forEach(inp => { const v = inp.value.trim(); if (v !== '') body[inp.dataset.key] = v; });
      if (!Object.keys(body).length) { toast('Nothing changed.', ''); btn.disabled = false; btn.textContent = 'Save server settings'; return; }
      try {
        const res = await api('/api/settings', { method: 'PUT', body });
        toast(`Saved ${res.saved.length} setting(s). Billing test mode: ${res.test_mode ? 'ON' : 'OFF'}.`, 'ok');
        if (state.meta) { try { state.meta = await api('/api/meta'); } catch (e) { /* ignore */ } }
        render();
      } catch (e) { toast(e.detail || e.message, 'err'); btn.disabled = false; btn.textContent = 'Save server settings'; }
    };
  }

  async function renderSettings(view, seq) {
    const r = await api('/api/settings');
    if (seq !== renderSeq) return;
    const me = state.me;
    const expiry = me.plan_expires_at ? fmtDT(me.plan_expires_at) : '';
    const accountCard = me.is_owner
      ? `<div class="card"><h3>Account</h3>
          <p class="small muted">${esc(me.email)} · ${esc(me.plan_label)}${expiry ? ` · access until ${esc(expiry)}` : ''}</p>
          <p class="hint" style="margin:0">Owner account: unlimited clients, videos and AI scripts. <a href="#/pricing">See plan usage →</a></p>
        </div>`
      : r.allow_master_entry
        ? `<div class="card"><h3>First-time owner setup</h3>
            <p class="small muted">No owner account exists yet on this server. Enter the master backup code to make this account the owner (unlimited).</p>
            <form id="masterForm" class="row">
              <div class="field grow" style="margin:0"><label for="s_master">Master backup code (owner)</label><input id="s_master" type="password" placeholder="Enter the owner master code" autocomplete="off"></div>
              <button class="btn" type="submit" style="align-self:flex-end">Unlock unlimited</button>
            </form>
            <p class="hint" style="margin-top:8px">Find the code in the <code>MASTER_CODE</code> setting or in <code>data/master_code.txt</code>. It is never shown in the server log.</p>
          </div>`
        : `<div class="card"><h3>Account</h3>
            <p class="small muted">${esc(me.email)} · ${esc(me.plan_label)}${expiry ? ` · access until ${esc(expiry)}` : ''}</p>
            <p class="small muted" style="margin:0"><a href="#/pricing">See plans and usage →</a></p>
          </div>`;
    view.innerHTML = `
      <div class="page-head"><div><h1>Settings</h1><p class="muted small">Account, plan and data.</p></div></div>
      ${accountCard}
      ${me.is_owner ? `<div class="card"><h3>Automation status</h3><div class="row">
        <span class="chip ${(state.meta && state.meta.youtube_oauth) ? 'ok' : 'off'}">YouTube sign-in: ${(state.meta && state.meta.youtube_oauth) ? 'on' : 'off'}</span>
        <span class="chip ${(state.meta && state.meta.cron_configured) ? 'ok' : 'off'}">Auto publish cron: ${(state.meta && state.meta.cron_configured) ? 'on' : 'off'}</span>
        <span class="chip ${(state.meta && state.meta.storage && state.meta.storage.configured) ? 'ok' : 'off'}">Video storage: ${(state.meta && state.meta.storage && state.meta.storage.configured) ? 'Backblaze B2' : 'local disk'}</span>
        <span class="chip ${(state.meta && state.meta.render && state.meta.render.browser_worker) ? 'ok' : 'off'}">Renderer: ${esc((state.meta && state.meta.render && state.meta.render.mode) || 'server ffmpeg')}</span>
      </div><p class="hint" style="margin-top:8px">Set GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET for YouTube sign-in, CRON_SECRET for auto publish, B2_KEY_ID / B2_APP_KEY / B2_BUCKET / B2_ENDPOINT / B2_REGION for storage, and BROWSER_RENDER_URL for the browser worker in the server environment.</p></div>` : ''}
      ${r.fields ? renderOwnerSettings(r) : `<div class="card"><h3>Server credentials</h3><p class="small muted">Only the owner account can view or change platform keys. They are stored on the server only, never in the browser code and never in git.</p></div>`}
      <div class="card">
        <h3>Legal and data</h3>
        <p class="small muted">Read the <a href="/terms" target="_blank" rel="noopener">Terms of service</a>, <a href="/privacy" target="_blank" rel="noopener">Privacy policy</a> and <a href="/data-deletion" target="_blank" rel="noopener">Data deletion</a> pages.</p>
        <details>
          <summary>Delete my account and data</summary>
          <p class="small muted">This deletes your account, clients, posts, videos, captions, connected tokens and monthly usage counts. Billing and payment records stay for accounting and tax. This cannot be undone.</p>
          <form id="deleteForm" class="stack">
            <div class="field"><label for="d_pass">Your password</label><input id="d_pass" type="password" autocomplete="current-password" required></div>
            <div class="field"><label for="d_confirm">Type DELETE to confirm</label><input id="d_confirm" type="text" autocomplete="off" placeholder="DELETE" required></div>
            <button class="btn danger" type="submit" id="deleteBtn">Delete my account</button>
          </form>
        </details>
      </div>`;
    const mf = $('#masterForm');
    if (mf) mf.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const res = await api('/api/settings/master-code', { method: 'POST', body: { code: $('#s_master').value } });
        state.me = res.user; toast(res.message, 'ok'); render();
      } catch (e) { toast(e.detail || e.message, 'err'); }
    };
    const df = $('#deleteForm');
    if (df) df.onsubmit = async (ev) => {
      ev.preventDefault();
      if (!confirm('Delete your account and all your data? This cannot be undone. Billing records stay.')) return;
      const btn = $('#deleteBtn'); btn.disabled = true; btn.textContent = 'Deleting…';
      try {
        const res = await api('/api/account/delete', { method: 'POST', body: { password: $('#d_pass').value, confirm: $('#d_confirm').value.trim() } });
        toast(res.message || 'Account deleted.', 'ok');
        state.me = null; state.clients = []; state.plan = null;
        setTimeout(() => { window.location.href = '/'; }, 900);
      } catch (e) { toast(e.detail || e.message, 'err'); btn.disabled = false; btn.textContent = 'Delete my account'; }
    };
    if (r.fields) bindOwnerSettings(view);
  }

  // ------------------------------------------------------------ router
  async function render() {
    const my = ++renderSeq;
    const hash = location.hash.replace(/^#/, '') || '/clients';
    const [pathPart, queryPart] = hash.split('?');
    const parts = pathPart.split('/').filter(Boolean);
    const query = Object.fromEntries(new URLSearchParams(queryPart || ''));
    const view = $('#view');

    if (!state.me) {
      if (parts[0] === 'signup' || parts[0] === 'login') { renderAuth(view, parts[0]); return; }
      location.hash = '#/login';
      return;
    }
    renderTop();
    if (parts[0] === 'login' || parts[0] === 'signup') { location.hash = '#/clients'; return; }
    const active = !parts[0] || parts[0] === 'client' ? 'clients' : parts[0];
    renderTabs(['clients', 'tray', 'pricing', 'settings'].includes(active) ? active : 'clients');
    view.onclick = null;
    try {
      if (parts[0] === 'client' && parts[1] === 'new') return await renderClientEdit(view, null, my);
      if (parts[0] === 'client' && parts[1]) {
        const id = Number(parts[1]);
        if (!id || isNaN(id)) { location.hash = '#/clients'; return; }
        const sub = parts[2] || 'trends';
        if (sub === 'edit') return await renderClientEdit(view, id, my);
        return await renderClient(view, id, sub, my);
      }
      if (parts[0] === 'tray') return await renderTray(view, my);
      if (parts[0] === 'pricing') return await renderPricing(view, my);
      if (parts[0] === 'settings') return await renderSettings(view, my);
      return await renderClients(view, my);
    } catch (e) {
      if (my !== renderSeq) return;
      view.innerHTML = `<div class="banner err">${esc(e.detail || e.message || 'Something went wrong.')}</div>`;
      if (e.status === 401) location.hash = '#/login';
    }
  }

  async function boot() {
    try { state.meta = await api('/api/meta'); } catch (e) { /* ignore */ }
    try { const r = await api('/api/auth/me'); state.me = r.user; } catch (e) { state.me = null; }
    const params = new URLSearchParams(location.search);
    if (params.get('billing') === 'callback') {
      const ref = params.get('reference');
      if (state.me && ref) {
        try {
          const r = await api('/api/billing/verify?reference=' + encodeURIComponent(ref));
          state.me = r.user; toast(r.message || 'Payment verified. Pro is active.', 'ok');
        } catch (e) { toast(e.detail || 'Could not verify payment.', 'err'); }
      }
      history.replaceState(null, '', '/app' + (location.hash || '#/pricing'));
    }
    const yt = params.get('youtube');
    if (yt) {
      if (yt === 'connected') toast('YouTube connected. Uploads can use it now.', 'ok');
      else if (yt === 'denied') toast('YouTube sign-in was cancelled.', 'err');
      else toast('YouTube sign-in failed. Try again.', 'err');
      history.replaceState(null, '', '/app' + (location.hash || '#/clients'));
    }
    if (state.me) await refreshTrayCount();
    window.addEventListener('hashchange', render);
    await render();
  }

  boot();
})();
