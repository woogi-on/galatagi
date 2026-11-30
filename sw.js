/* 갈아타기 계산기 서비스 워커
   - 앱으로 설치되게 해 주고(홈 화면 아이콘에 브라우저 표시 없음)
   - 인터넷이 없을 때 마지막으로 받은 화면·데이터를 보여주고
   - (안드로이드 크롬에 설치한 경우) 하루 한 번쯤 내 후보 단지 새 실거래·새 급매 의심 거래를 확인해 알림을 보낸다.
   항상 최신을 먼저 받고(network-first), 실패하면 저장해 둔 것을 쓴다. */
const CACHE = 'galatagi-v14';
const ALERT_CACHE = 'galatagi-alert';
const CORE = ['./', './index.html', './manifest.webmanifest', './icon-192.png', './icon-512.png', './data/data.json'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(CORE)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE && k !== ALERT_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET' || new URL(req.url).origin !== location.origin) return;
  e.respondWith(
    fetch(req)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
        }
        return res;
      })
      .catch(() => caches.match(req, { ignoreSearch: true }).then((r) => r || caches.match('./index.html')))
  );
});

/* ---------- 내 후보 단지 새 실거래 알림 (백그라운드) ---------- */
const eok = (n) => (Math.round(n * 100) / 100).toLocaleString('ko-KR') + '억';
const tid = (key, d) => key + '|' + d[0] + '|' + d[1] + '|' + d[2];

async function checkTrades() {
  const ac = await caches.open(ALERT_CACHE);
  const r = await ac.match('cfg');
  if (!r) return;
  const cfg = await r.json();
  if (!cfg.on || !(cfg.mine || []).length) return;
  const res = await fetch('./data/data.json', { cache: 'no-cache' });
  if (!res.ok) return;
  const data = await res.json();
  caches.open(CACHE).then((c) => c.put('./data/data.json', new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })));
  if (data.updated === cfg.notifiedVer) return;
  const byKey = {};
  (data.complexes || []).forEach((c) => { byKey[c.k] = c; });
  const known = new Set(cfg.keys || []), seen = new Set(cfg.ids || []);
  const fresh = [];
  for (const key of cfg.mine) {
    if (!known.has(key)) continue;            // 새로 추가한 후보는 앱을 연 뒤부터
    const [k, size] = key.split('|');
    const cx = byKey[k], t = cx && cx.s[size];
    for (const d of (t && t.r) || []) if (!seen.has(tid(key, d))) fresh.push({ name: cx.name, size, d });
  }
  cfg.notifiedVer = data.updated;
  await ac.put('cfg', new Response(JSON.stringify(cfg), { headers: { 'Content-Type': 'application/json' } }));
  if (!fresh.length) return;
  fresh.sort((a, b) => (a.d[0] < b.d[0] ? 1 : -1));
  const body = fresh.slice(0, 3).map((x) => x.name + ' ' + x.size + '㎡ ' + eok(x.d[1]) + '(' + x.d[2] + '층, ' + x.d[0].slice(5).replace('-', '.') + ')').join(' · ')
    + (fresh.length > 3 ? ' 외 ' + (fresh.length - 3) + '건' : '');
  await self.registration.showNotification('내 후보 단지 새 실거래 ' + fresh.length + '건', {
    body, icon: 'icon-192.png', badge: 'icon-192.png', tag: 'galatagi-trade', data: { url: './?tab=apt' },
  });
}


/* ---------- 실거래 급매 알림 (백그라운드, 급매 탭 조건) ---------- */
const qid = (q) => q[0] + '|' + q[1] + '|' + q[2] + '|' + q[3] + '|' + q[4];
function matchQ(q, cfg) {
  if (cfg.size !== 'all' && q[1] !== cfg.size) return false;
  if (cfg.onlyMine && (cfg.mine || []).indexOf(q[0] + '|' + q[1]) < 0) return false;
  if (cfg.afford && (q[3] < cfg.cap ? q[3] > cfg.capLow : q[3] > cfg.capHigh)) return false;
  return true;
}
async function checkQuick() {
  const ac = await caches.open(ALERT_CACHE);
  const r = await ac.match('cfgq');
  if (!r) return;
  const cfg = await r.json();
  if (!cfg.on) return;
  const res = await fetch('./data/data.json', { cache: 'no-cache' });
  if (!res.ok) return;
  const data = await res.json();
  if (!data.quick || data.updated === cfg.notifiedVer) return;
  const byKey = {};
  (data.complexes || []).forEach((c) => { byKey[c.k] = c; });
  const seen = new Set(cfg.seen || []);
  const fresh = data.quick.filter((q) => byKey[q[0]] && !seen.has(qid(q)) && matchQ(q, cfg));
  cfg.notifiedVer = data.updated;
  await ac.put('cfgq', new Response(JSON.stringify(cfg), { headers: { 'Content-Type': 'application/json' } }));
  if (!fresh.length) return;
  const body = fresh.slice(0, 3).map((q) => byKey[q[0]].name + ' ' + q[1] + '㎡ ' + eok(q[3]) + '(−' + q[5] + '%)').join(' · ')
    + (fresh.length > 3 ? ' 외 ' + (fresh.length - 3) + '건' : '');
  await self.registration.showNotification('급매 의심 ' + fresh.length + '건 새로 나왔어요', {
    body, icon: 'icon-192.png', badge: 'icon-192.png', tag: 'galatagi-quick', data: { url: './?tab=q' },
  });
}

self.addEventListener('periodicsync', (e) => {
  if (e.tag === 'trade-check') e.waitUntil(checkTrades().catch(() => {}));
  if (e.tag === 'quick-check') e.waitUntil(checkQuick().catch(() => {}));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || './?tab=apt', self.registration.scope).href;
  e.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
      for (const w of list) {
        if (w.url.startsWith(self.registration.scope)) { w.navigate(url).catch(() => {}); return w.focus(); }
      }
      return self.clients.openWindow(url);
    })
  );
});
