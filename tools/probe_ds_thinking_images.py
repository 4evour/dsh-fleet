import base64
import json
import os
import re
import urllib.request

# 探针不写死作者机器的配置路径和内网地址：两者都由环境变量提供。
cfg_path = os.environ.get("CODEX_CONFIG") or os.path.expanduser(r"~\.codex\config.toml")
cfg = open(cfg_path, encoding='utf-8').read()
tok = re.search(r'experimental_bearer_token\s*=\s*"([^"]+)"', cfg).group(1)
base = os.environ.get("DSH_PROBE_BASE", "http://127.0.0.1:3000")

png = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)
data_uri = 'data:image/png;base64,' + base64.b64encode(png).decode()


def call(model, n_images, extra):
    content = [{'type': 'text', 'text': 'reply ok'}]
    for _ in range(n_images):
        content.append({'type': 'image_url', 'image_url': {'url': data_uri}})
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': content}],
        'max_tokens': 16,
    }
    payload.update(extra)
    body = json.dumps(payload).encode()
    req = urllib.request.Request(base + '/v1/chat/completions', data=body, headers={
        'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + tok,
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            d = json.loads(resp.read().decode())
            msg = d['choices'][0]['message']
            return 'OK model=%s content=%r reasoning_len=%d' % (
                d.get('model'), (msg.get('content') or '')[:20], len(msg.get('reasoning_content') or ''))
    except Exception as e:
        bodytext = ''
        if hasattr(e, 'read'):
            try:
                bodytext = e.read().decode()[:200]
            except Exception:
                pass
        return 'ERR ' + str(e)[:100] + ' | ' + bodytext


variants = [
    ('plain', {}),
    ('reasoning_effort=high', {'reasoning_effort': 'high'}),
    ('thinking=enabled', {'thinking': {'type': 'enabled'}}),
]
for model in ['deepseek-flash', 'deepseek-v4-pro']:
    for name, extra in variants:
        print(model, '| 5 images |', name, '->', call(model, 5, extra))
