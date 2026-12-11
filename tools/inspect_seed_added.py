import json, os

p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 'state', 'tmp-webhook', 'mr1199-changes.json')
d = json.load(open(p, encoding='utf-8-sig'))
for ch in d.get('changes', []):
    if ch['new_path'] == 'local-dev/seed/assets/assets.jsonl':
        added = [l for l in ch['diff'].splitlines() if l.startswith('+') and not l.startswith('+++')]
        print('added_lines=', len(added))
        for i, l in enumerate(added):
            print(i, l[:180])
