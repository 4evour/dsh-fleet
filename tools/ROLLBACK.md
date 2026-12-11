# Rollback / operations notes — report parser moved to fleetd

Owned files (under `%USERPROFILE%\.dsh\dsh-fleet\`, or `$DSH_HOME/dsh-fleet`):

| file | writer | meaning |
|---|---|---|
| `state.json` | DSH host + `fleetd parse-reports` + `fleetd report` | task table; all writers use tmp + rename |
| `report-authority.json` | `fleetd report` only | task ids last written by the explicit `report` command; the parser consults it so a legacy chat report cannot overwrite those cards (the host POST drops unknown task fields) |
| `parse-offsets.json` | `fleetd parse-reports` only | per-session `offset` (last complete zstd frame), `pending` (partial JSONL line), `size`, `mtime_ns` |
| `state.lock` | `fleetd parse-reports` / `fleetd report` | OS advisory lock (`msvcrt.locking` / `flock`) around the state read-modify-write; released on process exit, so a crash cannot leave it stuck |
| `parse.lock` | `fleetd parse-reports` | OS lock so two scans cannot process the same bytes twice |
| `heartbeat.json` | `fleetd parse-reports --watch` | watcher identity written by the watcher itself: sid/kind/alias/home/pid/`createdAt`/`lastBeatAt`/cycle/`scriptFingerprint`/last summary; independent of stdout redirection |
| `health-monitor.pid` | `fleet_health_monitor.py` | resident-monitor identity (JSON: kind/home/sid/pid/`createdAt`/`commandFingerprint`); `--once` never writes it, normal exit removes it, `--stop` verifies it before killing |
| `sidecar-watchdog.pid` | `sidecar-watchdog.py` | resident-watchdog identity (same JSON shape) |
| `watcher.lock` / `health-monitor.lock` / `sidecar-watchdog.lock` | each resident sidecar | per-home lifetime OS locks: one process of each kind per `FLEET_HOME`; released automatically on exit |

The DSH host does **not** take `state.lock`; `apply_report_events` re-reads the raw file before the
rename and retries on top of a newer write (optimistic guard), which narrows the race but cannot
eliminate the tiny window between that final read and `os.replace`.

## Sidecar identity (N3 round 3)

`sidecar-watchdog.py`, `fleet_sidecar_guard.py`, `fleet_state_lint.py`, `fleet-bootstrap.ps1` and
`tools/tests/verify-bootstrap.ps1` share `tools/fleet_identity.py`. Identity is now **only** the file
each sidecar writes itself under its own `FLEET_HOME`, plus pid liveness and process creation time as
the PID-reuse guard. No tool enumerates the global process table and no rule matches command-line
substrings (the previous rules misidentified a spaced external checkout path and a reused legacy
PID; negative tests also depended on the ambient process table).

* `alive` = fresh heartbeat with matching sid/kind/alias/home/script and a live pid whose creation
  time equals `createdAt`. `stalled` = same live pid, heartbeat older than the threshold; the
  watchdog deliberately does **not** start a second watcher. Inspect `heartbeat.json` and
  `sidecar-watchdog.log`; stop the identified pid yourself, then the next cycle recovers.
* `unverified` = no usable identity but this home still shows evidence (watch lock held, fresh watch
  log, parse.lock holder, legacy numeric pidfile with a live PID). The tools log it, put it in the
  JSON `unverified` field, and never adopt, start or kill anything. Restart the sidecars once
  manually after an upgrade.
* An old numeric pidfile has no identity information. A live PID is `unverified` (not adopted, not
  killed); a dead PID makes the file stale and it is removed. This also applies when the live PID's
  command line happens to mention the monitor script: command-line text is not identity.
* `fleet_health_monitor.py --once` never creates or overwrites the pidfile; it only removes a dead
  one. A resident monitor refuses to start when another monitor holds the lifetime lock.
* `fleet_health_monitor.py --stop` checks sid/kind/home/script/pid/creation time. A mismatch
  (including an old numeric pidfile) prints `refusing to kill` and exits non-zero without killing
  anything. `python tools/fleet_identity.py stop --home <home>` does the same for all three.
* Parallel homes are supported: each `FLEET_HOME` has its own identity files and lifetime locks, so
  one checkout can run one watcher per home (and several homes in parallel); tools are home-scoped.
* One-time upgrade: the base monitor wrote `<repo>/state/ux-audit/health-monitor.pid` and the base
  watchdog wrote no pidfile at all, so the new tools cannot prove their identity. A live bare PID in
  the audit-dir pidfile, a fresh `fleetd-watch.out.log`, or a fresh `sidecar-watchdog.log` is reported
  as `unverified` (never adopted, never duplicated, never killed). Stop the old watcher/monitor/
  watchdog once, wait for the old logs to age (~60 s), then run bootstrap (or run it again). A
  verified `fleet_identity.py stop` leaves `state="stopped"` identity files, so the next bootstrap
  starts immediately without that wait.

## Stop / disable

Stop the `parse-reports --watch` process (job kill or Ctrl+C). The host has no parser effect anymore,
so with the sidecar stopped no new report blocks reach `state.tasks`.

`fleetd report` is a one-shot writer, not a daemon: it writes one card and exits. To stop command
reports, stop calling it. The supported rollback (parser becomes the only writer again) is:

1. stop calling `fleetd report`;
2. restart the watcher with the override flag:

   ```
   python tools/fleetd.py parse-reports --watch --overwrite-reported
   ```

   `--overwrite-reported` ignores both `source="fleetd-report"` and
   `report-authority.json`, so old chat reports apply again and the parser's 200-card cap once
   more covers the whole table. During normal operation the cap only counts chat-parsed cards:
   a `fleetd report` card is never counted or evicted. The bootstrap starts the watcher
   without the flag; pass it manually (or add it to the bootstrap args) during a rollback window.

Deleting `report-authority.json` alone is **not** enough while a card still carries
`source="fleetd-report"` (that field also selects the skip rule). A permanent cleanup therefore
needs both: delete the ledger and remove `source`/`reportedAt`/`note`/`noteAt`/`evidence` from the
report-owned cards while the sidecars are stopped. Prefer the flag above for normal rollbacks: it
needs no data edit and is reversible by restarting without it.

## Restore the task table

```
Copy-Item "$env:USERPROFILE\.dsh\dsh-fleet\state.json.bak-<timestamp>" `
          "$env:USERPROFILE\.dsh\dsh-fleet\state.json" -Force
```

## Reset incremental state (replay history next run)

```
Remove-Item "$env:USERPROFILE\.dsh\dsh-fleet\parse-offsets.json" -Force
```

Deleting it is always safe: the next scan re-reads every selected session from byte 0. To keep the
current 7 cards on the first live run, copy the offsets produced by the verification replay
(`.dev/parse-reports-verify/dsh-fleet/parse-offsets.json`) into the live `dsh-fleet` dir **before**
starting the watcher; otherwise the 10:51 report will (re)create T03/T05/T07.

`state.lock` / `parse.lock` are empty marker files; they can be deleted while no sidecar runs.

## Restore host-side parsing (code rollback)

The host parser effect was removed from `packages/dsh-fleet/src/index.ts`. If the sidecar must be
abandoned, re-add this effect inside `apply()` (before the nested `ctx.inject(['agents'], ...)` block)
and rebuild with `node scripts/build.mjs`:

```ts
  ctx.effect(() => {
    if (typeof ctx.on !== 'function') return () => {}
    const off = ctx.on('session/event', (session, event) => {
      const text = assistantMessageText(event)
      if (text === undefined) return
      const reports = parseFleetReports(text)
      if (reports.length === 0) return
      const sessionId = (session as { id?: unknown } | null)?.id
      if (typeof sessionId !== 'string' || sessionId === '') return
      const eventSeq = typeof event.seq === 'number' ? event.seq : undefined
      void withStateLock(() => {
        const state = readState()
        state.tasks = upsertFleetReports(state.tasks, reports, sessionId, new Date().toISOString(), eventSeq)
        state.updatedAt = new Date().toISOString()
        writeState(state)
      }).catch((error: unknown) => { console.error('[dsh-fleet] task table update failed:', error) })
    })
    return () => { try { off() } catch { /* already disposed */ } }
  }, 'dsh-fleet: task table parser')
```

Then restart DSH Desktop (the running host keeps the old bundle until restart either way).
`tests/host.test.mjs` can get its old `session/event feed persists reports...` test back from
`git diff`/session history; the pure functions (`parseFleetReports`, `upsertFleetReports`,
`assistantMessageText`) are still exported.
