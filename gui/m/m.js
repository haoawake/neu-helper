/* ============================================================================
   NEU Helper — 手机版

   数据全部来自电脑上的 NEU Helper(phone.py 那个只读入口)。这里只管三件事:
   - 配对:6 位配对码换一个长期口令,存在本机 localStorage,之后每个请求带上
   - 显示:今日 / 日程 / 成绩 / 邮件,外加一个对话
   - 断网:每份数据拿到就存一份,电脑关机时照样能看,顶上标明是几点的数据

   文案不走桌面那套 i18n.js:那套是"凡进 DOM 的中文只要表里有就换掉",
   而这里一大半是邮件摘要、简报这类数据,误翻的风险比桌面大得多。
   所以每处文案都写成 tr(中文, English)。
   ============================================================================ */
'use strict';

const $ = (id) => document.getElementById(id);

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

// 图标是写死的常量,没有任何外部数据进 innerHTML
const ICON = {
  refresh: '<svg viewBox="0 0 24 24"><path d="M19.5 12a7.5 7.5 0 11-2.2-5.3M19.5 4.5v4h-4"/></svg>',
  plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
  history: '<svg viewBox="0 0 24 24"><path d="M4.5 12a7.5 7.5 0 102.2-5.3M4.5 4.5v4h4M12 8v4.5l3 1.8"/></svg>',
  chev: '<svg viewBox="0 0 24 24"><path d="M9.5 5.5L16 12l-6.5 6.5"/></svg>',
  left: '<svg viewBox="0 0 24 24"><path d="M14.5 5.5L8 12l6.5 6.5"/></svg>',
  up: '<svg viewBox="0 0 24 24"><path d="M12 19V5M5 12l7-7 7 7"/></svg>',
  stop: '<svg viewBox="0 0 24 24"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>',
  gear: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/></svg>',
};
function icon(name, cls) {
  const s = el('span', cls || 'row-chev');
  s.innerHTML = ICON[name];
  return s;
}

/* ─────────── 本机存储(无痕模式下可能整个不可用) ─────────── */
const LS = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* 满了或者被禁了 */ } },
  del(k) { try { localStorage.removeItem(k); } catch (e) { /* 同上 */ } },
};

/* **语言只有一份,和电脑同步**:在手机上切,电脑也跟着切(POST /api/lang);
   在电脑上切,手机下次连上就跟过来。nh:lang 是上次从电脑拿到的,离线时照它显示。

   **外观是这台手机自己的**,存在本机,默认「跟随电脑」 —— 手机和电脑屏幕
   环境不一样,强行同步反而别扭。电脑的主题从 /api/me 来,存在 nh:srvTheme。 */
LS.del('nh:langPref');          // 早先"手机单独选语言"留下的,已经不用了
let LANG = LS.get('nh:lang') === 'en' ? 'en' : 'zh';
const tr = (zh, en) => (LANG === 'en' ? en : zh);
let TOKEN = LS.get('nh:token') || '';

const THEMES = ['desktop', 'system', 'light', 'dark', 'neu', 'beach', 'pixel'];
let THEME_PREF = THEMES.includes(LS.get('nh:themePref')) ? LS.get('nh:themePref') : 'desktop';
let SRV_THEME = LS.get('nh:srvTheme') || 'auto';

function effectiveTheme() {
  const t = THEME_PREF === 'desktop' ? SRV_THEME : THEME_PREF;
  return ['light', 'dark', 'neu', 'beach', 'pixel'].includes(t) ? t : 'system';
}

function applyTheme() {
  const t = effectiveTheme();
  if (t === 'system') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  // 状态栏 / Safari 工具栏的颜色跟着背景走
  const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
  document.querySelectorAll('meta[name="theme-color"]').forEach((m) => {
    if (t === 'system') {
      m.content = m.media.includes('dark') ? '#0d1118' : '#f2f4f8';
    } else {
      m.content = bg;
    }
  });
}

function adoptTheme(theme) {
  const t = String(theme || 'auto');
  if (t === SRV_THEME) return;
  SRV_THEME = t;
  LS.set('nh:srvTheme', t);
  applyTheme();
}

function applyLangStatic() {
  document.documentElement.lang = LANG === 'en' ? 'en' : 'zh-CN';
  if (LANG !== 'en') return;
  document.querySelectorAll('[data-en]').forEach((n) => { n.textContent = n.dataset.en; });
  document.querySelectorAll('[data-en-placeholder]').forEach((n) => {
    n.placeholder = n.dataset.enPlaceholder;
  });
  $('pairCode').setAttribute('aria-label', 'Pairing code');
  $('chatSend').setAttribute('aria-label', 'Send');
  $('sheetBack').setAttribute('aria-label', 'Back');
}

/* 电脑上的语言和这一页不一样(在电脑上切过了)就刷新一次 ——
   静态文案是单向替换的,从英文切回中文只能重新加载 */
function adoptLang(lang) {
  const want = lang === 'en' ? 'en' : 'zh';
  if (want === LANG) return;
  LS.set('nh:lang', want);
  location.reload();
}

/* 在手机上切语言:先改电脑上的,成功了再刷新自己 */
async function setLang(lang) {
  if (lang === LANG) return;
  try {
    await api('/api/lang', { method: 'POST', body: { lang } });
  } catch (e) {
    if (!(e instanceof Unpaired)) toast(tr(`没切成:${e.message}`, `Not switched: ${e.message}`));
    return;
  }
  LS.set('nh:lang', lang);
  location.reload();
}

/* ─────────── 时间 ─────────── */
const WD = {
  zh: ['周日', '周一', '周二', '周三', '周四', '周五', '周六'],
  en: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],
};
const MON_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const pad2 = (n) => String(n).padStart(2, '0');
const ymd = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
const hm = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
function parseYmd(s) {
  const [y, m, d] = String(s).split('-').map(Number);
  return new Date(y, m - 1, d);
}
function md(d) {
  return LANG === 'en' ? `${MON_EN[d.getMonth()]} ${d.getDate()}` : `${d.getMonth() + 1}月${d.getDate()}日`;
}
function fmtStamp(ms) {
  const d = new Date(ms);
  if (isNaN(d)) return '';
  return ymd(d) === ymd(new Date()) ? hm(d) : `${d.getMonth() + 1}/${d.getDate()} ${hm(d)}`;
}
function dayWord(d) {
  const diff = Math.round((parseYmd(ymd(d)) - parseYmd(ymd(new Date()))) / 864e5);
  if (diff === 0) return tr('今天', 'Today');
  if (diff === 1) return tr('明天', 'Tomorrow');
  if (diff === -1) return tr('昨天', 'Yesterday');
  return `${d.getMonth() + 1}/${d.getDate()} ${WD[LANG][d.getDay()]}`;
}
function fmtDue(iso, allday) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return '';
  return allday ? dayWord(d) : `${dayWord(d)} ${hm(d)}`;
}
function fmtLeft(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return '';
  const ms = d - Date.now();
  const h = Math.abs(ms) / 36e5;
  let s;
  if (h < 1) {
    const m = Math.max(1, Math.round(Math.abs(ms) / 6e4));
    s = tr(`${m} 分钟`, `${m} min`);
  } else if (h < 48) {
    s = tr(`${Math.round(h)} 小时`, `${Math.round(h)} h`);
  } else {
    s = tr(`${Math.round(h / 24)} 天`, `${Math.round(h / 24)} d`);
  }
  return ms < 0 ? tr(`逾期 ${s}`, `${s} overdue`) : tr(`还剩 ${s}`, `${s} left`);
}

/* ─────────── 网络 ─────────── */
class Unpaired extends Error {}

async function api(path, opts = {}) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), opts.timeout || 12000);
  const headers = { 'X-NEU-Device': TOKEN };
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  let r;
  try {
    r = await fetch(path, {
      method: opts.method || 'GET', headers, cache: 'no-store', signal: ctl.signal,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch (e) {
    const err = new Error(tr('连不上电脑', 'Cannot reach your computer'));
    err.network = true;
    throw err;
  } finally {
    clearTimeout(timer);
  }
  if (r.status === 401) {
    unpair(true);
    throw new Unpaired('unpaired');
  }
  let j = null;
  try { j = await r.json(); } catch (e) { j = null; }
  if (j === null && r.status >= 500) {
    // Tailscale 自己回的 502:隧道通着,但电脑上的服务没开 —— 当成连不上
    const err = new Error(tr('电脑上的 NEU Helper 没在运行', 'NEU Helper is not running on your computer'));
    err.network = true;
    throw err;
  }
  j = j || {};
  if (!r.ok) {
    const err = new Error(j.error || j.message || `HTTP ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return j;
}

const CACHE = 'nh:c:';
function cacheSave(key, data) {
  if (key) LS.set(CACHE + key, JSON.stringify({ at: Date.now(), data }));
}
function cacheLoad(key) {
  if (!key) return null;
  try { return JSON.parse(LS.get(CACHE + key) || 'null'); } catch (e) { return null; }
}

/* 拿得到就存一份;连不上就退回存着的那份,顶上挂一条"这是几点的数据"。
   key 为 null 的不缓存(翻到别的周、邮件第二页之类) */
async function getCached(path, key) {
  const k = key === undefined ? path : key;
  try {
    const d = await api(path);
    cacheSave(k, d);
    setOffline(null);
    return { data: d, fresh: true };
  } catch (e) {
    if (e instanceof Unpaired || !e.network) throw e;
    const c = cacheLoad(k);
    setOffline(c ? c.at : 0, e.message);
    if (c) return { data: c.data, fresh: false, at: c.at };
    throw e;
  }
}

function setOffline(at, why) {
  const b = $('offline');
  if (at === null) { b.hidden = true; return; }
  b.hidden = false;
  b.textContent = at
    ? tr(`${why || '连不上电脑'} · 显示的是 ${fmtStamp(at)} 的数据`,
         `${why || 'Cannot reach your computer'} · showing data from ${fmtStamp(at)}`)
    : tr(`${why || '连不上电脑'}。电脑开着吗?手机上的 Tailscale 连上了吗?`,
         `${why || 'Cannot reach your computer'}. Is it on? Is Tailscale connected on this phone?`);
}

let toastTimer = 0;
function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2600);
}

/* ─────────── 文本渲染 ─────────── */
const URL_RE = /https?:\/\/[^\s<>"')\]]+/g;

function linkify(text, parent) {
  let last = 0;
  String(text).replace(URL_RE, (m, idx) => {
    if (idx > last) parent.appendChild(document.createTextNode(text.slice(last, idx)));
    const a = el('a', null, m.length > 60 ? m.slice(0, 57) + '…' : m);
    a.href = m;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    parent.appendChild(a);
    last = idx + m.length;
    return m;
  });
  if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
}

function mdInline(text, parent) {
  const RE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\([^)\s]+\))|(\*[^*\n]+\*)|(https?:\/\/[^\s<>"')\]]+)/;
  let rest = text;
  let guard = 0;
  while (rest && guard++ < 2000) {
    const m = rest.match(RE);
    if (!m) { parent.appendChild(document.createTextNode(rest)); return; }
    if (m.index > 0) parent.appendChild(document.createTextNode(rest.slice(0, m.index)));
    const tok = m[0];
    if (tok.startsWith('`')) {
      parent.appendChild(el('code', 'md-code', tok.slice(1, -1)));
    } else if (tok.startsWith('**')) {
      parent.appendChild(el('strong', null, tok.slice(2, -2)));
    } else if (tok.startsWith('[')) {
      const mm = tok.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
      if (/^https?:\/\//.test(mm[2])) {
        const a = el('a', null, mm[1]);
        a.href = mm[2];
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        parent.appendChild(a);
      } else {
        // 指向电脑上本地文件的链接,手机上点了也打不开 —— 只留文字
        parent.appendChild(el('span', 'md-code', mm[1]));
      }
    } else if (tok.startsWith('http')) {
      linkify(tok, parent);
    } else {
      parent.appendChild(el('em', null, tok.slice(1, -1)));
    }
    rest = rest.slice(m.index + tok.length);
  }
}

const MD_BLOCK = /^(#{1,6}\s|```|\s*[-*+]\s|\s*\d+\.\s|\s*\|.*\|\s*$|\s*(-{3,}|\*{3,})\s*$)/;

function renderMd(raw, box) {
  box.textContent = '';
  const lines = String(raw || '').split('\n');
  let i = 0;
  const cells = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      const pre = el('pre', 'md-pre');
      pre.appendChild(el('code', null, buf.join('\n')));
      box.appendChild(pre);
      continue;
    }
    const head = line.match(/^#{1,6}\s+(.*)$/);
    if (head) {
      const n = el('div', 'md-h');
      mdInline(head[1], n);
      box.appendChild(n);
      i++;
      continue;
    }
    if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { box.appendChild(el('hr', 'md-hr')); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
      const table = el('table', 'md-table');
      const tr0 = el('tr');
      cells(line).forEach((c) => { const th = el('th'); mdInline(c, th); tr0.appendChild(th); });
      table.appendChild(tr0);
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        const r = el('tr');
        cells(lines[i]).forEach((c) => { const td = el('td'); mdInline(c, td); r.appendChild(td); });
        table.appendChild(r);
        i++;
      }
      box.appendChild(table);
      continue;
    }
    const isUl = /^\s*[-*+]\s+/.test(line);
    const isOl = /^\s*\d+\.\s+/.test(line);
    if (isUl || isOl) {
      const RE = isUl ? /^\s*[-*+]\s+/ : /^\s*\d+\.\s+/;
      const list = el(isUl ? 'ul' : 'ol', 'md-ul');
      while (i < lines.length && RE.test(lines[i])) {
        const li = el('li');
        mdInline(lines[i].replace(RE, ''), li);
        list.appendChild(li);
        i++;
      }
      box.appendChild(list);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !MD_BLOCK.test(lines[i])) { buf.push(lines[i]); i++; }
    const p = el('div', 'md-p');
    mdInline(buf.join('\n'), p);
    p.style.whiteSpace = 'pre-wrap';
    box.appendChild(p);
  }
}

/* 简报预览:去掉 markdown 记号,只留文字 */
function plain(md) {
  return String(md || '')
    .split('\n')
    .filter((l) => l.trim() && !/^\s*\|?[\s:|-]+\|?\s*$/.test(l))
    .map((l) => l.replace(/^#{1,6}\s+/, '').replace(/^\s*[-*+]\s+/, '· ')
      .replace(/\*\*|`|\|/g, ' ').replace(/\s+/g, ' ').trim())
    .join('\n');
}

function senderName(s) {
  const m = String(s || '').match(/^\s*"?([^"<]*?)"?\s*<([^>]+)>/);
  if (m) return m[1].trim() || m[2];
  return String(s || '').trim();
}

/* ─────────── 详情页(一叠) ─────────── */
const sheets = [];

function pushSheet(title, render, tag) {
  sheets.push({ title, render, tag: tag || '' });
  history.pushState({ sheet: sheets.length }, '');
  drawSheet();
}
function drawSheet() {
  const top = sheets[sheets.length - 1];
  if (!top) { $('sheet').hidden = true; return; }
  $('sheet').hidden = false;
  $('sheetTitle').textContent = top.title;
  const body = $('sheetBody');
  body.textContent = '';
  body.scrollTop = 0;
  Promise.resolve(top.render(body)).catch((e) => {
    if (!(e instanceof Unpaired)) body.appendChild(el('p', 'err', e.message));
  });
}
/* 异步的结果回来了:最上面那页正好是它才重画 */
function redrawSheet(tag) {
  const top = sheets[sheets.length - 1];
  if (top && top.tag === tag) drawSheet();
}

function closeSheets() {
  const n = sheets.length;
  sheets.length = 0;
  drawSheet();
  if (n) history.go(-n);
}
window.addEventListener('popstate', () => {
  if (!sheets.length) return;
  sheets.pop();
  drawSheet();
});

function loading(parent) {
  const p = el('p', 'note', tr('加载中…', 'Loading…'));
  parent.appendChild(p);
  return p;
}

/* ═══════════════════════════════ 今日 ═══════════════════════════════ */
const GROUPS = [
  ['overdue', '已逾期', 'Overdue'],
  ['today', '今天', 'Today'],
  ['unscheduled', '待安排', 'No date'],
  ['upcoming', '未来 7 天', 'Next 7 days'],
  ['info', '值得一看', 'Worth a look'],
  ['snoozed', '稍后提醒', 'Snoozed'],
];
const SOURCE = {
  canvas: ['作业', 'Canvas'], memo: ['备忘', 'Memo'], mail: ['邮件', 'Mail'], schedule: ['上课', 'Class'],
};

const state = {
  // 早先的「成绩」页已经并进「学业」
  page: LS.get('nh:page') === 'grades' ? 'study' : (LS.get('nh:page') || 'today'),
  today: null,
  sched: null,
  weekStart: '',
  selDay: new Date().getDay(),
  grades: null,
  deadlines: null,
  // 学业页停在哪一栏:ddl | grades
  studySeg: LS.get('nh:studySeg') === 'grades' ? 'grades' : 'ddl',
  mail: { filter: 'all', page: 1, pages: 1, rows: [], total: 0, watching: 0,
          q: '', box: 'in', sort: '', level: 0, tag: '', account: '', person: '', meta: null },
};

async function loadToday() {
  const box = $('pg-today');
  if (!state.today) {
    const c = cacheLoad('/api/today');
    if (c) { state.today = c.data; renderToday(); } else if (!box.firstChild) loading(box);
  }
  try {
    const res = await getCached('/api/today');
    state.today = res.data;
    renderToday();
  } catch (e) {
    if (e instanceof Unpaired) return;
    if (!state.today) { box.textContent = ''; box.appendChild(el('p', 'err', e.message)); }
  }
}

function isClass(it) { return it.source === 'schedule' && it.reason === 'schedule'; }

function renderToday() {
  const d = state.today;
  if (!d) return;
  const box = $('pg-today');
  box.textContent = '';

  const now = new Date();
  const canvas = d.canvas || {};
  const bits = [`${md(now)} ${WD[LANG][now.getDay()]}`];
  if (canvas.last_success) bits.push(tr(`Canvas ${fmtStamp(Date.parse(canvas.last_success))}`,
                                        `Canvas ${fmtStamp(Date.parse(canvas.last_success))}`));
  if (state.page === 'today') $('topSub').textContent = bits.join(' · ');

  if (d.hero) {
    const h = d.hero;
    const urgent = h.days < 1;
    // 整张卡是个按钮:点进学业页的作业清单,看全部 DDL
    const card = el('button', 'card hero' + (urgent ? ' is-urgent' : ''));
    card.appendChild(el('div', 'hero-k', tr('距离下一个截止', 'Next deadline in')));
    const n = el('div', 'hero-n');
    if (h.hours < 48) {
      n.appendChild(document.createTextNode(String(Math.max(0, h.hours))));
      n.appendChild(el('small', null, tr('小时', 'hours')));
    } else {
      n.appendChild(document.createTextNode(String(Math.round(h.days))));
      n.appendChild(el('small', null, tr('天', 'days')));
    }
    card.appendChild(n);
    card.appendChild(el('div', 'hero-t', h.title));
    card.appendChild(el('div', 'hero-m', [h.course, h.due_iso ? fmtDue(h.due_iso) : h.due]
      .filter(Boolean).join(' · ')));
    const go = el('div', 'hero-go', tr('全部作业 DDL', 'All deadlines'));
    go.appendChild(icon('chev', 'hero-go-i'));
    card.appendChild(go);
    card.addEventListener('click', () => { state.studySeg = 'ddl'; LS.set('nh:studySeg', 'ddl'); setPage('study'); });
    box.appendChild(card);
  }

  const briefs = [['study', d.briefing, d.briefing_busy], ['mail', d.mail_briefing, d.mail_briefing_busy]]
    .filter((x) => x[1] || x[2] || regenWait[x[0]]);
  if (briefs.length) {
    box.appendChild(el('div', 'sec-h', tr('简报', 'Briefs')));
    const list = el('div', 'list');
    briefs.forEach(([kind, b, busy]) => {
      const btn = el('button', 'brief');
      const head = el('div', 'brief-h');
      head.appendChild(el('span', null, BRIEF_NAME[kind]()));
      let when = '';
      if (busy || regenWait[kind]) when = tr('正在生成…', 'Generating…');
      else if (b) when = (b.date === ymd(now) ? tr('今天', 'Today') : b.date.slice(5)) + (b.generated_at ? ' ' + b.generated_at : '');
      head.appendChild(el('span', null, when));
      btn.appendChild(head);
      btn.appendChild(el('div', 'brief-x', b ? plain(b.text) : tr('还没有简报', 'No brief yet')));
      btn.addEventListener('click', () => openBrief(kind));
      list.appendChild(btn);
    });
    box.appendChild(list);
  }

  const items = (d.items || []).filter((it) => !isClass(it) || it.group === 'today');
  let shown = 0;
  GROUPS.forEach(([g, zh, en]) => {
    const rows = items.filter((it) => it.group === g);
    if (!rows.length) return;
    shown += rows.length;
    const h = el('div', 'sec-h' + (g === 'overdue' ? ' is-critical' : ''));
    h.appendChild(el('span', null, tr(zh, en)));
    h.appendChild(el('span', 'sec-n', rows.length));
    box.appendChild(h);
    const list = el('div', 'list');
    // 「值得一看」是 AI 判为要紧、但你没盯的未读信,一周能攒十几封 —— 先给 5 条
    const cap = g === 'info' && !state.allInfo && rows.length > 6 ? 5 : rows.length;
    rows.slice(0, cap).forEach((it) => list.appendChild(todayRow(it)));
    box.appendChild(list);
    if (cap < rows.length) {
      const more = el('button', 'more', tr(`显示全部 ${rows.length} 条`, `Show all ${rows.length}`));
      more.addEventListener('click', () => { state.allInfo = true; renderToday(); });
      box.appendChild(more);
    }
  });
  if (!shown && !d.hero) {
    const e = el('div', 'empty');
    e.appendChild(el('div', 'empty-big', '✓'));
    e.appendChild(el('div', null, tr('近 7 天没有要处理的事', 'Nothing to handle in the next 7 days')));
    box.appendChild(e);
  }
  if (canvas.state === 'error' && canvas.message) {
    box.appendChild(el('p', 'note', tr('Canvas 上次没拉成:', 'Canvas refresh failed: ') + canvas.message));
  }

  const n = (d.items || []).filter((it) => (it.group === 'overdue' || it.group === 'today') && !isClass(it)).length;
  const badge = $('badge-today');
  badge.hidden = !n;
  badge.textContent = n;
}

/* ─────────── 简报:详情 + 用当前语言重新生成 ─────────── */
const BRIEF_NAME = { study: () => tr('课业简报', 'Study brief'), mail: () => tr('邮件简报', 'Mail brief') };
const regenWait = { study: false, mail: false };
const briefOf = (kind) => (state.today || {})[kind === 'mail' ? 'mail_briefing' : 'briefing'];
const briefBusy = (kind) => !!(state.today || {})[kind === 'mail' ? 'mail_briefing_busy' : 'briefing_busy'];

function openBrief(kind) {
  pushSheet(BRIEF_NAME[kind](), (body) => {
    const b = briefOf(kind);
    const busy = regenWait[kind] || briefBusy(kind);
    if (b) body.appendChild(el('div', 'd-meta', b.date + (b.generated_at ? ' · ' + b.generated_at : '')));
    const row = el('div', 'btn-row');
    const go = el('button', 'btn btn-primary',
      busy ? tr('正在生成…', 'Generating…') : tr('用中文重新生成', 'Regenerate in English'));
    go.disabled = busy;
    go.addEventListener('click', () => regenBrief(kind));
    row.appendChild(go);
    body.appendChild(row);
    body.appendChild(el('p', 'set-note', busy
      ? tr('电脑上正在写,一般一两分钟。写好了这一页会自动换成新的。',
           'Your computer is writing it, usually a minute or two. This page updates when it is done.')
      : tr('在电脑上按当前语言重新写一份今天的简报,会调用一次 Claude。',
           "Rewrites today's brief on your computer in the current language. Uses one Claude call.")));
    if (b) {
      const card = el('div', 'd-box');
      const mdBox = el('div', 'md');
      renderMd(b.text, mdBox);
      card.appendChild(mdBox);
      body.appendChild(card);
    }
  }, 'brief:' + kind);
}

async function regenBrief(kind) {
  if (regenWait[kind]) return;
  try {
    const r = await api('/api/briefings/regenerate', { method: 'POST', body: { kind } });
    if (!r.started && r.reason !== 'busy') { toast(r.reason || tr('没开始', 'Did not start')); return; }
  } catch (e) {
    if (!(e instanceof Unpaired)) toast(e.message);
    return;
  }
  regenWait[kind] = true;
  redrawSheet('brief:' + kind);
  if (state.page === 'today') renderToday();
  const before = (briefOf(kind) || {}).generated_at || '';
  const beforeText = (briefOf(kind) || {}).text || '';
  const t0 = Date.now();
  let changed = false;
  // 生成前电脑要先刷新数据(邮件简报还要等过目跑完),所以前一段 busy 还是 false ——
  // 只认"正文或时间变了",最多等 6 分钟
  while (Date.now() - t0 < 6 * 60e3) {
    await new Promise((r) => setTimeout(r, 5000));
    try {
      state.today = (await getCached('/api/today')).data;
    } catch (e) {
      if (e instanceof Unpaired) break;
      continue;
    }
    const b = briefOf(kind) || {};
    if (!briefBusy(kind) && ((b.generated_at || '') !== before || (b.text || '') !== beforeText)) {
      changed = true;
      break;
    }
  }
  regenWait[kind] = false;
  if (state.page === 'today') renderToday();
  redrawSheet('brief:' + kind);
  toast(changed ? tr('简报已更新', 'Brief updated')
                : tr('等了 6 分钟还没生成好,稍后再看', 'Still not done after 6 minutes; check back later'));
}

function todayRow(it) {
  const canOpen = (it.source === 'canvas' && it.assignment_id) || it.mail_id;
  const row = el(canOpen ? 'button' : 'div', 'row');
  // 全天的(邮件里只说了哪天)不算过去 —— 它的 due 是当天 00:00
  const past = it.source === 'schedule' && !it.allday && it.due && new Date(it.due) < new Date();
  row.appendChild(el('span', 'dot ' + (it.group === 'overdue' ? 'dot-critical' : 'dot-' + it.source)));
  const main = el('div', 'row-main');
  main.appendChild(el('div', 'row-title', it.title));
  const meta = el('div', 'row-meta');
  const src = it.source === 'schedule' && it.reason === 'mail_event'
    ? tr('邮件日程', 'From mail') : tr(...(SOURCE[it.source] || ['', '']));
  [it.course || src, fmtDue(it.due, it.allday),
   it.points ? tr(`${it.points} 分`, `${it.points} pts`) : ''].filter(Boolean)
    .forEach((t) => meta.appendChild(el('span', null, t)));
  main.appendChild(meta);
  row.appendChild(main);
  if (it.due && (it.source === 'canvas' || it.source === 'memo') && !it.allday) {
    row.appendChild(el('span', 'row-side', fmtLeft(it.due)));
  }
  if (past) row.style.opacity = '0.55';
  if (canOpen) {
    row.appendChild(icon('chev'));
    row.addEventListener('click', () => {
      if (it.mail_id) openMail(it.mail_id);
      else openAssignment(it.course_id, it.assignment_id, { course: it.course, due: it.due });
    });
  }
  return row;
}

/* ═══════════════════════════════ 作业详情 ═══════════════════════════════ */
const STATE_LABEL = {
  unsubmitted: ['未提交', 'Not submitted'], submitted: ['已提交', 'Submitted'],
  graded: ['已评分', 'Graded'], pending_review: ['待批改', 'Pending review'],
};

function openAssignment(courseId, assignmentId, hint) {
  hint = hint || {};
  pushSheet(hint.course || tr('作业', 'Assignment'), async (body) => {
    const wait = loading(body);
    const d = await api(`/api/assignment/${courseId}/${assignmentId}`);
    wait.remove();
    body.appendChild(el('div', 'd-title', d.name));
    const kv = el('dl', 'kv');
    const add = (k, v) => { if (v === undefined || v === null || v === '') return; kv.appendChild(el('dt', null, k)); kv.appendChild(el('dd', null, v)); };
    // 交过了就别再说"逾期 13 天"
    const open = d.state === 'unsubmitted';
    add(tr('截止', 'Due'), hint.due ? fmtDue(hint.due) + (open ? ` · ${fmtLeft(hint.due)}` : '') : d.due);
    add(tr('分值', 'Points'), d.points);
    add(tr('状态', 'Status'), tr(...(STATE_LABEL[d.state] || [d.state, d.state])));
    if (d.score !== null && d.score !== undefined) add(tr('得分', 'Score'), `${d.score} / ${d.points ?? '—'}`);
    const card = el('div', 'd-box');
    card.appendChild(kv);
    body.appendChild(card);

    const actions = el('div', 'btn-row');
    const ask = el('button', 'btn btn-primary', tr('问 Claude', 'Ask Claude'));
    ask.addEventListener('click', () => askAbout({
      kind: 'assignment', course: hint.course || '', title: d.name, due: d.due,
      points: d.points, submitted: d.state !== 'unsubmitted',
      course_id: courseId, assignment_id: assignmentId, url: d.url,
    }));
    actions.appendChild(ask);
    if (d.url) {
      const a = el('a', 'btn', tr('在 Canvas 打开', 'Open in Canvas'));
      a.href = d.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      actions.appendChild(a);
    }
    body.appendChild(actions);

    const desc = el('div', 'd-box');
    desc.appendChild(el('div', 'd-k', tr('要求', 'Instructions')));
    const t = el('div', 'd-text');
    linkify(d.description || tr('(没有说明)', '(no description)'), t);
    desc.appendChild(t);
    body.appendChild(desc);
  });
}

/* ═══════════════════════════════ 日程 ═══════════════════════════════ */
function sundayOf(d) {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  x.setDate(x.getDate() - x.getDay());
  return x;
}
const thisWeek = () => ymd(sundayOf(new Date()));

async function loadSchedule() {
  if (!state.weekStart) state.weekStart = thisWeek();
  const wk = state.weekStart;
  const isThis = wk === thisWeek();
  const box = $('pg-schedule');
  if (!state.sched && isThis) {
    const c = cacheLoad('/api/schedule');
    if (c) { state.sched = { week: wk, data: c.data }; renderSchedule(); }
  }
  if (!state.sched) { box.textContent = ''; loading(box); }
  try {
    const res = await getCached('/api/schedule?week=' + wk, isThis ? '/api/schedule' : null);
    if (state.weekStart !== wk) return;          // 等的时候又翻了一周
    state.sched = { week: wk, data: res.data };
    renderSchedule();
  } catch (e) {
    if (e instanceof Unpaired) return;
    box.textContent = '';
    box.appendChild(el('p', 'err', e.message));
  }
}

function minutes(s) {
  const m = String(s || '').match(/^(\d{1,2}):(\d{2})/);
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

function renderSchedule() {
  const box = $('pg-schedule');
  box.textContent = '';
  const s = state.sched;
  if (!s) return;
  const d = s.data;
  const start = parseYmd(s.week);
  const end = new Date(start);
  end.setDate(end.getDate() + 6);

  if (state.page === 'schedule') {
    $('topSub').textContent = s.week === thisWeek() ? tr('本周', 'This week')
      : `${md(start)} – ${md(end)}`;
  }

  const nav = el('div', 'week-nav');
  const prev = el('button', 'icon-btn');
  prev.innerHTML = ICON.left;
  prev.setAttribute('aria-label', tr('上一周', 'Previous week'));
  const next = el('button', 'icon-btn');
  next.innerHTML = ICON.chev;
  next.setAttribute('aria-label', tr('下一周', 'Next week'));
  const label = el('button', 'week-label', `${md(start)} – ${md(end)}`);
  const shift = (n) => {
    const x = parseYmd(state.weekStart);
    x.setDate(x.getDate() + 7 * n);
    state.weekStart = ymd(x);
    state.sched = null;
    loadSchedule();
  };
  prev.addEventListener('click', () => shift(-1));
  next.addEventListener('click', () => shift(1));
  // 回到今天:翻到别的周、或者点开了别的天才出现。同一周就只换选中的那天,不重新拉
  const goToday = () => {
    const sameWeek = state.weekStart === thisWeek();
    state.selDay = new Date().getDay();
    if (sameWeek) { renderSchedule(); return; }
    state.weekStart = thisWeek();
    state.sched = null;
    loadSchedule();
  };
  label.addEventListener('click', goToday);
  nav.append(prev, label, next);
  const away = s.week !== thisWeek() || state.selDay !== new Date().getDay();
  if (away) {
    const back = el('button', 'today-btn', tr('今天', 'Today'));
    back.addEventListener('click', goToday);
    nav.appendChild(back);
  }
  box.appendChild(nav);

  const items = d.items || [];
  const allday = d.allday || [];
  const todayStr = ymd(new Date());
  const days = el('div', 'days');
  for (let i = 0; i < 7; i++) {
    const date = new Date(start);
    date.setDate(start.getDate() + i);
    const n = items.filter((x) => x.weekday === i).length + allday.filter((x) => x.weekday === i).length;
    const b = el('button', 'day' + (ymd(date) === todayStr ? ' is-today' : '') + (i === state.selDay ? ' is-sel' : ''));
    b.appendChild(el('span', 'day-w', WD[LANG][i]));
    b.appendChild(el('span', 'day-d', date.getDate()));
    const dots = el('span', 'day-dots');
    for (let k = 0; k < Math.min(n, 3); k++) dots.appendChild(el('i'));
    b.appendChild(dots);
    b.addEventListener('click', () => { state.selDay = i; renderSchedule(); });
    days.appendChild(b);
  }
  box.appendChild(days);

  const sel = new Date(start);
  sel.setDate(start.getDate() + state.selDay);
  const isToday = ymd(sel) === todayStr;
  const nowMin = new Date().getHours() * 60 + new Date().getMinutes();

  const ad = allday.filter((x) => x.weekday === state.selDay);
  if (ad.length) {
    const wrap = el('div', 'allday');
    ad.forEach((x) => {
      const c = el(x.mid ? 'button' : 'span', 'chip chip-serious', x.title);
      if (x.mid) c.addEventListener('click', () => openMail(x.mid));
      wrap.appendChild(c);
    });
    box.appendChild(wrap);
  }

  const list = items.filter((x) => x.weekday === state.selDay);
  if (!list.length && !ad.length) {
    const e = el('div', 'empty');
    e.appendChild(el('div', null, tr('这天没有安排', 'Nothing on this day')));
    box.appendChild(e);
  } else if (list.length) {
    const card = el('div', 'list');
    list.forEach((x) => {
      const kind = ['lecture', 'office', 'memo', 'mail'].includes(x.kind) ? x.kind : 'other';
      const row = el(x.mid ? 'button' : 'div', `ev ev-${kind}`);
      row.style.width = '100%';
      row.style.textAlign = 'left';
      const s0 = minutes(x.start);
      const s1 = minutes(x.end);
      // 进行中 / 已结束要写出来,光靠变灰看不出是"上完了"
      let status = '';
      if (ymd(sel) < todayStr) status = 'past';
      else if (isToday && s0 !== null) {
        if (s1 !== null && s0 <= nowMin && nowMin < s1) status = 'now';
        else if ((s1 ?? s0) <= nowMin) status = 'past';
      }
      if (status === 'now') row.classList.add('is-now');
      if (status === 'past') row.classList.add('is-past');
      const time = el('div', 'ev-time');
      time.appendChild(el('div', 'ev-s', x.start || '—'));
      if (x.end) time.appendChild(el('div', 'ev-e', x.end));
      row.appendChild(time);
      row.appendChild(el('div', 'ev-bar'));
      const main = el('div', 'row-main');
      const title = x.course && !String(x.title || '').includes(x.course)
        ? `${x.course} · ${x.title}` : x.title;
      main.appendChild(el('div', 'row-title', title));
      if (status) {
        main.appendChild(el('span', status === 'now' ? 'chip chip-accent ev-st' : 'chip ev-st',
          status === 'now' ? tr('进行中', 'Now') : tr('已结束', 'Ended')));
      }
      const sub = [x.who, x.place].filter(Boolean).join(' · ');
      if (sub) main.appendChild(el('div', 'row-sub', sub));
      if (x.note) main.appendChild(el('div', 'row-meta', x.note));
      row.appendChild(main);
      if (x.mid) {
        row.appendChild(icon('chev'));
        row.addEventListener('click', () => openMail(x.mid));
      }
      card.appendChild(row);
    });
    box.appendChild(card);
  }

  if ((d.notes || []).length) {
    box.appendChild(el('div', 'sec-h', tr('备注', 'Notes')));
    const n = el('div', 'list');
    d.notes.forEach((x) => {
      const r = el('div', 'row');
      const m = el('div', 'row-main');
      m.appendChild(el('div', 'row-meta', x.course));
      m.appendChild(el('div', 'row-sub', x.text));
      r.appendChild(m);
      n.appendChild(r);
    });
    box.appendChild(n);
  }
}

/* ═══════════════════════════════ 学业:作业 DDL / 成绩 ═══════════════════════════════
   两栏共用一个标签页。DDL 是仪表盘那份待办(Canvas planner,看得比今日清单远,
   交过的也列),成绩是每门课的总评。 */
async function loadStudy() {
  return state.studySeg === 'grades' ? loadGrades() : loadDeadlines();
}

function studyBox() {
  // 每次重画都先放好上面那排分栏,内容画进下面的容器
  const page = $('pg-study');
  page.textContent = '';
  const seg = el('div', 'seg');
  [['ddl', '作业 DDL', 'Deadlines'], ['grades', '成绩', 'Grades']].forEach(([k, zh, en]) => {
    const b = el('button', k === state.studySeg ? 'is-on' : '', tr(zh, en));
    b.addEventListener('click', () => {
      if (state.studySeg === k) return;
      state.studySeg = k;
      LS.set('nh:studySeg', k);
      renderStudy();
      loadStudy();
    });
    seg.appendChild(b);
  });
  page.appendChild(seg);
  const box = el('div');
  page.appendChild(box);
  return box;
}

function renderStudy() {
  if (state.studySeg === 'grades') renderGrades(); else renderDeadlines();
}

async function loadDeadlines() {
  if (!state.deadlines) {
    const c = cacheLoad('/api/deadlines');
    if (c) { state.deadlines = c.data; renderDeadlines(); } else { loading(studyBox()); }
  }
  try {
    const res = await getCached('/api/deadlines');
    state.deadlines = res.data;
    if (state.studySeg === 'ddl') renderDeadlines();
  } catch (e) {
    if (e instanceof Unpaired) return;
    if (!state.deadlines && state.studySeg === 'ddl') studyBox().appendChild(el('p', 'err', e.message));
  }
}

function renderDeadlines() {
  const d = state.deadlines;
  const box = studyBox();
  if (!d) return;
  if (state.page === 'study') {
    $('topSub').textContent = d.fetched_at ? tr(`Canvas 更新于 ${fmtStamp(Date.parse(d.fetched_at))}`,
                                                `Canvas updated ${fmtStamp(Date.parse(d.fetched_at))}`) : '';
  }
  if (d.error) box.appendChild(el('p', 'err', d.error));
  const now = Date.now();
  const items = d.items || [];
  const due = (x) => (x.due_utc ? Date.parse(x.due_utc) : NaN);
  const open = items.filter((x) => !x.submitted && !x.dismissed);
  const overdue = open.filter((x) => due(x) < now);
  const pending = open.filter((x) => !(due(x) < now));
  const within = (x, h) => due(x) - now <= h * 36e5;
  const groups = [
    ['overdue', tr('已逾期', 'Overdue'), overdue],
    ['3d', tr('3 天内', 'Within 3 days'), pending.filter((x) => within(x, 72))],
    ['7d', tr('7 天内', 'Within 7 days'), pending.filter((x) => !within(x, 72) && within(x, 168))],
    ['later', tr('更晚', 'Later'), pending.filter((x) => !within(x, 168))],
    ['done', tr('已交', 'Submitted'), items.filter((x) => x.submitted)],
    ['dismissed', tr('已划掉', 'Crossed out'), items.filter((x) => !x.submitted && x.dismissed)],
  ];

  const pts = open.reduce((n, x) => n + (Number(x.points) || 0), 0);
  const sum = el('div', 'sum');
  [[open.length, tr('待交', 'To do'), false], [overdue.length, tr('已逾期', 'Overdue'), overdue.length > 0],
   [Math.round(pts), tr('待拿分值', 'Points open'), false]].forEach(([n, k, bad]) => {
    const c = el('div', 'sum-c' + (bad ? ' is-critical' : ''));
    c.appendChild(el('div', 'sum-n', n));
    c.appendChild(el('div', 'sum-k', k));
    sum.appendChild(c);
  });
  box.appendChild(sum);

  let shown = 0;
  groups.forEach(([g, name, rows]) => {
    if (!rows.length) return;
    shown += rows.length;
    const h = el('div', 'sec-h' + (g === 'overdue' ? ' is-critical' : ''));
    h.appendChild(el('span', null, name));
    h.appendChild(el('span', 'sec-n', rows.length));
    box.appendChild(h);
    const list = el('div', 'list');
    rows.forEach((x) => list.appendChild(ddlRow(x, g)));
    box.appendChild(list);
  });
  if (!shown && !d.error) {
    const e = el('div', 'empty');
    e.appendChild(el('div', 'empty-big', '✓'));
    e.appendChild(el('div', null, tr('近几周没有要交的作业', 'Nothing due in the coming weeks')));
    box.appendChild(e);
  }

  // 标签上的数字:已逾期 + 24 小时内到期
  const n = overdue.length + pending.filter((x) => within(x, 24)).length;
  const badge = $('badge-study');
  badge.hidden = !n;
  badge.textContent = n;
}

function ddlRow(x, group) {
  const canOpen = x.course_id && x.assignment_id;
  const row = el(canOpen || x.url ? 'button' : 'div',
    'row' + (group === 'done' || group === 'dismissed' ? ' is-dim' : ''));
  const left = x.due_utc ? Date.parse(x.due_utc) - Date.now() : Infinity;
  const dot = group === 'overdue' ? 'dot-critical' : group === 'done' ? 'dot-schedule' : 'dot-canvas';
  row.appendChild(el('span', 'dot ' + dot));
  const main = el('div', 'row-main');
  main.appendChild(el('div', 'row-title', x.title));
  const meta = el('div', 'row-meta');
  [x.course_short, x.due_utc ? fmtDue(x.due_utc) : tr('没有截止时间', 'No due date'),
   x.points ? tr(`${x.points} 分`, `${x.points} pts`) : ''].filter(Boolean)
    .forEach((t) => meta.appendChild(el('span', null, t)));
  main.appendChild(meta);
  row.appendChild(main);
  let chip = null;
  if (group === 'done') chip = el('span', 'chip chip-good', x.graded ? tr('已评分', 'Graded') : tr('已交', 'Done'));
  else if (group === 'dismissed') chip = el('span', 'chip', tr('已划掉', 'Crossed out'));
  else if (x.due_utc) {
    const cls = left < 24 * 36e5 ? 'chip-critical' : left < 72 * 36e5 ? 'chip-serious' : 'chip-accent';
    chip = el('span', 'chip ' + cls, fmtLeft(x.due_utc));
  }
  if (chip) {
    const side = el('div', 'row-side');
    side.appendChild(chip);
    row.appendChild(side);
  }
  if (canOpen) {
    row.addEventListener('click', () => openAssignment(x.course_id, x.assignment_id,
      { course: x.course_short, due: x.due_utc }));
  } else if (x.url) {
    row.addEventListener('click', () => window.open(x.url, '_blank', 'noopener'));
  }
  return row;
}

async function loadGrades() {
  if (!state.grades) {
    const c = cacheLoad('/api/grades');
    if (c) { state.grades = c.data; renderGrades(); } else { loading(studyBox()); }
  }
  try {
    const res = await getCached('/api/grades');
    state.grades = res.data;
    if (state.studySeg === 'grades') renderGrades();
  } catch (e) {
    if (e instanceof Unpaired) return;
    if (!state.grades && state.studySeg === 'grades') studyBox().appendChild(el('p', 'err', e.message));
  }
}

function pct(v) {
  return v === null || v === undefined ? '—' : `${Number(v).toFixed(1)}%`;
}

function renderGrades() {
  const d = state.grades;
  const box = studyBox();
  if (!d) return;
  if (state.page === 'study') {
    $('topSub').textContent = d.fetched_at ? tr(`更新于 ${fmtStamp(Date.parse(d.fetched_at))}`,
                                                `Updated ${fmtStamp(Date.parse(d.fetched_at))}`) : '';
  }
  if (d.error) box.appendChild(el('p', 'err', d.error));
  const courses = d.courses || [];
  if (!courses.length) {
    if (!d.error) box.appendChild(el('div', 'empty', tr('这学期还没有课', 'No courses this term')));
    return;
  }
  const list = el('div', 'list');
  courses.forEach((c) => {
    const b = el('button', 'course');
    const main = el('div', 'course-main');
    main.appendChild(el('div', 'course-code', c.short));
    main.appendChild(el('div', 'course-name', c.name));
    if (c.score !== null && c.score !== undefined) {
      const bar = el('div', 'score-bar');
      const fill = el('i');
      fill.style.width = `${Math.max(0, Math.min(100, c.score))}%`;
      bar.appendChild(fill);
      main.appendChild(bar);
    }
    b.appendChild(main);
    const sc = el('div', 'course-score');
    sc.appendChild(el('div', 'course-pct', pct(c.score)));
    if (c.letter) sc.appendChild(el('div', 'course-letter', c.letter));
    b.appendChild(sc);
    b.appendChild(icon('chev'));
    b.addEventListener('click', () => openCourse(c));
    list.appendChild(b);
  });
  box.appendChild(list);
  box.appendChild(el('p', 'note', tr('总评是 Canvas 按已评分的部分算的,还没出分的不计入。',
                                     'Totals are what Canvas computes from graded work so far.')));
}

function openCourse(c) {
  pushSheet(c.short, async (body) => {
    const wait = loading(body);
    const res = await getCached('/api/grades/' + c.id);
    wait.remove();
    const d = res.data;
    body.appendChild(el('div', 'd-title', d.name || c.name));
    const sc = d.score || {};
    const meta = el('div', 'd-meta');
    meta.appendChild(el('span', null, tr(`当前总评 ${pct(sc.current)}`, `Current ${pct(sc.current)}`)));
    if (sc.letter) meta.appendChild(el('span', null, sc.letter));
    body.appendChild(meta);

    const as = (d.assignments || []).slice().sort((a, b) =>
      String(b.due_utc || '').localeCompare(String(a.due_utc || '')));
    if (!as.length) {
      body.appendChild(el('div', 'empty', tr('没有作业', 'No assignments')));
      return;
    }
    body.appendChild(el('div', 'sec-h', tr('作业', 'Assignments')));
    const list = el('div', 'list');
    as.forEach((a) => {
      const r = el('button', 'row');
      const main = el('div', 'row-main');
      main.appendChild(el('div', 'row-title', a.name));
      const meta2 = el('div', 'row-meta');
      if (a.due_utc) meta2.appendChild(el('span', null, fmtDue(a.due_utc)));
      if (a.missing) meta2.appendChild(el('span', 'chip chip-critical', tr('缺交', 'Missing')));
      else if (a.late) meta2.appendChild(el('span', 'chip chip-serious', tr('迟交', 'Late')));
      else if (!a.submitted && a.score === null && a.due_utc && new Date(a.due_utc) > new Date()) {
        meta2.appendChild(el('span', 'chip chip-accent', tr('未提交', 'Not submitted')));
      }
      main.appendChild(meta2);
      r.appendChild(main);
      const side = el('div', 'row-side');
      if (a.score !== null && a.score !== undefined) {
        side.appendChild(el('span', 'pts', a.score));
        side.appendChild(document.createTextNode(` / ${a.points ?? '—'}`));
      } else {
        side.textContent = a.points ? tr(`${a.points} 分`, `${a.points} pts`) : '';
      }
      r.appendChild(side);
      r.addEventListener('click', () => openAssignment(c.id, a.id, { course: c.short, due: a.due_utc }));
      list.appendChild(r);
    });
    body.appendChild(list);
  });
}

/* ═══════════════════════════════ 邮件 ═══════════════════════════════ */
/* 邮件列表:搜索 + 筛选。参数和桌面同一套(见 phone.py 的 /api/mail)。
   搜索框只建一次 —— 列表每次重画,输入框要是跟着重建,打字打到一半键盘就收了。 */
const SORTS = [['date_desc', '最新在前', 'Newest'], ['date_asc', '最早在前', 'Oldest'],
               ['level', '按重要程度', 'Importance']];
const LEVEL_OPTS = [[0, '全部', 'All'], [2, '留意以上', 'Notable+'], [3, '只看要紧', 'Important']];
let mailSeq = 0;
let mailTimer = 0;

function mailFiltered() {
  const m = state.mail;
  return !!(m.q || m.box === 'trash' || m.tag || m.level || m.account || m.person || m.sort);
}

function mailUrl(page) {
  const m = state.mail;
  const q = new URLSearchParams({ page: String(page) });
  if (m.filter === 'unread') q.set('unread', '1');
  if (m.filter === 'star') q.set('star', '1');
  if (m.q) q.set('q', m.q);
  if (m.box === 'trash') q.set('box', 'trash');
  if (m.tag) q.set('tag', m.tag);
  if (m.level) q.set('level', String(m.level));
  if (m.account) q.set('account', m.account);
  if (m.person) q.set('person', m.person);
  if (m.sort) q.set('sort', m.sort);
  return '/api/mail?' + q.toString();
}

async function loadMail(more) {
  const m = state.mail;
  mailHead();
  const plainView = !mailFiltered() && m.filter === 'all';
  if (!more) {
    m.page = 1;
    if (!m.rows.length && plainView) {
      const c = cacheLoad('/api/mail');
      if (c) { Object.assign(m, { rows: c.data.messages, pages: c.data.pages, total: c.data.total }); renderMail(); }
    }
    if (!m.rows.length) { const b = $('mailBody'); b.textContent = ''; loading(b); }
  }
  const page = more ? m.page + 1 : 1;
  const seq = ++mailSeq;
  try {
    const res = await getCached(mailUrl(page), page === 1 && plainView ? '/api/mail' : null);
    if (seq !== mailSeq) return;                 // 期间又改了搜索词 / 筛选,这份作废
    const d = res.data;
    m.page = page;
    m.rows = more ? m.rows.concat(d.messages) : d.messages;
    m.pages = d.pages;
    m.total = d.total;
    m.watching = d.watching || 0;
    m.unread = d.unread;
    if (d.accounts) m.meta = { accounts: d.accounts, tags: d.tags || [], groups: d.groups || [], boxes: d.boxes || {} };
    renderMail();
    redrawSheet('mailfilter');
  } catch (e) {
    if (e instanceof Unpaired || seq !== mailSeq) return;
    if (more) { toast(e.message); renderMail(); return; }
    if (!m.rows.length) { const b = $('mailBody'); b.textContent = ''; b.appendChild(el('p', 'err', e.message)); }
  }
}

/* 页头:搜索框 + 筛选按钮 + 三个分栏 + 已生效的筛选。只建一次,之后只更新状态 */
function mailHead() {
  const page = $('pg-mail');
  if ($('mailSearch')) return;
  page.textContent = '';
  const row = el('div', 'search');
  const sb = el('div', 'search-box');
  sb.innerHTML = '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/></svg>';
  const input = el('input', 'search-in');
  input.id = 'mailSearch';
  input.type = 'search';
  input.enterKeyHint = 'search';
  input.placeholder = tr('搜索发件人、主题、摘要、标签', 'Search sender, subject, summary, tags');
  input.value = state.mail.q || '';
  const x = el('button', 'search-x', '×');
  x.id = 'mailSearchX';
  x.type = 'button';
  x.setAttribute('aria-label', tr('清空', 'Clear'));
  x.hidden = !input.value;
  input.addEventListener('input', () => {
    x.hidden = !input.value;
    clearTimeout(mailTimer);
    mailTimer = setTimeout(() => {
      const v = input.value.trim();
      if (v === state.mail.q) return;
      state.mail.q = v;
      state.mail.rows = [];
      loadMail(false);
    }, 350);
  });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') input.blur(); });
  x.addEventListener('click', () => {
    input.value = '';
    x.hidden = true;
    if (!state.mail.q) return;
    state.mail.q = '';
    state.mail.rows = [];
    loadMail(false);
  });
  sb.append(input, x);
  const fb = el('button', 'filter-btn');
  fb.id = 'mailFilterBtn';
  fb.type = 'button';
  fb.innerHTML = '<svg viewBox="0 0 24 24"><path d="M4 6h16M7 12h10M10 18h4"/></svg>';
  fb.appendChild(el('span', null, tr('筛选', 'Filter')));
  fb.addEventListener('click', openMailFilter);
  row.append(sb, fb);
  page.appendChild(row);

  const seg = el('div', 'seg');
  seg.id = 'mailSeg';
  page.appendChild(seg);
  const chips = el('div', 'chips');
  chips.id = 'mailChips';
  page.appendChild(chips);
  const note = el('div', 'result-note');
  note.id = 'mailNote';
  page.appendChild(note);
  const body = el('div');
  body.id = 'mailBody';
  page.appendChild(body);
}

function setMail(patch) {
  Object.assign(state.mail, patch);
  state.mail.rows = [];
  loadMail(false);
}

function renderMail() {
  const m = state.mail;
  mailHead();
  if (state.page === 'mail') {
    const bits = [];
    if (m.unread !== undefined && m.unread !== null) bits.push(tr(`${m.unread} 封未读`, `${m.unread} unread`));
    if (m.watching) bits.push(tr(`盯着 ${m.watching} 封`, `watching ${m.watching}`));
    $('topSub').textContent = bits.join(' · ');
  }
  const badge = $('badge-mail');
  badge.hidden = !m.watching;
  badge.textContent = m.watching || '';

  const seg = $('mailSeg');
  seg.textContent = '';
  [['all', '全部', 'All'], ['unread', '未读', 'Unread'], ['star', '盯着的', 'Watching']].forEach(([k, zh, en]) => {
    const b = el('button', k === m.filter ? 'is-on' : '', tr(zh, en));
    b.addEventListener('click', () => { if (m.filter !== k) setMail({ filter: k }); });
    seg.appendChild(b);
  });

  // 已生效的筛选,一个一个能点掉
  const chips = $('mailChips');
  chips.textContent = '';
  const chip = (text, clear) => {
    const c = el('span', 'chip chip-accent', text);
    const x = el('button', null, '×');
    x.setAttribute('aria-label', tr('去掉', 'Remove'));
    x.addEventListener('click', clear);
    c.appendChild(x);
    chips.appendChild(c);
  };
  if (m.box === 'trash') chip(tr('垃圾箱', 'Trash'), () => setMail({ box: 'in' }));
  if (m.level) chip(tr(...LEVEL_OPTS.find((o) => o[0] === m.level).slice(1)), () => setMail({ level: 0 }));
  if (m.tag) chip('#' + m.tag, () => setMail({ tag: '' }));
  if (m.person) chip(m.person, () => setMail({ person: '' }));
  if (m.account) {
    const a = ((m.meta || {}).accounts || []).find((x) => x.id === m.account);
    chip(a ? a.label : m.account, () => setMail({ account: '' }));
  }
  if (m.sort) chip(tr(...SORTS.find((o) => o[0] === m.sort).slice(1)), () => setMail({ sort: '' }));
  chips.hidden = !chips.firstChild;
  const nf = (m.box === 'trash') + !!m.level + !!m.tag + !!m.person + !!m.account + !!m.sort;
  $('mailFilterBtn').classList.toggle('is-on', nf > 0);

  $('mailNote').textContent = mailFiltered() ? tr(`${m.total} 封`, `${m.total} messages`) : '';
  $('mailNote').hidden = !mailFiltered();

  const box = $('mailBody');
  box.textContent = '';
  if (!m.rows.length) {
    box.appendChild(el('div', 'empty', m.q ? tr('没有匹配的邮件', 'No mail matches')
      : m.filter === 'star' ? tr('没有盯着的邮件', 'Nothing is being watched') : tr('没有邮件', 'No mail')));
    return;
  }
  const list = el('div', 'list');
  m.rows.forEach((row) => list.appendChild(mailRow(row)));
  box.appendChild(list);
  if (m.page < m.pages) {
    const more = el('button', 'more', tr(`再加载 ${Math.min(30, m.total - m.rows.length)} 封`, 'Load more'));
    more.addEventListener('click', () => { more.disabled = true; loadMail(true); });
    box.appendChild(more);
  }
}

/* 筛选面板。点一下立刻生效(列表在后面跟着刷新),返回就是"完成" */
function openMailFilter() {
  pushSheet(tr('筛选邮件', 'Filter mail'), (body) => {
    const m = state.mail;
    const meta = m.meta || {};
    const seg = (pairs, cur, pick) => {
      const s = el('div', 'seg');
      pairs.forEach(([v, label]) => {
        const b = el('button', v === cur ? 'is-on' : '', label);
        b.addEventListener('click', () => { if (v !== cur) { pick(v); drawSheet(); } });
        s.appendChild(b);
      });
      return s;
    };
    const pickList = (values, cur, pick, label) => {
      const w = el('div', 'pick');
      values.forEach((v) => {
        const b = el('button', v === cur ? 'is-on' : '', label ? label(v) : v);
        b.addEventListener('click', () => { pick(v === cur ? '' : v); drawSheet(); });
        w.appendChild(b);
      });
      return w;
    };
    const boxes = meta.boxes || {};
    body.appendChild(el('div', 'sec-h', tr('邮箱', 'Folder')));
    body.appendChild(seg([
      ['in', tr('收件箱', 'Inbox') + (boxes.inbox !== undefined ? ` ${boxes.inbox}` : '')],
      ['trash', tr('垃圾箱', 'Trash') + (boxes.trash !== undefined ? ` ${boxes.trash}` : '')],
    ], m.box || 'in', (v) => setMail({ box: v })));
    body.appendChild(el('div', 'sec-h', tr('排序', 'Sort')));
    body.appendChild(seg(SORTS.map(([v, zh, en]) => [v, tr(zh, en)]), m.sort || 'date_desc',
      (v) => setMail({ sort: v === 'date_desc' ? '' : v })));
    body.appendChild(el('div', 'sec-h', tr('重要程度', 'Importance')));
    body.appendChild(seg(LEVEL_OPTS.map(([v, zh, en]) => [v, tr(zh, en)]), m.level || 0,
      (v) => setMail({ level: v })));
    if ((meta.tags || []).length) {
      body.appendChild(el('div', 'sec-h', tr('标签', 'Tag')));
      body.appendChild(pickList(meta.tags, m.tag, (v) => setMail({ tag: v })));
    }
    if ((meta.groups || []).length) {
      body.appendChild(el('div', 'sec-h', tr('发件人分组', 'Sender group')));
      body.appendChild(pickList(meta.groups, m.person, (v) => setMail({ person: v })));
    }
    if ((meta.accounts || []).length > 1) {
      body.appendChild(el('div', 'sec-h', tr('账号', 'Account')));
      const labels = {};
      meta.accounts.forEach((a) => { labels[a.id] = a.label; });
      body.appendChild(pickList(meta.accounts.map((a) => a.id), m.account, (v) => setMail({ account: v }),
        (v) => labels[v] || v));
    }
    const row = el('div', 'btn-row');
    const reset = el('button', 'btn', tr('全部清除', 'Clear all'));
    reset.addEventListener('click', () => {
      setMail({ box: 'in', sort: '', level: 0, tag: '', person: '', account: '' });
      drawSheet();
    });
    const done = el('button', 'btn btn-primary', tr(`看结果 · ${m.total} 封`, `Show ${m.total}`));
    done.addEventListener('click', () => history.back());
    row.append(reset, done);
    body.appendChild(row);
  }, 'mailfilter');
}

function mailRow(x) {
  const r = x.rank || {};
  const row = el('button', 'row m-row ' + (x.unread ? 'm-unread' : 'm-read'));
  const lv = Math.max(0, Math.min(3, Number(r.level) || 0));
  row.appendChild(el('span', `lv lv-${lv}`, r.icon || '·'));
  const main = el('div', 'row-main');
  const top = el('div', 'm-from row-meta');
  top.appendChild(el('b', null, senderName(x.from)));
  if (x.person) top.appendChild(el('span', 'chip chip-accent', x.person));
  main.appendChild(top);
  main.appendChild(el('div', 'row-title', (x.star && !x.done ? '★ ' : '') + (x.subject || tr('(无主题)', '(no subject)'))));
  if (r.summary) main.appendChild(el('div', 'row-sub', r.summary));
  const tags = (r.tags || []).slice(0, 3);
  if (tags.length || x.files) {
    const meta = el('div', 'row-meta');
    tags.forEach((t) => meta.appendChild(el('span', 'chip', t)));
    if (x.files) meta.appendChild(el('span', null, tr(`📎 ${x.files}`, `📎 ${x.files}`)));
    main.appendChild(meta);
  }
  row.appendChild(main);
  row.appendChild(el('span', 'row-side', shortDate(x.ts, x.date_local)));
  row.addEventListener('click', () => openMail(x.id, x));
  return row;
}

function shortDate(ts, fallback) {
  const d = new Date(ts);
  if (isNaN(d)) return String(fallback || '').slice(5, 11);
  return ymd(d) === ymd(new Date()) ? hm(d) : `${d.getMonth() + 1}/${d.getDate()}`;
}

function openMail(id, known) {
  pushSheet(tr('邮件', 'Mail'), async (body) => {
    let x = known;
    if (!x) {
      const wait = loading(body);
      try {
        x = (await api('/api/mail/one?id=' + encodeURIComponent(id))).message;
      } catch (e) {
        wait.remove();
        if (e.status === 404) {
          body.appendChild(el('p', 'err', tr('这封信已经不在电脑上的本地索引里了', 'This message is no longer in the local index')));
          return;
        }
        throw e;
      }
      wait.remove();
    }
    const r = x.rank || {};
    body.appendChild(el('div', 'd-title', x.subject || tr('(无主题)', '(no subject)')));
    const meta = el('div', 'd-meta');
    meta.appendChild(el('span', null, senderName(x.from)));
    meta.appendChild(el('span', null, x.date_local || ''));
    if (x.account) meta.appendChild(el('span', null, x.account));
    body.appendChild(meta);

    if (r.summary || r.why || (r.tags || []).length) {
      const ai = el('div', 'd-box');
      const k = el('div', 'd-k');
      k.textContent = [r.label, ...(r.tags || [])].filter(Boolean).join(' · ');
      ai.appendChild(k);
      if (r.summary) ai.appendChild(el('div', 'd-text', r.summary));
      if (r.why) ai.appendChild(el('div', 'row-meta', r.why));
      body.appendChild(ai);
    }

    const actions = el('div', 'btn-row');
    const ask = el('button', 'btn btn-primary', tr('问 Claude', 'Ask Claude'));
    ask.addEventListener('click', () => askAbout({
      kind: 'mail', title: x.subject, course: x.account, from: x.from,
      date: x.date_local, excerpt: r.summary || '', url: x.web_url || '',
    }));
    actions.appendChild(ask);
    if (x.web_url) {
      const a = el('a', 'btn', tr('网页版打开', 'Open in webmail'));
      a.href = x.web_url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      actions.appendChild(a);
    }
    body.appendChild(actions);

    const box = el('div', 'd-box');
    box.appendChild(el('div', 'd-k', tr('正文', 'Message')));
    const t = el('div', 'd-text', tr('加载中…', 'Loading…'));
    box.appendChild(t);
    body.appendChild(box);
    try {
      const b = await api('/api/mail/body?id=' + encodeURIComponent(x.id), { timeout: 30000 });
      t.textContent = '';
      // HTML 邮件转出来的纯文本常有成片的空行,手机上一屏就没了
      const text = String(b.text || '').split('\n')
        .map((l) => (/^[\s\u00a0\u034f\u200b-\u200f\u2060\ufeff]*$/.test(l) ? '' : l.replace(/\s+$/, '')))
        .join('\n').replace(/\n{3,}/g, '\n\n').trim();
      linkify(text || tr('(没有正文)', '(empty)'), t);
      if ((b.files || []).length) {
        const f = el('div', 'd-files');
        f.style.marginTop = '12px';
        f.textContent = tr('附件(在电脑上):', 'Attachments (on your computer): ')
          + b.files.map((z) => z.name).join('、');
        box.appendChild(f);
      }
    } catch (e) {
      if (e instanceof Unpaired) return;
      t.textContent = e.message;
    }
  });
}

/* ═══════════════════════════════ 对话 ═══════════════════════════════ */
const chat = { loaded: false, messages: [], busy: false, live: null, ctx: [], error: '', title: '' };
let liveNode = null;
let liveRaf = 0;

async function loadChat() {
  try {
    const d = await api('/api/chat');
    cacheSave('/api/chat', d);
    applyChat(d, false);
  } catch (e) {
    if (e instanceof Unpaired) return;
    const c = cacheLoad('/api/chat');
    if (c && !chat.loaded) applyChat(c.data, true);
    if (e.network) setOffline(c ? c.at : 0, e.message);
  }
}

function applyChat(d, stale) {
  chat.loaded = true;
  chat.messages = d.messages || [];
  chat.title = d.title || '';
  chat.busy = !!d.busy && !stale;
  chat.live = chat.busy ? { text: d.partial || '', status: '' } : null;
  renderChat();
}

function renderChat() {
  const log = $('chatLog');
  log.textContent = '';
  liveNode = null;
  if (state.page === 'chat') {
    $('topSub').textContent = chat.messages.length ? chat.title : tr('电脑上的 Claude,带着你的 Canvas 和邮件', 'Claude on your computer, with your Canvas and mail');
  }
  if (!chat.messages.length && !chat.busy) {
    const e = el('div', 'chat-empty');
    e.appendChild(el('h3', null, tr('想问点什么?', 'What do you want to know?')));
    e.appendChild(el('div', null, tr('回答在电脑上跑,用的是电脑上那个 Claude 账号。', 'Answers run on your computer, on its Claude account.')));
    const sugs = el('div', 'sugs');
    [
      ['这周我还有哪些要交的?', 'What is still due this week?'],
      ['昨天有什么需要我回复的邮件?', 'Any mail from yesterday I need to answer?'],
      ['帮我排一下今天的时间', 'Help me plan today'],
    ].forEach(([zh, en]) => {
      const b = el('button', 'sug', tr(zh, en));
      b.addEventListener('click', () => sendChat(tr(zh, en)));
      sugs.appendChild(b);
    });
    e.appendChild(sugs);
    log.appendChild(e);
  }
  chat.messages.forEach((m) => log.appendChild(msgNode(m)));
  if (chat.live) {
    liveNode = el('div', 'msg msg-ai');
    log.appendChild(liveNode);
    drawLive(true);
  }
  if (chat.error) log.appendChild(el('div', 'msg-err', chat.error));
  updateSend();
  scrollChat();
}

function msgNode(m) {
  if (m.role === 'user') {
    const n = el('div', 'msg msg-me');
    if ((m.ctx || []).length) {
      n.appendChild(el('div', 'msg-ctx', '↳ ' + m.ctx.map((c) => [c.course, c.title].filter(Boolean).join(' · ')).join(';')));
    }
    n.appendChild(document.createTextNode(m.text));
    return n;
  }
  const n = el('div', 'msg msg-ai');
  const b = el('div', 'md');
  renderMd(m.text, b);
  n.appendChild(b);
  return n;
}

function drawLive(now) {
  if (!liveNode || !chat.live) return;
  const paint = () => {
    liveRaf = 0;
    if (!liveNode || !chat.live) return;
    liveNode.textContent = '';
    if (chat.live.text) {
      const b = el('div', 'md');
      renderMd(chat.live.text, b);
      liveNode.appendChild(b);
    }
    const st = el('div', 'msg-status');
    const dots = el('span', 'typing');
    dots.append(el('i'), el('i'), el('i'));
    st.appendChild(dots);
    if (chat.live.status) st.appendChild(el('span', null, chat.live.status));
    liveNode.appendChild(st);
    scrollChat(true);
  };
  if (now) { paint(); return; }
  if (!liveRaf) liveRaf = requestAnimationFrame(paint);
}

function scrollChat(onlyIfNear) {
  if (state.page !== 'chat') return;
  const gap = document.documentElement.scrollHeight - window.innerHeight - window.scrollY;
  if (onlyIfNear && gap > 220) return;
  window.scrollTo(0, document.documentElement.scrollHeight);
}

function onChatEvent(ev) {
  switch (ev.kind) {
    case 'start':
      chat.busy = true;
      if (!chat.live) { chat.live = { text: '', status: '' }; renderChat(); } else { chat.live.status = ''; drawLive(); }
      break;
    case 'text':
      chat.busy = true;
      if (!chat.live) { chat.live = { text: '', status: '' }; renderChat(); }
      chat.live.text = ev.at === chat.live.text.length
        ? chat.live.text + ev.text
        : chat.live.text.slice(0, ev.at) + ev.text;
      chat.live.status = '';
      drawLive();
      break;
    case 'tool':
      if (chat.live) { chat.live.status = ev.text || ''; drawLive(); }
      break;
    case 'thinking':
      if (chat.live) { chat.live.status = tr('思考中…', 'Thinking…'); drawLive(); }
      break;
    case 'error':
      chat.error = ev.text || tr('出错了', 'Something went wrong');
      if (state.page === 'chat') renderChat();
      break;
    case 'done':
      chat.busy = false;
      chat.live = null;
      loadChat();
      break;
    default:
      break;
  }
  updateSend();
}

let stream = null;
function streamWanted() { return !!TOKEN && !document.hidden && !$('appView').hidden; }

async function openStream() {
  if (stream || !streamWanted()) return;
  const ctl = new AbortController();
  stream = ctl;
  try {
    const r = await fetch('/api/chat/stream', {
      headers: { 'X-NEU-Device': TOKEN }, signal: ctl.signal, cache: 'no-store',
    });
    if (r.status === 401) { unpair(true); return; }
    if (!r.ok || !r.body) throw new Error('stream ' + r.status);
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    let first = true;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        if (first) {
          // 连上(或重连)之后对一次账:断开那段时间里的回答已经落盘了
          first = false;
          if (chat.loaded) loadChat();
        }
        chunk.split('\n').forEach((line) => {
          if (!line.startsWith('data: ')) return;
          try { onChatEvent(JSON.parse(line.slice(6))); } catch (e) { /* 半条 */ }
        });
      }
    }
  } catch (e) {
    /* 断了:下面重连 */
  } finally {
    if (stream === ctl) stream = null;
    if (!ctl.signal.aborted && streamWanted()) setTimeout(openStream, 3000);
  }
}
function closeStream() {
  const s = stream;
  stream = null;
  if (s) s.abort();
}

function updateSend() {
  const b = $('chatSend');
  b.classList.toggle('is-stop', chat.busy);
  b.innerHTML = chat.busy ? ICON.stop : ICON.up;
  b.setAttribute('aria-label', chat.busy ? tr('停止', 'Stop') : tr('发送', 'Send'));
  b.disabled = !chat.busy && !$('chatInput').value.trim();
}

async function sendChat(text) {
  text = String(text || '').trim();
  if (!text || chat.busy) return;
  const ctx = chat.ctx.slice();
  chat.error = '';
  chat.messages.push({ role: 'user', text, ctx: ctx.map((c) => ({ kind: c.kind, title: c.title, course: c.course })) });
  chat.busy = true;
  chat.live = { text: '', status: tr('发送中…', 'Sending…') };
  $('chatInput').value = '';
  autosize();
  renderChat();
  openStream();
  try {
    // 带上手机这边的语言:手机可以和电脑选的不一样,回答跟手机走
    const r = await api('/api/chat', { method: 'POST', body: { message: text, context: ctx, lang: LANG } });
    if (!r.ok) throw new Error(r.message || tr('没发出去', 'Not sent'));
    chat.ctx = [];
    renderCtx();
  } catch (e) {
    if (e instanceof Unpaired) return;
    chat.messages.pop();
    chat.busy = false;
    chat.live = null;
    chat.error = e.message;
    $('chatInput').value = text;
    autosize();
    renderChat();
  }
}

function renderCtx() {
  const box = $('chatCtx');
  box.textContent = '';
  box.hidden = !chat.ctx.length;
  chat.ctx.forEach((c, i) => {
    const chip = el('span', 'chip chip-accent', '↳ ' + [c.course, c.title].filter(Boolean).join(' · '));
    const x = el('button', null, '×');
    x.setAttribute('aria-label', tr('去掉', 'Remove'));
    x.addEventListener('click', () => { chat.ctx.splice(i, 1); renderCtx(); });
    chip.appendChild(x);
    box.appendChild(chip);
  });
}

function askAbout(item) {
  chat.ctx = [item];
  closeSheets();
  setPage('chat');
  renderCtx();
  setTimeout(() => $('chatInput').focus(), 250);
}

function autosize() {
  const t = $('chatInput');
  t.style.height = 'auto';
  t.style.height = Math.min(140, t.scrollHeight) + 'px';
  updateSend();
}

async function newChat() {
  if (chat.busy && !confirm(tr('正在回答,要停下来开新对话吗?', 'A reply is running. Stop it and start over?'))) return;
  try {
    applyChat(await api('/api/chat/new', { method: 'POST', body: {} }), false);
    chat.error = '';
  } catch (e) {
    if (!(e instanceof Unpaired)) toast(e.message);
  }
}

function openHistory() {
  pushSheet(tr('历史对话', 'Past chats'), async (body) => {
    const wait = loading(body);
    const d = await api('/api/chats');
    wait.remove();
    const rows = (d.chats || []).filter((c) => c.turns > 0);
    if (!rows.length) {
      body.appendChild(el('div', 'empty', tr('还没有聊过', 'No chats yet')));
      return;
    }
    const list = el('div', 'list');
    rows.forEach((c) => {
      const r = el('button', 'row');
      const main = el('div', 'row-main');
      main.appendChild(el('div', 'row-title', c.title));
      main.appendChild(el('div', 'row-meta', `${c.updated.slice(5, 16)} · ${tr(`${c.turns} 轮`, `${c.turns} turns`)}`));
      r.appendChild(main);
      if (c.id === d.active) r.appendChild(el('span', 'chip chip-accent', tr('当前', 'Current')));
      r.addEventListener('click', async () => {
        try {
          applyChat(await api('/api/chats/open', { method: 'POST', body: { id: c.id } }), false);
          closeSheets();
        } catch (e) {
          if (!(e instanceof Unpaired)) toast(e.message);
        }
      });
      list.appendChild(r);
    });
    body.appendChild(list);
  });
}

/* ═══════════════════════════════ 页面切换 / 顶栏 ═══════════════════════════════ */
const PAGES = {
  today: { title: ['今日', 'Today'], load: loadToday },
  schedule: { title: ['日程', 'Schedule'], load: loadSchedule },
  study: { title: ['学业', 'Study'], load: loadStudy },
  mail: { title: ['邮件', 'Mail'], load: () => loadMail(false) },
  chat: { title: ['对话', 'Chat'], load: loadChat },
};

function topButton(name, label, fn) {
  const b = el('button', 'icon-btn');
  b.innerHTML = ICON[name];
  b.setAttribute('aria-label', label);
  b.addEventListener('click', () => fn(b));
  return b;
}

function renderTopActions() {
  const box = $('topActions');
  box.textContent = '';
  if (state.page === 'chat') {
    box.appendChild(topButton('history', tr('历史对话', 'Past chats'), openHistory));
    box.appendChild(topButton('plus', tr('新对话', 'New chat'), newChat));
  } else {
    box.appendChild(topButton('refresh', tr('刷新', 'Refresh'), (b) => refreshAll(b)));
  }
  box.appendChild(topButton('gear', tr('设置', 'Settings'), openSettings));
}

/* ═══════════════════════════════ 设置 ═══════════════════════════════ */
const THEME_INFO = {
  desktop: { zh: '跟随电脑', en: 'Computer', sw: null },
  system: { zh: '跟随系统', en: 'System', sw: ['#f2f4f8', '#0d1118'] },
  light: { zh: '浅色', en: 'Light', sw: ['#f2f4f8', '#ffffff', '#2a78d6'] },
  dark: { zh: '深色', en: 'Dark', sw: ['#0d1118', '#171c26', '#5b9cf0'] },
  neu: { zh: 'NEU', en: 'NEU', sw: ['#0a0a0c', '#18181c', '#ef2d47'] },
  beach: { zh: '海边', en: 'Beach', sw: ['#f7efdd', '#fffdf8', '#0d7f8c'] },
  pixel: { zh: '像素', en: 'Pixel', sw: ['#cfc9b0', '#fffdf2', '#c0392b'] },
};
const SRV_THEME_NAME = {
  auto: ['跟随系统', 'system'], light: ['浅色', 'light'], dark: ['深色', 'dark'],
  neu: ['NEU', 'NEU'], beach: ['海边', 'beach'], pixel: ['像素', 'pixel'],
};
let meInfo = null;

function swatch(colors) {
  const s = el('span', 'opt-sw');
  colors.forEach((c) => {
    const i = el('i');
    i.style.background = c;
    s.appendChild(i);
  });
  return s;
}

function openSettings() {
  pushSheet(tr('设置', 'Settings'), (body) => {
    // ── 语言
    body.appendChild(el('div', 'sec-h', tr('语言', 'Language')));
    const seg = el('div', 'seg');
    [['zh', '中文'], ['en', 'English']].forEach(([k, label]) => {
      const b = el('button', k === LANG ? 'is-on' : '', label);
      b.addEventListener('click', () => setLang(k));
      seg.appendChild(b);
    });
    body.appendChild(seg);
    body.appendChild(el('p', 'set-note', tr(
      '和电脑共用一个语言设置:这里改了,电脑上也跟着改。之后生成的简报、邮件摘要、日程标题都用新语言;已经生成的那些不会变,简报可以点进去重新生成。',
      'Shared with your computer: changing it here changes it there too. Briefs, mail summaries and schedule titles written from now on use the new language; existing ones stay as they are, though a brief can be regenerated from its page.')));

    // ── 外观
    body.appendChild(el('div', 'sec-h', tr('外观', 'Appearance')));
    const grid = el('div', 'opts');
    THEMES.forEach((k) => {
      const info = THEME_INFO[k];
      const b = el('button', 'opt' + (k === THEME_PREF ? ' is-on' : ''));
      let colors = info.sw;
      if (k === 'desktop') {
        const t = SRV_THEME === 'auto' ? 'system' : SRV_THEME;
        colors = (THEME_INFO[t] || THEME_INFO.system).sw;
      }
      b.appendChild(swatch(colors));
      b.appendChild(el('span', null, tr(info.zh, info.en)));
      if (k === 'desktop') {
        const n = SRV_THEME_NAME[SRV_THEME] || SRV_THEME_NAME.auto;
        b.appendChild(el('span', 'opt-sub', tr(`现在是${n[0]}`, `now ${n[1]}`)));
      }
      b.addEventListener('click', () => {
        THEME_PREF = k;
        if (k === 'desktop') LS.del('nh:themePref'); else LS.set('nh:themePref', k);
        applyTheme();
        drawSheet();
      });
      grid.appendChild(b);
    });
    body.appendChild(grid);

    // ── 这台手机
    body.appendChild(el('div', 'sec-h', tr('这台设备', 'This device')));
    const card = el('div', 'd-box');
    const kv = el('dl', 'kv');
    const add = (k, v) => { if (!v) return; kv.appendChild(el('dt', null, k)); kv.appendChild(el('dd', null, v)); };
    const dev = (meInfo && meInfo.device) || {};
    add(tr('名称', 'Name'), dev.name);
    add(tr('配对于', 'Paired'), String(dev.created || '').slice(0, 10));
    add(tr('电脑上的版本', 'Computer version'), meInfo && meInfo.version ? 'v' + meInfo.version : '');
    add(tr('连接', 'Connection'), $('offline').hidden ? tr('已连上电脑', 'Connected') : tr('连不上电脑', 'Offline'));
    card.appendChild(kv);
    body.appendChild(card);

    const row = el('div', 'btn-row');
    const clear = el('button', 'btn', tr('清除本机缓存', 'Clear cached data'));
    clear.addEventListener('click', () => {
      try {
        Object.keys(localStorage).filter((k) => k.startsWith(CACHE)).forEach((k) => LS.del(k));
      } catch (e) { /* 存储不可用 */ }
      toast(tr('已清除。离线时就看不到旧数据了', 'Cleared. Nothing will show while offline until the next load'));
    });
    const out = el('button', 'btn btn-danger', tr('退出配对', 'Unpair'));
    out.addEventListener('click', async () => {
      if (!confirm(tr('退出后这台手机要重新输配对码才能用。确定?', 'This phone will need a new pairing code. Continue?'))) return;
      try { await api('/api/me/unpair', { method: 'POST', body: {} }); } catch (e) { /* 离线也照样在本机忘掉 */ }
      closeSheets();
      unpair(false);
      pairError(tr('已退出配对', 'Unpaired'));
    });
    row.append(clear, out);
    body.appendChild(row);
    body.appendChild(el('p', 'set-note', tr(
      '要从电脑那边管理所有设备,在电脑上打开 设置 → 手机。',
      'To manage all devices, open Settings → Phone on the computer.')));
  });
}

function setPage(p) {
  if (!PAGES[p]) p = 'today';
  const changed = state.page !== p;
  state.page = p;
  LS.set('nh:page', p);
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('is-on', t.dataset.page === p));
  document.querySelectorAll('.page').forEach((s) => { s.hidden = s.dataset.page !== p; });
  $('chatForm').hidden = p !== 'chat';
  $('topTitle').textContent = tr(...PAGES[p].title);
  $('topSub').textContent = '';
  renderTopActions();
  if (changed) window.scrollTo(0, 0);
  // 先用手上的数据画一遍(副标题跟着页面走),再去拉新的
  ({ today: renderToday, schedule: renderSchedule, study: renderStudy, mail: renderMail, chat: renderChat })[p]();
  PAGES[p].load();
}

/* 刷新:让电脑重拉一遍 Canvas、收一轮邮件,然后把当前页重新取一遍。
   Canvas 那一轮要几秒,所以隔一会儿再取一次 */
let refreshing = false;
async function refreshAll(btn) {
  if (refreshing) return;
  refreshing = true;
  if (btn) btn.classList.add('spinning');
  $('ptr').classList.add('is-on');
  try {
    await api('/api/refresh', { method: 'POST', body: {} });
    await PAGES[state.page].load();
    for (let i = 0; i < 6; i++) {
      await new Promise((r) => setTimeout(r, 2500));
      if (state.page !== 'today') { await PAGES[state.page].load(); break; }
      await loadToday();
      if (!state.today || !state.today.canvas || state.today.canvas.state !== 'loading') break;
    }
  } catch (e) {
    if (!(e instanceof Unpaired)) toast(e.message);
  } finally {
    refreshing = false;
    if (btn) btn.classList.remove('spinning');
    $('ptr').classList.remove('is-on');
  }
}

/* 下拉刷新(聊天页不要:往上翻历史时会误触) */
function wirePullToRefresh() {
  let y0 = null;
  let armed = false;
  window.addEventListener('touchstart', (e) => {
    y0 = (window.scrollY <= 0 && state.page !== 'chat' && $('sheet').hidden) ? e.touches[0].clientY : null;
    armed = false;
  }, { passive: true });
  window.addEventListener('touchmove', (e) => {
    if (y0 === null) return;
    armed = e.touches[0].clientY - y0 > 80;
  }, { passive: true });
  window.addEventListener('touchend', () => {
    if (armed) refreshAll(null);
    y0 = null;
    armed = false;
  });
}

/* ═══════════════════════════════ 配对 ═══════════════════════════════ */
const PAIR_ERR = {
  no_code: ['电脑上还没有生成配对码,或者它已经被用掉了', 'No active pairing code on the computer (or it was already used)'],
  expired: ['配对码过期了,在电脑上重新生成一个', 'That code expired. Make a new one on the computer'],
  wrong: ['配对码不对,再核对一下', 'Wrong code. Check it again'],
  locked: ['输错太多次,这个码已经作废,请重新生成', 'Too many tries. That code is void; make a new one'],
};

function deviceName() {
  const ua = navigator.userAgent;
  const kind = /iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1) ? 'iPad'
    : /iPhone/.test(ua) ? 'iPhone' : /Android/.test(ua) ? 'Android'
      : /Mac/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows' : tr('手机', 'Phone');
  const standalone = window.navigator.standalone === true
    || (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
  return `${kind} · ${standalone ? tr('主屏幕', 'Home Screen') : tr('浏览器', 'Browser')}`;
}

function pairError(msg) {
  const p = $('pairErr');
  p.textContent = msg;
  p.hidden = !msg;
}

async function doPair(code) {
  code = String(code || '').replace(/\D/g, '');
  if (code.length !== 6) { pairError(tr('配对码是 6 位数字', 'The code is six digits')); return; }
  const btn = $('btnPair');
  btn.disabled = true;
  pairError('');
  try {
    const r = await fetch('/api/pair', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
      body: JSON.stringify({ code, name: deviceName() }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.token) {
      TOKEN = j.token;
      LS.set('nh:token', TOKEN);
      $('pairCode').value = '';
      showApp();
      return;
    }
    pairError(tr(...(PAIR_ERR[j.error] || [`配对没成功(${r.status})`, `Pairing failed (${r.status})`])));
  } catch (e) {
    pairError(tr('连不上电脑。手机上的 Tailscale 连上了吗?', 'Cannot reach your computer. Is Tailscale connected on this phone?'));
  } finally {
    btn.disabled = false;
  }
}

function showPair(code, why) {
  $('appView').hidden = true;
  $('pairView').hidden = false;
  if (code) $('pairCode').value = code;
  pairError(why || '');
}

/* 口令失效(电脑上点了「移除」)就回到配对页,顺手清掉缓存的数据 */
function unpair(revoked) {
  TOKEN = '';
  LS.del('nh:token');
  closeStream();
  try {
    Object.keys(localStorage).filter((k) => k.startsWith(CACHE)).forEach((k) => LS.del(k));
  } catch (e) { /* 存储不可用 */ }
  showPair('', revoked ? tr('这台设备的配对已经在电脑上被移除了,重新配一次吧', 'This device was removed on the computer. Pair it again.') : '');
}

async function showApp() {
  $('pairView').hidden = true;
  $('appView').hidden = false;
  setPage(state.page);
  openStream();
  try {
    meInfo = await api('/api/me');
    adoptTheme(meInfo.theme);
    adoptLang(meInfo.lang);
  } catch (e) { /* 离线时就按上次的语言和外观 */ }
}

/* ═══════════════════════════════ 启动 ═══════════════════════════════ */
function wire() {
  document.querySelectorAll('.tab').forEach((t) => {
    t.addEventListener('click', () => {
      if (t.dataset.page === state.page) { window.scrollTo({ top: 0, behavior: 'smooth' }); return; }
      setPage(t.dataset.page);
    });
  });
  $('sheetBack').addEventListener('click', () => history.back());
  $('pairForm').addEventListener('submit', (e) => { e.preventDefault(); doPair($('pairCode').value); });
  $('pairCode').addEventListener('input', () => {
    const v = $('pairCode').value.replace(/\D/g, '');
    if (v.length === 6) doPair(v);
  });
  $('chatForm').addEventListener('submit', (e) => {
    e.preventDefault();
    if (chat.busy) {
      api('/api/chat/cancel', { method: 'POST', body: {} }).catch(() => {});
      return;
    }
    sendChat($('chatInput').value);
  });
  $('chatInput').addEventListener('input', autosize);
  $('chatInput').addEventListener('keydown', (e) => {
    // 外接键盘:回车发送,Shift+回车换行。触屏键盘上的回车照常换行
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && matchMedia('(hover: hover)').matches) {
      e.preventDefault();
      sendChat($('chatInput').value);
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { closeStream(); return; }
    if (!TOKEN || $('appView').hidden) return;
    openStream();
    PAGES[state.page].load();
  });
  wirePullToRefresh();
}

function registerSW() {
  const ok = location.protocol === 'https:' || ['localhost', '127.0.0.1'].includes(location.hostname);
  if (ok && 'serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
}

async function boot() {
  applyTheme();
  applyLangStatic();
  wire();
  registerSW();
  const m = location.hash.match(/pair=(\d{6})/);
  const code = m ? m[1] : '';
  if (!TOKEN) {
    // 还没配对:先和电脑对齐语言,**再**清地址栏。对不上要刷新一次,配对码得留在
    // # 里跟着刷新过去 —— 原来先清了地址栏,扫码进来、电脑又是英文的话,
    // 刷新之后配对码就没了,只能手敲
    try {
      const r = await fetch('/api/hello', { cache: 'no-store' });
      const lang = (await r.json()).lang === 'en' ? 'en' : 'zh';
      if (lang !== LANG) {
        LS.set('nh:lang', lang);
        location.reload();
        return;
      }
    } catch (e) { /* 连不上的话,配对时会报 */ }
  }
  if (location.hash) history.replaceState(null, '', location.pathname + location.search);
  if (TOKEN) { showApp(); return; }
  showPair(code);
  if (code) doPair(code);
}

boot();
