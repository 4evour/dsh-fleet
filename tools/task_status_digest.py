import io, json, os, sys, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleetd

targets = fleetd.load_targets()

old = {}
bak = os.path.expanduser(r'~\.dsh\dsh-fleet\state.json.bak-20261126-1055')
if os.path.exists(bak):
    for t in json.load(io.open(bak, encoding='utf-8')).get('tasks', []):
        old[t['id']] = t.get('workerSessionId')

pairs = []
seen = set()
for alias in sorted(targets):
    sid = targets[alias]
    if sid in seen:
        continue
    seen.add(sid)
    pairs.append((alias.upper(), sid))
for tid, sid in old.items():
    if sid and sid not in seen:
        seen.add(sid)
        pairs.append((tid, sid))

out = []
for label, sid in pairs:
    path = fleetd.find_session_file(sid)
    if path is None:
        out.append((label, sid, 'log not found', ''))
        continue
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime('%m-%d %H:%M')
    events = fleetd.tail_events(path)
    last = ''
    kind = ''
    for ev in events:
        k = ev.get('type') or ''
        if k:
            kind = k
        if k == 'assistant/message':
            txt = fleetd.text_of((((ev.get('data') or {}).get('message') or {}).get('content')), 2500)
            if txt.strip():
                last = txt
    out.append((label, sid, (kind + ' @ ' + mtime), last))

with io.open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'state', 'task-status-digest.md'), 'w', encoding='utf-8') as f:
    for label, sid, when, last in out:
        f.write('## %s\n\n' % label)
        f.write('- session: %s\n' % sid)
        f.write('- last: %s\n\n' % when)
        f.write('```\n%s\n```\n\n' % (last.strip() or '(no assistant text)'))
print('wrote', len(out), 'entries to task-status-digest.md')
