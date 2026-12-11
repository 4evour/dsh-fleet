import json
import os
import subprocess

body = open(os.environ.get("COMMENT_MD", "docs/issue3844-comment-final-20261126.md"),
            encoding='utf-8').read()
cmd = [
    'glab', 'api', '--hostname', 'git.gobies.org',
    'projects/893/issues/3844/notes', '--method', 'POST',
    '--field', 'body=' + body,
]
out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=r'D:\backend\backend')
print('post rc=', out.returncode)
print(out.stdout[:300])
print(out.stderr[:300])
try:
    note = json.loads(out.stdout)
    print('NOTE_ID=', note.get('id'))
except Exception:
    pass
