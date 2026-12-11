import io

p = r'D:\backend\backend\.agents\worktrees\3982-cert-history-ship\internal\service\search_host_cert_execution_coverage_test.go'
s = io.open(p, encoding='utf-8').read()
old = 'input := &model.SearchInput{Query: `@@invalid-query@@`}'
new = 'input := &model.SearchInput{Query: `&&&&`}'
assert old in s, 'old input line not found'
s = s.replace(old, new)
oldc = '// 非法查询由查询编译器确定性拒绝，不依赖引擎/网络是否可用。'
newc = '// 非法查询（`&&&&`）由查询编译器确定性拒绝，不依赖引擎/网络是否可用。'
if oldc in s:
    s = s.replace(oldc, newc)
io.open(p, 'w', encoding='utf-8', newline='\n').write(s)
print('ok')
