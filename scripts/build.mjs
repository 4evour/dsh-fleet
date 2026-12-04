#!/usr/bin/env node
/**
 * Repository-root entry point for the bundle build check.
 *
 * The real build script lives in packages/fleetcord/scripts/build.mjs. This
 * thin forwarder keeps `node scripts/build.mjs --check` working from the
 * repository root (the command used in the PR checklist and docs) without
 * duplicating any build logic.
 */
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const target = fileURLToPath(new URL('../packages/fleetcord/scripts/build.mjs', import.meta.url))
const result = spawnSync(process.execPath, [target, ...process.argv.slice(2)], { stdio: 'inherit' })

if (result.error) {
  console.error(`[build] failed to start ${target}: ${result.error.message}`)
  process.exit(1)
}
process.exit(result.status ?? 1)
