import json
import os
import re
import subprocess

path = os.environ.get("COMMENT_MD", "docs/issue4034-comment-draft-20261126.md")
text = open(path, encoding='utf-8').read()

# 删除发布时不应出现的本地证据索引段（含 HTML 注释标记）
marker = '<!-- 以下为本地证据索引'
idx = text.find(marker)
if idx != -1:
    text = text[:idx].rstrip() + '\n'

# 兜底：去掉任何本地绝对路径（任意盘符，不写死某一个）
text = re.sub(r'[A-Za-z]:\\[^\s`）)]+', '（已归档）', text)

body = text
cmd = [
    'glab', 'api', '--hostname', 'git.gobies.org',
    'projects/893/issues/4034/notes', '--method', 'POST',
    '--field', 'body=' + body,
]
out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=r'D:\backend\backend')
print('rc=', out.returncode)
print(out.stderr[:300])
try:
    note = json.loads(out.stdout)
    print('NOTE_ID=', note.get('id'))
except Exception:
    print(out.stdout[:300])
