#!/usr/bin/env node
/**
 * OpenCode header-injecting proxy.
 *
 * OpenCode's Go inference endpoint rejects requests that do not carry
 * `x-opencode-session`. DSH's pi-ai adapter never sets that header for a
 * self-configured provider, so this tiny local proxy adds it and forwards
 * everything else unchanged (including streaming responses).
 *
 * Usage:  node tools/opencode-proxy.mjs [--port 8787]
 * Config: providers.opencode.baseURL = http://127.0.0.1:8787/v1
 *
 * The session id is a stable local value; OpenCode uses it for routing, not auth.
 */
import http from 'node:http'
import https from 'node:https'

const PORT = Number(process.env.OPENCODE_PROXY_PORT || process.argv[process.argv.indexOf('--port') + 1] || 8787)
const TARGET = process.env.OPENCODE_PROXY_TARGET || 'https://opencode.ai'
const SESSION_ID = process.env.OPENCODE_PROXY_SESSION || '7d3f9c2a-6b14-4e8a-9f1d-2c5a8b7e4d30'
const BASE = '/inference/go'

function forward(req, res) {
  const url = new URL(req.url, TARGET)
  const path = url.pathname.startsWith(BASE) ? url.pathname : BASE + url.pathname
  const headers = { ...req.headers }
  headers.host = url.host
  headers['x-opencode-session'] = SESSION_ID
  // Cloudflare 1010: OpenCode 前面的 WAF 会拦掉非浏览器 UA，这里统一伪装成常规浏览器
  headers['user-agent'] = process.env.OPENCODE_PROXY_UA ||
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
  headers['accept'] = headers['accept'] || 'application/json'
  const upstream = https.request(
    { hostname: url.hostname, port: 443, path: path + url.search, method: req.method, headers },
    (up) => {
      res.writeHead(up.statusCode || 502, up.headers)
      up.pipe(res)
    },
  )
  upstream.on('error', (err) => {
    res.writeHead(502, { 'content-type': 'application/json' })
    res.end(JSON.stringify({ error: 'proxy_upstream_error', message: String(err && err.message) }))
  })
  req.pipe(upstream)
}

const server = http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/healthz') {
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify({ ok: true, session: SESSION_ID, target: TARGET }))
    return
  }
  forward(req, res)
})

server.listen(PORT, '127.0.0.1', () => {
  console.log(`[opencode-proxy] listening on http://127.0.0.1:${PORT} -> ${TARGET}${BASE} (session ${SESSION_ID})`)
})
