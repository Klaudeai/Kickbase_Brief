// Prueft, ob ein Browser die Kickbase-API direkt abrufen darf (CORS). Nur lesend.
import { chromium } from 'playwright';
import http from 'http';
const srv = http.createServer((q, s) => { s.writeHeader(200, { 'content-type': 'text/html' }); s.end('<!doctype html><title>t</title>'); }).listen(8098);
const b = await chromium.launch();
const pg = await b.newPage();
await pg.goto('http://localhost:8098/');
const r = await pg.evaluate(async () => {
  const out = {};
  for (const [k, u, o] of [
    ['GET eventtypes', 'https://api.kickbase.com/v4/live/eventtypes', {}],
    ['GET mit Auth-Header', 'https://api.kickbase.com/v4/leagues/selection', { headers: { Authorization: 'Bearer x', Accept: 'application/json' } }],
    ['POST login (leer)', 'https://api.kickbase.com/v4/user/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }],
  ]) {
    try { const res = await fetch(u, o); out[k] = 'Status ' + res.status + ' ACAO=' + res.headers.get('access-control-allow-origin'); }
    catch (e) { out[k] = 'FEHLER ' + e; }
  }
  return out;
});
console.log('Browser-Abruf von http://localhost:', JSON.stringify(r, null, 1));
// Rohe Antwortkoepfe ansehen (Abruf ausserhalb des Browsers)
const ctx = pg.context().request;
for (const [m, u, h] of [['OPTIONS', 'https://api.kickbase.com/v4/user/login', { Origin: 'http://localhost:8098', 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type' }],
                         ['GET', 'https://api.kickbase.com/v4/live/eventtypes', { Origin: 'http://localhost:8098' }]]) {
  try { const res = await ctx.fetch(u, { method: m, headers: h }); const hd = res.headers();
    console.log(m, u, res.status(), JSON.stringify(Object.fromEntries(Object.entries(hd).filter(([k]) => /access-control|server|cf-|vary/.test(k))))); }
  catch (e) { console.log(m, u, 'FEHLER', String(e)); }
}
await b.close(); srv.close();
