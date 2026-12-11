import json
import subprocess

desc = '''## 目的

修复 #3982：资产只存在于 ES history 索引时，`GET /v1/search/hosts/cert?id=` 返回空证书，证书面板只剩 Issuer/Subject 标题。

本 MR 为**单提交压缩版**，接手已关闭的 MR !1167（该 MR 提交数过多，CI 单测在浅克隆下取不到覆盖率 diff base）。本 MR 的树内容与 !1167 的最后 head `f138c3cef` **完全一致**，父提交为最新 `dev`（`de99cab39`），单提交保证 CI 覆盖率 diff base 可达。

## 改动

- 证书读取改为单次 Search 生命周期内 live → history-only（仅全时段用户）→ Doris 近期兜底
- 读源完整性标记（失败分片/超时）与错误优先级：已配置读源失败优先于兜底源错误
- 权限：受限用户不读 history、Doris 只查近期；用户级内容拒绝 → 403；参数校验 → 400
- HTTP 语义：完整未命中 → 200 空证书；服务端读取/配置失败 → 500；封禁 → 403
- Doris 配置「键存在即已配置」，形状错误交给引擎透出；配置读取错误统一收敛为服务端错误
- 内容过滤与 Fraud 口径：live/history/Doris 三读源对齐
- 测试日志截断（UTF-8 边界、补换行、安装时机）；CI 单测 job `GIT_DEPTH: 100`

## 验证

- 本地 review：approve / 0 blocking（report 在 git common dir `local-review/r24-20261126`）
- 本地 build 与定向测试通过；prelint（CI 同款 lint）PASS
- 历史 head `9d4bbc47e` 曾跑通全绿 pipeline（lint/unit/es9/mixed/doris），AICR 曾判「未发现阻断缺陷」

## 已知限制（详见下方）

- Doris 回退阶段不做正文内容过滤投影（只按策略字段命中）
- 证书三阶段执行器保留步骤表，可后续重构为显式顺序

## 关联

- 关闭的旧 MR：!1167
- Issue：#3982
'''

cmd = [
    'glab', 'api', '--hostname', 'git.gobies.org',
    'projects/784/merge_requests', '--method', 'POST',
    '--field', 'source_branch=hotfix/3982-cert-single',
    '--field', 'target_branch=dev',
    '--field', 'title=fix(search): 按 id 取证书补 ES history 索引，修复历史资产证书面板无明细 (#3982)',
    '--field', 'description=' + desc,
    '--field', 'remove_source_branch=false',
]
out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=r'D:\backend\backend')
print('rc=', out.returncode)
print(out.stdout[:600])
print(out.stderr[:400])
try:
    mr = json.loads(out.stdout)
    print('NEW_MR_IID=', mr.get('iid'))
    print('NEW_MR_URL=', mr.get('web_url'))
except Exception:
    pass
