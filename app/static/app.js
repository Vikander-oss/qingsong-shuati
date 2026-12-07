/* 轻松刷题 APP 前端逻辑（原生 JS，无框架） */
'use strict';

const TYPES = { single: '单选题', multi: '多选题', judge: '判断题' };
const TABS = [
  ['banks', '题库', '▤'],
  ['practice', '练习', '✎'],
  ['exam', '考试', '⏱'],
  ['wrong', '错题', '✗'],
  ['stats', '统计', '▥'],
];
const ADMIN_ROLES = ['super_admin', 'bank_admin', 'exam_admin'];
const ROLE_LABELS = { super_admin: '超级管理员', bank_admin: '题库管理员', exam_admin: '考试管理员', user: '普通用户' };

function isAdminUser() {
  return ADMIN_ROLES.includes((S.auth.user || {}).role);
}

function currentTabs() {
  const tabs = TABS.slice();
  if (S.auth.user && ADMIN_ROLES.includes(S.auth.user.role)) tabs.push(['admin', '管理', '⚙']);
  return tabs;
}

const S = {
  auth: { ready: false, user: null, mode: 'login', departments: [], error: '', force: false },
  tab: 'banks',
  banks: [],
  totals: {},
  settings: {},
  bootError: '',
  overviewLoaded: false,
  bankDetail: null,
  qlist: { items: [], page: 1, size: 50, total: 0, qtype: '', q: '', chapter: '', chapters: [] },
  chapters: [],
  practice: null,
  exam: null,
  examHidden: false,
  formal: { view: false, list: [], active: null, result: null, saving: 0, focusExamId: null, navOpen: false },
  resultMap: { mode: '', open: false },
  admin: { tab: 'users', users: [], invites: [], submissions: [], exams: [], examBankIds: [], departments: [], userQuery: '' },
  notifs: { items: [], unread: 0, loaded: false },
  sessions: [],
  wrong: { items: [], total: 0, starred: 0, view: 'wrong', page: 1, size: 200, hasMore: false },
  wrongSelected: [],
  favSelected: [],
  wf: { bankId: '', qtype: '', starred: false },
  stats: null,
  importState: null,
  practiceLoading: false,
  pcfg: { mode: 'seq', bankId: '', qtypes: ['single', 'multi', 'judge'], count: 20, chapter: '', resume: true },
  ecfg: { bankIds: [], total: 30, ratioMode: 'auto', durationMode: 'auto', minutes: 40, shuffle: false, ratios: { single: 40, multi: 30, judge: 30 } },
};

/* ---------------------------------------------------------------- 基础 */
const $ = (sel, root = document) => root.querySelector(sel);

/* 飞牛桌面通过 /cgi/ThirdParty/<app>/index.cgi/ 访问，直连端口时是 /。
   所有接口和静态下载都跟着当前入口走，避免 CGI 下请求打到系统根路径。 */
const BASE = (() => {
  const p = location.pathname || '/';
  const m = p.match(/^\/cgi\/ThirdParty\/[^/]+(?:\/index\.cgi)?/);
  return m ? m[0] + '/' : '/';
})();

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 2400);
}

let notifPollHandle = null;
function stopNotifPolling() {
  if (notifPollHandle) { clearInterval(notifPollHandle); notifPollHandle = null; }
}
function startNotifPolling() {
  stopNotifPolling();
  notifPollHandle = setInterval(() => {
    if (!S.auth.user || S.auth.force) return;
    if (document.visibilityState !== 'visible') return;
    loadNotifications().catch(() => {});
  }, 60000);
}

function clearSessionState() {
  stopNotifPolling();
  clearInterval(formalTimerHandle);
  clearInterval(timerHandle);
  if (S.practice) clearTimeout(S.practice.autoNextTimer);
  if (S.formal.active) clearTimeout(S.formal.active.saveTimer);
  closeModal();
  S.auth.force = false;
  S.practice = null;
  S.exam = null;
  S.formal = { view: false, list: [], active: null, result: null, saving: 0, focusExamId: null };
  S.resultMap = { mode: '', open: false };
  S.bankDetail = null;
  S.overviewLoaded = false;
  S.banks = [];
  S.sessions = [];
  S.stats = null;
  S.notifs = { items: [], unread: 0, loaded: false };
  S.wrong = { items: [], total: 0, starred: 0, view: 'wrong', page: 1, size: 200, hasMore: false };
  S.wrongSelected = [];
}

async function api(path, opts = {}) {
  const { method = 'GET', body } = opts;
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = typeof body === 'string' ? body : JSON.stringify(body);
  }
  const res = await fetch(BASE + 'api' + path, init);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
  if (!res.ok) {
    if (res.status === 502) throw new Error('应用后端没有启动，请到应用中心把「轻松刷题」停止后再启动');
    if (res.status === 401 && !String(path).startsWith('/auth/login') && !String(path).startsWith('/auth/register')) {
      S.auth.user = null;
      S.auth.ready = true;
      S.auth.error = '登录已失效，请重新登录';
      clearSessionState();
      render();
    }
    const err = new Error((data && data.error) || ('请求失败 ' + res.status));
    err.status = res.status;
    throw err;
  }
  return data;
}

function fmtDur(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 60) return sec + ' 秒';
  const m = Math.floor(sec / 60);
  if (m < 60) return m + ' 分' + (sec % 60 ? ' ' + (sec % 60) + ' 秒' : '');
  const h = Math.floor(m / 60);
  return h + ' 小时 ' + (m % 60) + ' 分';
}

function fmtClock(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const p = n => String(n).padStart(2, '0');
  return h ? h + ':' + p(m) + ':' + p(s) : p(m) + ':' + p(s);
}

function shuffle(arr) {
  const a = arr.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

function accuracy(correct, total) { return total ? Math.round(correct / total * 100) : 0; }

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme === 'dark' ? 'dark' : 'light';
  const btn = $('#themeBtn');
  if (btn) btn.textContent = theme === 'dark' ? '☀' : '☾';
}

function storedTheme() {
  try { return localStorage.getItem('shuati_theme') || ''; } catch (e) { return ''; }
}

function saveTheme(theme) {
  try { localStorage.setItem('shuati_theme', theme); } catch (e) {}
}

/* ---------------------------------------------------------------- 弹窗 */
function openModal(title, body, foot) {
  const m = $('#modal');
  m.innerHTML =
    '<div class="modal-mask" data-act="closeModal"></div>' +
    '<div class="modal-card">' +
      '<div class="modal-head"><h3>' + esc(title) + '</h3><button data-act="closeModal">✕</button></div>' +
      '<div class="modal-body">' + body + '</div>' +
      (foot ? '<div class="modal-foot">' + foot + '</div>' : '') +
    '</div>';
  m.hidden = false;
}
function closeModal() {
  const m = $('#modal');
  m.hidden = true;
  m.innerHTML = '';
}

/* ---------------------------------------------------------------- 登录 / 注册 */
function authDeptOptions() {
  return '<option value="">请选择部门</option>' + (S.auth.departments || []).map(d =>
    '<option value="' + d.id + '">' + esc(d.name) + '</option>').join('');
}

function authHtml() {
  const a = S.auth;
  const err = a.error ? '<div class="auth-error" id="authError">' + esc(a.error) + '</div>' : '<div class="auth-error" id="authError" hidden></div>';
  if (a.mode === 'register') {
    return '<section class="auth-page"><div class="auth-card card">' +
      '<div class="auth-brand"><span class="auth-logo">刷</span><div><h1>注册账号</h1><p>使用管理员发放的邀请码注册</p></div></div>' +
      err +
      '<div class="field"><label>邀请码</label><input class="input" id="regInvite" maxlength="32" placeholder="请输入邀请码" autocomplete="one-time-code"></div>' +
      '<div class="field"><label>警号（登录用户名）</label><input class="input" id="regPolice" maxlength="30" placeholder="例如 000123" autocomplete="username"></div>' +
      '<div class="field"><label>姓名</label><input class="input" id="regName" maxlength="30" placeholder="请输入真实姓名"></div>' +
      '<div class="field"><label>部门</label><select class="input" id="regDept">' + authDeptOptions() + '</select></div>' +
      '<div class="field"><label>密码</label><input class="input" id="regPassword" type="password" maxlength="64" placeholder="至少 6 位" autocomplete="new-password"></div>' +
      '<div class="field"><label>确认密码</label><input class="input" id="regPassword2" type="password" maxlength="64" placeholder="再输入一次" autocomplete="new-password"></div>' +
      '<button class="btn primary block mt12" data-act="doRegister">注册并登录</button>' +
      '<p class="auth-switch">已有账号？<button data-act="authMode" data-mode="login">返回登录</button></p>' +
    '</div></section>';
  }
  return '<section class="auth-page"><div class="auth-card card">' +
    '<div class="auth-brand"><span class="auth-logo">刷</span><div><h1>轻松刷题</h1><p>请使用警号登录</p></div></div>' +
    err +
    '<div class="field"><label>警号</label><input class="input" id="loginPolice" maxlength="30" placeholder="请输入警号" autocomplete="username"></div>' +
    '<div class="field"><label>密码</label><input class="input" id="loginPassword" type="password" maxlength="64" placeholder="请输入密码" autocomplete="current-password"></div>' +
    '<label class="row small muted auth-remember"><input type="checkbox" id="loginRemember" checked> 记住密码（30 天内免登录）</label>' +
    '<button class="btn primary block mt12" data-act="doLogin">登录</button>' +
    '<p class="auth-switch">还没有账号？<button data-act="authMode" data-mode="register">用邀请码注册</button></p>' +
  '</div></section>';
}

function forcePasswordHtml() {
  const u = S.auth.user || {};
  return '<section class="auth-page"><div class="auth-card card">' +
    '<div class="auth-brand"><span class="auth-logo">刷</span><div><h1>请修改初始密码</h1>' +
      '<p>' + esc(u.name || u.police_no || '') + '，当前密码为初始密码或已被管理员重置，修改后才能进入系统</p></div></div>' +
    '<div class="field"><label>当前密码</label><input class="input" id="forcePwdOld" type="password" maxlength="64" placeholder="当前密码" autocomplete="current-password"></div>' +
    '<div class="field"><label>新密码</label><input class="input" id="forcePwdNew" type="password" maxlength="64" placeholder="至少 6 位" autocomplete="new-password"></div>' +
    '<div class="field"><label>确认新密码</label><input class="input" id="forcePwdNew2" type="password" maxlength="64" placeholder="再输入一次" autocomplete="new-password"></div>' +
    '<button class="btn primary block mt12" data-act="doForcePassword">保存并进入系统</button>' +
    '<p class="auth-switch"><button data-act="doLogout">退出登录</button></p>' +
  '</div></section>';
}

function updateNotifBadge() {
  const badge = $('#notifBadge');
  if (!badge) return;
  const unread = Number(S.notifs.unread || 0);
  badge.textContent = unread > 99 ? '99+' : String(unread);
  badge.hidden = !unread;
}

function renderAuthChrome() {
  const authed = !!S.auth.user && !S.auth.force;
  const actions = document.querySelector('.top-actions');
  if (actions) actions.style.display = authed ? '' : 'none';
  const btn = $('#userBtn');
  if (btn) {
    btn.hidden = !authed;
    if (authed) {
      btn.textContent = S.auth.user.name || S.auth.user.police_no;
      btn.title = S.auth.user.police_no + ' · ' + (S.auth.user.role_label || '');
    }
  }
  const nbtn = $('#notifBtn');
  if (nbtn) nbtn.hidden = !authed;
  updateNotifBadge();
}

function authError(msg) {
  S.auth.error = msg || '';
  const el = $('#authError');
  if (el) {
    el.textContent = S.auth.error;
    el.hidden = !S.auth.error;
  }
}

async function enterApp(user) {
  stopNotifPolling();
  S.auth.user = user;
  S.auth.ready = true;
  S.auth.error = '';
  S.auth.force = !!user.must_change;
  S.bootError = '';
  S.overviewLoaded = false;
  S.practice = null;
  S.exam = null;
  S.formal = { view: false, list: [], active: null, result: null, saving: 0, focusExamId: null };
  S.resultMap = { mode: '', open: false };
  S.banks = [];
  S.settings = {};
  S.sessions = [];
  S.stats = null;
  S.bankDetail = null;
  S.notifs = { items: [], unread: 0, loaded: false };
  S.admin = { tab: 'users', users: [], invites: [], submissions: [], exams: [], examBankIds: [], departments: [], userQuery: '' };
  S.pcfg = { mode: 'seq', bankId: '', qtypes: ['single', 'multi', 'judge'], count: 20, chapter: '', resume: true };
  S.ecfg = { bankIds: [], total: 30, ratioMode: 'auto', durationMode: 'auto', minutes: 40, shuffle: false, ratios: { single: 40, multi: 30, judge: 30 } };
  S.tab = 'banks';
  applyTheme(storedTheme() || 'light');
  if (S.auth.force) { render(); return; }
  try { await loadOverview(); } catch (e) { S.bootError = e.message; }
  await loadNotifications().catch(() => {});
  applyTheme(S.settings.theme || storedTheme() || 'light');
  render();
  startNotifPolling();
  toast('欢迎，' + (user.name || user.police_no));
}


/* ---------------------------------------------------------------- 渲染 */
function render(opts = {}) {
  const keepScroll = !!opts.keepScroll;
  const prevScroll = keepScroll ? window.scrollY : 0;
  const examRunning = S.tab === 'exam' && (
    (S.exam && S.exam.phase === 'running' && !S.examHidden) || !!S.formal.active);
  const resultFocus = !examRunning && S.tab === 'exam' && (
    (S.exam && S.exam.phase === 'result' && !S.examHidden) || !!S.formal.result);
  const busy = (S.practice && S.practice.phase === 'running') || examRunning;
  document.body.classList.toggle('immersive', !!busy);
  document.body.classList.toggle('exam-focus', !!examRunning);
  document.body.classList.toggle('result-focus', !!resultFocus);
  document.body.classList.toggle('authed', !!S.auth.user && !S.auth.force);
  renderAuthChrome();
  $('#view').innerHTML = viewHtml();
  renderNav();
  afterRender(keepScroll);
  if (keepScroll) window.scrollTo({ top: prevScroll, behavior: 'instant' });
  armBackGuard();
}

/* ---------------------------------------------------------------- 手机返回键 */
let backGuardActive = false;
let lastRootBackAt = 0;

function armBackGuard() {
  if (backGuardActive) return;
  try {
    history.pushState({ shuatiGuard: 1 }, '');
    backGuardActive = true;
  } catch (e) { /* 某些 WebView 禁用 history，退回系统默认行为 */ }
}

function rearmBackGuard() {
  // popstate 回调里立即 pushState 在部分 WebView 会被拒；放到下一个任务再补。
  setTimeout(armBackGuard, 0);
}

function modalOpen() {
  const m = $('#modal');
  return m && !m.hidden;
}

function exitApp() {
  try { if (window.plus && window.plus.runtime && window.plus.runtime.quit) { window.plus.runtime.quit(); return; } } catch (e) {}
  try { if (navigator.app && typeof navigator.app.exitApp === 'function') { navigator.app.exitApp(); return; } } catch (e) {}
  try { if (window.AndroidBridge && typeof window.AndroidBridge.exitApp === 'function') { window.AndroidBridge.exitApp(); return; } } catch (e) {}
  try { if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.exitApp) { window.webkit.messageHandlers.exitApp.postMessage('exit'); return; } } catch (e) {}
  try { window.close(); } catch (e) {}
  setTimeout(() => { try { history.back(); } catch (e) {} }, 60);
}

function leavePracticeToSetup() {
  const p = S.practice;
  if (p) clearTimeout(p.autoNextTimer);
  S.practice = null;
  S.practiceLoading = false;
  const ret = (p && p.returnTo) || { tab: 'practice' };
  const finish = (p && p.sessionId && p.phase !== 'summary')
    ? api('/practice/finish', { method: 'POST', body: { session_id: p.sessionId } })
    : Promise.resolve(null);

  if (ret.tab === 'wrong') {
    S.tab = 'wrong';
    S.wrong.view = ret.view === 'fav' ? 'fav' : 'wrong';
    render();
    finish.then(() => {
      loadOverview().catch(() => {});
      if (S.wrong.view === 'fav') {
        return api('/favorites').then(d => { S.favItems = d.items; render(); });
      }
      return loadWrong().then(render);
    }).catch(() => {});
  } else {
    S.tab = 'practice';
    render();
    finish.then(() => loadOverview().catch(() => {})).catch(() => {});
  }
}

function leaveExamToParent() {
  if (S.exam && S.exam.phase === 'running') {
    S.examHidden = true;
  } else {
    S.exam = null;
  }
  S.tab = 'exam';
  render();
}

function navBack() {
  if (modalOpen()) { closeModal(); lastRootBackAt = 0; return true; }
  if (S.resultMap && S.resultMap.open) {
    setResultMapOpen(false);
    lastRootBackAt = 0;
    return true;
  }
  if (S.tab === 'import') {
    S.tab = 'banks';
    S.bankDetail = null;
    S.importState = null;
    S.importTarget = null;
    lastRootBackAt = 0;
    render();
    return true;
  }
  if (S.tab === 'banks' && S.bankDetail) {
    S.bankDetail = null;
    S.importTarget = null;
    lastRootBackAt = 0;
    render();
    return true;
  }
  if (S.tab === 'wrong' && S.wrong.view === 'fav') {
    S.wrong.view = 'wrong';
    lastRootBackAt = 0;
    render();
    return true;
  }
  if (S.tab === 'practice' && S.practice) {
    leavePracticeToSetup();
    lastRootBackAt = 0;
    return true;
  }
  if (S.tab === 'exam' && S.formal.active) {
    openModal('退出考试', '<p>退出后已答内容会保存，可在正式考试列表里继续答题；考试时间不会暂停。</p>',
      '<button class="btn ghost" data-act="closeModal">继续答题</button><button class="btn danger" data-act="doFormalExit">退出</button>');
    lastRootBackAt = 0;
    return true;
  }
  if (S.tab === 'exam' && S.formal.result) {
    S.formal.result = null;
    S.formal.view = true;
    S.tab = 'exam';
    lastRootBackAt = 0;
    render();
    loadFormalExams().then(() => { if (S.tab === 'exam' && S.formal.view && !S.formal.result) render(); }).catch(() => {});
    return true;
  }
  if (S.tab === 'exam' && S.formal.view) {
    S.formal.view = false;
    S.formal.result = null;
    S.tab = 'exam';
    lastRootBackAt = 0;
    render();
    return true;
  }
  if (S.tab === 'exam' && S.exam && !S.examHidden) {
    leaveExamToParent();
    lastRootBackAt = 0;
    return true;
  }
  if (S.tab !== 'banks') {
    S.tab = 'banks';
    S.bankDetail = null;
    S.importState = null;
    lastRootBackAt = 0;
    render();
    loadOverview().catch(() => {});
    return true;
  }
  // 兜底：正式考试子视图状态还在时，返回不能退出应用，先回到考试页。
  if (S.formal.view || S.formal.result) {
    S.tab = 'exam';
    S.formal.view = false;
    S.formal.result = null;
    S.bankDetail = null;
    S.importState = null;
    lastRootBackAt = 0;
    render();
    return true;
  }
  return false;
}

window.addEventListener('popstate', () => {
  backGuardActive = false;
  if (navBack()) {
    rearmBackGuard();
    return;
  }
  const now = Date.now();
  if (now - lastRootBackAt < 2200) {
    lastRootBackAt = 0;
    exitApp();
    return;
  }
  lastRootBackAt = now;
  toast('再按一次返回退出');
  rearmBackGuard();
});

function renderNav() {
  if (!S.auth.user || S.auth.force) {
    $('#tabs').innerHTML = '';
    $('#bottomNav').innerHTML = '';
    return;
  }
  const busy = (S.practice && S.practice.phase === 'running') ||
               (S.exam && S.exam.phase === 'running' && !S.examHidden) ||
               !!S.formal.active;
  const resultFocus = S.tab === 'exam' && (
    (S.exam && S.exam.phase === 'result' && !S.examHidden) || !!S.formal.result);
  if (busy || resultFocus) {
    $('#tabs').innerHTML = '';
    $('#bottomNav').innerHTML = '';
    return;
  }
  const active = S.tab === 'import' ? 'banks' : S.tab;
  $('#tabs').innerHTML = currentTabs().map(([id, label]) =>
    '<button class="tab ' + (active === id ? 'active' : '') + '" data-act="goTab" data-tab="' + id + '">' + label + '</button>').join('');
  $('#bottomNav').innerHTML = currentTabs().map(([id, label, ico]) =>
    '<button class="' + (active === id ? 'active' : '') + '" data-act="goTab" data-tab="' + id + '">' +
    '<span class="ico">' + ico + '</span><span>' + label + '</span></button>').join('');
}

function bootErrorHtml() {
  if (!S.bootError) return '';
  return '<div class="card boot-error">' +
    '<div class="boot-error-head"><span>⚠</span><b>连接应用服务失败</b></div>' +
    '<p>' + esc(S.bootError) + '</p>' +
    '<p class="muted small">先确认应用中心里「轻松刷题」处于运行中；如果仍失败，在浏览器直接打开 ' +
      '<code>' + esc(location.origin) + '</code> 查看具体报错，或到应用中心把应用停止再启动。</p>' +
    '<button class="btn primary sm" data-act="retryBoot">重新连接</button>' +
  '</div>';
}

function viewHtml() {
  if (!S.auth.ready) {
    return '<div class="card auth-loading"><div class="score-ring" style="--p:100;width:54px;height:54px"><div class="score" style="font-size:15px">…</div></div><p class="muted">正在检查登录状态</p></div>';
  }
  if (!S.auth.user) return bootErrorHtml() + authHtml();
  if (S.auth.force) return forcePasswordHtml();
  const err = bootErrorHtml();
  if (S.tab === 'banks') return err + (S.bankDetail ? bankDetailHtml() : banksHtml());
  if (S.tab === 'practice') return err + practiceViewHtml();
  if (S.tab === 'exam') return err + examViewHtml();
  if (S.tab === 'wrong') return err + wrongViewHtml();
  if (S.tab === 'stats') return err + statsHtml();
  if (S.tab === 'admin') return err + adminHtml();
  if (S.tab === 'import') return err + importHtml();
  return err;
}

function applyAdminUserFilter(raw) {
  const tokens = String(raw || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
  const rows = Array.from(document.querySelectorAll('#adminUserRows .admin-row'));
  let shown = 0;
  rows.forEach(row => {
    const text = (row.dataset.search || '').toLowerCase();
    const hit = !tokens.length || tokens.every(t => text.includes(t));
    row.style.display = hit ? '' : 'none';
    if (hit) shown += 1;
  });
  const count = $('#adminUserCount');
  if (count) count.textContent = tokens.length ? ('匹配 ' + shown + ' / 共 ' + rows.length + ' 人') : ('共 ' + rows.length + ' 人');
}

function afterRender(keepScroll) {
  if (!keepScroll) window.scrollTo({ top: 0, behavior: 'instant' });
  applyAdminUserFilter(S.admin.userQuery || '');
  const search = $('#qsearch');
  if (search) {
    search.addEventListener('keydown', e => {
      if (e.key === 'Enter') { S.qlist.q = e.target.value.trim(); S.qlist.page = 1; loadBankQuestions(); }
    });
  }
  const drop = $('#drop');
  if (drop) {
    drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
    drop.addEventListener('dragleave', () => drop.classList.remove('over'));
    drop.addEventListener('drop', e => {
      e.preventDefault();
      drop.classList.remove('over');
      if (e.dataTransfer.files && e.dataTransfer.files[0]) handleFile(e.dataTransfer.files[0]);
    });
  }
}

/* ---------------------------------------------------------------- 数据加载 */
async function loadOverview() {
  const d = await api('/overview');
  S.banks = d.banks;
  S.totals = d.totals;
  S.settings = d.settings;
  S.overviewLoaded = true;
  if (!S.pcfg.bankId && S.banks.length) S.pcfg.bankId = String(S.banks[0].id);
  if (!S.ecfg.bankIds.length && S.banks.length) S.ecfg.bankIds = S.banks.map(b => b.id);
}

async function loadNotifications() {
  const d = await api('/notifications');
  S.notifs.items = d.items || [];
  S.notifs.unread = Number(d.unread || 0);
  S.notifs.loaded = true;
  updateNotifBadge();
}

let navSeq = 0;

async function go(tab) {
  const seq = ++navSeq;
  lastRootBackAt = 0;
  S.tab = tab;
  S.bankDetail = null;
  S.importState = null;
  S.bootError = '';
  S.formal.focusExamId = null;
  if (tab !== 'exam') {
    // 离开考试页时清掉正式考试子视图，避免切到其他 tab 后返回逻辑仍停留在旧状态。
    S.formal.view = false;
    S.formal.result = null;
    S.formal.focusExamId = null;
  }
  if (tab === 'wrong') S.wrong.view = 'wrong';

  // 先用手里的数据立即切换页面，再去后台取最新数据，避免点一下像没反应。
  render();
  try {
    if (!S.overviewLoaded) {
      await loadOverview();
    } else {
      loadOverview().catch(() => {});
    }
    if (tab === 'practice') {
      S.chapters = S.pcfg.bankId ? (await api('/chapters?bank_id=' + S.pcfg.bankId)).items : [];
    }
    if (tab === 'exam') {
      S.sessions = (await api('/sessions?mode=exam')).items;
      await loadFormalExams();
    }
    if (tab === 'wrong') await loadWrong();
    if (tab === 'stats') S.stats = await api('/stats');
    if (tab === 'admin') await loadAdmin();
  } catch (e) {
    if (seq === navSeq) S.bootError = e.message;
  }
  if (seq !== navSeq) return;
  render();
}

async function loadWrong(reset = true) {
  const q = new URLSearchParams();
  q.set('page', reset ? 1 : (S.wrong.page || 1) + 1);
  q.set('size', S.wrong.size || 200);
  if (S.wf.bankId) q.set('bank_id', S.wf.bankId);
  if (S.wf.qtype) q.set('qtype', S.wf.qtype);
  if (S.wf.starred) q.set('starred', '1');
  const d = await api('/wrong?' + q.toString());
  S.wrong.items = reset ? (d.items || []) : (S.wrong.items || []).concat(d.items || []);
  S.wrong.total = d.total;
  S.wrong.starred = d.starred;
  S.wrong.page = d.page || (reset ? 1 : S.wrong.page + 1);
  S.wrong.hasMore = !!d.has_more;
  S.wrongSelected = S.wrongSelected.filter(id => S.wrong.items.some(q => Number(q.id) === id));
}

async function loadFormalExams() {
  const d = await api('/formal/exams');
  S.formal.list = d.items || [];
}

async function loadAdmin() {
  const role = (S.auth.user || {}).role;
  const tasks = [
    api('/admin/users').then(d => { S.admin.users = d.items || []; }),
    api('/admin/invites').then(d => { S.admin.invites = d.items || []; }),
    api('/admin/departments').then(d => { S.admin.departments = d.items || []; S.auth.departments = S.admin.departments; }),
  ];
  if (role === 'super_admin' || role === 'bank_admin') {
    tasks.push(api('/admin/submissions?status=pending').then(d => { S.admin.submissions = d.items || []; }));
  }
  if (role === 'super_admin' || role === 'exam_admin') {
    tasks.push(api('/admin/exams').then(d => { S.admin.exams = d.items || []; }));
  }
  await Promise.all(tasks);
}

async function loadBankQuestions() {
  const L = S.qlist;
  const q = new URLSearchParams({ page: L.page, size: L.size });
  if (L.qtype) q.set('qtype', L.qtype);
  if (L.q) q.set('q', L.q);
  if (L.chapter) q.set('chapter', L.chapter);
  const d = await api('/banks/' + S.bankDetail.id + '/questions?' + q.toString());
  L.items = d.items;
  L.total = d.total;
  L.chapters = d.chapters;
  if (L.page > 1 && !d.items.length) { L.page = Math.max(1, L.page - 1); return loadBankQuestions(); }
  render();
}

async function openBank(id) {
  S.bankDetail = await api('/banks/' + id);
  S.qlist = { items: [], page: 1, size: 50, total: 0, qtype: '', q: '', chapter: '', chapters: [] };
  S.tab = 'banks';
  lastRootBackAt = 0;
  await loadBankQuestions();
}

/* ---------------------------------------------------------------- 首页/题库 */
function banksHtml() {
  const banks = S.banks || [];
  const canMaintainPublic = ['super_admin', 'bank_admin'].includes((S.auth.user || {}).role);
  const canCreateBank = (S.auth.user || {}).role !== 'exam_admin';
  const cards = banks.map(b => {
    const hasQuestions = Number(b.question_count) > 0;
    return '<div class="bank-card" data-act="openBank" data-id="' + b.id + '">' +
      '<button class="bank-handle" type="button" data-bank-handle="' + b.id + '" title="长按拖动排序" aria-label="长按拖动排序">' +
        '<i></i><i></i><i></i>' +
      '</button>' +
      '<div class="bank-name" title="' + esc(b.name) + '">' + esc(b.name) + '</div>' +
      '<div class="bank-meta">' +
        '<span class="chip ' + (b.is_public ? 'public' : 'private') + '">' + (b.is_public ? '公共' : '私有') + '</span>' +
        '<span class="chip">' + b.question_count + ' 题</span>' +
        '<span class="chip primary">单选 ' + b.single_count + '</span>' +
        '<span class="chip ok">多选 ' + b.multi_count + '</span>' +
        '<span class="chip warn">判断 ' + b.judge_count + '</span>' +
      '</div>' +
      '<div class="bank-foot">' +
        '<div class="bank-count">' + b.question_count + '<span>道题</span></div>' +
        '<div class="row">' +
          (b.is_public
            ? (canMaintainPublic
              ? (!hasQuestions ? '<button class="btn sm ghost" data-act="bankImport" data-id="' + b.id + '">导入</button>' : '') +
                '<button class="btn sm danger" data-act="deleteBank" data-id="' + b.id + '">删除</button>'
              : '')
            : (!hasQuestions ? '<button class="btn sm ghost" data-act="bankImport" data-id="' + b.id + '">导入</button>' : '') +
              '<button class="btn sm danger" data-act="deleteBank" data-id="' + b.id + '">删除</button>') +
          '<button class="btn sm primary" data-act="quickPractice" data-id="' + b.id + '">刷题</button>' +
        '</div>' +
      '</div>' +
    '</div>';
  }).join('');

  return '<section class="page-head"><div><h1>题库</h1><p class="sub">' +
      (banks.length
        ? banks.length + ' 个题库 · 共 ' + S.totals.questions + ' 道题' +
          (banks.length > 1 ? ' · 长按右上角三横拖动排序' : '')
        : '还没有题库，先导入一份题表') +
      '</p></div>' +
      '<div class="actions">' +
        (canCreateBank ? '<button class="btn primary" data-act="openImport">导入题库</button>' +
        '<button class="btn ghost" data-act="newBank">新建题库</button>' : '') +
      '</div></section>' +
    '<div class="stat-strip home-stats">' +
      '<button type="button" class="stat accent stat-link" data-act="openStats">' +
        '<div class="num">' + (S.totals.today_answered || 0) + '</div><div class="label">今日答题</div></button>' +
      '<button type="button" class="stat bad stat-link" data-act="wrongPractice" data-all="1">' +
        '<div class="num">' + (S.totals.wrong || 0) + '</div><div class="label">错题待复习</div></button>' +
      '<button type="button" class="stat stat-link" data-act="openStats">' +
        '<div class="num">' + (S.totals.today_answered ? (S.totals.today_accuracy || 0) + '%' : '—') + '</div>' +
        '<div class="label">今日正确率</div></button>' +
    '</div>' +
    (banks.length ? '<div class="bank-grid">' + cards + '</div>' : emptyBanksHtml());
}

function emptyBanksHtml() {
  return '<div class="card" style="text-align:center;padding:46px 20px">' +
    '<div style="font-size:42px;opacity:.7">▤</div>' +
    '<h3 style="margin:10px 0 6px">还没有题库</h3>' +
    '<p class="muted small">支持 Excel（xlsx / xls）、CSV、TXT、Word（docx）导入，自动识别单选 / 多选 / 判断题。</p>' +
    '<div class="actions" style="justify-content:center;margin-top:16px">' +
      '<a class="btn ghost" href="' + BASE + 'template.xlsx" download>下载 Excel 模板</a>' +
      '<button class="btn primary" data-act="openImport">导入题库</button>' +
    '</div></div>';
}

/* ---------------------------------------------------------------- 题库详情 */
function bankDetailHtml() {
  const b = S.bankDetail;
  const L = S.qlist;
  const canManage = !!b.can_manage;
  const canDelete = !!b.can_delete;
  const rows = L.items.map((q, i) => {
    const idx = (L.page - 1) * L.size + i + 1;
    return '<div class="qrow">' +
      '<div class="idx">' + idx + '</div>' +
      '<div class="body"><div class="stem">' + esc(q.stem) + '</div>' +
        '<div class="meta"><span class="chip primary">' + TYPES[q.qtype] + '</span>' +
        '<span class="chip">答案 ' + esc(q.qtype === 'judge' ? (q.answer === 'A' ? '正确' : '错误') : q.answer) + '</span>' +
        (q.chapter ? '<span class="chip">' + esc(q.chapter) + '</span>' : '') +
        (q.wrong_count ? '<span class="chip bad">错 ' + q.wrong_count + ' 次</span>' : '') +
        (q.favorite ? '<span class="chip star">★ 收藏</span>' : '') +
        '</div></div>' +
      (canManage
        ? '<div class="ops">' +
          '<button class="btn sm ghost" data-act="editQuestion" data-id="' + q.id + '">编辑</button>' +
          '<button class="btn sm danger" data-act="deleteQuestion" data-id="' + q.id + '">删除</button>' +
          '</div>'
        : '') +
      '</div>';
  }).join('') || '<p class="muted small" style="padding:20px 0">没有符合条件的题目</p>';

  const pages = Math.max(1, Math.ceil(L.total / L.size));
  const typeChip = (val, label) =>
    '<button class="chip-btn ' + (L.qtype === val ? 'active' : '') + '" data-act="filterType" data-type="' + val + '">' + label + '</button>';

  return '<section class="page-head">' +
      '<div><div class="row"><button class="btn sm ghost" data-act="backBanks">← 题库</button>' +
      '<h1>' + esc(b.name) + '</h1></div>' +
      '<p class="sub">共 ' + b.total + ' 题 · 单选 ' + b.single + ' · 多选 ' + b.multi + ' · 判断 ' + b.judge +
      (b.progress && b.progress.updated_at ? ' · 上次刷题 ' + b.progress.updated_at.slice(0, 16) : '') + '</p></div>' +
      '<div class="actions">' +
        '<a class="btn ghost" href="' + BASE + 'api/export?bank_id=' + b.id + '&fmt=csv">导出 CSV</a>' +
        '<a class="btn ghost" href="' + BASE + 'api/export?bank_id=' + b.id + '&fmt=json">导出 JSON</a>' +
        (canManage ? '<button class="btn ghost" data-act="bankImport" data-id="' + b.id + '">导入到此题库</button>' : '') +
        (canManage ? '<button class="btn ghost" data-act="renameBank" data-id="' + b.id + '">重命名</button>' : '') +
        (canManage && Number(b.total) > 1 ? '<button class="btn ghost" data-act="dedupeBank" data-id="' + b.id + '">去重</button>' : '') +
        (!b.is_public && canManage ? '<button class="btn ghost" data-act="submitBank" data-id="' + b.id + '" data-name="' + esc(b.name) + '">投稿公共题库</button>' : '') +
        (canDelete ? '<button class="btn sm danger" data-act="deleteBank" data-id="' + b.id + '">删除</button>' : '') +
        '<button class="btn primary" data-act="practiceBank" data-id="' + b.id + '">顺序刷题</button>' +
      '</div></section>' +
    '<div class="card flat" style="margin-bottom:14px">' +
      '<div class="row">' +
        '<input class="input grow" id="qsearch" placeholder="搜索题干 / 解析 / 考点" value="' + esc(L.q) + '" style="max-width:320px">' +
        '<div class="select-chips">' + typeChip('', '全部') + typeChip('single', '单选') + typeChip('multi', '多选') + typeChip('judge', '判断') + '</div>' +
        (L.chapters.length ? '<select class="input" data-change="filterChapter" style="width:auto;min-width:140px">' +
          '<option value="">全部章节</option>' + L.chapters.map(([c, n]) =>
            '<option value="' + esc(c) + '" ' + (L.chapter === c ? 'selected' : '') + '>' + esc(c) + '（' + n + '）</option>').join('') +
          '</select>' : '') +
      '</div>' +
    '</div>' +
    '<div class="card flat">' +
      '<div class="spread small muted" style="margin-bottom:6px"><span>共 ' + L.total + ' 题</span><span>第 ' + L.page + ' / ' + pages + ' 页</span></div>' +
      rows +
      '<div class="spread mt12">' +
        '<button class="btn sm ghost" data-act="pagePrev" ' + (L.page <= 1 ? 'disabled' : '') + '>上一页</button>' +
        '<button class="btn sm ghost" data-act="pageNext" ' + (L.page >= pages ? 'disabled' : '') + '>下一页</button>' +
      '</div>' +
    '</div>';
}

/* ---------------------------------------------------------------- 练习 */
function practiceViewHtml() {
  const p = S.practice;
  if (!p) {
    if (S.practiceLoading) {
      return '<section class="page-head"><div><h1>练习</h1><p class="sub">正在准备题目…</p></div></section>' +
        '<div class="card" style="text-align:center;padding:44px"><div class="spinner"></div>' +
        '<p class="muted small mt12">正在从题库取题，请稍候</p></div>';
    }
    return practiceSetupHtml();
  }
  if (p.phase === 'running') return practiceRunHtml();
  return practiceSummaryHtml();
}

function practiceSetupHtml() {
  const c = S.pcfg;
  const bankOpts = S.banks.map(b => '<option value="' + b.id + '" ' + (String(c.bankId) === String(b.id) ? 'selected' : '') + '>' +
    esc(b.name) + '（' + b.question_count + ' 题）</option>').join('');
  const counts = [10, 20, 30, 50, 300];
  const hasProgress = c.bankId && S.banks.find(b => String(b.id) === String(c.bankId));
  const chapterField = (c.bankId && (S.chapters || []).length)
    ? '<div class="field"><label>章节（可选）</label><select class="input" data-change="setPracticeChapter">' +
      '<option value="">全部章节</option>' +
      S.chapters.map(ch => '<option value="' + esc(ch.chapter) + '"' + (c.chapter === ch.chapter ? ' selected' : '') + '>' +
        esc(ch.chapter) + '（' + ch.count + '）</option>').join('') + '</select></div>'
    : '';

  let extra = '';
  if (c.mode === 'type') {
    extra = '<div class="field"><label>题型</label><div class="select-chips">' +
      ['single', 'multi', 'judge'].map(t => '<button class="chip-btn ' + (c.qtypes.includes(t) ? 'active' : '') +
        '" data-act="toggleType" data-type="' + t + '">' + TYPES[t] + '</button>').join('') + '</div></div>' +
      '<div class="field"><label>题量</label><div class="select-chips">' +
      counts.map(n => '<button class="chip-btn ' + (c.count === n ? 'active' : '') + '" data-act="setCount" data-count="' + n + '">' +
        (n >= 300 ? '全部（最多300题）' : n + ' 题') + '</button>').join('') + '</div></div>';
  } else if (c.mode === 'random') {
    extra = '<div class="field"><label>题量</label><div class="select-chips">' +
      counts.map(n => '<button class="chip-btn ' + (c.count === n ? 'active' : '') + '" data-act="setCount" data-count="' + n + '">' +
        (n >= 300 ? '全部（最多300题）' : n + ' 题') + '</button>').join('') + '</div></div>';
  } else if (c.mode === 'seq') {
    extra = '<div class="card flat small muted" style="margin-top:6px">顺序刷题会按题库原始顺序出题，自动记录进度，下次可接着上次的题继续。' +
      (hasProgress ? ' <label class="row" style="display:inline-flex;gap:6px;margin-left:8px"><input type="checkbox" data-change="toggleResume" ' +
        (c.resume ? 'checked' : '') + '> 继续上次进度</label>' : '') + '</div>';
  }

  return '<section class="page-head"><div><h1>练习</h1><p class="sub">顺序、随机、专项三种模式，答错自动进错题本</p></div></section>' +
    '<div class="card">' +
      '<div class="field"><label>模式</label><div class="seg">' +
        [['seq', '顺序刷题'], ['random', '随机刷题'], ['type', '专项练习']].map(([m, l]) =>
          '<button class="' + (c.mode === m ? 'active' : '') + '" data-act="setMode" data-mode="' + m + '">' + l + '</button>').join('') +
      '</div></div>' +
      '<div class="field"><label>题库</label><select class="input" data-change="setPracticeBank">' +
        '<option value="">全部题库</option>' + bankOpts + '</select></div>' + chapterField + extra +
      '<div class="field"><label>选项顺序</label><label class="row small muted" style="gap:6px">' +
        '<input type="checkbox" data-change="toggleShuffle"> 打乱选项顺序（判断题除外）</label></div>' +
      '<button class="btn primary block mt8" data-act="startPractice">开始练习</button>' +
      (S.banks.length ? '' : '<p class="small muted mt12">先到「题库」导入题目再开始练习。</p>') +
    '</div>';
}

function optionKeys(q) {
  // 保持题库/试卷里的选项顺序；正式考试若生成时已打乱，这里直接沿用该试卷的顺序。
  return (q.options || []).map(o => o.key);
}

function canonAnswer(value) {
  return String(value || '').toUpperCase().replace(/[^A-Z]/g, '').split('')
    .filter((c, i, arr) => arr.indexOf(c) === i).sort().join('');
}

/* 显示字母永远是 A、B、C、D……；data-key 仍保留题库里的原始 key，
   这样即使打乱选项，判题和答案映射也不会错。 */
function optionHtml(q, result, selected, order, action, qid) {
  const keys = (order && order.length) ? order : optionKeys(q);
  action = action || 'pickOption';
  return keys.map((key, i) => {
    const opt = q.options.find(o => o.key === key) || { key, text: '' };
    const letter = String.fromCharCode(65 + i);
    let cls = 'option';
    if (q.qtype === 'judge') cls += ' judge';
    let mark = '';
    if (result) {
      if (result.rightAnswer.split('').includes(key)) { cls += ' correct'; mark = '✓'; }
      else if (result.answer.split('').includes(key)) { cls += ' wrong'; mark = '✗'; }
    } else if (selected.includes(key)) cls += ' selected';
    return '<button class="' + cls + '" data-act="' + action + '" data-key="' + key + '"' +
      (qid ? ' data-qid="' + qid + '"' : '') + (result ? ' disabled' : '') + '>' +
      '<span class="key">' + letter + '</span><span class="text">' + esc(opt.text) + '</span>' +
      (mark ? '<span class="mark">' + mark + '</span>' : '') + '</button>';
  }).join('');
}

function optionLetter(q, key, order) {
  const keys = (order && order.length) ? order : optionKeys(q);
  const i = keys.indexOf(key);
  return i >= 0 ? String.fromCharCode(65 + i) : key;
}

function optionLetters(q, keys, order) {
  return String(keys || '').split('').map(k => optionLetter(q, k, order)).join('');
}

function optionKeyForLetter(q, letter, order) {
  const keys = (order && order.length) ? order : optionKeys(q);
  const i = String(letter || '').toUpperCase().charCodeAt(0) - 65;
  return (i >= 0 && i < keys.length) ? keys[i] : letter;
}

function practiceRunHtml() {
  const p = S.practice;
  const q = p.questions[p.idx];
  const result = p.results[q.id];
  const sel = p.selection || [];
  const order = p.orders[q.id] || optionKeys(q);
  const answered = Object.keys(p.results).length;
  const right = Object.values(p.results).filter(r => r.correct).length;
  const total = p.total || p.questions.length;

  return '<div class="practice-top">' +
      '<button class="btn sm ghost" data-act="navBack">← 返回</button>' +
      '<div class="practice-bar"><div class="spread tiny muted"><span>' + esc(p.title) + '</span>' +
        '<span>' + (p.idx + 1) + ' / ' + total + '</span></div>' +
        '<div class="bar mt8"><div class="fill" style="width:' + ((p.idx + 1) / total * 100) + '%"></div></div></div>' +
      '<span class="chip ' + (right && answered && right / answered >= 0.6 ? 'ok' : '') + '">正确率 ' + accuracy(right, answered) + '%</span>' +
    '</div>' +
    '<div class="card swipe-area">' +
      '<div class="q-head"><div class="left"><span class="chip primary">' + TYPES[q.qtype] + '</span>' +
        '<span class="chip">' + esc((S.banks.find(b => b.id === q.bank_id) || {}).name || '') + '</span>' +
        (result ? '<span class="chip ' + (result.correct ? 'ok' : 'bad') + '">' + (result.correct ? '已答对' : '已答错') + '</span>' : '') +
        '</div><div class="row"><div class="q-index">' + (p.idx + 1) + ' / ' + total + '</div>' +
        '<button class="icon-btn" title="收藏" data-act="toggleFavorite" data-id="' + q.id + '" style="width:32px;height:32px">' +
        (q.favorite ? '★' : '☆') + '</button></div></div>' +
      '<div class="q-stem">' + esc(q.stem) + '</div>' +
      '<div class="options">' + optionHtml(q, result, sel, order) + '</div>' +
      (result ? verdictHtml(result, q, order) : '') +
      '<div class="q-actions">' +
        '<button class="btn ghost" data-act="prevQuestion" ' + (p.idx === 0 ? 'disabled' : '') + '>上一题</button>' +
        '<div class="right">' +
          (!result ? (q.qtype === 'multi' || S.settings.instant !== '1' ?
            '<button class="btn primary" data-act="submitPractice"' + (sel.length ? '' : ' disabled') + '>提交答案</button>' : '') : '') +
          (result ? '<button class="btn primary" data-act="nextQuestion">' + (p.idx + 1 >= total ? '完成练习' : '下一题') + '</button>' : '') +
        '</div>' +
      '</div>' +
    '</div>' +
    '<p class="swipe-hint">左右滑动切换上一题 / 下一题</p>';
}

function verdictHtml(r, q, order) {
  const cls = r.correct ? 'ok' : 'bad';
  let ans;
  if (r.qtype === 'judge') {
    ans = '正确答案：' + (r.rightAnswer === 'A' ? '正确' : '错误') + '，你的答案：' + (r.answer === 'A' ? '正确' : (r.answer === 'B' ? '错误' : '未答'));
  } else {
    ans = '正确答案：' + optionLetters(q, r.rightAnswer, order) + '，你的答案：' + (r.answer ? optionLetters(q, r.answer, order) : '未答');
  }
  return '<div class="verdict ' + cls + '">' + (r.correct ? '✓ 回答正确' : '✗ 回答错误') +
      '<span class="ans">' + esc(ans) + '</span></div>' +
    '<div class="analysis"><b>解析</b>' + (esc(r.analysis) || '暂无解析') + '</div>';
}

function practiceSummaryHtml() {
  const p = S.practice;
  const sum = p.summary || {};
  const wrongItems = p.questions.filter(q => p.results[q.id] && !p.results[q.id].correct);
  const ret = p.returnTo;
  const backLabel = ret && ret.tab === 'wrong'
    ? (ret.view === 'fav' ? '返回收藏夹' : '返回错题集')
    : '返回题库';
  const backAct = ret && ret.tab === 'wrong' ? 'practiceBack' : 'backBanks';
  return '<section class="page-head"><div><h1>练习完成</h1><p class="sub">' + esc(p.title) + '</p></div></section>' +
    '<div class="card">' +
      '<div class="score-wrap">' +
        '<div class="score-ring ' + (sum.accuracy >= 60 ? 'ok' : 'bad') + '" style="--p:' + sum.accuracy + '">' +
          '<div class="score">' + sum.accuracy + '<small>%</small></div></div>' +
        '<div class="grow"><div class="stat-strip" style="margin-bottom:0">' +
          '<div class="stat"><div class="num">' + (sum.answered || 0) + '</div><div class="label">已答</div></div>' +
          '<div class="stat"><div class="num" style="color:var(--ok)">' + (sum.correct || 0) + '</div><div class="label">答对</div></div>' +
          '<div class="stat"><div class="num" style="color:var(--bad)">' + (sum.answered - sum.correct) + '</div><div class="label">答错</div></div>' +
          '<div class="stat"><div class="num" style="font-size:19px">' + fmtDur(sum.duration) + '</div><div class="label">用时</div></div>' +
        '</div></div>' +
      '</div>' +
      (wrongItems.length ? '<div class="mt24"><div class="small muted" style="margin-bottom:8px">本次错题（已自动加入错题本）</div>' +
        wrongItems.map(q => '<div class="qrow"><div class="idx">·</div><div class="body"><div class="stem">' + esc(q.stem) + '</div>' +
          '<div class="meta"><span class="chip primary">' + TYPES[q.qtype] + '</span>' +
          '<span class="chip ok">答案 ' + esc(q.qtype === 'judge' ? (p.results[q.id].rightAnswer === 'A' ? '正确' : '错误') : optionLetters(q, p.results[q.id].rightAnswer, p.orders[q.id])) + '</span></div></div></div>').join('') +
        '</div>' : '') +
      '<div class="actions mt24">' +
        '<button class="btn ghost" data-act="' + backAct + '">' + backLabel + '</button>' +
        '<button class="btn ghost" data-act="goTab" data-tab="wrong">查看错题本</button>' +
        '<button class="btn primary" data-act="restartPractice">再来一组</button>' +
      '</div>' +
    '</div>';
}

/* ---------------------------------------------------------------- 考试 */
function examViewHtml() {
  if (S.formal.active) return formalRunHtml();
  if (S.formal.result) return formalResultHtml();
  if (S.formal.view) return formalListHtml();
  const e = S.exam;
  if (e && !S.examHidden) {
    if (e.phase === 'running') return examRunHtml();
    return examResultHtml();
  }
  return examSetupHtml();
}

function examSetupHtml() {
  const c = S.ecfg;
  const bankChips = S.banks.map(b => '<button class="chip-btn ' + (c.bankIds.includes(b.id) ? 'active' : '') +
    '" data-act="toggleExamBank" data-id="' + b.id + '">' + esc(b.name) + '（' + b.question_count + '）</button>').join('');
  const history = (S.sessions || []).map(s => '<div class="session-row" data-act="reviewSession" data-id="' + s.id + '">' +
      '<div><div>' + esc(s.title) + '</div><div class="tiny muted">' + esc((s.finished_at || s.created_at || '').slice(0, 16)) + '</div></div>' +
      '<div class="row" style="gap:8px"><div class="score" style="color:' + (s.score >= 60 ? 'var(--ok)' : 'var(--bad)') + '">' + (s.score == null ? '—' : s.score + ' 分') + '</div>' +
        '<button class="btn sm ghost" data-act="deleteSession" data-id="' + s.id + '" data-title="' + esc(s.title) + '">删除</button></div>' +
    '</div>').join('') || '<p class="muted small">还没有考试记录</p>';
  const pending = S.exam && S.examHidden && S.exam.phase === 'running' ? S.exam : null;
  const pendingLeft = pending ? Math.max(0, Math.round((pending.endAt - Date.now()) / 1000)) : 0;

  return '<section class="formal-entry-bar">' +
      '<div class="formal-entry-info"><span class="formal-entry-kicker">正式考试</span>' +
        '<span class="formal-entry-sub">管理员发布 · 正考、补考各一次</span></div>' +
      '<button class="formal-start-btn" data-act="openFormal"><span>开始考试</span><span class="formal-start-arrow">→</span></button>' +
    '</section>' +
    '<section class="page-head"><div><h1>模拟考试</h1><p class="sub">自定义题量（10 题为单位），按题型比例自动组卷</p></div></section>' +
    (pending ? '<div class="card flat" style="margin-bottom:14px"><div class="spread"><div><b>有一场未完成的考试</b>' +
      '<div class="small muted mt4">' + esc(pending.title) + ' · 已答 ' + Object.values(pending.answers).filter(Boolean).length +
      ' / ' + pending.questions.length + ' 题 · 剩余 ' + fmtClock(pendingLeft) + '</div></div>' +
      '<button class="btn primary sm" data-act="resumeExam">继续考试</button></div></div>' : '') +
    '<div class="card">' +
      '<div class="field"><label>题库（可多选）</label><div class="select-chips">' + (bankChips || '<span class="muted small">先导入题库</span>') + '</div></div>' +
      '<div class="field"><label>题量</label><div class="row"><div class="stepper">' +
        '<button data-act="examMinus">−</button><div class="val">' + c.total + ' 题</div><button data-act="examPlus">＋</button></div>' +
        '<span class="muted small">按 10 题递增，最多 200 题</span></div></div>' +
      '<div class="field"><label>题型配比</label><div class="seg">' +
        '<button class="' + (c.ratioMode === 'auto' ? 'active' : '') + '" data-act="setRatioMode" data-mode="auto">按题库比例</button>' +
        '<button class="' + (c.ratioMode === 'manual' ? 'active' : '') + '" data-act="setRatioMode" data-mode="manual">自定义比例</button></div>' +
        (c.ratioMode === 'manual' ? '<div class="row mt12">' +
          '<label class="small muted">单选 <input class="input" id="rSingle" data-change="ratioPct" type="number" min="0" max="100" value="' + c.ratios.single + '" style="width:76px;height:36px"> %</label>' +
          '<label class="small muted">多选 <input class="input" id="rMulti" data-change="ratioPct" type="number" min="0" max="100" value="' + c.ratios.multi + '" style="width:76px;height:36px"> %</label>' +
          '<label class="small muted">判断 <input class="input" id="rJudge" data-change="ratioPct" type="number" min="0" max="100" value="' + c.ratios.judge + '" style="width:76px;height:36px"> %</label>' +
        '</div>' : '<p class="tiny muted mt8">按所选题库中三种题型的实际数量比例抽题；某题型不足时自动用其他题型补齐。</p>') +
      '</div>' +
      '<div class="field"><label>考试时长</label><div class="row">' +
        '<div class="seg"><button class="' + (c.durationMode === 'auto' ? 'active' : '') + '" data-act="setDurationMode" data-mode="auto">自动（每题 1 分钟）</button>' +
        '<button class="' + (c.durationMode === 'manual' ? 'active' : '') + '" data-act="setDurationMode" data-mode="manual">手动</button></div>' +
        (c.durationMode === 'manual' ? '<input class="input" id="examMinutes" data-change="durationMin" type="number" min="1" max="600" value="' + c.minutes + '" style="width:96px;height:38px"> <span class="muted small">分钟</span>' : '') +
      '</div></div>' +
      '<div class="field"><label class="row small muted" style="gap:6px"><input type="checkbox" data-change="toggleExamShuffle"> 打乱选项顺序</label></div>' +
      '<button class="btn primary block" data-act="startExam">开始模拟考试</button>' +
    '</div>' +
    '<div class="card"><div class="spread" style="margin-bottom:6px"><h3 style="margin:0;font-size:16px">考试记录</h3></div>' + history + '</div>';
}

/* ---------------------------------------------------------------- 正式考试 */
function parseLocalDate(s) {
  if (!s) return 0;
  const t = new Date(String(s).replace(' ', 'T')).getTime();
  return Number.isFinite(t) ? t : 0;
}

function formalStatusChip(item) {
  if (item.status === 'closed') return '<span class="chip">已结束</span>';
  if (item.window === 'upcoming') return '<span class="chip warn">未开始</span>';
  if (item.window === 'closed') return '<span class="chip">已结束</span>';
  return '<span class="chip ok">进行中</span>';
}

function formalScoreInline(attempt, item) {
  if (!attempt || attempt.status !== 'submitted') return '';
  const val = attempt.score == null ? '—' : attempt.score;
  const ok = Number(attempt.score || 0) >= Number(item.pass_score || 0);
  return '<span class="formal-score-inline ' + (ok ? 'ok' : 'bad') + '" title="' +
    (attempt.round_type === 'makeup' ? '补考' : '正考') + '得分">' + val + '<small>分</small></span>';
}

function formalActionHtml(item) {
  const attempts = item.attempts || [];
  const ongoing = attempts.find(a => a.status === 'ongoing');
  const active = item.status === 'published' && item.window === 'open';
  if (ongoing) {
    return '<button class="btn primary sm" data-act="formalResume" data-id="' + ongoing.id + '">继续考试</button>' +
      (item.status === 'closed' ? '<span class="small muted">考试已结束，可在截止前继续完成</span>' : '');
  }
  const normal = item.normal, makeup = item.makeup;
  let actions = '';
  if (normal && normal.status === 'submitted') {
    actions += '<button class="btn ghost sm" data-act="formalViewResult" data-id="' + normal.id + '">正考成绩</button>' +
      formalScoreInline(normal, item);
  }
  if (makeup && makeup.status === 'submitted') {
    actions += '<button class="btn ghost sm" data-act="formalViewResult" data-id="' + makeup.id + '">补考成绩</button>' +
      formalScoreInline(makeup, item);
  }
  if (item.can_start && active) {
    const label = normal ? '开始补考' : '开始正考';
    actions += '<button class="btn primary sm" data-act="formalStart" data-id="' + item.id + '">' + label + '</button>';
  }
  return actions || '<span class="small muted">' + (item.status === 'closed' || item.window === 'closed' ? '考试已结束' : (item.window === 'upcoming' ? '等待开放' : '暂不可参加')) + '</span>';
}

function formalListHtml() {
  const items = S.formal.list || [];
  const focus = Number(S.formal.focusExamId || 0);
  const cards = items.map(item => {
    const counts = item.counts || {};
    const points = item.points || {};
    return '<div class="card formal-card' + (Number(item.id) === focus ? ' focus' : '') +
      '" id="formalExam-' + item.id + '">' +
      '<div class="spread"><div><div class="formal-title">' + esc(item.title || '') + '</div>' +
        '<div class="tiny muted mt4">' + esc((item.open_at || '').slice(0, 16)) + ' 至 ' + esc((item.close_at || '').slice(0, 16)) + '</div></div>' +
        formalStatusChip(item) + '</div>' +
      '<div class="meta mt12"><span class="chip primary">' + item.total + ' 题</span>' +
        '<span class="chip">单选 ' + (counts.single || 0) + ' / ' + (points.single || 0) + '分</span>' +
        '<span class="chip">多选 ' + (counts.multi || 0) + ' / ' + (points.multi || 0) + '分</span>' +
        '<span class="chip">判断 ' + (counts.judge || 0) + ' / ' + (points.judge || 0) + '分</span>' +
        '<span class="chip">' + Math.round((item.duration_sec || 0) / 60) + ' 分钟</span>' +
        '<span class="chip">及格 ' + item.pass_score + ' 分</span></div>' +
      (item.description ? '<p class="small muted mt8">' + esc(item.description) + '</p>' : '') +
      '<div class="actions mt12">' + formalActionHtml(item) + '</div>' +
    '</div>';
  }).join('') || '<div class="card" style="text-align:center;padding:38px"><p class="muted">暂无正式考试，等待管理员发布。</p></div>';
  return '<section class="page-head"><div><h1>正式考试</h1><p class="sub">管理员发布的考试，正考、补考各一次；结束后的考试不再显示，本人参加过的仍可查看成绩</p></div>' +
      '<div class="actions"><button class="btn ghost sm" data-act="formalBack">返回模拟考试</button></div></section>' + cards;
}

function formalOrders(questions) {
  const orders = {};
  (questions || []).forEach(q => { orders[q.id] = optionKeys(q); });
  return orders;
}

function enterFormalAttempt(d) {
  const deadlineAt = d.remaining_sec != null
    ? Date.now() + Number(d.remaining_sec) * 1000
    : parseLocalDate(d.deadline_at);
  S.formal.active = {
    attemptId: d.attempt_id, examId: d.exam_id, title: d.title,
    roundType: d.round_type, attemptNo: d.attempt_no,
    questions: d.questions || [], answers: d.answers || {},
    orders: formalOrders(d.questions), deadlineAt: deadlineAt,
    submitting: false, saveTimer: 0,
  };
  S.formal.result = null;
  S.formal.view = false;
  S.formal.navOpen = false;
  S.tab = 'exam';
  startFormalTimer();
  render();
}

function formalRunHtml() {
  const a = S.formal.active;
  const left = Math.max(0, Math.round((a.deadlineAt - Date.now()) / 1000));
  const expired = left <= 0;
  const answered = Object.values(a.answers || {}).filter(Boolean).length;
  const nav = a.questions.map((q, i) =>
    '<button class="formal-cell ' + ((a.answers[q.id] || '') ? 'answered' : '') +
    '" data-act="jumpFormal" data-qid="' + q.id + '">' + (i + 1) + '</button>').join('');
  const paper = a.questions.map((q, i) => {
    const ans = a.answers[q.id] || '';
    return '<section class="card formal-q" id="formalQ-' + q.id + '" data-qid="' + q.id + '">' +
      '<div class="formal-q-head"><span class="chip primary">第 ' + (i + 1) + ' 题</span>' +
        '<span class="chip">' + TYPES[q.qtype] + '</span>' +
        '<span class="chip">' + (q.points || 0) + ' 分</span>' +
        (q.chapter ? '<span class="chip">' + esc(q.chapter) + '</span>' : '') + '</div>' +
      '<div class="q-stem">' + esc(q.stem) + '</div>' +
      '<div class="options">' + optionHtml(q, null, ans.split(''), a.orders[q.id], 'pickFormalOption', q.id) + '</div>' +
    '</section>';
  }).join('');
  return '<div class="formal-top"><div class="formal-timer-wrap"><span class="tiny muted">剩余时间</span>' +
      '<span class="timer" id="formalTimer">' + fmtClock(left) + '</span></div>' +
      '<div class="formal-top-title"><b>' + esc(a.title) + '</b><div class="tiny muted">' +
        (a.roundType === 'makeup' ? '补考' : '正考') + ' · 已答 <span id="formalAnsCount">' + answered + '</span> / ' + a.questions.length + '</div></div>' +
      '<div class="grow"></div><button class="btn sm ghost formal-nav-toggle" id="formalNavToggle" data-act="toggleFormalNav" aria-expanded="' + (S.formal.navOpen ? 'true' : 'false') + '">答题卡</button>' +
      '<button class="btn sm primary" data-act="formalSubmit">交卷</button></div>' +
    (expired ? '<div class="formal-expired">考试时间已到，不能再修改答案。' +
      (a.autoSubmitFailed ? '自动交卷失败，请手动点击“交卷”。' : '正在自动交卷…') + '</div>' : '') +
    '<div class="formal-layout"><aside class="formal-nav' + (S.formal.navOpen ? ' open' : '') + '" id="formalNavPanel"><div class="formal-nav-head"><span>答题卡 <span class="tiny muted">点击题号跳转</span></span>' +
      '<button class="formal-nav-close" type="button" data-act="toggleFormalNav" aria-label="收起答题卡">✕</button></div>' +
      '<div class="formal-grid" id="formalNav">' + nav + '</div>' +
      '<div class="formal-legend"><span class="dot answered"></span>已答 <span class="dot"></span>未答</div></aside>' +
      '<div class="formal-paper">' + paper + '</div></div>';
}

function setFormalNavOpen(open) {
  const nav = $('#formalNavPanel');
  if (!nav) return;
  S.formal.navOpen = !!open;
  nav.classList.toggle('open', S.formal.navOpen);
  const btn = $('#formalNavToggle');
  if (btn) {
    btn.setAttribute('aria-expanded', S.formal.navOpen ? 'true' : 'false');
    btn.textContent = S.formal.navOpen ? '收起' : '答题卡';
  }
}

function updateFormalQuestion(qid) {
  const a = S.formal.active;
  if (!a) return;
  const q = a.questions.find(x => String(x.id) === String(qid));
  if (!q) return;
  const ans = a.answers[q.id] || '';
  const sec = document.getElementById('formalQ-' + q.id);
  if (!sec) return;
  sec.querySelectorAll('.option').forEach(btn => {
    btn.classList.toggle('selected', ans.split('').includes(btn.dataset.key));
  });
}

function updateFormalNav() {
  const a = S.formal.active;
  if (!a) return;
  const answered = Object.values(a.answers || {}).filter(Boolean).length;
  const cnt = document.getElementById('formalAnsCount');
  if (cnt) cnt.textContent = answered;
  const nav = document.getElementById('formalNav');
  if (nav) nav.querySelectorAll('.formal-cell').forEach(cell => {
    const qid = cell.dataset.qid;
    cell.classList.toggle('answered', !!(a.answers[qid] || ''));
  });
}

function scheduleFormalSave() {
  const a = S.formal.active;
  if (!a || a.submitting) return;
  clearTimeout(a.saveTimer);
  a.saveTimer = setTimeout(() => {
    if (!S.formal.active || S.formal.active !== a || a.submitting) return;
    api('/formal/save', { method: 'POST', body: { attempt_id: a.attemptId, answers: a.answers } }).catch(() => {});
  }, 900);
}

let formalTimerHandle = null;
function startFormalTimer() {
  clearInterval(formalTimerHandle);
  updateFormalTimer();
  formalTimerHandle = setInterval(updateFormalTimer, 1000);
}

function updateFormalTimer() {
  const a = S.formal.active;
  if (!a) { clearInterval(formalTimerHandle); return; }
  const left = Math.max(0, Math.round((a.deadlineAt - Date.now()) / 1000));
  const el = document.getElementById('formalTimer');
  if (el) el.textContent = fmtClock(left);
  if (left <= 0) {
    a.expired = true;
    if (a.autoSubmitFailed) { clearInterval(formalTimerHandle); return; }
    if (!a.submitting && !a.autoSubmitPending) {
      clearInterval(formalTimerHandle);
      performFormalSubmit(true);
    }
  }
}

async function formalGone(e) {
  // 管理员删除了考试：用户端立即退出答题/成绩视图，回到正式考试列表并刷新
  if (!e || e.status !== 404) return false;
  clearInterval(formalTimerHandle);
  S.formal.active = null;
  S.formal.result = null;
  S.formal.view = true;
  S.tab = 'exam';
  try { await loadFormalExams(); } catch (_) { /* 忽略 */ }
  render();
  toast('这场考试已被管理员删除');
  return true;
}

async function performFormalSubmit(auto) {
  const a = S.formal.active;
  if (!a || a.submitting) return;
  a.submitting = true;
  if (auto) a.autoSubmitPending = true;
  clearTimeout(a.saveTimer);
  clearInterval(formalTimerHandle);
  try {
    const d = await api('/formal/submit', { method: 'POST', body: { attempt_id: a.attemptId, answers: a.answers } });
    S.tab = 'exam';
    S.formal.active = null;
    S.formal.result = d;
    S.formal.view = false;
    S.resultMap = { mode: 'formal', open: false };
    render();
    toast(auto ? '考试时间到，已自动交卷' : '交卷成功');
  } catch (e) {
    a.submitting = false;
    a.autoSubmitPending = false;
    if (await formalGone(e)) return;
    if (auto || Date.now() >= a.deadlineAt) {
      a.autoSubmitFailed = true;
      a.expired = true;
      clearInterval(formalTimerHandle);
      const top = document.querySelector('.formal-top');
      if (top && !document.querySelector('.formal-expired')) {
        top.insertAdjacentHTML('afterend', '<div class="formal-expired">考试时间已到，不能再修改答案。自动交卷失败，请手动点击“交卷”。</div>');
      }
      toast('自动交卷失败：' + e.message + '。答题已锁定，请手动点击“交卷”重试');
    } else {
      startFormalTimer();
      toast(e.message);
    }
  }
}

function formalResultHtml() {
  const d = S.formal.result || {};
  const pass = d.pass;
  const detail = d.detail || [];
  const items = detail.map((q, i) => reviewItemHtml({
    ...q, correct: canonAnswer(q.answer) === canonAnswer((d.answers || {})[q.id]),
    user_answer: (d.answers || {})[q.id] || '',
  }, i)).join('');
  return '<section class="page-head"><div><h1>考试成绩</h1><p class="sub">' + esc(d.title || '') + ' · ' +
      (d.round_type === 'makeup' ? '补考' : '正考') + '</p></div>' +
      '<div class="actions"><button class="btn ghost sm" data-act="openFormal">返回正式考试</button></div></section>' +
    '<div class="formal-score-hero ' + (pass ? 'ok' : 'bad') + '">' +
      '<span class="big">' + (d.score == null ? '—' : d.score) + '<small>分</small></span>' +
      '<span class="pill">' + (pass ? '及格' : '未及格') + '</span>' +
      '<div class="hint">答对 ' + (d.correct_count || 0) + ' / ' + (d.total_count || 0) + ' 题 · 及格分 ' + (d.pass_score || 80) + ' 分 · 用时 ' + fmtDur(d.duration_sec) + '</div>' +
    '</div>' +
    '<div class="card"><div class="stat-strip" style="margin-bottom:0">' +
        '<div class="stat"><div class="num">' + (pass ? '及格' : '未及格') + '</div><div class="label">结果</div></div>' +
        '<div class="stat clickable-stat" data-act="showFormalAnswerMap" title="点击查看答对 / 答错 / 未答题号"><div class="num">' + (d.correct_count || 0) + ' / ' + (d.total_count || 0) + '</div><div class="label">答对题数 <span class="stat-more">›</span></div></div>' +
        '<div class="stat"><div class="num">' + (d.pass_score || 80) + '</div><div class="label">及格分</div></div>' +
        '<div class="stat"><div class="num" style="font-size:18px">' + fmtDur(d.duration_sec) + '</div><div class="label">用时</div></div>' +
    '</div></div>' +
    (items ? '<div class="card"><h3 style="margin:0 0 6px;font-size:16px">逐题解析</h3>' + items + '</div>' :
      '<div class="card"><p class="muted">暂无答题明细。</p></div>') +
    resultMapHtml();
}


/* ---------------------------------------------------------------- 管理后台 */
function adminAllowedTabs() {
  const role = (S.auth.user || {}).role;
  const tabs = [];
  if (role === 'super_admin' || role === 'exam_admin') tabs.push(['exams', '正式考试']);
  tabs.push(['users', '用户']);
  tabs.push(['departments', '部门']);
  tabs.push(['invites', '邀请码']);
  if (role === 'super_admin' || role === 'bank_admin') tabs.push(['submissions', '题库审核']);
  if (role === 'super_admin' || role === 'exam_admin') tabs.push(['exams', '正式考试']);
  return tabs.filter((x, i, a) => a.findIndex(y => y[0] === x[0]) === i);
}

function adminHtml() {
  const tabs = adminAllowedTabs();
  if (!tabs.some(([id]) => id === S.admin.tab)) S.admin.tab = tabs[0] ? tabs[0][0] : 'users';
  let body = '';
  if (S.admin.tab === 'users') body = adminUsersHtml();
  else if (S.admin.tab === 'departments') body = adminDepartmentsHtml();
  else if (S.admin.tab === 'invites') body = adminInvitesHtml();
  else if (S.admin.tab === 'submissions') body = adminSubmissionsHtml();
  else body = adminExamsHtml();
  return '<section class="page-head"><div><h1>管理后台</h1><p class="sub">当前账号：' +
      esc((S.auth.user || {}).role_label || '') + '</p></div></section>' +
    '<div class="seg admin-seg">' + tabs.map(([id, label]) =>
      '<button class="' + (S.admin.tab === id ? 'active' : '') + '" data-act="adminTab" data-tab="' + id + '">' + label + '</button>').join('') + '</div>' +
    body;
}

function canAdminDeleteUser(u) {
  const me = S.auth.user || {};
  if (!me.id || String(u.id) === String(me.id)) return false;
  if (u.role === 'super_admin') return false;
  if (ADMIN_ROLES.includes(u.role) && me.role !== 'super_admin') return false;
  return true;
}

function adminUsersHtml() {
  const rows = (S.admin.users || []).map(u => {
    const isSuper = (S.auth.user || {}).role === 'super_admin';
    const canTouchAdmin = isSuper || !ADMIN_ROLES.includes(u.role);
    return '<div class="admin-row" data-search="' +
      esc((u.name || '').toLowerCase() + ' ' + (u.police_no || '').toLowerCase()) + '">' +
    '<div class="admin-main"><b>' + esc(u.name) + '</b><span class="small muted">' + esc(u.police_no) +
      ' · ' + esc(u.department || '未分部门') + '</span></div>' +
    '<span class="chip ' + (u.role === 'super_admin' ? 'warn' : 'primary') + '">' + esc(ROLE_LABELS[u.role] || u.role) + '</span>' +
    '<div class="admin-actions">' +
      (canTouchAdmin
        ? '<button class="btn sm ghost" data-act="adminResetPwd" data-id="' + u.id + '" data-name="' + esc(u.name) + '" data-no="' + esc(u.police_no) + '">改密</button>'
        : '') +
      (isSuper
        ? '<button class="btn sm ghost" data-act="adminChangeRole" data-id="' + u.id + '" data-role="' + u.role + '" data-name="' + esc(u.name) + '">角色</button>'
        : '') +
      '<button class="btn sm ghost" data-act="adminChangeDept" data-id="' + u.id + '" data-dept="' + (u.department_id || '') + '" data-name="' + esc(u.name) + '">部门</button>' +
      (canTouchAdmin
        ? '<button class="btn sm ghost" data-act="adminResetUserStats" data-id="' + u.id + '" data-name="' + esc(u.name) + '" data-no="' + esc(u.police_no) + '">重置统计</button>'
        : '') +
      (canAdminDeleteUser(u) ? '<button class="btn sm danger" data-act="adminDeleteUser" data-id="' + u.id + '" data-name="' + esc(u.name) + '" data-no="' + esc(u.police_no) + '">删除</button>' : '') +
    '</div>' +
  '</div>';
  }).join('') || '<p class="muted small">暂无用户</p>';
  return '<div class="card"><div class="spread mb12" style="gap:10px;flex-wrap:wrap">' +
      '<h3 style="margin:0;font-size:16px">用户管理</h3>' +
      '<input class="input" id="adminUserSearch" maxlength="30" placeholder="搜索姓名或警号" value="' + esc(S.admin.userQuery || '') + '" style="max-width:240px">' +
      '<span class="small muted" id="adminUserCount">共 ' + (S.admin.users || []).length + ' 人</span></div>' +
    '<div id="adminUserRows">' + rows + '</div></div>';
}

function adminDepartmentsHtml() {
  const list = S.admin.departments || [];
  const rows = list.map((d, idx) => {
    const names = (d.users || []).map(u => '<button class="dept-user-link" data-act="adminManageUser" data-id="' + u.id + '">' +
      esc(u.name) + '</button>').join('、') || '<span class="muted">暂无用户</span>';
    return '<div class="admin-row dept-sort-row" data-dept-id="' + d.id + '">' +
      '<button class="dept-handle" type="button" title="拖动排序" aria-label="拖动排序"><i></i><i></i><i></i></button>' +
      '<div class="admin-main"><b>' + esc(d.name) + '</b><span class="small muted">' + (d.user_count || 0) + ' 人</span>' +
        '<div class="dept-users">' + names + '</div></div>' +
      '<div class="admin-actions dept-actions">' +
        '<div class="dept-move">' +
          '<button class="btn sm ghost dept-move-btn" data-act="moveDepartment" data-id="' + d.id + '" data-delta="-1" title="上移"' + (idx === 0 ? ' disabled' : '') + '>↑</button>' +
          '<button class="btn sm ghost dept-move-btn" data-act="moveDepartment" data-id="' + d.id + '" data-delta="1" title="下移"' + (idx === list.length - 1 ? ' disabled' : '') + '>↓</button>' +
        '</div>' +
        '<button class="btn sm ghost" data-act="adminRenameDepartment" data-id="' + d.id +
        '" data-name="' + esc(d.name) + '">改名</button>' +
        '<button class="btn sm danger" data-act="adminDeleteDepartment" data-id="' + d.id +
        '" data-name="' + esc(d.name) + '" data-count="' + (d.user_count || 0) + '">删除</button></div></div>';
  }).join('') || '<p class="muted small">暂无部门</p>';
  return '<div class="card"><h3 style="margin:0 0 10px;font-size:16px">新增部门</h3>' +
    '<div class="row"><input class="input grow" id="deptName" maxlength="40" placeholder="输入部门名称，例如：治安大队">' +
    '<button class="btn primary" data-act="adminCreateDepartment">添加</button></div></div>' +
    '<div class="card"><div class="spread mb12"><h3 style="margin:0;font-size:16px">部门列表</h3>' +
      '<div class="dept-sort-tools"><span class="small muted">共 ' + list.length + ' 个</span>' +
      (list.length > 1 ? '<button class="btn sm ghost" data-act="smartSortDepartments" title="按部门人数从多到少排序，人数相同按名称">按人数智能排序</button>' : '') +
      '</div></div>' +
    (list.length > 1 ? '<p class="tiny muted dept-sort-hint">拖动左侧手柄即可排序；也可点 ↑↓ 单步调整，或一键按人数智能排序</p>' : '') +
    rows + '</div>';
}

function adminInvitesHtml() {
  const actor = (S.auth.user || {}).role;
  const roles = actor === 'super_admin' ? ['user', 'bank_admin', 'exam_admin', 'super_admin'] : ['user'];
  const roleOpts = roles.map(k => '<option value="' + k + '">' + ROLE_LABELS[k] + '</option>').join('');
  const rows = (S.admin.invites || []).map(i => {
    const canManage = actor === 'super_admin' || i.role === 'user';
    return '<div class="admin-row">' +
    '<div class="admin-main"><b class="mono">' + esc(i.code) + '</b><span class="small muted">' + esc(ROLE_LABELS[i.role] || i.role) +
      ' · 已用 ' + i.used_count + '/' + i.max_uses + (i.expires_at ? ' · 至 ' + esc(i.expires_at.slice(0, 16)) : '') + '</span></div>' +
    '<div class="admin-actions"><button class="btn sm ghost" data-act="adminCopyCode" data-code="' + esc(i.code) + '">复制</button>' +
      (canManage ? '<button class="btn sm danger" data-act="adminDisableInvite" data-code="' + esc(i.code) + '">停用</button>' : '') + '</div>' +
  '</div>';
  }).join('') || '<p class="muted small">暂无可用邀请码</p>';
  return '<div class="card"><h3 style="margin:0 0 10px;font-size:16px">生成邀请码</h3>' +
    '<div class="admin-form-grid"><label class="small muted">角色<select class="input" id="invRole">' + roleOpts + '</select></label>' +
      '<label class="small muted">可用次数<input class="input" id="invMax" type="number" min="1" max="1000" value="1"></label>' +
      '<label class="small muted">有效天数<input class="input" id="invDays" type="number" min="0" max="3650" value="7"></label></div>' +
    '<button class="btn primary sm mt8" data-act="adminCreateInvite">生成</button></div>' +
    '<div class="card"><h3 style="margin:0 0 10px;font-size:16px">邀请码列表</h3>' + rows + '</div>';
}

function adminSubmissionsHtml() {
  const rows = (S.admin.submissions || []).map(s => '<div class="admin-row">' +
    '<div class="admin-main"><b>' + esc(s.name) + '</b><span class="small muted">' + esc(s.police_no) + ' · ' +
      esc(s.submitter_name) + ' · ' + s.question_count + ' 题 · ' + esc((s.created_at || '').slice(0, 16)) + '</span></div>' +
    '<div class="admin-actions"><button class="btn sm ghost" data-act="adminSubmissionDetail" data-id="' + s.id + '">查看</button>' +
      '<button class="btn sm primary" data-act="adminApproveSubmission" data-id="' + s.id + '">通过</button>' +
      '<button class="btn sm danger" data-act="adminRejectSubmission" data-id="' + s.id + '">驳回</button></div>' +
  '</div>').join('') || '<p class="muted small">暂无待审核投稿</p>';
  return '<div class="card"><div class="spread mb12"><h3 style="margin:0;font-size:16px">私有题库投稿审核</h3>' +
    '<span class="small muted">待审核 ' + (S.admin.submissions || []).length + ' 个</span></div>' + rows + '</div>';
}

function adminExamBankChips() {
  if (!S.admin.examBankIds.length) {
    S.admin.examBankIds = (S.banks || []).filter(b => b.is_public).map(b => b.id);
  }
  const publicBanks = (S.banks || []).filter(b => b.is_public);
  return publicBanks.map(b => '<button class="chip-btn ' + (S.admin.examBankIds.includes(b.id) ? 'active' : '') +
    '" data-act="adminExamBank" data-id="' + b.id + '">' + esc(b.name) + '</button>').join('') ||
    '<span class="small muted">没有公共题库</span>';
}

function adminExamPreviewText() {
  const v = id => Number(($(id) || {}).value || 0);
  const counts = [v('#axCS'), v('#axCM'), v('#axCJ')];
  const points = [v('#axPS'), v('#axPM'), v('#axPJ')];
  const total = counts.reduce((a, b) => a + b, 0);
  const score = counts.reduce((sum, n, i) => sum + n * points[i], 0);
  return '总题数自动合计 ' + total + ' 题 · 总分自动合计 ' + score + ' 分';
}

function updateAdminExamPreview() {
  const v = id => Number(($(id) || {}).value || 0);
  const counts = [v('#axCS'), v('#axCM'), v('#axCJ')];
  const points = [v('#axPS'), v('#axPM'), v('#axPJ')];
  const total = counts.reduce((a, b) => a + b, 0);
  const score = counts.reduce((sum, n, i) => sum + n * points[i], 0);
  const totalEl = $('#axTotal');
  if (totalEl) totalEl.value = total;
  const scoreEl = $('#axScore');
  if (scoreEl) scoreEl.value = score;
  const passEl = $('#axPass');
  if (passEl) passEl.max = Math.max(1, score);
  const el = $('#axPreview');
  if (el) el.textContent = adminExamPreviewText();
}

function nextExamWindow(now) {
  const h = now.getHours();
  if (h >= 4) {
    const close = new Date(now);
    close.setDate(close.getDate() + 1);
    close.setHours(2, 0, 0, 0);
    return { open: now, close: close };
  }
  if (h < 2) {
    const close = new Date(now);
    close.setHours(2, 0, 0, 0);
    return { open: now, close: close };
  }
  const open = new Date(now);
  open.setHours(4, 0, 0, 0);
  const close = new Date(open);
  close.setDate(close.getDate() + 1);
  close.setHours(2, 0, 0, 0);
  return { open: open, close: close };
}

function adminExamsHtml() {
  const now = new Date();
  const local = d => {
    const z = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate()) + 'T' + z(d.getHours()) + ':' + z(d.getMinutes());
  };
  const win = nextExamWindow(now);
  const rows = (S.admin.exams || []).map(e => {
    const ended = e.status === 'closed' || e.window === 'closed';
    const statusText = ended ? '已结束' : (e.status === 'published' ? '已发布' : '草稿');
    return '<div class="admin-row">' +
      '<div class="admin-main"><b>' + esc(e.title) + '</b><span class="small muted">' + e.total + ' 题 · ' +
        Math.round((e.duration_sec || 0) / 60) + ' 分钟 · ' + esc((e.open_at || '').slice(0, 16)) + ' 至 ' + esc((e.close_at || '').slice(0, 16)) +
        ' · 参考 ' + (e.attempt_count || 0) + ' 人 / 交卷 ' + (e.submitted_count || 0) +
        (Number(e.ongoing_count) ? ' / 答题中 ' + e.ongoing_count + ' 人' : '') + '</span></div>' +
      '<span class="chip ' + (ended ? '' : 'ok') + '">' + statusText + '</span>' +
      '<div class="admin-actions"><button class="btn sm ghost" data-act="adminExamResults" data-id="' + e.id + '">成绩</button>' +
        '<button class="btn sm ghost" data-act="adminExamExport" data-id="' + e.id + '" data-type="summary" title="导出汇总">汇总</button>' +
        '<button class="btn sm ghost" data-act="adminExamExport" data-id="' + e.id + '" data-type="detail" title="导出明细">明细</button>' +
        (!ended && e.status === 'published' ? '<button class="btn sm danger" data-act="adminCloseExam" data-id="' + e.id + '" data-title="' + esc(e.title) + '" data-ongoing="' + (e.ongoing_count || 0) + '">结束</button>' : '') +
        (ended || e.status === 'draft' ? '<button class="btn sm danger" data-act="adminDeleteExam" data-id="' + e.id + '" data-title="' + esc(e.title) + '" data-attempts="' + (e.attempt_count || 0) + '" data-ongoing="' + (e.ongoing_count || 0) + '">删除</button>' : '') +
      '</div></div>';
  }).join('') || '<p class="muted small">暂无正式考试</p>';
  return '<div class="card"><h3 style="margin:0 0 10px;font-size:16px">发布正式考试</h3>' +
    '<div class="field"><label>考试名称</label><input class="input" id="axTitle" maxlength="60" placeholder="例如：2026 年执法资格模拟考"></div>' +
    '<div class="field"><label>说明（可选）</label><input class="input" id="axDesc" maxlength="200" placeholder="考试范围、注意事项"></div>' +
    '<div class="field"><label>组卷方式</label><select class="input" id="axMode"><option value="random">每人随机抽题（试卷池）</option><option value="same">正考、补考各一套（同轮统一）</option></select></div>' +
    '<label class="small muted row" style="gap:8px;margin:-2px 0 10px"><input type="checkbox" id="axShuffle"> 打乱选项顺序</label>' +
    '<div class="field"><label>公共题库（可多选）</label><div class="select-chips">' + adminExamBankChips() + '</div></div>' +
    '<div class="admin-form-grid"><label class="key-field"><span>总题数</span><input class="input key-input" id="axTotal" type="number" value="50" readonly aria-readonly="true"></label>' +
      '<label class="small muted">单选数量<input class="input" id="axCS" type="number" min="0" value="20" data-change="adminExamCfg"></label>' +
      '<label class="small muted">多选数量<input class="input" id="axCM" type="number" min="0" value="15" data-change="adminExamCfg"></label>' +
      '<label class="small muted">判断数量<input class="input" id="axCJ" type="number" min="0" value="15" data-change="adminExamCfg"></label></div>' +
    '<div class="admin-form-grid"><label class="key-field"><span>总分</span><input class="input key-input" id="axScore" type="number" value="100" readonly aria-readonly="true"></label>' +
      '<label class="small muted">单选每题分<input class="input" id="axPS" type="number" min="1" value="2" data-change="adminExamCfg"></label>' +
      '<label class="small muted">多选每题分<input class="input" id="axPM" type="number" min="1" value="3" data-change="adminExamCfg"></label>' +
      '<label class="small muted">判断每题分<input class="input" id="axPJ" type="number" min="1" value="1" data-change="adminExamCfg"></label></div>' +
    '<div class="admin-form-grid"><label class="small muted">及格分<input class="input" id="axPass" type="number" min="1" max="100" value="80"></label>' +
      '<label class="key-field"><span>时长（分钟）</span><input class="input key-input" id="axMinutes" type="number" min="1" max="600" value="60"></label>' +
      '<label class="small muted">随机试卷池<input class="input" id="axPool" type="number" min="1" max="500" value="120"></label></div>' +
    '<div class="admin-form-grid"><label class="small muted">开始时间<input class="input" id="axOpen" type="datetime-local" value="' + local(win.open) + '"></label>' +
      '<label class="small muted">结束时间<input class="input" id="axClose" type="datetime-local" value="' + local(win.close) + '"></label>' +
      '<label class="small muted">最终成绩<select class="input" id="axRule"><option value="best">两次取最高</option><option value="makeup">以补考为准</option></select></label></div>' +
    '<p class="small muted mt8" id="axPreview">总题数自动合计 50 题 · 总分自动合计 100 分</p>' +
    '<button class="btn primary block mt8" data-act="adminCreateExam">发布考试</button></div>' +
    '<div class="card"><h3 style="margin:0 0 10px;font-size:16px">已发布考试</h3>' + rows + '</div>';
}

function adminResultsHtml(d) {
  const rows = (d.items || []).map(r => {
    const normalStatus = r.normal_status_text || (r.normal_score == null ? '未参加' : '已交卷');
    const makeupStatus = r.makeup_status_text || (r.makeup_score == null ? '未参加' : '已交卷');
    const normalScore = r.normal_status === 'submitted' && r.normal_score != null ? r.normal_score : '—';
    const makeupScore = r.makeup_status === 'submitted' && r.makeup_score != null ? r.makeup_score : '—';
    return '<tr><td>' + esc(r.police_no) + '</td><td>' + esc(r.name) + '</td><td>' + esc(r.department) +
      '</td><td>' + esc(normalStatus) + '</td><td>' + normalScore +
      '</td><td>' + esc(makeupStatus) + '</td><td>' + makeupScore +
      '</td><td><b>' + (r.final_score == null ? '—' : r.final_score) + '</b></td><td>' +
      (r.final_score == null ? '—' : (r.passed ? '是' : '否')) + '</td></tr>';
  }).join('');
  return '<div class="table-wrap"><table class="preview-table"><thead><tr><th>警号</th><th>姓名</th><th>部门</th>' +
    '<th>正考状态</th><th>正考分</th><th>补考状态</th><th>补考分</th><th>最终</th><th>及格</th></tr></thead><tbody>' +
    (rows || '<tr><td colspan="9" class="muted">暂无参考记录</td></tr>') + '</tbody></table></div>';
}


function doAdminResetPwd(id, name, policeNo) {
  openModal('重置密码', '<p class="small muted">为 <b>' + esc(name) + '</b>（' + esc(policeNo) + '）设置新密码，至少 6 位。</p>' +
    '<div class="field"><label>新密码</label><input class="input" id="adminNewPwd" type="password" autocomplete="new-password"></div>' +
    '<div class="field"><label>确认新密码</label><input class="input" id="adminNewPwd2" type="password" autocomplete="new-password"></div>',
    '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="doAdminResetPwd" data-id="' + id + '">确定</button>');
}

async function submitAdminResetPwd(id) {
  const pwd = ($('#adminNewPwd') || {}).value || '';
  const pwd2 = ($('#adminNewPwd2') || {}).value || '';
  if (pwd.length < 6) return toast('密码至少 6 位');
  if (pwd !== pwd2) return toast('两次输入的密码不一致');
  try {
    await api('/admin/users/' + id + '/reset_password', { method: 'POST', body: JSON.stringify({ password: pwd }) });
    closeModal(); toast('密码已重置');
  } catch (e) { toast(e.message); }
}

function doAdminChangeRole(id, name, role) {
  const actor = (S.auth.user || {}).role;
  const opts = Object.keys(ROLE_LABELS).filter(k => actor === 'super_admin' || k !== 'super_admin')
    .map(k => '<option value="' + k + '" ' + (k === role ? 'selected' : '') + '>' + ROLE_LABELS[k] + '</option>').join('');
  openModal('修改角色', '<p class="small muted">用户：<b>' + esc(name) + '</b>。' + (actor === 'super_admin' ? '' : '超级管理员角色只能由超级管理员设置。') + '</p>' +
    '<div class="field"><label>角色</label><select class="input" id="adminRoleSel">' + opts + '</select></div>',
    '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="doAdminChangeRole" data-id="' + id + '">保存</button>');
}

async function submitAdminChangeRole(id) {
  const role = ($('#adminRoleSel') || {}).value;
  try {
    await api('/admin/users/' + id + '/role', { method: 'POST', body: JSON.stringify({ role }) });
    closeModal(); toast('角色已更新'); await loadAdmin(); render();
  } catch (e) { toast(e.message); }
}

function findAdminUser(id) {
  const uid = String(id);
  const hit = (S.admin.users || []).find(u => String(u.id) === uid);
  if (hit) return hit;
  for (const d of (S.admin.departments || [])) {
    const u = (d.users || []).find(x => String(x.id) === uid);
    if (u) return { ...u, department: d.name, department_id: d.id };
  }
  return null;
}

function doAdminManageUser(id) {
  const u = findAdminUser(id);
  if (!u) return toast('用户不存在或已注销');
  const deleteBtn = canAdminDeleteUser(u)
    ? '<button class="btn sm danger" data-act="adminDeleteUser" data-id="' + u.id + '" data-name="' + esc(u.name) + '" data-no="' + esc(u.police_no) + '">删除账户</button>'
    : '<span class="small muted">系统管理员账号不支持删除</span>';
  openModal('管理用户',
    '<div class="account-head"><div class="account-name">' + esc(u.name) + '</div>' +
      '<div class="small muted">警号 ' + esc(u.police_no) + ' · ' + esc(ROLE_LABELS[u.role] || u.role) +
      ' · ' + esc(u.department || '未分部门') + '</div></div>' +
    '<div class="row" style="flex-wrap:wrap;gap:8px">' +
      '<button class="btn sm ghost" data-act="adminResetPwd" data-id="' + u.id + '" data-name="' + esc(u.name) + '" data-no="' + esc(u.police_no) + '">修改密码</button>' +
      '<button class="btn sm ghost" data-act="adminChangeDept" data-id="' + u.id + '" data-dept="' + (u.department_id || '') + '" data-name="' + esc(u.name) + '">更改部门</button>' +
      '<button class="btn sm ghost" data-act="adminResetUserStats" data-id="' + u.id + '" data-name="' + esc(u.name) + '" data-no="' + esc(u.police_no) + '">重置统计</button>' +
      (S.auth.user && S.auth.user.role === 'super_admin'
        ? '<button class="btn sm ghost" data-act="adminChangeRole" data-id="' + u.id + '" data-role="' + u.role + '" data-name="' + esc(u.name) + '">修改角色</button>' : '') +
      deleteBtn + '</div>',
    '<button class="btn ghost" data-act="closeModal">关闭</button>');
}

function doAdminChangeDept(id, name, deptId) {
  const opts = ['<option value="">未分部门</option>'].concat((S.admin.departments || []).map(d =>
    '<option value="' + d.id + '" ' + (String(d.id) === String(deptId) ? 'selected' : '') + '>' + esc(d.name) + '</option>')).join('');
  openModal('更改部门', '<p class="small muted">用户：<b>' + esc(name) + '</b></p>' +
    '<div class="field"><label>所在部门</label><select class="input" id="adminDeptSel">' + opts + '</select></div>',
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn primary" data-act="doAdminChangeDept" data-id="' + id + '">保存</button>');
}

async function submitAdminChangeDept(id) {
  const dept = ($('#adminDeptSel') || {}).value || '';
  try {
    await api('/admin/users/' + id + '/department', { method: 'POST', body: { department_id: dept || null } });
    closeModal();
    await loadAdmin();
    render();
    toast('部门已更新');
  } catch (e) { toast(e.message); }
}

function doAdminDeleteUser(id, name, policeNo) {
  openModal('删除账号',
    '<p>确定删除 <b>' + esc(name) + '</b>（' + esc(policeNo) + '）的账号？</p>' +
    '<p class="small muted">删除后该账号无法登录，个人私有题库会一并隐藏；历史正式考试成绩保留。</p>',
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn danger" data-act="doAdminDeleteUser" data-id="' + id + '">确认删除</button>');
}

async function submitAdminDeleteUser(id) {
  try {
    await api('/admin/users/' + id, { method: 'DELETE' });
    closeModal();
    await loadAdmin();
    render();
    toast('账号已删除');
  } catch (e) { toast(e.message); }
}

function doAdminResetUserStats(id, name, policeNo) {
  openModal('重置练习统计',
    '<p>确定重置 <b>' + esc(name) + '</b>（' + esc(policeNo) + '）的练习统计？</p>' +
    '<p class="small muted">答题数、正确率、练习记录和刷题进度会清零；错题集、收藏和正式考试成绩保留。</p>',
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn danger" data-act="doAdminResetUserStats" data-id="' + id + '">确认重置</button>');
}

async function submitAdminResetUserStats(id) {
  try {
    const d = await api('/admin/users/' + id + '/reset_stats', { method: 'POST', body: {} });
    closeModal();
    await loadAdmin();
    if (S.auth.user && String(S.auth.user.id) === String(id)) await loadOverview();
    render();
    toast('已重置：答题 ' + (d.cleared_answers || 0) + ' 条、练习记录 ' + (d.cleared_sessions || 0) + ' 条'); 
  } catch (e) { toast(e.message); }
}

async function doAdminCreateDepartment() {
  const name = (($('#deptName') || {}).value || '').trim();
  if (!name) return toast('请输入部门名称');
  try {
    await api('/admin/departments', { method: 'POST', body: { name: name } });
    await loadAdmin();
    render();
    toast('部门已添加');
  } catch (e) { toast(e.message); }
}

function saveDepartmentOrder(arr, message) {
  S.admin.departments = arr;
  render({ keepScroll: true });
  return api('/admin/departments/reorder', { method: 'POST', body: { ids: arr.map(d => d.id) } })
    .then(() => toast(message))
    .catch(async e => {
      await loadAdmin().catch(() => {});
      render({ keepScroll: true });
      toast(e.message);
    });
}

function smartSortDepartments() {
  const arr = (S.admin.departments || []).slice().sort((a, b) =>
    (Number(b.user_count) || 0) - (Number(a.user_count) || 0) ||
    String(a.name || '').localeCompare(String(b.name || ''), 'zh-Hans-CN'));
  saveDepartmentOrder(arr, '已按人数智能排序');
}

function moveDepartment(id, delta) {
  const arr = (S.admin.departments || []).slice();
  const from = arr.findIndex(d => d.id === id);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= arr.length) return;
  const item = arr.splice(from, 1)[0];
  arr.splice(to, 0, item);
  saveDepartmentOrder(arr, delta < 0 ? '已上移' : '已下移');
}

function doAdminRenameDepartment(id, name) {
  openModal('修改部门名称',
    '<div class="field"><label>部门名称</label><input class="input" id="deptRename" maxlength="40" value="' + esc(name) + '"></div>',
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn primary" data-act="doAdminRenameDepartment" data-id="' + id + '">保存</button>');
}

async function submitAdminRenameDepartment(id) {
  const name = (($('#deptRename') || {}).value || '').trim();
  if (!name) return toast('请输入部门名称');
  if (name.length > 40) return toast('部门名称不能超过 40 字');
  try {
    await api('/admin/departments/' + id, { method: 'POST', body: { name: name } });
    closeModal();
    await loadAdmin();
    render();
    toast('部门名称已修改');
  } catch (e) { toast(e.message); }
}

function doAdminDeleteDepartment(id, name, count) {
  openModal('删除部门',
    '<p>确定删除部门「<b>' + esc(name) + '</b>」？</p>' +
    (Number(count) > 0
      ? '<p class="small muted">该部门下有 ' + count + ' 个用户，删除后这些用户会变为“未分部门”。</p>'
      : '<p class="small muted">该部门暂无用户。</p>'),
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn danger" data-act="doAdminDeleteDepartment" data-id="' + id + '">确认删除</button>');
}

async function submitAdminDeleteDepartment(id) {
  try {
    await api('/admin/departments/' + id, { method: 'DELETE' });
    closeModal();
    await loadAdmin();
    render();
    toast('部门已删除');
  } catch (e) { toast(e.message); }
}

async function doAdminCreateInvite() {
  const role = ($('#invRole') || {}).value || 'user';
  const maxUses = Number(($('#invMax') || {}).value || 1);
  const days = Number(($('#invDays') || {}).value || 0);
  const stamp = ms => {
    const d = new Date(ms), z = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate()) + ' ' + z(d.getHours()) + ':' + z(d.getMinutes()) + ':' + z(d.getSeconds());
  };
  const expiresAt = days > 0 ? stamp(Date.now() + days * 86400000) : null;
  try {
    const d = await api('/admin/invites', { method: 'POST', body: JSON.stringify({ role, max_uses: maxUses, expires_at: expiresAt }) });
    const code = d.code || '';
    await loadAdmin();
    openModal('邀请码已生成', '<div class="invite-code">' + esc(code) + '</div><p class="small muted">请把它发给需要注册的同事。邀请码区分大小写。</p>' +
      '<button class="btn ghost block mt8" data-act="adminCopyCode" data-code="' + esc(code) + '">复制邀请码</button>',
      '<button class="btn primary" data-act="closeModal">完成</button>');
    render();
  } catch (e) { toast(e.message); }
}

async function doAdminCopyCode(code) {
  try {
    await navigator.clipboard.writeText(code); toast('已复制');
  } catch (e) {
    const ta = document.createElement('textarea'); ta.value = code; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('已复制'); } catch (_) { toast('复制失败，请手动选择'); }
    ta.remove();
  }
}

async function doAdminDisableInvite(code) {
  if (!confirm('确定停用邀请码 ' + code + '？')) return;
  try { await api('/admin/invites/' + encodeURIComponent(code) + '/disable', { method: 'POST' }); toast('已停用并移出列表'); await loadAdmin(); render(); }
  catch (e) { toast(e.message); }
}

async function doAdminSubmissionDetail(id) {
  try {
    const d = await api('/admin/submissions/' + id);
    const qs = (d.questions || []).slice(0, 8).map((q, i) => '<p class="small"><b>' + (i + 1) + '.</b> [' + esc(TYPES[q.qtype] || q.qtype) + '] ' + esc(q.stem) + '</p>').join('');
    const pending = d.status === 'pending';
    const statusText = pending ? '待审核' : (d.status === 'approved' ? '已通过' : (d.status === 'rejected' ? '已驳回' : d.status));
    openModal('投稿详情', '<p class="small muted">题库：<b>' + esc(d.name) + '</b> · 共 ' + (d.questions || []).length + ' 题 · ' +
      '<span class="chip ' + (pending ? 'warn' : 'primary') + '">' + esc(statusText) + '</span></p>' +
      (d.description ? '<p class="small muted">' + esc(d.description) + '</p>' : '') + qs +
      ((d.questions || []).length > 8 ? '<p class="small muted">仅预览前 8 题…</p>' : '') +
      (!pending && d.review_note ? '<p class="small muted">审核备注：' + esc(d.review_note) + '</p>' : ''),
      pending
        ? '<button class="btn danger" data-act="doAdminRejectSubmission" data-id="' + id + '">驳回</button>' +
          '<button class="btn primary" data-act="doAdminApproveSubmission" data-id="' + id + '">通过并转为公共</button>'
        : '<button class="btn primary" data-act="closeModal">关闭</button>');
  } catch (e) { toast(e.message); }
}

async function doAdminApproveSubmission(id) {
  try { await api('/admin/submissions/' + id + '/review', { method: 'POST', body: JSON.stringify({ action: 'approve' }) }); closeModal(); toast('已通过，该题库已转为公共题库'); await loadAdmin(); render(); }
  catch (e) { toast(e.message); }
}

function doAdminRejectSubmission(id) {
  openModal('驳回投稿', '<div class="field"><label>驳回原因（必填）</label><textarea class="input" id="adminRejectNote" rows="3"></textarea></div>',
    '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn danger" data-act="doAdminReject" data-id="' + id + '">确认驳回</button>');
}

async function doAdminReject(id) {
  const note = (($('#adminRejectNote') || {}).value || '').trim();
  if (!note) return toast('请填写驳回原因');
  try { await api('/admin/submissions/' + id + '/review', { method: 'POST', body: JSON.stringify({ action: 'reject', note }) }); closeModal(); toast('已驳回'); await loadAdmin(); render(); }
  catch (e) { toast(e.message); }
}

function toggleAdminExamBank(id) {
  if (S.admin.examBankIds.includes(id)) S.admin.examBankIds = S.admin.examBankIds.filter(x => x !== id);
  else S.admin.examBankIds = S.admin.examBankIds.concat(id);
  render();
}

async function doAdminCreateExam() {
  const v = id => (($(id) || {}).value || '').trim();
  const title = v('#axTitle');
  if (!title) return toast('请填写考试名称');
  if (!S.admin.examBankIds.length) return toast('请至少选择一个公共题库');
  const counts = [Number(v('#axCS')), Number(v('#axCM')), Number(v('#axCJ'))];
  const points = [Number(v('#axPS')), Number(v('#axPM')), Number(v('#axPJ'))];
  const total = counts.reduce((a, b) => a + b, 0);
  if (!Number.isInteger(total) || total <= 0) return toast('各题型数量合计必须大于 0');
  if (total > 300) return toast('总题数不能超过 300 题');
  if (counts.some(n => !Number.isInteger(n) || n < 0)) return toast('各题型数量必须是非负整数');
  if (points.some(n => !Number.isInteger(n) || n <= 0)) return toast('每种题型分值必须是正整数');
  if (!(points[1] > points[0] && points[1] > points[2])) return toast('多选题分值必须高于单选题和判断题');
  const totalScore = counts[0] * points[0] + counts[1] * points[1] + counts[2] * points[2];
  const passScore = Number(v('#axPass'));
  if (!(passScore >= 1 && passScore <= totalScore)) return toast('及格分需在 1–' + totalScore + ' 之间');
  const minutes = Number(v('#axMinutes'));
  if (!(minutes >= 1)) return toast('考试时长至少 1 分钟');
  const openAt = v('#axOpen').replace('T', ' ');
  const closeAt = v('#axClose').replace('T', ' ');
  if (!openAt || !closeAt) return toast('请设置开始和结束时间');
  if (closeAt <= openAt) return toast('结束时间必须晚于开始时间');
  try {
    const d = await api('/admin/exams', { method: 'POST', body: JSON.stringify({
      title, description: v('#axDesc'), mode: v('#axMode'), bank_ids: S.admin.examBankIds,
      total, counts: { single: counts[0], multi: counts[1], judge: counts[2] },
      points: { single: points[0], multi: points[1], judge: points[2] }, pass_score: passScore, duration_sec: Math.round(minutes * 60),
      open_at: openAt, close_at: closeAt, pool_size: Number(v('#axPool') || 120),
      final_rule: v('#axRule'), shuffle_options: !!($('#axShuffle') && $('#axShuffle').checked)
    }) });
    toast('考试已发布，生成 ' + (d.papers || 1) + ' 套试卷');
    await loadAdmin(); render();
  } catch (e) { toast(e.message); }
}

async function doAdminExamResults(id) {
  try {
    const d = await api('/admin/exams/' + id + '/results');
    openModal('考试成绩', '<p class="small muted">' + esc((d.exam || {}).title || '') +
      ' · 参考 ' + (d.attended || 0) + ' 人 · 交卷 ' + (d.submitted || 0) +
      ' 人 · 管理员成绩默认不显示</p>' + adminResultsHtml(d),
      '<button class="btn primary" data-act="closeModal">关闭</button>');
  } catch (e) { toast(e.message); }
}

function doAdminCloseExam(id, title, ongoing) {
  const n = Math.max(0, Number(ongoing || 0));
  openModal('结束考试',
    '<p>确定结束考试「<b>' + esc(title || '') + '</b>」？结束后不能再有新的用户开始正考或补考。</p>' +
    (n
      ? '<p class="small" style="color:var(--warn)">仍有 <b>' + n + '</b> 人答题中。结束考试会按他们已保存的答案自动交卷并判分，未作答的题按 0 分计。</p>'
      : '<p class="small muted">当前没有用户正在答题。</p>'),
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn danger" data-act="adminCloseExamConfirm" data-id="' + id + '">确认结束</button>');
}

async function confirmAdminCloseExam(id) {
  try {
    const d = await api('/admin/exams/' + id + '/close', { method: 'POST' });
    closeModal();
    toast(d && d.auto_submitted ? '考试已结束，' + d.auto_submitted + ' 份答题中的答卷已自动交卷' : '考试已结束');
    await loadAdmin();
    render();
  } catch (e) { toast(e.message); }
}

function doAdminDeleteExam(id, title, attemptCount, ongoing) {
  const total = Math.max(0, Number(attemptCount || 0));
  const live = Math.max(0, Number(ongoing || 0));
  openModal('删除考试',
    '<p>确定删除考试「<b>' + esc(title || '') + '</b>」？</p>' +
    (live
      ? '<p class="small" style="color:var(--warn)">还有 <b>' + live + '</b> 人正在答题。删除会立即终止他们的作答，已保存的答案不会保留。</p>'
      : '') +
    (total
      ? '<p class="small muted">这场考试的 <b>' + total + '</b> 份答卷与成绩记录会一并删除。</p>'
      : '<p class="small muted">这场考试还没有人参考。</p>') +
    '<p class="small muted">删除后所有用户的正式考试列表、成绩和通知里都不再显示这场考试，操作不可恢复。</p>',
    '<button class="btn ghost" data-act="closeModal">取消</button>' +
    '<button class="btn danger" data-act="doAdminDeleteExam" data-id="' + id + '">确认删除</button>');
}

async function submitAdminDeleteExam(id) {
  try {
    const d = await api('/admin/exams/' + id, { method: 'DELETE' });
    closeModal();
    await loadAdmin();
    render();
    toast(d && d.attempts ? ('考试已删除，' + d.attempts + ' 份答卷一并清理') : '考试已删除');
  } catch (e) { toast(e.message); }
}

function doAdminExamExport(id, type) {
  window.open(BASE + 'api/admin/exams/' + id + '/export?type=' + encodeURIComponent(type), '_blank');
}


function examRunHtml() {
  const e = S.exam;
  const answered = Object.values(e.answers).filter(Boolean).length;
  const paper = e.questions.map((q, i) => {
    const ans = e.answers[q.id] || '';
    const order = e.orders[q.id] || optionKeys(q);
    return '<section class="card formal-q" id="examQ-' + q.id + '" data-exam-q="1">' +
      '<div class="formal-q-head"><span class="chip primary">第 ' + (i + 1) + ' 题</span>' +
        '<span class="chip">' + TYPES[q.qtype] + '</span>' +
        (q.chapter ? '<span class="chip">' + esc(q.chapter) + '</span>' : '') + '</div>' +
      '<div class="q-stem">' + esc(q.stem) + '</div>' +
      '<div class="options">' + optionHtml(q, null, ans.split(''), order, 'pickMockOption', q.id) + '</div>' +
    '</section>';
  }).join('');
  return '<div class="formal-top"><div class="formal-timer-wrap"><span class="tiny muted">剩余时间</span>' +
      '<span class="timer" id="timer">' + fmtClock((e.endAt - Date.now()) / 1000) + '</span></div>' +
      '<div class="formal-top-title"><b>' + esc(e.title || '模拟考试') + '</b><div class="tiny muted">' +
        '已答 <span id="examAnsCount">' + answered + '</span> / ' + e.questions.length + '</div></div>' +
      '<div class="grow"></div>' +
      '<button class="btn sm ghost" data-act="showAnswerCard">答题卡</button>' +
      '<button class="btn sm primary" data-act="confirmSubmit">' + (e.autoSubmitFailed ? '重新交卷' : '交卷') + '</button>' +
    '</div>' +
    (e.expired ? '<div class="formal-expired">考试时间已到，不能再修改答案。' +
      (e.autoSubmitFailed ? '自动交卷失败，请手动点击“重新交卷”。' : '正在自动交卷…') + '</div>' : '') +
    '<div class="formal-paper exam-paper">' + paper + '</div>' +
    '<p class="tiny muted mt12" style="text-align:center">单页长卷，上下滚动答题；考试模式不即时判题，交卷后统一评分并查看解析</p>';
}

function answerStatusRows(items, answers) {
  const map = answers || {};
  return (items || []).map((q, i) => {
    const ua = String(map[q.id] || '').trim().toUpperCase();
    const right = String(q.answer || '').trim().toUpperCase();
    return { id: q.id, index: i, status: !ua ? 'blank' : (canonAnswer(ua) === canonAnswer(right) ? 'ok' : 'bad') };
  });
}

function resultMapData() {
  if (S.formal.result) {
    const d = S.formal.result;
    return { mode: 'formal', title: '答题卡', showOk: true, rows: answerStatusRows(d.detail || [], d.answers || {}) };
  }
  if (S.exam && S.exam.phase === 'result' && !S.examHidden) {
    const d = S.exam.data || {};
    const answers = {};
    (d.items || []).forEach(q => { answers[q.id] = q.user_answer || ''; });
    const rows = answerStatusRows(d.items || [], answers).filter(r => r.status !== 'ok');
    return { mode: 'mock', title: '答错 / 未答', showOk: false, rows };
  }
  return null;
}

function resultMapHtml() {
  const data = resultMapData();
  if (!data) return '';
  const rows = data.rows;
  const counts = { ok: 0, bad: 0, blank: 0 };
  rows.forEach(r => { counts[r.status] += 1; });
  const open = !!(S.resultMap && S.resultMap.mode === data.mode && S.resultMap.open);
  const cells = rows.length
    ? '<div class="answer-grid answer-map">' + rows.map(r =>
        '<button class="cell ' + r.status + '" data-act="jumpReview" data-qid="' + r.id + '">' +
        (r.index + 1) + '</button>').join('') + '</div>'
    : '<p class="muted small">没有可展示的题目。</p>';
  const legend = '<div class="answer-map-legend">' +
    (data.showOk ? '<span class="dot ok"></span>答对 ' + counts.ok + ' 题 ' : '') +
    '<span class="dot bad"></span>答错 ' + counts.bad + ' 题 ' +
    '<span class="dot blank"></span>未答 ' + counts.blank + ' 题</div>';
  return '<div class="result-map' + (open ? ' open' : '') + '" id="resultMap" data-mode="' + data.mode + '">' +
      '<div class="result-map-panel" id="resultMapPanel">' +
        '<div class="result-map-head"><b>' + data.title + '</b><span class="tiny muted">共 ' + rows.length + ' 题</span>' +
          '<button type="button" class="result-map-close" data-act="toggleResultMap" aria-label="收起答题卡">✕</button></div>' +
        cells + legend +
        '<p class="tiny muted mt12">点击题号跳转，答题卡会收起；需要再次查看时点右下角“答题卡”。</p>' +
      '</div>' +
      '<button type="button" class="result-map-fab" data-act="toggleResultMap" aria-expanded="' + (open ? 'true' : 'false') + '">' +
        '<span class="rm-ico">▦</span><span>答题卡</span><span class="rm-count">' + rows.length + '</span>' +
      '</button>' +
    '</div>';
}

function setResultMapOpen(open) {
  if (!S.resultMap) S.resultMap = { mode: '', open: false };
  const el = document.getElementById('resultMap');
  if (el && el.dataset.mode) S.resultMap.mode = el.dataset.mode;
  S.resultMap.open = !!open;
  if (!el) return;
  el.classList.toggle('open', !!open);
  const fab = el.querySelector('.result-map-fab');
  if (fab) fab.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function examResultHtml() {
  const e = S.exam;
  const d = e.data || {};
  const items = d.items || [];
  const pct = d.score != null ? d.score : 0;
  const review = e.review;
  return '<section class="page-head"><div><h1>' + (review ? '考试回顾' : '考试结果') + '</h1>' +
      '<p class="sub">' + esc(d.title || '') + ' · ' + (d.created_at || '').slice(0, 16) + '</p></div>' +
      '<div class="actions"><button class="btn ghost" data-act="exitExam">返回考试</button></div></section>' +
    '<div class="card">' +
      '<div class="score-wrap">' +
        '<div class="score-ring ' + (pct >= 60 ? 'ok' : 'bad') + '" style="--p:' + pct + '">' +
          '<div class="score">' + pct + '<small>分</small></div></div>' +
        '<div class="grow"><div class="stat-strip" style="margin-bottom:0">' +
          '<div class="stat"><div class="num">' + (d.correct || 0) + ' / ' + (d.total || 0) + '</div><div class="label">答对题数</div></div>' +
          '<div class="stat clickable-stat" data-act="showExamWrongMap" title="点击查看答错 / 未答题号"><div class="num">' + (d.total - d.correct) + '</div><div class="label">答错 / 未答 <span class="stat-more">›</span></div></div>' +
          '<div class="stat"><div class="num" style="font-size:19px">' + fmtDur(d.duration) + '</div><div class="label">用时</div></div>' +
          '<div class="stat"><div class="num">' + (d.composition ? '单选' + d.composition.single + ' 多选' + d.composition.multi + ' 判断' + d.composition.judge : '—') + '</div><div class="label">题型构成</div></div>' +
        '</div></div>' +
      '</div>' +
    '</div>' +
    '<div class="card"><h3 style="margin:0 0 6px;font-size:16px">逐题解析</h3>' +
      items.map((q, i) => reviewItemHtml(q, i)).join('') + '</div>' +
    resultMapHtml();
}

function reviewItemHtml(q, i) {
  const ok = q.correct;
  const unanswered = !String(q.user_answer || '').trim();
  const statusLabel = ok ? '答对' : (unanswered ? '未答' : '答错');
  const statusCls = ok ? 'ok' : (unanswered ? '' : 'bad');
  const yourColor = ok ? 'var(--ok)' : (unanswered ? 'var(--muted)' : 'var(--bad)');
  const order = optionKeys(q);
  const opts = order.map((key, idx) => {
    const o = q.options.find(x => x.key === key) || { key, text: '' };
    let cls = 'opt-line';
    if (q.answer.split('').includes(key)) cls += ' right';
    else if ((q.user_answer || '').split('').includes(key)) cls += ' wrong';
    return '<div class="' + cls + '">' + String.fromCharCode(65 + idx) + '. ' + esc(o.text) + '</div>';
  }).join('');
  const yours = q.qtype === 'judge'
    ? ((q.user_answer === 'A' ? '正确' : q.user_answer === 'B' ? '错误' : '未答'))
    : (q.user_answer ? optionLetters(q, q.user_answer, order) : '未答');
  const right = q.qtype === 'judge' ? (q.answer === 'A' ? '正确' : '错误') : optionLetters(q, q.answer, order);
  return '<div class="review-item" id="reviewQ-' + q.id + '">' +
    '<div class="tag-row"><span class="chip ' + statusCls + '">' + (i + 1) + ' · ' + statusLabel + '</span>' +
    '<span class="chip">' + TYPES[q.qtype] + '</span>' +
    (q.chapter ? '<span class="chip">' + esc(q.chapter) + '</span>' : '') + '</div>' +
    '<div class="stem">' + esc(q.stem) + '</div>' +
    '<div class="mt8">' + opts + '</div>' +
    '<div class="row small mt8"><span class="muted">你的答案：<b style="color:' + yourColor + '">' + esc(yours) + '</b></span>' +
      '<span class="muted">正确答案：<b style="color:var(--ok)">' + esc(right) + '</b></span></div>' +
    (q.analysis ? '<div class="analysis" style="margin-top:10px"><b>解析</b>' + esc(q.analysis) + '</div>' : '') +
  '</div>';
}

/* ---------------------------------------------------------------- 错题 / 收藏 */
function wrongViewHtml() {
  if (S.wrong.view === 'fav') return favoritesHtml();
  const items = S.wrong.items || [];
  const bankOpts = '<option value="">全部题库</option>' + S.banks.map(b =>
    '<option value="' + b.id + '" ' + (String(S.wf.bankId) === String(b.id) ? 'selected' : '') + '>' + esc(b.name) + '</option>').join('');

  const cards = items.map(q => {
    const star = q.starred;
    const picked = S.wrongSelected.includes(Number(q.id));
    return '<div class="card wrong-card">' +
      '<div class="row">' +
        '<label class="pick-box"><input type="checkbox" data-change="pickWrong" data-id="' + q.id + '" ' + (picked ? 'checked' : '') + '> 选择</label>' +
        '<span class="chip bad">错 ' + q.wrong_count + ' 次</span>' +
        (q.wrong_count >= 2 ? '<span class="chip warn">★ 重点</span>' : '') +
        '<span class="chip primary">' + TYPES[q.qtype] + '</span>' +
        '<span class="chip">' + esc(q.bank_name || '') + '</span>' +
        '<div class="grow"></div>' +
        '<button class="btn sm ghost" data-act="toggleStar" data-id="' + q.id + '" data-on="' + (star ? '0' : '1') + '">' + (star ? '取消重点' : '设为重点') + '</button>' +
      '</div>' +
      '<div class="stem">' + esc(q.stem) + '</div>' +
      '<div class="opt-mini">' + optionKeys(q).map((key, i) => String.fromCharCode(65 + i) + '. ' + esc((q.options.find(o => o.key === key) || {}).text || '')).join('　') + '</div>' +
      '<details class="answer-box"><summary>查看答案与解析 ▾</summary><div class="inner">' +
        '<div>正确答案：<b style="color:var(--ok)">' + esc(q.qtype === 'judge' ? (q.answer === 'A' ? '正确' : '错误') : optionLetters(q, q.answer, optionKeys(q))) + '</b></div>' +
        '<div class="mt8">' + (esc(q.analysis) || '暂无解析') + '</div></div></details>' +
      (q.note ? '<div class="note-text">备注：' + esc(q.note) + '</div>' : '') +
      '<div class="actions mt12">' +
        '<button class="btn sm ghost" data-act="editNote" data-id="' + q.id + '">备注</button>' +
        '<button class="btn sm ghost" data-act="wrongPracticeOne" data-id="' + q.id + '">练这题</button>' +
        '<button class="btn sm danger" data-act="removeWrong" data-id="' + q.id + '">移出错题</button>' +
      '</div>' +
    '</div>';
  }).join('') || '<div class="card" style="text-align:center;padding:40px"><p class="muted">错题本是空的，去练习吧。</p>' +
    '<button class="btn primary" data-act="goTab" data-tab="practice">开始练习</button></div>';

  const pickedCount = items.filter(q => S.wrongSelected.includes(Number(q.id))).length;
  const allPicked = items.length > 0 && pickedCount === items.length;

  return '<section class="page-head"><div><h1>错题集</h1><p class="sub">共 ' + S.wrong.total + ' 道错题，' + S.wrong.starred + ' 道重点 · 连续答对 2 次自动移出</p></div>' +
      '<div class="actions"><button class="btn ghost" data-act="switchWrongView" data-view="fav">收藏夹</button>' +
      '<button class="btn ghost" data-act="wrongPractice" data-starred="0">错题专练</button>' +
      '<button class="btn primary" data-act="wrongPractice" data-starred="1">只练重点</button></div></section>' +
    '<div class="card flat" style="margin-bottom:14px"><div class="spread" style="gap:10px;flex-wrap:wrap">' +
      '<span class="small muted">已选 <b id="wrongPickedCount">' + pickedCount + '</b> 题</span>' +
      '<div class="row" style="gap:8px;flex-wrap:wrap">' +
        '<button class="btn sm ghost" data-act="selectAllWrong">' + (allPicked ? '取消全选' : '全选') + '</button>' +
        '<button class="btn sm danger" data-act="deleteSelectedWrong">删除选中</button>' +
        '<button class="btn sm danger" data-act="clearAllWrong">全部删除</button></div></div></div>' +
    '<div class="card flat" style="margin-bottom:14px"><div class="row">' +
      '<select class="input" data-change="setWrongBank" style="max-width:200px">' + bankOpts + '</select>' +
      '<div class="select-chips">' +
        [['', '全部'], ['single', '单选'], ['multi', '多选'], ['judge', '判断']].map(([t, l]) =>
          '<button class="chip-btn ' + (S.wf.qtype === t ? 'active' : '') + '" data-act="setWrongType" data-type="' + t + '">' + l + '</button>').join('') +
      '</div>' +
    '</div></div>' +
    cards +
    (S.wrong.hasMore ? '<div class="card" style="text-align:center"><button class="btn ghost" data-act="loadMoreWrong">加载更多错题</button><p class="tiny muted mt4">已显示 ' + items.length + ' / ' + S.wrong.total + ' 题</p></div>' : '');
}

function favoritesHtml() {
  const items = S.favItems || [];
  const pickedCount = items.filter(q => S.favSelected.includes(Number(q.id))).length;
  const allPicked = items.length > 0 && pickedCount === items.length;
  return '<section class="page-head"><div><h1>收藏夹</h1><p class="sub">练习中点 ☆ 收藏的题目</p></div>' +
    '<div class="actions"><button class="btn ghost" data-act="switchWrongView" data-view="wrong">返回错题集</button>' +
    '<button class="btn primary" data-act="favPractice">收藏专练</button></div></section>' +
    (items.length ? '<div class="card flat" style="margin-bottom:14px"><div class="spread" style="gap:10px;flex-wrap:wrap">' +
      '<span class="small muted">已选 <b id="favPickedCount">' + pickedCount + '</b> 题</span>' +
      '<div class="row" style="gap:8px;flex-wrap:wrap">' +
        '<button class="btn sm ghost" data-act="selectAllFav">' + (allPicked ? '取消全选' : '全选') + '</button>' +
        '<button class="btn sm danger" data-act="deleteSelectedFav">删除选中</button>' +
        '<button class="btn sm danger" data-act="clearAllFav">全部删除</button></div></div></div>' : '') +
    (items.length ? items.map(q => '<div class="card wrong-card">' +
      '<div class="row"><label class="pick-box"><input type="checkbox" data-change="pickFav" data-id="' + q.id + '" ' +
        (S.favSelected.includes(Number(q.id)) ? 'checked' : '') + '> 选择</label>' +
      '<span class="chip star">★ 收藏</span><span class="chip primary">' + TYPES[q.qtype] + '</span>' +
      '<span class="chip">' + esc(q.bank_name || '') + '</span></div>' +
      '<div class="stem">' + esc(q.stem) + '</div>' +
      '<div class="opt-mini">' + q.options.map(o => o.key + '. ' + esc(o.text)).join('　') + '</div>' +
      '<details class="answer-box"><summary>查看答案与解析 ▾</summary><div class="inner">' +
      '<div>正确答案：<b style="color:var(--ok)">' + esc(q.qtype === 'judge' ? (q.answer === 'A' ? '正确' : '错误') : q.answer) + '</b></div>' +
      '<div class="mt8">' + (esc(q.analysis) || '暂无解析') + '</div></div></details></div>').join('')
      : '<div class="card" style="text-align:center;padding:40px"><p class="muted">还没有收藏题目，练习时点题目右上角的 ☆ 收藏。</p></div>');
}

/* ---------------------------------------------------------------- 统计 */
function statsHtml() {
  const d = S.stats;
  if (!d) return '<div class="card">加载中…</div>';
  const maxDay = Math.max(1, ...d.days.map(x => x.answered));
  const trend = d.days.map(x => {
    const h = Math.round(x.answered / maxDay * 110);
    const dt = x.date.slice(5).replace('-', '/');
    return '<div class="col"><span class="n">' + (x.answered || '') + '</span>' +
      '<div class="b ' + (x.answered && x.correct === x.answered ? 'ok' : '') + '" style="height:' + Math.max(3, h) + 'px"></div>' +
      '<span class="d">' + dt + '</span></div>';
  }).join('');

  const periodCards = (d.periods || []).map(p => {
    const has = Number(p.answered) > 0;
    let delta = '<span class="delta flat">暂无练习</span>';
    if (has) {
      if (p.delta === null || p.delta === undefined) {
        delta = '<span class="delta flat">首次统计</span>';
      } else if (p.delta === 0) {
        delta = '<span class="delta flat">→ 持平</span><span class="period-vs">' + esc(p.compare || '') + '</span>';
      } else {
        const up = p.delta > 0;
        delta = '<span class="delta ' + (up ? 'up' : 'down') + '">' + (up ? '↑' : '↓') + ' ' +
          Math.abs(p.delta).toFixed(1) + '%</span><span class="period-vs">' + esc(p.compare || '') + '</span>';
      }
    }
    return '<div class="period-card ' + (p.key === 'today' ? 'today' : '') + '">' +
      '<div class="period-label">' + esc(p.label) + '</div>' +
      '<div class="period-num">' + (has ? Number(p.accuracy).toFixed(1) + '%' : '—') + '</div>' +
      '<div class="period-meta">' + (has ? '答对 ' + p.correct + ' / ' + p.answered : '本时段还没有答题') + '</div>' +
      '<div class="period-delta">' + delta + '</div>' +
      '</div>';
  }).join('');

  const recent = d.recent || { answered: 0, accuracy: 0, prev_answered: 0, delta: null };
  let recentNote = '先练几题，趋势会出现在这里';
  let recentClass = 'flat';
  let recentArrow = '';
  if (recent.answered) {
    if (recent.prev_answered && recent.delta !== null && recent.delta !== undefined) {
      recentArrow = recent.delta >= 0 ? '↑ ' : '↓ ';
      recentClass = recent.delta >= 0 ? 'up' : 'down';
      recentNote = '较前 30 题 ' + recentArrow + Math.abs(recent.delta).toFixed(1) + '%';
    } else {
      recentNote = '已有最近答题，继续练可形成对比';
    }
  }

  const typeRows = ['single', 'multi', 'judge'].map(t => {
    const item = d.by_type.find(x => x.qtype === t) || { answered: 0, correct: 0, accuracy: 0 };
    return '<div class="bar-row"><span>' + TYPES[t] + '</span><div class="track"><div class="fill ' + (item.accuracy >= 60 ? 'ok' : '') +
      '" style="width:' + item.accuracy + '%"></div></div><span class="val">' + item.accuracy + '% · ' + item.correct + '/' + item.answered + '</span></div>';
  }).join('');

  const bankRows = d.banks.map(b => '<div class="bar-row"><span title="' + esc(b.name) + '">' + esc(b.name.slice(0, 8)) + '</span>' +
    '<div class="track"><div class="fill" style="width:' + b.coverage + '%"></div></div>' +
    '<span class="val">' + b.answered + '/' + b.total + '</span></div>').join('') || '<p class="muted small">暂无题库</p>';

  return '<section class="page-head"><div><h1>学习统计</h1><p class="sub">按时间段看正确率变化，最近一次作答反映当前掌握度</p></div>' +
    '<div class="actions"><button class="btn ghost" data-act="resetMyStats">重置数据</button></div></section>' +
    (periodCards ? '<div class="period-strip">' + periodCards + '</div>' : '') +
    '<div class="card progress-card">' +
      '<div class="spread"><div><h3 style="margin:0;font-size:16px">最近 30 题</h3>' +
        '<p class="tiny muted" style="margin:4px 0 0">最近答题正确率，和上一组对比</p></div>' +
        '<span class="delta ' + recentClass + '">' + (recent.answered ? (recent.prev_answered && recent.delta !== null && recent.delta !== undefined ? recentArrow + Math.abs(recent.delta).toFixed(1) + '%' : '样本不足') : '暂无') + '</span></div>' +
      '<div class="progress-main"><div class="progress-rate">' + (recent.answered ? recent.accuracy + '%' : '—') + '</div>' +
        '<div class="progress-side"><span>' + (recent.answered ? '本组答对 <b>' + recent.correct + ' / ' + recent.answered + '</b>' : '还没有最近答题') + '</span>' +
        '<span class="delta ' + recentClass + '">' + recentNote + '</span></div></div>' +
    '</div>' +
    '<div class="stat-strip">' +
      '<div class="stat accent"><div class="num">' + d.accuracy + '%</div><div class="label">当前掌握度</div></div>' +
      '<div class="stat"><div class="num">' + d.cumulative_accuracy + '%</div><div class="label">累计正确率</div></div>' +
      '<div class="stat"><div class="num">' + d.today + '</div><div class="label">今日答题</div></div>' +
      '<div class="stat bad"><div class="num">' + d.wrong + '</div><div class="label">错题待复习</div></div>' +
    '</div>' +
    '<div class="card"><div class="spread"><h3 style="margin:0;font-size:16px">近 7 天答题量</h3>' +
      '<span class="tiny muted">绿色 = 当天全对</span></div><div class="trend">' + trend + '</div></div>' +
    '<div class="card"><h3 style="margin:0 0 14px;font-size:16px">题型正确率</h3><div class="bars">' + typeRows + '</div></div>' +
    '<div class="card"><h3 style="margin:0 0 14px;font-size:16px">题库覆盖率</h3><div class="bars">' + bankRows + '</div>' +
      '<p class="tiny muted mt12">覆盖率 = 已做过的题目数 / 题库总题数</p></div>' +
    '<div class="card"><div class="stat-strip" style="margin-bottom:0">' +
      '<div class="stat"><div class="num">' + d.exams.count + '</div><div class="label">模拟考试次数</div></div>' +
      '<div class="stat"><div class="num">' + d.exams.avg + '</div><div class="label">平均分</div></div>' +
      '<div class="stat"><div class="num">' + d.exams.best + '</div><div class="label">最高分</div></div>' +
      '<div class="stat"><div class="num">' + d.today_accuracy + '%</div><div class="label">今日正确率</div></div>' +
    '</div></div>';
}

/* ---------------------------------------------------------------- 导入 */
function importHtml() {
  const st = S.importState;
  if (!st) {
    return '<section class="page-head"><div><h1>导入题库</h1><p class="sub">支持 Excel、CSV、TXT、Word、JSON</p></div>' +
      '<div class="actions"><button class="btn ghost" data-act="backBanks">返回题库</button>' +
      '<a class="btn ghost" href="' + BASE + 'template.xlsx" download>下载 Excel 模板</a></div></section>' +
      '<div class="drop" id="drop">' +
        '<div class="big">＋</div><h3>点击选择文件，或拖拽到此处</h3>' +
        '<p class="muted small">.xlsx / .xls / .csv / .txt / .docx / .json，单个文件建议不超过 50 MB</p>' +
        '<input type="file" id="fileInput" class="file-input" accept=".xlsx,.xls,.xlsm,.csv,.tsv,.txt,.md,.docx,.json">' +
      '</div>' +
      '<div class="card mt16 flat small muted">' +
        '<b style="color:var(--text)">表格格式</b><br>第一行是表头，需包含「题干」「答案」列；可选「题型 / 选项A-D / 解析 / 章节 / 难度 / 标签」。表头上方有标题行也能自动识别。' +
        '题型列可写 单选、多选、判断，留空则按选项和答案自动识别（答案含多个字母即多选，无选项且答案为对/错即判断）。<br><br>' +
        '<b style="color:var(--text)">导入规则</b><br>文件中的题目按原样导入，重复行也会保留，不自动去重。<br><br>' +
        '<b style="color:var(--text)">纯文本格式</b><br>1、题干<br>A. 选项一<br>B. 选项二<br>答案：A<br>解析：……（题与题之间自动按序号切分）' +
      '</div>';
  }
  const pv = st.preview;
  const okRows = pv.rows.filter(r => r.status === 'ok');
  const rowsHtml = pv.rows.slice(0, 300).map((r, i) => {
    const bad = r.status !== 'ok';
    return '<tr class="' + (bad ? 'bad' : '') + '"><td>' + (i + 1) + '</td>' +
      '<td>' + (TYPES[r.qtype] || '—') + '</td>' +
      '<td class="stem-cell">' + esc((r.stem || '').slice(0, 120)) + '</td>' +
      '<td>' + esc(r.qtype === 'judge' ? (r.answer === 'A' ? '正确' : r.answer === 'B' ? '错误' : '') : r.answer) + '</td>' +
      '<td>' + (r.options || []).length + '</td>' +
      '<td class="' + (bad ? '' : 'muted') + '">' + (bad ? esc(r.message || '异常') : '正常') + '</td></tr>';
  }).join('');

  const bankOpts = '<option value="">＋ 新建题库</option>' + S.banks.map(b =>
    '<option value="' + b.id + '" ' + (String(st.target) === String(b.id) ? 'selected' : '') + '>' + esc(b.name) + '</option>').join('');

  return '<section class="page-head"><div><h1>导入预览</h1><p class="sub">' + esc(pv.filename) +
      ' · 解析 ' + pv.total + ' 条 · 可用 ' + pv.ok + ' 条 · 异常 ' + pv.error + ' 条</p></div>' +
      '<div class="actions"><button class="btn ghost" data-act="resetImport">重新选择文件</button></div></section>' +
    (pv.warnings && pv.warnings.length ? '<div class="card flat small" style="border-color:var(--warn);color:var(--warn)">' + pv.warnings.map(esc).join('<br>') + '</div>' : '') +
    '<div class="card flat mt16" style="padding:0">' +
      '<div class="preview-wrap"><table class="preview-table"><thead><tr><th>#</th><th>题型</th><th>题干</th><th>答案</th><th>选项数</th><th>状态</th></tr></thead>' +
      '<tbody>' + rowsHtml + '</tbody></table></div>' +
      (pv.rows.length > 300 ? '<p class="tiny muted" style="padding:8px 12px">仅显示前 300 条，导入时会处理全部可用题目</p>' : '') +
    '</div>' +
    '<div class="card mt16">' +
      '<div class="field"><label>导入到</label><select class="input" data-change="setImportTarget">' + bankOpts + '</select></div>' +
      (st.target ? '' : '<div class="field"><label>新题库名称</label><input class="input" id="newBankName" value="' + esc(st.newName) + '"></div>') +
      '<div class="spread"><span class="small muted">将导入 ' + okRows.length + ' 道题，原样导入，不自动去重</span>' +
      '<button class="btn primary" data-act="commitImport"' + (okRows.length ? '' : ' disabled') + '>确认导入</button></div>' +
    '</div>';
}

/* ---------------------------------------------------------------- 动作 */
function notificationTarget(n) {
  if (n.type === 'submission_pending') return '去审核';
  if (n.type === 'exam_published') return '去考试';
  if (n.type === 'submission_approved' || n.type === 'submission_rejected') return '查看题库';
  return '';
}

function notificationsModalHtml() {
  const items = S.notifs.items || [];
  if (!items.length) return '<p class="muted" style="text-align:center;padding:24px 0">暂无通知</p>';
  return '<div class="notif-list">' + items.map(n => {
    const target = notificationTarget(n);
    return '<button type="button" class="notif-item ' + (n.is_read ? '' : 'unread') + '" data-act="openNotification" data-id="' + n.id + '">' +
      '<div class="notif-top"><b>' + esc(n.title || '通知') + '</b><span class="tiny muted">' + esc((n.created_at || '').slice(0, 16)) + '</span></div>' +
      '<p class="small">' + esc(n.body || '') + '</p>' +
      '<span class="notif-state">' + (n.is_read ? '已读' : '未读') + (target ? ' · ' + target + ' ›' : '') + '</span>' +
    '</button>';
  }).join('') + '</div>';
}

function openNotificationsModal() {
  openModal('通知中心', notificationsModalHtml(),
    '<button class="btn ghost" data-act="closeModal">关闭</button>' +
    (S.notifs.unread ? '<button class="btn primary" data-act="readAllNotifications">全部已读</button>' : ''));
}

async function openNotifications() {
  try {
    await loadNotifications();
    openNotificationsModal();
  } catch (e) { toast(e.message); }
}

async function readNotificationOnly(id) {
  try { await api('/notifications/' + id + '/read', { method: 'POST' }); }
  catch (e) { /* 已读失败不阻断跳转 */ }
  await loadNotifications().catch(() => {});
}

async function openNotification(id) {
  const n = (S.notifs.items || []).find(x => Number(x.id) === Number(id));
  if (!n) return;
  const busy = (S.practice && S.practice.phase === 'running') ||
               (S.exam && S.exam.phase === 'running' && !S.examHidden) ||
               !!S.formal.active;
  if (busy) {
    closeModal();
    return toast('正在答题，请先交卷或退出后再查看通知');
  }
  await readNotificationOnly(id);
  if (!S.auth.user) return;
  const role = S.auth.user.role;
  const rid = Number(n.related_id || 0);
  if (n.type === 'submission_pending') {
    if (role !== 'super_admin' && role !== 'bank_admin') {
      closeModal();
      return toast('当前账号没有题库审核权限');
    }
    closeModal();
    S.tab = 'admin';
    S.admin.tab = 'submissions';
    try {
      await loadAdmin();
      render();
      if (rid) await doAdminSubmissionDetail(rid);
      else toast('通知缺少投稿信息，请到题库审核列表查看');
    } catch (e) { toast(e.message); }
    return;
  }
  if (n.type === 'exam_published') {
    closeModal();
    S.tab = 'exam';
    S.formal.view = true;
    S.formal.result = null;
    S.formal.focusExamId = rid || null;
    try {
      await loadFormalExams();
      render();
      const exam = rid ? (S.formal.list || []).find(x => Number(x.id) === rid) : null;
      if (rid && !exam) {
        toast('该考试已删除或已不在可参加范围，请查看当前考试列表');
      } else {
        if (exam) {
          setTimeout(() => {
            const el = $('#formalExam-' + exam.id);
            if (el) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
          }, 40);
        }
        toast(exam ? '已定位到考试「' + (exam.title || '') + '」' : '已进入正式考试');
      }
    } catch (e) { toast(e.message); }
    return;
  }
  if (n.type === 'submission_approved' || n.type === 'submission_rejected') {
    closeModal();
    S.tab = 'banks';
    S.bankDetail = null;
    try {
      await loadOverview();
      render();
      const bank = n.link_kind === 'bank' && rid
        ? (S.banks || []).find(x => Number(x.id) === rid) : null;
      if (bank) {
        await openBank(rid);
      } else if (n.link_kind === 'bank' && rid) {
        toast('该题库已删除，已返回题库列表');
      } else {
        toast('通知关联的是旧版投稿记录，已返回题库列表');
      }
    } catch (e) { toast(e.message); }
    return;
  }
  await loadNotifications().catch(() => {});
  openNotificationsModal();
}

async function readAllNotifications() {
  try {
    await api('/notifications/read_all', { method: 'POST' });
    await loadNotifications();
    openNotificationsModal();
  } catch (e) { toast(e.message); }
}

const ACT = {
  openNotifications: () => openNotifications(),
  openNotification: el => openNotification(Number(el.dataset.id)),
  readNotification: el => openNotification(Number(el.dataset.id)),
  readAllNotifications: () => readAllNotifications(),
  /* 登录 / 账户 */
  authMode: el => {
    S.auth.mode = el.dataset.mode === 'register' ? 'register' : 'login';
    S.auth.error = '';
    render();
  },
  doLogin: async () => {
    const police = (($('#loginPolice') || {}).value || '').trim();
    const password = ($('#loginPassword') || {}).value || '';
    const remember = !!($('#loginRemember') || {}).checked;
    if (!police || !password) return authError('请输入警号和密码');
    try {
      const d = await api('/auth/login', { method: 'POST', body: { police_no: police, password, remember } });
      await enterApp(d.user);
    } catch (e) { authError(e.message); }
  },
  doRegister: async () => {
    const invite = (($('#regInvite') || {}).value || '').trim();
    const police = (($('#regPolice') || {}).value || '').trim();
    const name = (($('#regName') || {}).value || '').trim();
    const dept = (($('#regDept') || {}).value || '');
    const password = ($('#regPassword') || {}).value || '';
    const password2 = ($('#regPassword2') || {}).value || '';
    if (!invite || !police || !name || !dept || !password) return authError('请填写完整的注册信息');
    if (password.length < 6) return authError('密码至少 6 位');
    if (password !== password2) return authError('两次输入的密码不一致');
    try {
      const d = await api('/auth/register', { method: 'POST', body: {
        invite, police_no: police, name, department_id: Number(dept), password,
      } });
      await enterApp(d.user);
    } catch (e) { authError(e.message); }
  },
  openAccount: () => {
    const u = S.auth.user || {};
    openModal('账户',
      '<div class="account-head"><div class="account-name">' + esc(u.name || '') + '</div>' +
        '<div class="small muted">警号 ' + esc(u.police_no || '') + ' · ' + esc(u.role_label || '') + '</div></div>' +
      '<div class="field"><label>修改登录密码</label>' +
        '<input class="input" id="pwdOld" type="password" placeholder="原密码" autocomplete="current-password">' +
        '<input class="input mt8" id="pwdNew" type="password" placeholder="新密码（至少 6 位）" autocomplete="new-password">' +
        '<input class="input mt8" id="pwdNew2" type="password" placeholder="再输入一次新密码" autocomplete="new-password"></div>' +
      '<div class="account-danger"><div><b>注销账号</b><div class="small muted">注销后该警号无法登录，个人私有题库会隐藏，历史正式考试成绩保留。</div></div>' +
        (u.role === 'super_admin'
          ? '<span class="small muted">系统管理员账号不支持注销</span>'
          : '<button class="btn sm danger" data-act="selfDeletePrompt">注销账号</button>') + '</div>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doLogout">退出登录</button>' +
      '<button class="btn primary" data-act="doChangePassword">保存新密码</button>');
  },
  doForcePassword: async () => {
    const oldPwd = ($('#forcePwdOld') || {}).value || '';
    const newPwd = ($('#forcePwdNew') || {}).value || '';
    const newPwd2 = ($('#forcePwdNew2') || {}).value || '';
    if (!oldPwd || !newPwd) return toast('请填写当前密码和新密码');
    if (newPwd.length < 6) return toast('新密码至少 6 位');
    if (newPwd !== newPwd2) return toast('两次输入的新密码不一致');
    try {
      const d = await api('/auth/password', { method: 'POST', body: { old_password: oldPwd, new_password: newPwd } });
      closeModal();
      await enterApp(d.user || S.auth.user);
      toast('密码已修改，已进入系统');
    } catch (e) { toast(e.message); }
  },
  doChangePassword: async () => {
    const oldPwd = ($('#pwdOld') || {}).value || '';
    const newPwd = ($('#pwdNew') || {}).value || '';
    const newPwd2 = ($('#pwdNew2') || {}).value || '';
    if (!oldPwd || !newPwd) return toast('请填写原密码和新密码');
    if (newPwd.length < 6) return toast('新密码至少 6 位');
    if (newPwd !== newPwd2) return toast('两次输入的新密码不一致');
    try {
      const d = await api('/auth/password', { method: 'POST', body: { old_password: oldPwd, new_password: newPwd } });
      if (d && d.user) S.auth.user = d.user;
      closeModal();
      render();
      toast('密码已修改，其他设备已退出登录');
    } catch (e) { toast(e.message); }
  },
  selfDeletePrompt: () => {
    const u = S.auth.user || {};
    openModal('注销账号',
      '<p>确定注销 <b>' + esc(u.name || '') + '</b>（' + esc(u.police_no || '') + '）的账号？</p>' +
      '<p class="small muted">注销后该警号无法登录，个人私有题库会隐藏，历史正式考试成绩保留。此操作不可恢复。</p>' +
      '<div class="field"><label>输入当前密码确认</label><input class="input" id="selfDelPwd" type="password" autocomplete="current-password"></div>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doSelfDelete">确认注销</button>');
  },
  doSelfDelete: async () => {
    const pwd = ($('#selfDelPwd') || {}).value || '';
    if (!pwd) return toast('请输入当前密码');
    try {
      await api('/auth/delete_account', { method: 'POST', body: JSON.stringify({ password: pwd }) });
    } catch (e) { return toast(e.message); }
    clearSessionState();
    S.auth.user = null;
    S.auth.ready = true;
    S.auth.mode = 'login';
    S.auth.error = '';
    S.tab = 'banks';
    closeModal();
    render();
    toast('账号已注销');
  },
  doLogout: async () => {
    try { await api('/auth/logout', { method: 'POST' }); } catch (e) {}
    clearSessionState();
    S.auth.user = null;
    S.auth.ready = true;
    S.auth.mode = 'login';
    S.auth.error = '';
    S.tab = 'banks';
    closeModal();
    render();
    toast('已退出登录');
  },

  /* 导航 */
  goTab: async el => { await go(el.dataset.tab); },
  resetMyStats: () => {
    openModal('重置我的统计数据',
      '<p>确定清空当前账号的练习统计数据？</p>' +
      '<p class="small muted">答题数、正确率、练习记录和刷题进度会清零；错题集、收藏和正式考试成绩保留。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doResetMyStats">确认重置</button>');
  },
  doResetMyStats: async () => {
    try {
      const d = await api('/stats/reset', { method: 'POST', body: {} });
      closeModal();
      S.stats = await api('/stats');
      await loadOverview();
      render();
      toast('已重置：答题 ' + (d.cleared_answers || 0) + ' 条、练习记录 ' + (d.cleared_sessions || 0) + ' 条');
    } catch (e) { toast(e.message); }
  },
  openStats: async () => { await go('stats'); },
  navBack: () => { navBack(); },
  retryBoot: async () => {
    S.bootError = '';
    S.overviewLoaded = false;
    render();
    try { await loadOverview(); await loadNotifications().catch(() => {}); } catch (e) { S.bootError = e.message; }
    render();
  },
  closeModal: () => closeModal(),

  /* 题库 */
  openBank: async el => { try { await openBank(el.dataset.id); render(); } catch (e) { toast(e.message); } },
  backBanks: () => { S.bankDetail = null; S.tab = 'banks'; render(); },
  quickPractice: async el => {
    S.pcfg.bankId = el.dataset.id;
    S.pcfg.mode = 'seq';
    S.tab = 'practice';
    try { await startPractice(); } catch (e) { toast(e.message); }
  },
  newBank: () => {
    openModal('新建题库',
      '<div class="field"><label>题库名称</label><input class="input" id="bankName" placeholder="例如：2026 年业务知识题库"></div>' +
      '<div class="field"><label>说明（可选）</label><textarea class="input" id="bankDesc" placeholder="题库来源、适用范围"></textarea></div>',
      '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="saveNewBank">创建</button>');
    setTimeout(() => { const i = $('#bankName'); if (i) i.focus(); }, 50);
  },
  saveNewBank: async () => {
    const name = ($('#bankName') || {}).value || '';
    if (!name.trim()) return toast('请输入题库名称');
    const d = await api('/banks', { method: 'POST', body: { name: name.trim(), description: ($('#bankDesc') || {}).value || '' } });
    closeModal();
    await loadOverview();
    await openBank(d.id);
  },
  deleteBank: el => {
    const b = S.banks.find(x => String(x.id) === String(el.dataset.id));
    openModal('删除题库', '<p>确定删除题库「' + esc(b ? b.name : '') + '」及其全部题目？删除后题库会隐藏，但历史错题和练习记录仍保留；操作不可恢复。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn danger" data-act="doDeleteBank" data-id="' + el.dataset.id + '">删除</button>');
  },
  renameBank: el => {
    const b = S.bankDetail;
    openModal('重命名题库',
      '<div class="field"><label>题库名称</label><input class="input" id="bankName" maxlength="60" value="' + esc(b.name) + '"></div>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn primary" data-act="doRenameBank" data-id="' + b.id + '">保存</button>');
    const input = $('#bankName');
    if (input) { input.focus(); input.select(); }
  },
  doRenameBank: async el => {
    const input = $('#bankName');
    const name = (input ? input.value : '').trim();
    if (!name) return toast('名称不能为空');
    await api('/banks/' + el.dataset.id, { method: 'PATCH', body: { name: name } });
    closeModal();
    S.bankDetail.name = name;
    render();
    toast('已重命名');
  },
  dedupeBank: el => {
    openModal('题库去重',
      '<p>按题型、题干、选项和答案识别完全相同的题目，保留最早导入的一道。</p>' +
      '<p class="small muted">已有练习、错题、收藏、模拟练习或考试记录的重复题会保留，避免历史记录丢失。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn primary" data-act="doDedupeBank" data-id="' + el.dataset.id + '">开始去重</button>');
  },
  doDedupeBank: async el => {
    try {
      const d = await api('/banks/' + el.dataset.id + '/deduplicate', { method: 'POST', body: {} });
      closeModal();
      await openBank(el.dataset.id);
      let msg = d.removed ? '去重完成：删除 ' + d.removed + ' 道重复题' : '没有可删除的重复题';
      if (d.kept) msg += '；保留 ' + d.kept + ' 道有历史记录的重复题';
      toast(msg);
    } catch (e) { toast(e.message); }
  },
  submitBank: el => {
    openModal('投稿公共题库', '<p class="small muted">把私有题库「<b>' + esc(el.dataset.name || '') +
      '</b>」提交给题库管理员审核。通过后该题库会直接转为公共题库，原私有题库不再单独保留；审核期间不能重复投稿。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="doSubmitBank" data-id="' + el.dataset.id + '">提交审核</button>');
  },
  doSubmitBank: async el => {
    try {
      const d = await api('/banks/' + el.dataset.id + '/submit', { method: 'POST', body: {} });
      closeModal(); toast('已提交，共 ' + (d.question_count || 0) + ' 题，等待审核');
    } catch (e) { toast(e.message); }
  },
  doDeleteBank: async el => {
    await api('/banks/' + el.dataset.id, { method: 'DELETE' });
    closeModal();
    S.bankDetail = null;
    await loadOverview();
    render();
    toast('题库已删除');
  },
  practiceBank: async el => {
    S.pcfg.bankId = el.dataset.id;
    S.pcfg.mode = 'seq';
    S.tab = 'practice';
    try { await startPractice(); } catch (e) { toast(e.message); }
  },
  toggleResume: el => { S.pcfg.resume = el.checked; },
  setMode: el => { S.pcfg.mode = el.dataset.mode; render(); },
  setPracticeBank: el => {
    S.pcfg.bankId = el.value;
    S.pcfg.chapter = '';
    render();
  },
  toggleType: el => {
    const t = el.dataset.type;
    const i = S.pcfg.qtypes.indexOf(t);
    if (i >= 0) { if (S.pcfg.qtypes.length > 1) S.pcfg.qtypes.splice(i, 1); }
    else S.pcfg.qtypes.push(t);
    render();
  },
  setCount: el => { S.pcfg.count = Number(el.dataset.count); render(); },
  toggleShuffle: el => { S.settings.shuffleOptions = el.checked ? '1' : '0'; api('/settings', { method: 'POST', body: { settings: { shuffleOptions: S.settings.shuffleOptions } } }).catch(e => toast(e.message)); },
  startPractice: async () => {
    const c = S.pcfg;
    const body = {
      mode: c.mode,
      bank_id: c.bankId || null,
      qtypes: c.mode === 'type' ? c.qtypes : [],
      count: c.count >= 1000 ? 1000 : c.count,
      chapter: c.chapter || null,
      resume: c.mode === 'seq' ? c.resume : false,
      shuffle_options: S.settings.shuffleOptions === '1',
    };
    await startPractice(body);
  },
  pickOption: el => pickOption(el.dataset.key),
  pickMockOption: el => pickMockOption(el.dataset.qid, el.dataset.key),
  submitPractice: () => submitPracticeAnswer(),
  nextQuestion: async () => {
    const p = S.practice;
    if (!p) return;
    clearTimeout(p.autoNextTimer);
    const total = p.total || p.questions.length;
    if (p.idx + 1 >= total) return finishPractice();
    if (p.idx + 1 >= p.questions.length) {
      const ok = await loadMorePractice();
      if (!ok) return toast('题目加载失败，请稍后重试');
      render({ keepScroll: true });
    }
    p.idx += 1;
    p.selection = [];
    p.qStartAt = Date.now();
    render();
    prefetchPractice();
  },
  prevQuestion: () => {
    const p = S.practice;
    if (!p || p.idx === 0) return;
    clearTimeout(p.autoNextTimer);
    p.idx -= 1;
    p.selection = [];
    p.qStartAt = Date.now();
    render();
  },
  exitPractice: () => {
    const p = S.practice;
    if (!p) { render(); return; }
    openModal('退出练习', '<p>已答 ' + Object.keys(p.results).length + ' 题，退出后本次练习记录会保存，未答的题不计入。</p>',
      '<button class="btn ghost" data-act="closeModal">继续做题</button><button class="btn danger" data-act="doExitPractice">退出</button>');
  },
  doExitPractice: () => {
    closeModal();
    leavePracticeToSetup();
  },
  practiceBack: () => leavePracticeToSetup(),
  restartPractice: async () => {
    if (S.practice) clearTimeout(S.practice.autoNextTimer);
    S.practice = null;
    S.tab = 'practice';
    render();
  },
  toggleFavorite: async el => {
    const d = await api('/favorites/' + el.dataset.id, { method: 'POST' });
    if (S.practice) {
      const q = S.practice.questions[S.practice.idx];
      if (q && q.id === Number(el.dataset.id)) { q.favorite = d.favorite; render({ keepScroll: true }); }
    }
    toast(d.favorite ? '已收藏' : '已取消收藏');
  },

  /* 题目管理 */
  filterType: el => { S.qlist.qtype = el.dataset.type; S.qlist.page = 1; loadBankQuestions(); },
  pagePrev: () => { if (S.qlist.page > 1) { S.qlist.page -= 1; loadBankQuestions(); } },
  pageNext: () => { S.qlist.page += 1; loadBankQuestions(); },
  editQuestion: el => openQuestionEditor(el.dataset.id),
  saveQuestion: async el => {
    const type = $('#eqType').value;
    const options = ['A', 'B', 'C', 'D', 'E', 'F'].map(k => {
      const v = ($('#eqOpt' + k) || {}).value || '';
      return { key: k, text: v.trim() };
    }).filter(o => o.text);
    const body = {
      qtype: type,
      stem: $('#eqStem').value,
      options: type === 'judge' ? [{ key: 'A', text: '正确' }, { key: 'B', text: '错误' }] : options,
      answer: $('#eqAnswer').value,
      analysis: $('#eqAnalysis').value,
      chapter: $('#eqChapter').value,
      difficulty: Number($('#eqDiff').value || 3),
      tag: $('#eqTag').value,
    };
    await api('/questions/' + el.dataset.id, { method: 'PATCH', body });
    closeModal();
    await openBank(S.bankDetail.id);
    toast('已保存');
  },
  deleteQuestion: el => {
    openModal('删除题目', '<p>确定删除这道题？</p><p class="small muted">该题在练习记录、错题本和收藏夹中的历史也会一并删除。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doDeleteQuestion" data-id="' + el.dataset.id + '">删除</button>');
  },
  doDeleteQuestion: async el => {
    await api('/questions/' + el.dataset.id, { method: 'DELETE' });
    closeModal();
    await openBank(S.bankDetail.id);
    toast('已删除');
  },

  /* 正式考试 */
  openFormal: async () => {
    try {
      await loadFormalExams();
      S.tab = 'exam';
      S.formal.view = true;
      S.formal.result = null;
      render();
    } catch (e) { toast(e.message); }
  },
  formalBack: async () => {
    S.tab = 'exam';
    S.formal.view = false;
    S.formal.result = null;
    S.formal.active = null;
    S.formal.focusExamId = null;
    clearInterval(formalTimerHandle);
    try { await loadFormalExams(); } catch (e) {}
    render();
  },
  formalStart: async el => {
    try {
      const d = await api('/formal/start', { method: 'POST', body: { exam_id: Number(el.dataset.id) } });
      enterFormalAttempt(d);
    } catch (e) {
      if (await formalGone(e)) return;
      toast(e.message);
    }
  },
  formalResume: async el => {
    try {
      const d = await api('/formal/attempt/' + el.dataset.id);
      if (d.status === 'ongoing') enterFormalAttempt(d);
      else { S.tab = 'exam'; S.formal.result = d; S.formal.view = false; S.formal.active = null; S.resultMap = { mode: 'formal', open: false }; render(); }
    } catch (e) {
      if (await formalGone(e)) return;
      toast(e.message);
    }
  },
  formalViewResult: async el => {
    try {
      const d = await api('/formal/attempt/' + el.dataset.id);
      S.tab = 'exam';
      S.formal.result = d;
      S.formal.view = false;
      S.formal.active = null;
      S.resultMap = { mode: 'formal', open: false };
      render();
    } catch (e) {
      if (await formalGone(e)) return;
      toast(e.message);
    }
  },
  pickFormalOption: el => {
    const a = S.formal.active;
    if (!a || a.submitting) return;
    if (a.expired || Date.now() >= Number(a.deadlineAt || 0)) return toast('考试时间已到，不能再修改答案，请点击“交卷”');
    const qid = el.dataset.qid;
    const key = el.dataset.key;
    const q = a.questions.find(x => String(x.id) === String(qid));
    if (!q) return;
    const cur = (a.answers[qid] || '').split('');
    let next;
    if (q.qtype === 'multi') {
      const i = cur.indexOf(key);
      if (i >= 0) cur.splice(i, 1); else cur.push(key);
      cur.sort();
      next = cur.join('');
    } else {
      next = cur[0] === key ? '' : key;
    }
    a.answers[qid] = next;
    updateFormalQuestion(qid);
    updateFormalNav();
    scheduleFormalSave();
  },
  jumpFormal: el => {
    const target = document.getElementById('formalQ-' + el.dataset.qid);
    if (!target) return;
    if (S.formal.navOpen) {
      setFormalNavOpen(false);
      requestAnimationFrame(() => target.scrollIntoView({ behavior: 'smooth', block: 'start' }));
    } else {
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  },
  toggleFormalNav: () => setFormalNavOpen(!S.formal.navOpen),
  formalSubmit: () => {
    const a = S.formal.active;
    if (!a) return;
    const left = a.questions.length - Object.values(a.answers || {}).filter(Boolean).length;
    openModal('确认交卷', '<p>' + (left > 0 ? '还有 <b style="color:var(--bad)">' + left + '</b> 题未作答，' : '已全部作答，') + '确定交卷吗？</p>',
      '<button class="btn ghost" data-act="closeModal">再检查一下</button><button class="btn primary" data-act="doFormalSubmit">交卷</button>');
  },
  doFormalSubmit: () => { closeModal(); performFormalSubmit(false); },
  doFormalExit: async () => {
    const a = S.formal.active;
    if (a) {
      clearTimeout(a.saveTimer);
      clearInterval(formalTimerHandle);
      try { await api('/formal/save', { method: 'POST', body: { attempt_id: a.attemptId, answers: a.answers } }); } catch (e) {}
    }
    S.formal.active = null;
    S.formal.view = true;
    S.formal.result = null;
    closeModal();
    render();
  },

  /* 管理后台 */
  adminTab: el => {
    S.admin.tab = el.dataset.tab;
    render();
    if (el.dataset.tab === 'invites' && S.auth.user) {
      loadAdmin().then(() => { if (S.admin.tab === 'invites') render(); }).catch(() => {});
    }
  },
  adminResetPwd: el => doAdminResetPwd(Number(el.dataset.id), el.dataset.name || '', el.dataset.no || ''),
  adminChangeRole: el => doAdminChangeRole(Number(el.dataset.id), el.dataset.name || '', el.dataset.role || 'user'),
  adminChangeDept: el => doAdminChangeDept(Number(el.dataset.id), el.dataset.name || '', el.dataset.dept || ''),
  adminManageUser: el => doAdminManageUser(Number(el.dataset.id)),
  adminDeleteUser: el => doAdminDeleteUser(Number(el.dataset.id), el.dataset.name || '', el.dataset.no || ''),
  doAdminDeleteUser: el => submitAdminDeleteUser(Number(el.dataset.id)),
  adminResetUserStats: el => doAdminResetUserStats(Number(el.dataset.id), el.dataset.name || '', el.dataset.no || ''),
  doAdminResetUserStats: el => submitAdminResetUserStats(Number(el.dataset.id)),
  adminCreateDepartment: () => doAdminCreateDepartment(),
  smartSortDepartments: () => smartSortDepartments(),
  moveDepartment: el => moveDepartment(Number(el.dataset.id), Number(el.dataset.delta) < 0 ? -1 : 1),
  adminRenameDepartment: el => doAdminRenameDepartment(Number(el.dataset.id), el.dataset.name || ''),
  doAdminRenameDepartment: el => submitAdminRenameDepartment(Number(el.dataset.id)),
  adminDeleteDepartment: el => doAdminDeleteDepartment(Number(el.dataset.id), el.dataset.name || '', el.dataset.count || 0),
  doAdminDeleteDepartment: el => submitAdminDeleteDepartment(Number(el.dataset.id)),
  doAdminResetPwd: el => submitAdminResetPwd(Number(el.dataset.id)),
  doAdminChangeRole: el => submitAdminChangeRole(Number(el.dataset.id)),
  doAdminChangeDept: el => submitAdminChangeDept(Number(el.dataset.id)),
  adminCreateInvite: () => doAdminCreateInvite(),
  adminCopyCode: el => doAdminCopyCode(el.dataset.code || ''),
  adminDisableInvite: el => doAdminDisableInvite(el.dataset.code || ''),
  adminSubmissionDetail: el => doAdminSubmissionDetail(Number(el.dataset.id)),
  adminApproveSubmission: el => doAdminApproveSubmission(Number(el.dataset.id)),
  adminRejectSubmission: el => doAdminRejectSubmission(Number(el.dataset.id)),
  doAdminApproveSubmission: el => doAdminApproveSubmission(Number(el.dataset.id)),
  doAdminRejectSubmission: el => doAdminRejectSubmission(Number(el.dataset.id)),
  doAdminReject: el => doAdminReject(Number(el.dataset.id)),
  adminExamBank: el => toggleAdminExamBank(Number(el.dataset.id)),
  adminCreateExam: () => doAdminCreateExam(),
  adminExamResults: el => doAdminExamResults(Number(el.dataset.id)),
  adminCloseExam: el => doAdminCloseExam(Number(el.dataset.id), el.dataset.title || '', Number(el.dataset.ongoing || 0)),
  adminCloseExamConfirm: el => confirmAdminCloseExam(Number(el.dataset.id)),
  adminDeleteExam: el => doAdminDeleteExam(Number(el.dataset.id), el.dataset.title || '',
    el.dataset.attempts || 0, el.dataset.ongoing || 0),
  doAdminDeleteExam: el => submitAdminDeleteExam(Number(el.dataset.id)),
  adminExamExport: el => doAdminExamExport(Number(el.dataset.id), el.dataset.type || 'summary'),

  /* 考试 */
  toggleExamBank: el => {
    const id = Number(el.dataset.id);
    const i = S.ecfg.bankIds.indexOf(id);
    if (i >= 0) { if (S.ecfg.bankIds.length > 1) S.ecfg.bankIds.splice(i, 1); }
    else S.ecfg.bankIds.push(id);
    render();
  },
  examPlus: () => { if (S.ecfg.total < 200) S.ecfg.total += 10; render(); },
  examMinus: () => { if (S.ecfg.total > 10) S.ecfg.total -= 10; render(); },
  setRatioMode: el => { S.ecfg.ratioMode = el.dataset.mode; render(); },
  setDurationMode: el => { S.ecfg.durationMode = el.dataset.mode; render(); },
  toggleExamShuffle: el => { S.ecfg.shuffle = el.checked; },
  resumeExam: () => {
    if (!S.exam) return;
    S.examHidden = false;
    S.tab = 'exam';
    render();
    startTimer();
  },
  startExam: async () => {
    const c = S.ecfg;
    const body = { bank_ids: c.bankIds, total: c.total, shuffle_options: c.shuffle };
    if (c.durationMode === 'manual') body.duration = c.minutes * 60;
    if (c.ratioMode === 'manual') {
      body.ratios = S.ecfg.ratios;
      if (body.ratios.single + body.ratios.multi + body.ratios.judge <= 0) return toast('自定义比例不能都为 0');
    }
    try {
      const d = await api('/exam/start', { method: 'POST', body });
      S.examHidden = false;
      S.exam = {
        phase: 'running', sessionId: d.session_id, questions: d.questions, answers: {},
        idx: 0, total: d.total, duration: d.duration, endAt: Date.now() + d.duration * 1000,
        orders: {}, startedAt: Date.now(), title: d.title,
      };
      d.questions.forEach(q => { S.exam.orders[q.id] = S.ecfg.shuffle && q.qtype !== 'judge' ? shuffle(optionKeys(q)) : optionKeys(q); });
      startTimer();
      render();
    } catch (e) { toast(e.message); }
  },
  prevExam: () => { scrollExamQuestion(-1); },
  nextExam: () => { scrollExamQuestion(1); },
  showAnswerCard: () => {
    const e = S.exam;
    if (!e) return;
    openModal('答题卡', '<div class="answer-grid">' + e.questions.map((q, i) => {
      const ans = e.answers[q.id];
      return '<button class="cell ' + (ans ? 'answered' : '') +
        '" data-act="jumpExam" data-qid="' + q.id + '">' + (i + 1) + '</button>';
    }).join('') + '</div><p class="small muted mt12">已答 ' + Object.values(e.answers).filter(Boolean).length + ' / ' + e.questions.length + ' 题，点击题号跳转</p>',
      '<button class="btn ghost" data-act="closeModal">继续答题</button><button class="btn primary" data-act="confirmSubmit">交卷</button>');
  },
  jumpExam: el => {
    if (!S.exam) return;
    const qid = el.dataset.qid;
    const idx = S.exam.questions.findIndex(q => String(q.id) === String(qid));
    if (idx >= 0) S.exam.idx = idx;
    closeModal();
    setTimeout(() => {
      const sec = document.getElementById('examQ-' + qid);
      if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 0);
  },
  showExamWrongMap: () => {
    S.resultMap = { mode: 'mock', open: true };
    setResultMapOpen(true);
  },
  showFormalAnswerMap: () => {
    S.resultMap = { mode: 'formal', open: true };
    setResultMapOpen(true);
  },
  toggleResultMap: () => {
    if (!S.resultMap) S.resultMap = { mode: '', open: false };
    setResultMapOpen(!S.resultMap.open);
  },
  jumpReview: el => {
    const qid = el.dataset.qid;
    setResultMapOpen(false);
    setTimeout(() => {
      const target = document.getElementById('reviewQ-' + qid);
      if (!target) return toast('未找到该题解析');
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      target.classList.add('review-focus');
      let cleared = false;
      const clearFocus = () => {
        if (cleared) return;
        cleared = true;
        target.classList.remove('review-focus');
      };
      if ('onscrollend' in window) window.addEventListener('scrollend', clearFocus, { once: true });
      setTimeout(clearFocus, 5000);
    }, 0);
  },
  confirmSubmit: () => {
    const e = S.exam;
    if (!e) return;
    const left = e.questions.length - Object.values(e.answers).filter(Boolean).length;
    openModal('确认交卷', '<p>' + (left > 0 ? '还有 <b style="color:var(--bad)">' + left + '</b> 题未作答，' : '已全部作答，') + '确定交卷吗？</p>',
      '<button class="btn ghost" data-act="closeModal">再检查一下</button><button class="btn primary" data-act="doSubmitExam">交卷</button>');
  },
  doSubmitExam: () => { closeModal(); submitExam(false); },
  exitExam: async () => {
    S.exam = null;
    S.examHidden = false;
    S.tab = 'exam';
    S.sessions = (await api('/sessions?mode=exam')).items;
    render();
  },
  reviewSession: async el => {
    try {
      const d = await api('/sessions/' + el.dataset.id);
      S.examHidden = false;
      S.exam = { phase: 'result', review: true, data: d };
      S.resultMap = { mode: 'mock', open: false };
      render();
    } catch (e) { toast(e.message); }
  },
  deleteSession: el => {
    const id = Number(el.dataset.id);
    openModal('删除考试记录',
      '<p>确定删除这条考试记录？</p><p class="small muted">删除后不能再查看本次答题明细。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doDeleteSession" data-id="' + id + '">确认删除</button>');
  },
  doDeleteSession: async el => {
    try {
      await api('/sessions/' + el.dataset.id, { method: 'DELETE' });
      S.sessions = (await api('/sessions?mode=exam')).items;
      closeModal();
      render();
      toast('考试记录已删除');
    } catch (e) { toast(e.message); }
  },

  /* 错题 / 收藏 */
  switchWrongView: async el => {
    S.wrong.view = el.dataset.view === 'fav' ? 'fav' : 'wrong';
    if (S.wrong.view === 'fav') S.favItems = (await api('/favorites')).items;
    render();
  },
  setWrongBank: el => { S.wf.bankId = el.value; loadWrong().then(render); },
  setWrongType: el => { S.wf.qtype = el.dataset.type; loadWrong().then(render); },
  loadMoreWrong: async () => {
    try { await loadWrong(false); render(); } catch (e) { toast(e.message); }
  },
  toggleStar: async el => {
    await api('/wrong/' + el.dataset.id + '/star', { method: 'POST', body: { starred: el.dataset.on === '1' } });
    await loadWrong();
    render();
  },
  editNote: el => {
    const q = S.wrong.items.find(x => String(x.id) === String(el.dataset.id)) || {};
    openModal('错题备注', '<div class="field"><label>记录错因 / 记忆点</label><textarea class="input" id="noteInput" placeholder="例如：把“必须”看成了“可以”">' + esc(q.note || '') + '</textarea></div>',
      '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="saveNote" data-id="' + el.dataset.id + '">保存</button>');
  },
  saveNote: async el => {
    await api('/wrong/' + el.dataset.id + '/note', { method: 'POST', body: { note: $('#noteInput').value } });
    closeModal();
    await loadWrong();
    render();
    toast('备注已保存');
  },
  removeWrong: async el => {
    await api('/wrong/' + el.dataset.id, { method: 'DELETE' });
    await loadWrong();
    render();
    toast('已移出错题本');
  },
  selectAllWrong: () => {
    const ids = (S.wrong.items || []).map(q => Number(q.id));
    const all = ids.length && ids.every(id => S.wrongSelected.includes(id));
    S.wrongSelected = all ? [] : ids;
    render();
  },
  deleteSelectedWrong: () => {
    const ids = S.wrongSelected.filter(id => (S.wrong.items || []).some(q => Number(q.id) === id));
    if (!ids.length) return toast('请先选择要删除的题目');
    openModal('删除选中错题', '<p>确定从错题集删除选中的 <b>' + ids.length + '</b> 道题？</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doDeleteSelectedWrong">确认删除</button>');
  },
  doDeleteSelectedWrong: async () => {
    try {
      const ids = S.wrongSelected.slice();
      await api('/wrong/batch_delete', { method: 'POST', body: { ids } });
      S.wrongSelected = [];
      closeModal();
      await loadWrong();
      render();
      toast('已删除选中的错题');
    } catch (e) { toast(e.message); }
  },
  clearAllWrong: () => {
    if (!(S.wrong.items || []).length) return toast('错题集已是空的');
    openModal('全部删除错题', '<p>确定清空错题集？共 <b>' + S.wrong.items.length + '</b> 道题。</p>' +
      '<p class="small muted">收藏和练习统计不受影响。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doClearAllWrong">确认全部删除</button>');
  },
  doClearAllWrong: async () => {
    try {
      await api('/wrong/batch_delete', { method: 'POST', body: { all: true } });
      S.wrongSelected = [];
      closeModal();
      await loadWrong();
      render();
      toast('错题集已清空');
    } catch (e) { toast(e.message); }
  },
  selectAllFav: () => {
    const ids = (S.favItems || []).map(q => Number(q.id));
    const all = ids.length && ids.every(id => S.favSelected.includes(id));
    S.favSelected = all ? [] : ids;
    render();
  },
  deleteSelectedFav: () => {
    const ids = S.favSelected.filter(id => (S.favItems || []).some(q => Number(q.id) === id));
    if (!ids.length) return toast('请先选择要删除的题目');
    openModal('删除选中收藏', '<p>确定从收藏夹删除选中的 <b>' + ids.length + '</b> 道题？</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doDeleteSelectedFav">确认删除</button>');
  },
  doDeleteSelectedFav: async () => {
    try {
      const ids = S.favSelected.slice();
      await api('/favorites/batch_delete', { method: 'POST', body: { ids } });
      S.favSelected = [];
      closeModal();
      S.favItems = (await api('/favorites')).items;
      render();
      toast('已删除选中的收藏');
    } catch (e) { toast(e.message); }
  },
  clearAllFav: () => {
    if (!(S.favItems || []).length) return toast('收藏夹已是空的');
    openModal('全部删除收藏', '<p>确定清空收藏夹？共 <b>' + S.favItems.length + '</b> 道题。</p>' +
      '<p class="small muted">错题集和练习统计不受影响。</p>',
      '<button class="btn ghost" data-act="closeModal">取消</button>' +
      '<button class="btn danger" data-act="doClearAllFav">确认全部删除</button>');
  },
  doClearAllFav: async () => {
    try {
      await api('/favorites/batch_delete', { method: 'POST', body: { all: true } });
      S.favSelected = [];
      closeModal();
      S.favItems = (await api('/favorites')).items;
      render();
      toast('收藏夹已清空');
    } catch (e) { toast(e.message); }
  },
  wrongPractice: async el => {
    if (el.dataset.all === '1') S.wf = { bankId: '', qtype: '', starred: false };
    const body = {
      mode: 'wrong', only_starred: el.dataset.starred === '1',
      bank_ids: S.wf.bankId ? [S.wf.bankId] : [], qtypes: S.wf.qtype ? [S.wf.qtype] : [],
      shuffle_options: S.settings.shuffleOptions === '1',
    };
    try {
      await startPractice(body, { tab: 'wrong', view: 'wrong' });
    } catch (e) { toast(e.message); }
  },
  favPractice: async () => {
    try {
      await startPractice({ mode: 'favorite', shuffle_options: S.settings.shuffleOptions === '1' },
        { tab: 'wrong', view: 'fav' });
    } catch (e) { toast(e.message); }
  },
  wrongPracticeOne: async el => {
    const q = S.wrong.items.find(x => String(x.id) === String(el.dataset.id));
    if (!q) return;
    try {
      await startPractice({
        mode: 'wrong', count: 1, question_id: Number(q.id),
        shuffle_options: S.settings.shuffleOptions === '1',
      }, { tab: 'wrong', view: 'wrong' });
    } catch (e) { toast(e.message); }
  },

  /* 导入 */
  openImport: () => { S.tab = 'import'; S.importState = null; S.importTarget = null; render(); },
  bankImport: el => { S.tab = 'import'; S.importState = null; S.importTarget = el.dataset.id; render(); },
  pickFile: () => { const i = $('#fileInput'); if (i) i.click(); },
  resetImport: () => { S.importState = null; render(); },
  setImportTarget: el => { S.importState.target = el.value; render(); },
  commitImport: async () => {
    const st = S.importState;
    if (!st) return;
    const rows = st.preview.rows.filter(r => r.status === 'ok');
    if (!rows.length) return toast('没有可导入的有效题目');
    const nameEl = $('#newBankName');
    const body = {
      rows,
      bank_id: st.target ? Number(st.target) : null,
      bank_name: st.target ? null : (nameEl && nameEl.value.trim() ? nameEl.value.trim() : st.newName),
    };
    try {
      const d = await api('/import/commit', { method: 'POST', body });
      S.importState = null;
      await loadOverview();
      await openBank(d.bank_id);
      toast('导入完成：原样写入 ' + d.added + ' 题' + (d.failed ? '，失败 ' + d.failed : ''));
      if (d.duplicate_groups) {
        openModal('导入完成',
          '<p>已按文件原样导入 <b>' + d.added + '</b> 道题，没有自动去重。</p>' +
          '<p>题库中检测到 <b>' + d.duplicate_groups + '</b> 组完全相同的题目（多出 ' + d.duplicate_count + ' 道）。</p>' +
          '<p class="small muted">现在去重会保留每组最早导入的一道；已有练习、错题、收藏或考试记录的重复题会保留。也可以稍后在题库详情页点“去重”。</p>',
          '<button class="btn ghost" data-act="closeModal">保留重复</button>' +
          '<button class="btn primary" data-act="doDedupeBank" data-id="' + d.bank_id + '">立即去重</button>');
      }
    } catch (e) {
      toast('导入失败：' + e.message);
    }
  },

  /* 设置 */
  toggleTheme: () => {
    const next = (S.settings.theme === 'dark') ? 'light' : 'dark';
    S.settings.theme = next;
    applyTheme(next);
    saveTheme(next);
    api('/settings', { method: 'POST', body: { settings: { theme: next } } }).catch(() => {});
    render();
  },
  openSettings: () => {
    const s = S.settings;
    openModal('设置',
      '<div class="field"><label>外观</label><div class="seg">' +
        '<button class="' + (s.theme !== 'dark' ? 'active' : '') + '" data-act="setTheme" data-theme="light">浅色</button>' +
        '<button class="' + (s.theme === 'dark' ? 'active' : '') + '" data-act="setTheme" data-theme="dark">深色</button></div></div>' +
      '<div class="field"><label class="row small" style="gap:8px"><input type="checkbox" id="setInstant" ' + (s.instant === '1' ? 'checked' : '') + '> 练习时选完选项立即判题</label></div>' +
      '<div class="field"><label class="row small" style="gap:8px"><input type="checkbox" id="setShuffle" ' + (s.shuffleOptions === '1' ? 'checked' : '') + '> 练习与考试默认打乱选项顺序</label></div>' +
      '<div class="field"><label>错题移出条件</label><select class="input" id="setClear"><option value="0" ' + (s.clearStreak === '0' ? 'selected' : '') + '>不移出，永久保留</option>' +
        '<option value="1" ' + (s.clearStreak === '1' ? 'selected' : '') + '>连续答对 1 次</option>' +
        '<option value="2" ' + (s.clearStreak === '2' ? 'selected' : '') + '>连续答对 2 次（默认）</option>' +
        '<option value="3" ' + (s.clearStreak === '3' ? 'selected' : '') + '>连续答对 3 次</option></select></div>' +
      '<div class="field"><label>考试默认时长</label><div class="row small muted"><input class="input" id="setExamMin" type="number" min="1" max="10" style="width:80px" value="' + (s.examPerMinute || 1) + '"> 分钟 / 题</div></div>' +
      '<div class="field"><label>数据导出</label><a class="btn sm ghost" href="' + BASE + 'api/backup">导出题库与错题（JSON）</a><p class="tiny muted mt4">仅包含题库、题目、错题、收藏，不含练习和正式考试记录，不能用于整库恢复。</p></div>',
      '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="saveSettings">保存设置</button>');
  },
  setTheme: el => {
    S.settings.theme = el.dataset.theme;
    applyTheme(el.dataset.theme);
    saveTheme(el.dataset.theme);
    api('/settings', { method: 'POST', body: { settings: { theme: el.dataset.theme } } }).catch(() => {});
    render();
    ACT.openSettings();
  },
  saveSettings: async () => {
    const body = {
      instant: $('#setInstant').checked ? '1' : '0',
      shuffleOptions: $('#setShuffle').checked ? '1' : '0',
      clearStreak: $('#setClear').value,
      examPerMinute: $('#setExamMin').value || '1',
    };
    const d = await api('/settings', { method: 'POST', body: { settings: body } });
    S.settings = d.settings;
    closeModal();
    toast('设置已保存');
    render();
  },
};

/* ---------------------------------------------------------------- 行为 */
function pickMockOption(qid, key) {
  const e = S.exam;
  if (!e || e.phase !== 'running' || e.expired) return;
  const q = e.questions.find(x => String(x.id) === String(qid));
  if (!q) return;
  const cur = (e.answers[q.id] || '').split('');
  let next;
  if (q.qtype === 'multi') {
    const i = cur.indexOf(key);
    if (i >= 0) cur.splice(i, 1); else cur.push(key);
    cur.sort();
    next = cur.join('');
  } else {
    next = cur[0] === key ? '' : key;
  }
  e.answers[q.id] = next;
  const sec = document.getElementById('examQ-' + q.id);
  if (sec) {
    sec.querySelectorAll('.option').forEach(btn => {
      btn.classList.toggle('selected', next.split('').includes(btn.dataset.key));
    });
  }
  const cnt = document.getElementById('examAnsCount');
  if (cnt) cnt.textContent = Object.values(e.answers).filter(Boolean).length;
}

function scrollExamQuestion(dir) {
  const e = S.exam;
  if (!e || e.phase !== 'running') return;
  const sections = Array.from(document.querySelectorAll('[data-exam-q]'));
  if (!sections.length) return;
  const top = document.querySelector('.formal-top');
  const anchor = (top ? top.getBoundingClientRect().bottom : 0) + 12;
  let current = 0;
  sections.forEach((sec, i) => {
    if (sec.getBoundingClientRect().top <= anchor) current = i;
  });
  const target = current + dir;
  if (target < 0) return toast('已经是第一题');
  if (target >= sections.length) return toast('已经是最后一题，可以交卷了');
  e.idx = target;
  sections[target].scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function pickOption(key) {
  if (S.practice && S.practice.phase === 'running') {
    const p = S.practice;
    const q = p.questions[p.idx];
    if (p.results[q.id]) return;
    if (q.qtype === 'multi') {
      if (!p.selection) p.selection = [];
      const i = p.selection.indexOf(key);
      if (i >= 0) p.selection.splice(i, 1); else p.selection.push(key);
      p.selection.sort();
      render({ keepScroll: true });
    } else if (S.settings.instant === '1') {
      p.selection = [key];
      await submitPracticeAnswer();
    } else {
      p.selection = [key];
      render({ keepScroll: true });
    }
    return;
  }
  if (S.exam && S.exam.phase === 'running') {
    const e = S.exam;
    const q = e.questions[e.idx];
    const cur = (e.answers[q.id] || '').split('');
    let next;
    if (q.qtype === 'multi') {
      const i = cur.indexOf(key);
      if (i >= 0) cur.splice(i, 1); else cur.push(key);
      cur.sort();
      next = cur.join('');
    } else {
      next = cur[0] === key ? '' : key;
    }
    e.answers[q.id] = next;
    render({ keepScroll: true });
  }
}

async function submitPracticeAnswer() {
  const p = S.practice;
  if (!p || p.phase !== 'running') return;
  const q = p.questions[p.idx];
  if (p.results[q.id]) return;
  const answer = (p.selection || []).join('');
  if (!answer) return toast('请先选择答案');
  if (!p.sessionId) {
    // 单题重练，本地判题
    const correct = canonAnswer(answer) === canonAnswer(q.answer);
    p.results[q.id] = { answer, correct, rightAnswer: q.answer, analysis: q.analysis || '', qtype: q.qtype };
    render();
    if (correct) schedulePracticeNext(p, q.id);
    return;
  }
  try {
    const d = await api('/practice/answer', {
      method: 'POST',
      body: { session_id: p.sessionId, question_id: q.id, answer, spent: Math.round((Date.now() - (p.qStartAt || Date.now())) / 1000) },
    });
    p.results[q.id] = {
      answer, correct: d.correct, rightAnswer: d.answer, analysis: d.analysis, qtype: q.qtype,
      wrongCount: d.wrong_count,
    };
    render();
    if (d.correct) schedulePracticeNext(p, q.id);
  } catch (e) { toast(e.message); }
}

function schedulePracticeNext(p, questionId) {
  clearTimeout(p.autoNextTimer);
  p.autoNextTimer = setTimeout(() => {
    if (S.practice !== p || p.phase !== 'running') return;
    const q = p.questions[p.idx];
    if (!q || q.id !== questionId) return;
    const r = p.results[questionId];
    if (!r || !r.correct) return;
    ACT.nextQuestion();
  }, 260);
}

async function startPractice(body, returnTo) {
  body = body || {
    mode: S.pcfg.mode, bank_id: S.pcfg.bankId || null, qtypes: S.pcfg.mode === 'type' ? S.pcfg.qtypes : [],
    count: S.pcfg.count >= 1000 ? 1000 : S.pcfg.count, chapter: S.pcfg.chapter || null,
    resume: S.pcfg.mode === 'seq' ? S.pcfg.resume : false, shuffle_options: S.settings.shuffleOptions === '1',
  };
  if (!S.banks.length) { toast('请先导入题库'); return; }
  if (S.practice) clearTimeout(S.practice.autoNextTimer);
  S.practice = null;
  S.practiceLoading = true;
  S.tab = 'practice';
  render();
  let d;
  try {
    d = await api('/practice/start', { method: 'POST', body });
  } catch (e) {
    S.practiceLoading = false;
    render();
    throw e;
  }
  S.practiceLoading = false;
  S.practice = {
    phase: 'running', sessionId: d.session_id, title: d.title, questions: d.questions || [],
    idx: 0, results: {}, selection: [], orders: {}, qStartAt: Date.now(),
    total: d.total || (d.questions || []).length, hasMore: !!d.has_more,
    batchLoading: false, shuffleOptions: !!body.shuffle_options, returnTo: returnTo || null,
  };
  S.practice.questions.forEach(q => {
    S.practice.orders[q.id] = (body.shuffle_options && q.qtype !== 'judge') ? shuffle(optionKeys(q)) : optionKeys(q);
  });
  render();
  if (d.resumed) toast('已从第 ' + (d.offset + 1) + ' 题继续');
  prefetchPractice();
}

function loadMorePractice() {
  const p = S.practice;
  if (!p || p.phase !== 'running') return Promise.resolve(false);
  // 预取和翻到批末可能同时触发，复用同一个请求，避免重复下发同一批题目
  if (p.morePromise) return p.morePromise;
  if (p.questions.length >= (p.total || 0)) return Promise.resolve(false);
  p.batchLoading = true;
  p.morePromise = api('/practice/more', {
    method: 'POST', body: { session_id: p.sessionId, offset: p.questions.length },
  }).then(d => {
    const list = d.questions || [];
    if (!list.length) { p.hasMore = false; return false; }
    const known = new Set(p.questions.map(q => q.id));
    list.forEach(q => {
      if (known.has(q.id)) return;
      known.add(q.id);
      p.questions.push(q);
      p.orders[q.id] = (p.shuffleOptions && q.qtype !== 'judge') ? shuffle(optionKeys(q)) : optionKeys(q);
    });
    p.hasMore = !!d.has_more;
    if (d.total) p.total = d.total;
    return true;
  }).catch(e => {
    toast(e.message);
    return false;
  }).finally(() => {
    p.batchLoading = false;
    p.morePromise = null;
  });
  return p.morePromise;
}

function prefetchPractice() {
  const p = S.practice;
  if (!p || p.phase !== 'running' || p.batchLoading) return;
  if (p.questions.length >= (p.total || 0)) return;
  if (p.questions.length - p.idx > 10) return;
  loadMorePractice().then(ok => { if (ok) render({ keepScroll: true }); }).catch(() => {});
}

async function finishPractice() {
  const p = S.practice;
  if (!p) return;
  let sum = { answered: Object.keys(p.results).length, correct: Object.values(p.results).filter(r => r.correct).length, duration: 0 };
  sum.accuracy = accuracy(sum.correct, sum.answered);
  if (p.sessionId) {
    try {
      const d = await api('/practice/finish', { method: 'POST', body: { session_id: p.sessionId } });
      sum = d;
    } catch (e) { /* ignore */ }
  } else {
    sum.duration = Math.round((Date.now() - (p.startedAt || Date.now())) / 1000);
  }
  p.summary = sum;
  p.phase = 'summary';
  render();
}

let timerHandle = null;
function startTimer() {
  clearInterval(timerHandle);
  timerHandle = setInterval(() => {
    if (!S.exam || S.exam.phase !== 'running') { clearInterval(timerHandle); return; }
    const left = (S.exam.endAt - Date.now()) / 1000;
    const el = $('#timer');
    if (el) {
      el.textContent = fmtClock(left);
      el.classList.toggle('warn', left <= 60);
    }
    if (left <= 0) {
      clearInterval(timerHandle);
      if (S.exam) S.exam.expired = true;
      toast('考试时间到，自动交卷');
      submitExam(true);
    }
  }, 500);
}

async function submitExam(auto) {
  const e = S.exam;
  if (!e || e.phase !== 'running') return;
  if (e.submitting) return;
  e.submitting = true;
  clearInterval(timerHandle);
  try {
    const d = await api('/exam/submit', { method: 'POST', body: { session_id: e.sessionId, answers: e.answers } });
    S.examHidden = false;
    S.exam = { phase: 'result', data: d, review: false };
    S.resultMap = { mode: 'mock', open: false };
    render();
    toast('得分 ' + d.score + ' 分（' + d.correct + '/' + d.total + '）');
  } catch (err) {
    e.submitting = false;
    if (auto) {
      e.expired = true;
      e.autoSubmitFailed = true;
      render();
      toast('自动交卷失败：' + err.message + '。答题已锁定，请手动点击“交卷”重试');
    } else {
      if (Date.now() > e.endAt) e.expired = true;
      render();
      toast(err.message);
    }
  }
}

function openQuestionEditor(id) {
  const q = S.qlist.items.find(x => String(x.id) === String(id));
  if (!q) return;
  openModal('编辑题目',
    '<div class="field"><label>题型</label><select class="input" id="eqType">' +
      ['single', 'multi', 'judge'].map(t => '<option value="' + t + '" ' + (q.qtype === t ? 'selected' : '') + '>' + TYPES[t] + '</option>').join('') +
      '</select></div>' +
    '<div class="field"><label>题干</label><textarea class="input" id="eqStem" style="min-height:96px">' + esc(q.stem) + '</textarea></div>' +
    '<div class="field"><label>选项（判断题固定为 正确 / 错误）</label>' +
      ['A', 'B', 'C', 'D', 'E', 'F'].map(k => {
        const opt = (q.options || []).find(o => o.key === k);
        return '<div class="row" style="margin-bottom:6px"><span class="small muted" style="width:20px">' + k + '</span>' +
          '<input class="input" id="eqOpt' + k + '" value="' + esc(opt ? opt.text : '') + '"></div>';
      }).join('') + '</div>' +
    '<div class="row"><div class="field grow"><label>答案（多选写多个字母，如 ABD）</label><input class="input" id="eqAnswer" value="' + esc(q.answer) + '"></div>' +
      '<div class="field" style="width:110px"><label>难度</label><select class="input" id="eqDiff">' +
        [1, 2, 3, 4, 5].map(n => '<option value="' + n + '" ' + (q.difficulty === n ? 'selected' : '') + '>' + n + ' 星</option>').join('') +
      '</select></div></div>' +
    '<div class="row"><div class="field grow"><label>章节</label><input class="input" id="eqChapter" value="' + esc(q.chapter) + '"></div>' +
      '<div class="field grow"><label>标签</label><input class="input" id="eqTag" value="' + esc(q.tag) + '"></div></div>' +
    '<div class="field"><label>解析</label><textarea class="input" id="eqAnalysis">' + esc(q.analysis) + '</textarea></div>',
    '<button class="btn ghost" data-act="closeModal">取消</button><button class="btn primary" data-act="saveQuestion" data-id="' + q.id + '">保存</button>');
}

async function handleFile(file) {
  if (!file) return;
  if (file.size > 80 * 1024 * 1024) return toast('文件超过 80 MB，请拆分后再导入');
  const dataUrl = await new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = reject;
    r.readAsDataURL(file);
  });
  const b64 = String(dataUrl).split(',')[1] || '';
  try {
    const pv = await api('/import/preview', { method: 'POST', body: { filename: file.name, data: b64 } });
    S.importState = {
      preview: pv, target: S.importTarget || '',
      newName: file.name.replace(/\.(xlsx|xlsm|csv|tsv|txt|md|docx|json)$/i, '') || '导入题库',
    };
    S.importTarget = null;
    render();
  } catch (e) { toast(e.message); }
}

/* ---------------------------------------------------------------- 事件委托 */
let swipeStart = null;
let swipeBlockClick = 0;

function swipeTargetActive() {
  const p = S.practice;
  const e = S.exam;
  return (p && p.phase === 'running') || (e && e.phase === 'running' && !S.examHidden);
}

function swipeTo(dir) {
  const p = S.practice;
  const e = S.exam;
  if (p && p.phase === 'running') {
    if (dir < 0) ACT.nextQuestion();
    else ACT.prevQuestion();
    return;
  }
  if (e && e.phase === 'running' && !S.examHidden) {
    if (dir < 0) ACT.nextExam();
    else ACT.prevExam();
  }
}

let bankPress = null;
let bankClickBlock = 0;

function stopBankPress(restore) {
  if (!bankPress) return;
  clearTimeout(bankPress.timer);
  const press = bankPress;
  bankPress = null;
  press.card.style.pointerEvents = '';
  press.card.classList.remove('dragging');
  document.body.classList.remove('bank-dragging');
  if (press.active && restore && press.startOrder) {
    S.banks = press.startOrder;
    render();
  }
}

document.addEventListener('pointerdown', ev => {
  const handle = ev.target && ev.target.closest ? ev.target.closest('.bank-handle') : null;
  if (!handle) return;
  if (ev.pointerType === 'mouse' && ev.button !== 0) return;
  const card = handle.closest('.bank-card');
  if (!card) return;
  ev.preventDefault();
  stopBankPress(false);
  bankPress = {
    card, handle, id: ev.pointerId, x: ev.clientX, y: ev.clientY,
    active: false, timer: 0, startOrder: (S.banks || []).slice(),
  };
  bankPress.timer = setTimeout(() => {
    if (!bankPress) return;
    if ((S.banks || []).length < 2) {
      bankPress = null;
      toast('至少两个题库才能拖动排序');
      return;
    }
    bankPress.active = true;
    bankClickBlock = Date.now() + 700;
    bankPress.card.classList.add('dragging');
    bankPress.card.style.pointerEvents = 'none';
    document.body.classList.add('bank-dragging');
    if (navigator.vibrate) { try { navigator.vibrate(20); } catch (e) {} }
  }, 380);
});

document.addEventListener('pointermove', ev => {
  if (!bankPress || ev.pointerId !== bankPress.id) return;
  const dx = ev.clientX - bankPress.x;
  const dy = ev.clientY - bankPress.y;
  if (!bankPress.active) {
    if (Math.abs(dx) > 8 || Math.abs(dy) > 8) stopBankPress(false);
    return;
  }
  ev.preventDefault();
  const card = bankPress.card;
  card.style.pointerEvents = 'none';
  const under = document.elementFromPoint(ev.clientX, ev.clientY);
  const target = under && under.closest ? under.closest('.bank-card') : null;
  if (!target || target === card) return;
  const from = S.banks.findIndex(b => b.id === Number(card.dataset.id));
  const to = S.banks.findIndex(b => b.id === Number(target.dataset.id));
  if (from < 0 || to < 0 || from === to) return;
  const arr = S.banks.slice();
  const item = arr.splice(from, 1)[0];
  arr.splice(to, 0, item);
  S.banks = arr;
  if (from < to) target.parentNode.insertBefore(card, target.nextSibling);
  else target.parentNode.insertBefore(card, target);
}, { passive: false });

document.addEventListener('pointerup', ev => {
  if (!bankPress || ev.pointerId !== bankPress.id) return;
  const press = bankPress;
  clearTimeout(press.timer);
  if (!press.active) { bankPress = null; return; }
  bankPress = null;
  press.card.style.pointerEvents = '';
  press.card.classList.remove('dragging');
  document.body.classList.remove('bank-dragging');
  bankClickBlock = Date.now() + 700;
  const changed = press.startOrder.some((b, i) => !S.banks[i] || b.id !== S.banks[i].id);
  const ids = S.banks.map(b => b.id);
  render();
  if (!changed) return;
  api('/banks/reorder', { method: 'POST', body: { ids } })
    .then(() => toast('题库顺序已保存'))
    .catch(async e => {
      await loadOverview().catch(() => {});
      render();
      toast(e.message);
    });
});

document.addEventListener('pointercancel', ev => {
  if (bankPress && ev.pointerId === bankPress.id) stopBankPress(true);
});

let deptPress = null;

function stopDeptPress(restore) {
  if (!deptPress) return;
  clearTimeout(deptPress.timer);
  const press = deptPress;
  deptPress = null;
  press.row.style.pointerEvents = '';
  press.row.classList.remove('dragging');
  document.body.classList.remove('dept-dragging');
  if (press.active && restore && press.startOrder) {
    S.admin.departments = press.startOrder;
    render({ keepScroll: true });
  }
}

document.addEventListener('pointerdown', ev => {
  const handle = ev.target && ev.target.closest ? ev.target.closest('.dept-handle') : null;
  if (!handle) return;
  if (ev.pointerType === 'mouse' && ev.button !== 0) return;
  const row = handle.closest('.dept-sort-row');
  if (!row) return;
  ev.preventDefault();
  stopDeptPress(false);
  deptPress = {
    row, handle, id: ev.pointerId, x: ev.clientX, y: ev.clientY,
    active: true, moved: false, timer: 0, startOrder: (S.admin.departments || []).slice(),
  };
  if ((S.admin.departments || []).length < 2) {
    deptPress = null;
    toast('至少两个部门才能拖动排序');
    return;
  }
  deptPress.row.classList.add('dragging');
  try { handle.setPointerCapture(ev.pointerId); } catch (e) {}
  document.body.classList.add('dept-dragging');
  if (navigator.vibrate) { try { navigator.vibrate(20); } catch (e) {} }
});

document.addEventListener('pointermove', ev => {
  if (!deptPress || ev.pointerId !== deptPress.id) return;
  const dx = ev.clientX - deptPress.x;
  const dy = ev.clientY - deptPress.y;
  if (!deptPress.moved) {
    if (Math.abs(dx) < 5 && Math.abs(dy) < 5) return;
    deptPress.moved = true;
  }
  ev.preventDefault();
  const row = deptPress.row;
  row.style.pointerEvents = 'none';
  const under = document.elementFromPoint(ev.clientX, ev.clientY);
  const target = under && under.closest ? under.closest('.dept-sort-row') : null;
  if (!target || target === row) return;
  const from = S.admin.departments.findIndex(d => d.id === Number(row.dataset.deptId));
  const to = S.admin.departments.findIndex(d => d.id === Number(target.dataset.deptId));
  if (from < 0 || to < 0 || from === to) return;
  const arr = S.admin.departments.slice();
  const item = arr.splice(from, 1)[0];
  arr.splice(to, 0, item);
  S.admin.departments = arr;
  if (from < to) target.parentNode.insertBefore(row, target.nextSibling);
  else target.parentNode.insertBefore(row, target);
}, { passive: false });

document.addEventListener('pointerup', ev => {
  if (!deptPress || ev.pointerId !== deptPress.id) return;
  const press = deptPress;
  clearTimeout(press.timer);
  if (!press.active) { deptPress = null; return; }
  deptPress = null;
  press.row.style.pointerEvents = '';
  press.row.classList.remove('dragging');
  document.body.classList.remove('dept-dragging');
  const changed = press.startOrder.some((d, i) => !S.admin.departments[i] || d.id !== S.admin.departments[i].id);
  const ids = S.admin.departments.map(d => d.id);
  render({ keepScroll: true });
  if (!changed) return;
  api('/admin/departments/reorder', { method: 'POST', body: { ids } })
    .then(() => toast('部门顺序已保存'))
    .catch(async e => {
      await loadAdmin().catch(() => {});
      render({ keepScroll: true });
      toast(e.message);
    });
});

document.addEventListener('pointercancel', ev => {
  if (deptPress && ev.pointerId === deptPress.id) stopDeptPress(true);
});

document.addEventListener('pointerdown', ev => {
  swipeStart = null;
  if (ev.pointerType === 'mouse' && ev.button !== 0) return;
  if (modalOpen() || !swipeTargetActive()) return;
  if (ev.clientX < 28 || ev.clientX > window.innerWidth - 28) return;
  if (ev.target.closest('input, textarea, select, [contenteditable="true"]')) return;
  swipeStart = { x: ev.clientX, y: ev.clientY, at: Date.now(), id: ev.pointerId };
});

document.addEventListener('pointerup', ev => {
  const s = swipeStart;
  swipeStart = null;
  if (!s || s.id !== ev.pointerId || modalOpen() || !swipeTargetActive()) return;
  const dx = ev.clientX - s.x;
  const dy = ev.clientY - s.y;
  const dt = Date.now() - s.at;
  if (dt > 700 || Math.abs(dx) < 56 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
  swipeBlockClick = Date.now() + 500;
  swipeTo(dx < 0 ? -1 : 1);
});

document.addEventListener('pointercancel', () => { swipeStart = null; });

document.addEventListener('click', async ev => {
  if (Date.now() < swipeBlockClick || Date.now() < bankClickBlock) return;
  if (ev.target && ev.target.id === 'fileInput') return;
  if (ev.target.closest && ev.target.closest('.bank-handle')) return;
  const el = ev.target.closest('[data-act]');
  if (!el) return;
  const fn = ACT[el.dataset.act];
  if (!fn) return;
  ev.preventDefault();
  try {
    await fn(el, el.dataset);
  } catch (err) {
    toast(err.message || '操作失败');
  }
});

document.addEventListener('input', ev => {
  if (['axCS', 'axCM', 'axCJ', 'axPS', 'axPM', 'axPJ'].includes(ev.target.id)) {
    updateAdminExamPreview();
    return;
  }
  if (ev.target.id !== 'adminUserSearch') return;
  S.admin.userQuery = ev.target.value || '';
  applyAdminUserFilter(S.admin.userQuery);
});

document.addEventListener('change', async ev => {
  const el = ev.target;
  if (el.id === 'fileInput') {
    const file = el.files && el.files[0];
    el.value = '';
    await handleFile(file);
    return;
  }
  const key = el.dataset.change;
  if (!key) return;
  const fn = {
    setPracticeBank: () => {
      S.pcfg.bankId = el.value;
      S.pcfg.chapter = '';
      if (!el.value) { S.chapters = []; render(); return; }
      api('/chapters?bank_id=' + el.value).then(r => { S.chapters = r.items; render(); });
    },
    setPracticeChapter: () => { S.pcfg.chapter = el.value; },
    toggleResume: () => { S.pcfg.resume = el.checked; },
    filterChapter: () => { S.qlist.chapter = el.value; S.qlist.page = 1; loadBankQuestions(); },
    setImportTarget: () => { S.importState.target = el.value; render(); },
    setWrongBank: () => { S.wf.bankId = el.value; loadWrong().then(render); },
    toggleExamShuffle: () => { S.ecfg.shuffle = el.checked; },
    ratioPct: () => {
      const v = id => Number(($(id) || {}).value || 0);
      S.ecfg.ratios = { single: v('#rSingle'), multi: v('#rMulti'), judge: v('#rJudge') };
    },
    durationMin: () => { S.ecfg.minutes = Number(el.value) || 40; },
    pickWrong: () => {
      const id = Number(el.dataset.id);
      if (el.checked) { if (!S.wrongSelected.includes(id)) S.wrongSelected.push(id); }
      else S.wrongSelected = S.wrongSelected.filter(x => x !== id);
      const n = $('#wrongPickedCount');
      if (n) n.textContent = S.wrongSelected.filter(x => (S.wrong.items || []).some(q => Number(q.id) === x)).length;
    },
    pickFav: () => {
      const id = Number(el.dataset.id);
      if (el.checked) { if (!S.favSelected.includes(id)) S.favSelected.push(id); }
      else S.favSelected = S.favSelected.filter(x => x !== id);
      const n = $('#favPickedCount');
      if (n) n.textContent = S.favSelected.filter(x => (S.favItems || []).some(q => Number(q.id) === x)).length;
    },
    adminExamCfg: () => updateAdminExamPreview(),
  }[key];
  if (fn) fn();
});

document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape') {
    if (S.resultMap && S.resultMap.open) { setResultMapOpen(false); return; }
    closeModal();
    return;
  }
  if (ev.key === 'Enter' && S.auth.ready && !S.auth.user && S.auth.mode === 'login' &&
      ev.target && ['loginPolice', 'loginPassword', 'loginRemember'].includes(ev.target.id)) {
    ev.preventDefault();
    ACT.doLogin();
    return;
  }
  if (ev.target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(ev.target.tagName)) return;
  const p = S.practice;
  const e = S.exam;
  if (p && p.phase === 'running') {
    const q = p.questions[p.idx];
    const key = ev.key.toUpperCase();
    if (/^[A-F]$/.test(key) || /^[1-6]$/.test(key)) {
      const k = /^[A-F]$/.test(key) ? key : String.fromCharCode(64 + Number(key));
      const actual = optionKeyForLetter(q, k, p.orders[q.id]);
      if (q.options.some(o => o.key === actual)) { ev.preventDefault(); pickOption(actual); }
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      if (p.results[q.id]) ACT.nextQuestion(); else submitPracticeAnswer();
    } else if (ev.key === 'ArrowLeft') {
      ev.preventDefault(); ACT.prevQuestion();
    } else if (ev.key === 'ArrowRight') {
      ev.preventDefault();
      if (p.results[q.id]) ACT.nextQuestion();
    }
  } else if (e && e.phase === 'running') {
    const q = e.questions[e.idx];
    const key = ev.key.toUpperCase();
    if (/^[A-F]$/.test(key) || /^[1-6]$/.test(key)) {
      const k = /^[A-F]$/.test(key) ? key : String.fromCharCode(64 + Number(key));
      const actual = optionKeyForLetter(q, k, e.orders[q.id]);
      if (q.options.some(o => o.key === actual)) { ev.preventDefault(); pickOption(actual); }
    }
  }
});

/* ---------------------------------------------------------------- 启动 */
(async function init() {
  // 先把界面画出来，网络慢时也不会是一片空白。
  document.title = '轻松刷题';
  applyTheme(storedTheme() || S.settings.theme || 'light');
  render();
  try {
    const d = await api('/auth/status');
    S.auth.departments = d.departments || [];
    if (d.user) {
      S.auth.user = d.user;
      S.auth.ready = true;
      S.auth.force = !!d.user.must_change;
      if (!S.auth.force) {
        try { await loadOverview(); } catch (e) { S.bootError = e.message; }
        await loadNotifications().catch(() => {});
        startNotifPolling();
      }
    } else {
      S.auth.user = null;
      S.auth.ready = true;
    }
  } catch (e) {
    S.auth.ready = true;
    S.bootError = e.message;
  }
  applyTheme(S.settings.theme || storedTheme() || 'light');
  render();
})();
