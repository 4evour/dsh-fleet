import io

root = r'D:\backend\backend\.agents\worktrees\3982-cert-history-ship\manifest\config'
files = ['config.localdev.yaml', 'config.localdev.es.yaml', 'config.localdev.mixed.yaml', 'config.localdev.doris.yaml']
for name in files:
    p = root + '\\' + name
    s = io.open(p, encoding='utf-8').read()
    s = s.replace('logger:\n  level: "INFO"\n', 'logger:\n  level: "ALL"\n')
    s = s.replace('database:\n  logger:\n    level: "warn"\n', 'database:\n  logger:\n    level: "all"\n')
    io.open(p, 'w', encoding='utf-8', newline='\n').write(s)
    levels = [l.strip() for l in s.splitlines() if l.strip().startswith('level:')]
    print(name, levels)
