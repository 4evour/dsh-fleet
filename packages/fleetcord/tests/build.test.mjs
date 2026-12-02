import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = dirname(dirname(fileURLToPath(import.meta.url)))

test('committed artifacts and generated briefing match a fresh build', () => {
  let output = ''
  try {
    output = execFileSync(process.execPath, ['scripts/build.mjs', '--check'], {
      cwd: packageRoot,
      env: process.env,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    })
  } catch (error) {
    assert.fail('build --check failed:\n' + String(error.stdout ?? '') + String(error.stderr ?? ''))
  }
  assert.match(output, /match a fresh build/)
})
