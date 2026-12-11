import json
import subprocess

PROJECT = '784'
IID = '1167'
HOST = 'git.gobies.org'

def glab(args, data=None):
    cmd = ['glab', 'api', '--hostname', HOST] + args
    if data is not None:
        cmd += ['--method', 'PUT', '--field', 'description=' + data]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=r'D:\backend\backend')
    return out.stdout, out.stderr, out.returncode

mr_json, err, rc = glab([f'projects/{PROJECT}/merge_requests/{IID}'])
if rc != 0:
    raise SystemExit('get failed: ' + err[:300])
mr = json.loads(mr_json)
desc = mr.get('description') or ''
marker = '## 已知限制（本地 review 记录，2026-11-26）'
section = '''
## 已知限制（本地 review 记录，2026-11-26）

- **Doris 回退阶段不做正文内容过滤投影**：Doris 证书回退只按策略字段命中，不加载正文；仅命中正文的内容过滤规则在 Doris 回退路径上不会拦截证书正文。这是当前实现的有意限制，后续如需要需补正文来源（独立表按 id 有界读取或复用现有正文加载路径）。
- **证书三阶段执行器保留步骤表**：执行器仍用 map/loop 表达固定顺序（配置错误→live→history→Doris），已评估可改为显式顺序+早返回，但会牵动既有纯决策函数与测试；本轮不改，作为后续重构项。
'''
if marker not in desc:
    desc = desc.rstrip() + '\n' + section
    out, err, rc = glab([f'projects/{PROJECT}/merge_requests/{IID}'], data=desc)
    print('update rc=', rc)
    print(out[:200])
    print(err[:300])
else:
    print('already documented')
