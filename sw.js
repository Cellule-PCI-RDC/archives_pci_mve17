/* Archives PCI MVE17 — fonctionnement hors ligne (service worker).
   • À l'installation : l'application, ses bibliothèques et les fichiers de données sont enregistrés sur l'appareil.
   • En ligne : la version la plus récente est toujours demandée au serveur (et enregistrée). Pour l'application, si le
     réseau ne répond pas dans les 8 secondes, la copie enregistrée est affichée en attendant. Les fichiers de données
     (.json) attendent toujours la réponse du serveur : la copie enregistrée ne sert que sans réseau (ou après 30 s).
   • Hors ligne : la dernière copie enregistrée est affichée. Les données restent chiffrées comme sur le site.
   Pour forcer la mise à jour de tous les appareils, changer la valeur de V. */
const V = 'archives-pci-v3';
const CORE = ['./', 'index.html', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png', 'icon-maskable-512.png', 'apple-touch-icon.png', 'splash-emblem.png',
  'kdf.json', 'summary.json', 'liens.json', 'docs_form.json', 'epi.json', 'epidemio.html', 'acces.json',
  'data.enc.json', 'evaluations.enc.json', 'eds.enc.json', 'ppl.enc.json', 'ppl_inv.enc.json', 'docs.enc.json'];
const LIBS = ['https://cdnjs.cloudflare.com/ajax/libs/pptxgenjs/3.12.0/pptxgen.bundle.js',
  'https://cdnjs.cloudflare.com/ajax/libs/jspdf/2.5.1/jspdf.umd.min.js',
  'https://cdnjs.cloudflare.com/ajax/libs/jspdf-autotable/3.8.2/jspdf.plugin.autotable.min.js',
  'https://cdnjs.cloudflare.com/ajax/libs/xlsx/0.18.5/xlsx.full.min.js'];
const CDN = ['cdnjs.cloudflare.com', 'cdn.jsdelivr.net'];
const key = u => { const x = new URL(u, self.location.href); return x.origin + x.pathname; };

self.addEventListener('install', e => {
  e.waitUntil(caches.open(V).then(c => Promise.all([
    ...CORE.map(u => fetch(new Request(u, {cache: 'reload'})).then(r => r.ok && c.put(key(u), r)).catch(() => {})),
    ...LIBS.map(u => fetch(new Request(u, {mode: 'no-cors'})).then(r => c.put(u, r)).catch(() => {}))
  ])).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== V).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

function fromNetwork(req, k) {
  return fetch(req).then(r => {
    if (r && (r.ok || r.type === 'opaque')) { const cp = r.clone(); caches.open(V).then(c => c.put(k, cp)).catch(() => {}); }
    return r;
  });
}
function networkFirst(e, k, wait) {
  const net = fromNetwork(e.request, k);
  e.waitUntil(net.catch(() => {}));
  const cached = () => caches.match(k);
  return new Promise(res => {
    let done = false;
    const t = setTimeout(() => cached().then(c => { if (c && !done) { done = true; res(c); } }), wait || 8000);
    net.then(r => { if (done) return; if (r.ok || !r.status) { done = true; clearTimeout(t); res(r); }
                    else cached().then(c => { done = true; clearTimeout(t); res(c || r); }); })
       .catch(() => cached().then(c => { if (done) return; done = true; clearTimeout(t);
                    res(c || (e.request.mode === 'navigate' ? caches.match(key('./')) : null) || Response.error()); })
                    .then(() => {}));
  }).then(r => r || Response.error());
}
function cacheFirst(e, k) {
  return caches.match(k).then(c => c || fromNetwork(e.request, k));
}
self.addEventListener('fetch', e => {
  const req = e.request; if (req.method !== 'GET') return;
  const u = new URL(req.url);
  if (u.origin === self.location.origin) {
    if (req.headers.has('range')) return;
    const k = req.mode === 'navigate' && /\/$|index\.html$/.test(u.pathname) ? key('./') : key(req.url);
    if (/\/docs\/[^/]+\.bin$/.test(u.pathname) || /\.(png|jpg|svg|woff2?)$/.test(u.pathname)) { e.respondWith(cacheFirst(e, k)); return; }
    e.respondWith(networkFirst(e, k, /\.json$/.test(u.pathname) ? 30000 : 8000)); return;
  }
  if (CDN.includes(u.hostname)) e.respondWith(cacheFirst(e, req.url));
});
