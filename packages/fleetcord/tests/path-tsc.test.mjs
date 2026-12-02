import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = dirname(dirname(fileURLToPath(import.meta.url)))
const repoRoot = dirname(dirname(packageRoot))

/**
 * Regression for the PATH-tsc fallback: `execFileSync('tsc', args, {shell:true})`
 * joins arguments with spaces, so a repo path containing a space used to break
 * `-p`/`--outDir`. This runs the real build script in a temp repo whose path has
 * a space, with a tsc shim first on PATH that rejects split arguments.
 */
test('PATH tsc fallback keeps spaced paths intact', (t) => {
  const realTsc = process.env.TSC
  if (realTsc === undefined || realTsc === '' || !existsSync(realTsc)) {
    t.skip('set $env:TSC to a real tsc to run this regression')
    return
  }

  const sandbox = join(tmpdir(), 'fleet path regression ' + Math.random().toString(36).slice(2, 8))
  const copyRepo = join(sandbox, 'repo space')
  const copyPackage = join(copyRepo, 'packages', 'fleetcord')
  const shimDir = join(sandbox, 'path bin')
  t.after(() => { try { rmSync(sandbox, { recursive: true, force: true }) } catch { /* windows file lock */ } })

  mkdirSync(copyPackage, { recursive: true })
  mkdirSync(join(copyRepo, 'docs'), { recursive: true })
  mkdirSync(shimDir, { recursive: true })
  for (const entry of ['scripts', 'src', 'lib', 'client', 'tsconfig.json', 'tsconfig.client.json']) {
    cpSync(join(packageRoot, entry), join(copyPackage, entry), { recursive: true })
  }
  cpSync(join(repoRoot, 'docs', 'briefing-commander.md'), join(copyRepo, 'docs', 'briefing-commander.md'))

  const logPath = join(sandbox, 'tsc-args.jsonl')
  writeFileSync(logPath, '', 'utf8')
  const shim = join(shimDir, 'shim.mjs')
  writeFileSync(shim, [
    "import { execFileSync } from 'node:child_process'",
    "import { appendFileSync, existsSync } from 'node:fs'",
    'const args = process.argv.slice(2)',
    'appendFileSync(process.env.SHIM_LOG, JSON.stringify({ args }) + "\\n")',
    "const index = args.indexOf('-p')",
    'if (index < 0) { console.error("shim: missing -p"); process.exit(2) }',
    'const project = args[index + 1]',
    'if (project === undefined || !existsSync(project)) { console.error("shim: broken -p path: " + project); process.exit(3) }',
    'if (!project.includes(" ")) { console.error("shim: expected a spaced project path, got " + project); process.exit(4) }',
    "execFileSync(process.execPath, [process.env.REAL_TSC, ...args], { stdio: 'inherit' })",
    '',
  ].join('\n'), 'utf8')

  if (process.platform === 'win32') {
    // Absolute shim path: cmd's %~dp0 is unreliable when invoked through a
    // quoted PATH lookup, and we already know the path here.
    writeFileSync(join(shimDir, 'tsc.cmd'), '@echo off\r\nnode "' + shim + '" %*\r\n', 'utf8')
  } else {
    const unixShim = join(shimDir, 'tsc')
    writeFileSync(unixShim, '#!/bin/sh\nexec node "$(dirname "$0")/shim.mjs" "$@"\n', 'utf8')
    // chmod via node: no external tool.
    // eslint-disable-next-line no-sync
    spawnSync('chmod', ['+x', unixShim])
  }

  const env = { ...process.env, TSC: '', REAL_TSC: realTsc, SHIM_LOG: logPath }
  env.PATH = shimDir + delimiter + (process.env.PATH ?? '')
  const result = spawnSync(process.execPath, ['scripts/build.mjs', '--check'], {
    cwd: copyPackage,
    env,
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, 'build --check with PATH tsc failed:\n' + String(result.stdout) + String(result.stderr))

  const records = readFileSync(logPath, 'utf8').trim().split('\n').filter(Boolean).map((line) => JSON.parse(line))
  assert.ok(records.length >= 2, 'expected both tsc invocations to go through the PATH shim')
  for (const record of records) {
    const index = record.args.indexOf('-p')
    assert.ok(index >= 0)
    const project = record.args[index + 1]
    assert.match(project, /repo space/, 'spaced project path must arrive as one argument')
    assert.ok(project.startsWith(copyRepo), 'project path must be the temp copy: ' + project)
  }
})
