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
await pg.evaluate(async () => { await loadRaw(S.squad.map(p => p.id)); });
const out = await pg.evaluate(async () => {
  const lid = S.league.id, start = LS.get('startBudget.' + lid, S.leagueBudget || 50e6), t0 = leagueStart(), now = Date.now();
  const est = budgetEstimates();
  const rows = S.ranking.map(u => {
    const uid = String(u.i), it = (S.transfers[uid] || { items: [] }).items;
    const sells = it.filter(x => x.tty === 2).reduce((a, x) => a + x.trp, 0), buys = it.filter(x => x.tty === 1).reduce((a, x) => a + x.trp, 0);
    const r = est.rows.find(x => String(x.u.i) === uid);
    const M = v => Math.round(v / 1e4) / 100;
    return { n: u.n, transfers: it.length, erster: it.length ? it.map(x => x.dt).sort()[0] : null, start: M(start), verk: M(sells), kauf: M(buys),
      login: M(Math.floor((now - t0) / 864e5) * LOGIN_BONUS), auszahl: M(payouts(u, now, t0)), tv: M(tvBonus(u, now)), autoVK: M(autoSaleIncome(u, now)),
      hand: M(handBoni(uid, now)), tk: M(transferKing(uid, now)), roh: M(r.raw), fix: M(r.fix), est: M(r.est), worst: r.worst };
  });
  const me = S.ranking.find(u => String(u.i) === String(S.user.id));
  const sq = S.squad.slice(0, 4).map(p => ({ n: p.short, mv: p.mv, d1: p.d1, d7: p.d7, hist: (S.mvHist[p.id] || []).length,
    kl: mvAt(p, 'klassisch', updatesUntil(S.kickoff)), tr: mvAt(p, 'trend', updatesUntil(S.kickoff)), deltas: dailyDeltas(p).length }));
  const et = await eventTypes();
  const pid = S.squad[0].id, pf = await playerPerf(pid);
  const rd = pf && pf.filter(x => x.min > 0).length ? await rawDay(pid, pf.filter(x => x.min > 0).slice(-1)[0].day) : null;
  return { seasonStart: S.seasonStart && new Date(S.seasonStart).toISOString(), leagueBudget: S.leagueBudget, t0: t0 && new Date(t0).toISOString(),
    ligaStartOverride: LS.get('ligaStart.' + lid, null), startOverride: LS.get('startBudget.' + lid, null), kickoff: S.kickoff && new Date(S.kickoff).toISOString(),
    updatesUntil: updatesUntil(S.kickoff), mvMode: mvMode(), histLoaded: S.histLoaded, rows, meBudget: S.budget, meRaw: est.rows.find(x => x.me).raw,
    autoSales: autoSales().map(a => [a.pn || a.pid, a.seller, Math.round(a.trp / 1e5) / 10, a.guess ? 'geschaetzt' : 'feed', new Date(a.t).toISOString().slice(0, 10)]),
    tcDays: Object.keys(S.tc || {}), goalsPlayers: Object.keys(S.goals || {}).length, archDays: Object.keys(S.archRows || {}).length,
    squadMv: sq, eventTypes: Object.keys(et || {}).length, perfSample: pf && pf.slice(-3), rawSample: rd, rawAvgSquad: S.squad.map(p => [p.short, p.ap, rawAvg(p.id) == null ? null : Math.round(rawAvg(p.id))]), trList: Object.fromEntries(S.ranking.filter(u => ['Jonnhji','schwungzent'].includes(u.n)).map(u => [u.n, S.transfers[u.i].items.map(x => [x.dt, x.tty, x.trp, x.pid, x.pn, x.oth])])), mvpHist: Object.fromEntries(Object.entries(S.mvpHist || {}).map(([k, v]) => [k, v.filter(x => x.t > S.seasonStart - 864e5).map(x => [new Date(x.t).toISOString().slice(0, 10), x.u, x.k])])), rivalD1: Object.values(S.mgrSquads || {})[0].slice(0, 3).map(p => [p.short, p.d1, p.d7]) };
});
fs.writeFileSync('out.json', JSON.stringify(out)); console.log('TRLIST ' + JSON.stringify(out.trList)); delete out.trList; console.log(JSON.stringify(out));
console.log('Fehlgeschlagene Kickbase-Aufrufe', JSON.stringify(failed));
console.log('Fehler', JSON.stringify(errs.slice(0, 30), null, 1));
await b.close(); srv.close();
