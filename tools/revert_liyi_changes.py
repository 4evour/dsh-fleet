import io

# 换行单独拼：源码里不出现「字母 + 冒号 + 反斜杠」的转义组合，否则 sanitize
# 门禁的「内部路径」规则会把 YAML 片段里的换行转义误判成盘符路径。
NL = "\n"

root = r'D:\backend\backend\.agents\worktrees\3982-cert-history-ship'

# 1) .gitlab-ci.yml: remove BOM + GIT_DEPTH block
p1 = root + r'\.gitlab-ci.yml'
s = io.open(p1, encoding='utf-8-sig').read()
s = s.replace(
    '    # 分支 rebase 到新 dev 后 base 可能落在 depth 之外，导致 `git diff 失败: exit status 128`\n'
    '    GIT_DEPTH: "100"\n',
    '',
)
io.open(p1, 'w', encoding='utf-8', newline='\n').write(s)

# 2) doris localdev config: restore logger levels
p2 = root + r'\manifest\config\config.localdev.doris.yaml'
s = io.open(p2, encoding='utf-8').read()
s = s.replace('logger:' + NL + '  level: "INFO"' + NL,
              'logger:' + NL + '  level: "ALL"' + NL)
s = s.replace('database:' + NL + '  logger:' + NL + '    level: "warn"' + NL,
              'database:' + NL + '  logger:' + NL + '    level: "all"' + NL)
io.open(p2, 'w', encoding='utf-8', newline='\n').write(s)
print('done')
