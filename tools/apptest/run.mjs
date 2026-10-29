// Startet die Web-App headless mit den gespeicherten Zugangsdaten und gibt
// Diagnosewerte aus. Kickbase-Aufrufe laufen ueber Playwright (kein CORS).
// Die App liest nur, der einzige POST ist der Login.
import { chromium } from 'playwright';
import http from 'http';
import fs from 'fs';
import path from 'path';

const dir = path.dirname(new URL(import.meta.url).pathname);
const srv = http.createServer((q, r) => { r.writeHead(200, { 'Content-Type': 'text/html' }); r.end(fs.readFileSync(path.join(dir, 'index.html'))); }).listen(8099);
const b = await chromium.launch();
const pg = await b.newPage({ viewport: { width: 1200, height: 1400 } });
const errs = [];
pg.on('pageerror', e => errs.push('pageerror ' + e));
pg.on('console', m => { if (m.type() === 'error') errs.push('console ' + m.text()); });
const failed = {};
await pg.route('https://api.kickbase.com/**', async r => {
  try { const res = await r.fetch(); if (res.status() >= 400) { const k = r.request().url().replace(/\d{3,}/g, 'N').replace(/\?.*/, ''); failed[k + ' ' + res.status()] = (failed[k + ' ' + res.status()] || 0) + 1; } await r.fulfill({ response: res, headers: { ...res.headers(), 'access-control-allow-origin': '*' } }); }
  catch (e) { errs.push('fetch ' + r.request().url() + ' ' + e); await r.abort(); }
});
await pg.goto('http://localhost:8099/index.html');
await pg.fill('#em', process.env.KICKBASE_EMAIL);
await pg.fill('#pw', process.env.KICKBASE_PASSWORD);
await pg.click('#loginBtn');
await pg.waitForTimeout(4000);
const ln = (process.env.KICKBASE_LEAGUE_NAME || 'saunaclub').toLowerCase();
await pg.evaluate(ln => { const b = [...document.querySelectorAll('#leagueList button')].find(x => x.textContent.toLowerCase().includes(ln)); b && b.click(); }, ln);
await pg.waitForTimeout(8000);
await pg.evaluate(() => { const b = [...document.querySelectorAll('[data-tab="liga"]')].find(x => x.offsetParent); b && b.click(); });
for (let i = 0; i < 120; i++) {
  const st = await pg.evaluate(() => ({ tr: !!S.transfers, ow: !!S.mgrSquads, ar: !!S.archive, lh: !!S.lhist, tc: !!S.tcDone, gl: !!S.glDone, ac: !!S.actDone, mo: !!S.moDone }));
  if (i === 15) await pg.evaluate(() => render());
  if (Object.values(st).every(Boolean)) break;
  if (i % 10 === 0) console.log('lade', JSON.stringify(st));
  await pg.waitForTimeout(3000);
}
const sb = await pg.evaluate(async () => {
  const lid = S.league.id, t0 = S.seasonStart, d0 = Math.floor(t0 / 864e5), res = {};
  for (const u of S.ranking) {
    const it = S.transfers[u.i].items.slice().sort((a, b) => Date.parse(a.dt) - Date.parse(b.dt));
    const first = {}; it.forEach(x => { if (!(x.pid in first)) first[x.pid] = x; });
    const ids = Object.keys(first).filter(pid => first[pid].tty === 2);
    (S.mgrSquads[u.i] || []).forEach(p => { if (!(p.id in first)) ids.push(p.id); });
    let a = 0, b = 0, c = 0, miss = 0;
    for (const pid of ids) {
      const d = await soft(api('/leagues/' + lid + '/players/' + pid + '/marketValue/365'));
      const mv = ((d && d.it) || []).map(x => ({ t: num(x.dt), v: num(x.mv) })).sort((x, y) => x.t - y.t);
      const at = day => { let v = null; mv.forEach(x => { if (x.t <= day) v = x.v; }); return v; };
      const vb = at(d0 - 1), v0 = at(d0), v1 = at(d0 + 1);
      if (vb == null) miss++;
      a += vb || 0; b += v0 || 0; c += v1 || 0;
      await sleep(30);
    }
    const r = budgetEstimates().rows.find(x => String(x.u.i) === String(u.i));
    res[u.n] = { start: ids.length, fehlend: miss, mwVortag: Math.round(a / 1e5) / 10, mwTag0: Math.round(b / 1e5) / 10, mwTag1: Math.round(c / 1e5) / 10,
      start150Vortag: Math.round((150e6 - a) / 1e5) / 10, start150Tag0: Math.round((150e6 - b) / 1e5) / 10, worst: r.worst && Math.round(r.worst.v / 1e5) / 10, worstTag: r.worst && r.worst.day };
  }
  return res;
});
console.log('STARTBUDGET ' + JSON.stringify(sb, null, 1));
await b.close(); srv.close(); process.exit(0);
console.log('Fehlgeschlagene Kickbase-Aufrufe', JSON.stringify(failed));
console.log('Fehler', JSON.stringify(errs.slice(0, 30), null, 1));
await b.close(); srv.close();
