// Minimal CDP driver using Node 24 built-in WebSocket (no npm deps).
// Usage: node cdp.mjs <command> [args]
//   launch              -> start msedge with remote debugging
//   targets             -> list targets
//   goto <url>          -> navigate current page
//   eval <js>           -> evaluate JS in page
//   shot <path>         -> screenshot page
//   cookies             -> dump cookies
//   click <text>        -> click element whose innerText contains text
//   wait <ms>           -> sleep
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const PORT = 9333;
// Profile lives next to this script (the old D:\dsh-fleet workspace was deleted).
// FLEET_EDGE_PROFILE can point it elsewhere, e.g. at a throw-away profile.
const HERE = dirname(fileURLToPath(import.meta.url));
const PROFILE = process.env.FLEET_EDGE_PROFILE || join(HERE, 'edge-profile');
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
// Optional: prefer a page whose URL contains this host/substring (e.g. an
// internal dev host). Unset -> about:blank, then any page.
const PAGE_MATCH = process.env.FLEET_EDGE_PAGE_MATCH || '';

async function targets() {
  const r = await fetch(`http://127.0.0.1:${PORT}/json/list`);
  return await r.json();
}

function connect(wsUrl) {
  const ws = new WebSocket(wsUrl);
  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(ev.data.toString());
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else resolve(msg.result);
    }
  });
  const ready = new Promise((res) => ws.addEventListener('open', () => res()));
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const mid = ++id;
    pending.set(mid, { resolve, reject });
    ws.send(JSON.stringify({ id: mid, method, params }));
  });
  return { ws, ready, send };
}

async function pageTarget() {
  const list = await targets();
  const page = (PAGE_MATCH && list.find((t) => t.type === 'page' && t.url.includes(PAGE_MATCH)))
    || list.find((t) => t.type === 'page' && t.url === 'about:blank')
    || list.find((t) => t.type === 'page');
  if (!page) throw new Error('no page target');
  return page;
}

async function main() {
  const [cmd, ...args] = process.argv.slice(2);
  if (cmd === 'launch') {
    fs.mkdirSync(PROFILE, { recursive: true });
    const child = spawn(EDGE, [
      `--remote-debugging-port=${PORT}`,
      `--user-data-dir=${PROFILE}`,
      '--no-first-run',
      '--no-default-browser-check',
      'about:blank',
    ], { detached: true, stdio: 'ignore' });
    child.unref();
    await new Promise((r) => setTimeout(r, 2500));
    const list = await targets();
    console.log(JSON.stringify(list.map((t) => ({ type: t.type, url: t.url })), null, 2));
    return;
  }
  const t = await pageTarget();
  const { ready, send, ws } = connect(t.webSocketDebuggerUrl);
  await ready;
  await send('Page.enable');
  await send('Runtime.enable');
  if (cmd === 'targets') {
    console.log(JSON.stringify((await targets()).map((x) => ({ type: x.type, url: x.url })), null, 2));
  } else if (cmd === 'goto') {
    await send('Page.navigate', { url: args[0] });
    await new Promise((r) => setTimeout(r, 3000));
    const r = await send('Runtime.evaluate', { expression: 'document.location.href + " | " + document.title', returnByValue: true });
    console.log(r.result.value);
  } else if (cmd === 'eval') {
    const r = await send('Runtime.evaluate', { expression: args[0], returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) console.log('EXCEPTION ' + JSON.stringify(r.exceptionDetails).slice(0, 600));
    console.log(JSON.stringify(r.result && r.result.value, null, 1));
  } else if (cmd === 'shot') {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(args[0], Buffer.from(r.data, 'base64'));
    console.log('saved ' + args[0]);
  } else if (cmd === 'cookies') {
    const r = await send('Network.getAllCookies');
    console.log(JSON.stringify(r.cookies.map((c) => ({ name: c.name, domain: c.domain, path: c.path, expires: c.expires })), null, 2));
  } else if (cmd === 'click') {
    const js = `(() => { const els=[...document.querySelectorAll('button,a,div,span')]; const el=els.find(e=> (e.innerText||'').trim().includes(${JSON.stringify(args[0])})); if(!el) return 'not found'; el.click(); return 'clicked: '+(el.innerText||'').trim().slice(0,40); })()`;
    const r = await send('Runtime.evaluate', { expression: js, returnByValue: true });
    console.log(r.result.value);
  } else if (cmd === 'wait') {
    await new Promise((r) => setTimeout(r, Number(args[0] || 1000)));
    console.log('waited');
  } else {
    console.log('unknown command');
  }
  ws.close();
}

main().catch((e) => { console.error('ERR', e.message); process.exit(1); });
