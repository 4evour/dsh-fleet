import io, json, os, collections

p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 'state', 'ci-unit-survey', 'ci-unit-survey.json')
d = json.load(io.open(p, encoding='utf-8'))

def day(rec):
    ts = rec.get('created_at') or ''
    return ts[0:10]

per_day = collections.defaultdict(lambda: collections.Counter())
per_day_cat = collections.defaultdict(lambda: collections.Counter())
per_day_ref = collections.defaultdict(set)

for r in d:
    k = day(r)
    st = r.get('status') or 'unknown'
    per_day[k][st] += 1
    per_day[k]['total'] += 1
    if st == 'failed':
        per_day_cat[k][r.get('category') or 'not-sampled'] += 1
    per_day_ref[k].add(r.get('ref') or '')

days = sorted(per_day)
print('| 日期 | total | success | failed | canceled | skipped | 失败率 | 涉及 MR ref 数 |')
print('|---|---:|---:|---:|---:|---:|---:|---:|')
tot = collections.Counter()
for k in days:
    c = per_day[k]
    for x in ('total', 'success', 'failed', 'canceled', 'skipped'):
        tot[x] += c[x]
    rate = (c['failed'] / c['total'] * 100) if c['total'] else 0
    print('| %s | %d | %d | %d | %d | %d | %.1f%% | %d |' % (
        k, c['total'], c['success'], c['failed'], c['canceled'], c['skipped'], rate, len(per_day_ref[k])))
rate = (tot['failed'] / tot['total'] * 100) if tot['total'] else 0
print('| **合计** | %d | %d | %d | %d | %d | %.1f%% | %d(唯一) |' % (
    tot['total'], tot['success'], tot['failed'], tot['canceled'], tot['skipped'], rate, len(set(x for s in per_day_ref.values() for x in s))))

print()
print('失败分类（按天，仅抽样已分类项，not-sampled 单列）：')
print('| 日期 | failed | platform-es-lease | test-failure | coverage-gate | elapsed-gate | 其他平台/其它 | not-sampled |')
print('|---|---:|---:|---:|---:|---:|---:|---:|')
for k in days:
    if per_day[k]['failed'] == 0:
        continue
    cat = per_day_cat[k]
    es = cat.get('platform-es-lease', 0)
    tf = cat.get('test-failure', 0)
    cg = cat.get('coverage-gate', 0)
    eg = cat.get('elapsed-gate', 0) + cat.get('other:elapsed-gate', 0)
    ns = cat.get('not-sampled', 0)
    other = per_day[k]['failed'] - es - tf - cg - eg - ns
    print('| %s | %d | %d | %d | %d | %d | %d | %d |' % (k, per_day[k]['failed'], es, tf, cg, eg, other, ns))
