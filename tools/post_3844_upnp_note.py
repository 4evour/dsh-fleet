import json
import subprocess

body = '''## 补充：验收 1 的厂商归因，UPnP 数据不足以支撑通用补法

结论：**不做 UPnP join（不写 Telnet 数据、不新建管道）**；验收 1 用现有 UPnP 直证数据作佐证，`device_vendor` 不通过 IAC 推断。

依据（生产数据实测 2026-11-26）：

| 项 | 数值 |
|---|---|
| 生产 UPnP 资产总量 | 794,319 |
| 含 `modelNumber` 的 | 184,452（23.2%） |
| 含 `Brainboxes` 的 | **4 台** |
| UPnP 厂商/型号结构化字段 | **无**，只有 banner 文本，只能全文检索 |

说明：

- 即使做「按 IP join UPnP」的通用管道，也只能覆盖「UPnP 可达且描述符可解析」的设备；对本次关心的 Brainboxes 只有 4 台 UPnP 资产，投入产出不成比例。
- 已验证的 UPnP 直证只有 2 台有 Telnet：`69.55.156.38`（ES-257，fw4.69）、`195.78.18.183`（ES-246，fw7.02）；其余 5 个精确三连 DO 的 IP 无厂商直证。
- 因此：`device_vendor` / `device_model` 不作为本单验收硬指标；如后续有产品级需求（规模 > 数千台且需要页面展示），再单独立项评估。

其余验收结论与前面评论一致（验收 3/4 达成，验收 1/2 属单子口径与基线问题）。
'''
cmd = [
    'glab', 'api', '--hostname', 'git.gobies.org',
    'projects/893/issues/3844/notes', '--method', 'POST',
    '--field', 'body=' + body,
]
out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=r'D:\backend\backend')
print('rc=', out.returncode)
print(out.stdout[:200])
print(out.stderr[:200])
try:
    print('NOTE_ID=', json.loads(out.stdout).get('id'))
except Exception:
    pass
