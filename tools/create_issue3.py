import io
import json
import os
import subprocess

path = os.environ.get("ISSUE_DRAFT", "docs/new-issues-draft-3-20261126.md")
s = io.open(path, encoding='utf-8').read()
start = s.index('## 单 3：')
end = s.index('---\n\n## 建单前置') if '---\n\n## 建单前置' in s else len(s)
body = s[start:end]
body = body.replace('## 单 3：', '')
title = 'MCP 权限配置页操作逻辑优化（纯前端）'
desc = '验收人：@huangfengxiang\n\n' + body.strip()

cmd = [
    'glab', 'api', '--hostname', 'git.gobies.org',
    'projects/893/issues', '--method', 'POST',
    '--field', 'title=' + title,
    '--field', 'description=' + desc,
]
out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                     cwd=os.environ.get("REPO_ROOT", "."))
print('rc=', out.returncode)
print(out.stderr[:400])
try:
    issue = json.loads(out.stdout)
    print('ISSUE_IID=', issue.get('iid'))
    print('ISSUE_URL=', issue.get('web_url'))
except Exception:
    print(out.stdout[:400])
