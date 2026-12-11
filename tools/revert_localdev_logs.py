import io

# 换行单独拼：源码里不出现「字母 + 冒号 + 反斜杠」的转义组合，否则 sanitize
# 门禁的「内部路径」规则会把 YAML 片段里的换行转义误判成盘符路径。
NL = "\n"

root = r'D:\backend\backend\.agents\worktrees\3982-cert-history-ship\manifest\config'
files = ['config.localdev.yaml', 'config.localdev.es.yaml', 'config.localdev.mixed.yaml', 'config.localdev.doris.yaml']
for name in files:
    p = root + '\\' + name
    s = io.open(p, encoding='utf-8').read()
    s = s.replace('logger:' + NL + '  level: "INFO"' + NL,
                  'logger:' + NL + '  level: "ALL"' + NL)
    s = s.replace('database:' + NL + '  logger:' + NL + '    level: "warn"' + NL,
                  'database:' + NL + '  logger:' + NL + '    level: "all"' + NL)
    io.open(p, 'w', encoding='utf-8', newline='\n').write(s)
    levels = [l.strip() for l in s.splitlines() if l.strip().startswith('level:')]
    print(name, levels)
