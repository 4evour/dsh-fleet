# fleetcord (DSH bundle)

The DSH bundle half of **fleetcord**: a command center that shows the task
board, the live worker stream and the commander conversation in one window.
It is optional — the `fleetd` CLI in the repository root works without it.

## Requirements

- DeepSeek Harness `>= 0.2.2-rc.5`
- Node.js `>= 20` to build from source

## Install

From the repository root, add the package to your DSH profile's
`package.json` (see `INSTALL.md` for the full walkthrough):

```json
{
  "dependencies": {
    "fleetcord": "file:../fleetcord/packages/fleetcord"
  },
  "dsh": {
    "bundles": ["fleetcord"]
  }
}
```

Then restart DSH. The bundle patch mounts the panel; the CLI keeps writing the
same `state.json` the bundle reads.

## Layout

| Path | Purpose |
|---|---|
| `src/index.ts` | host half: HTTP routes, relay/spawn file bridge, session events |
| `src/client.ts` | browser half: task board, sessions, commander panel |
| `src/briefing.generated.ts` | generated from `docs/briefing-commander.md` (do not edit) |
| `lib/`, `client/` | committed build artifacts consumed by DSH |
| `cordis.patch.yml` | bundle patch (the DSH mount point) |
| `tests/` | `node --test` suite (host/build/path resolution) |

## Build

```bash
npm install
npm run check     # regenerates in a temp dir and compares byte-for-byte
npm run build     # stage only; writes build-staging/
npm run build -- --sync  # copy staged files into lib/ and client/
```

`src/briefing.generated.ts` has exactly one source of truth:
`docs/briefing-commander.md` at the repository root. Edit the doc, then run the
build; do not hand-edit the generated file.

## Configuration

The bundle reads the DSH home (`$DSH_HOME`, default `~/.dsh`) and stores its
state under `$DSH_HOME/fleetcord`. The CLI resolves the same directory by
default, so both halves agree without configuration.

## License

MIT. See `LICENSE` at the repository root.
