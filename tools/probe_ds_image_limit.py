import base64
import json
import os
import pathlib
import re
import subprocess
import urllib.request

cfg = (pathlib.Path.home() / '.codex' / 'config.toml').read_text(encoding='utf-8')
tok = re.search(r'experimental_bearer_token\s*=\s*"([^"]+)"', cfg).group(1)
base = os.environ.get('RELAY_BASE', 'http://127.0.0.1:3000')

png = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)
data_uri = 'data:image/png;base64,' + base64.b64encode(png).decode()

def call(model, n_images):
    content = [{'type': 'text', 'text': 'reply ok'}]
    for _ in range(n_images):
        content.append({'type': 'image_url', 'image_url': {'url': data_uri}})
    body = json.dumps({
        'model': model,
        'messages': [{'role': 'user', 'content': content}],
        'max_tokens': 16,
    }).encode()
    req = urllib.request.Request(base + '/v1/chat/completions', data=body, headers={
        'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + tok,
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return 'OK', resp.read().decode()[:220]
    except Exception as e:
        bodytext = ''
        if hasattr(e, 'read'):
            try:
                bodytext = e.read().decode()[:260]
            except Exception:
                pass
        return 'ERR ' + str(e)[:120], bodytext

for model in ['deepseek-flash', 'deepseek-v4-pro']:
    for n in [1, 5]:
        status, detail = call(model, n)
        print(model, 'images=' + str(n), '->', status)
        print('   ', detail.replace('\n', ' ')[:240])
