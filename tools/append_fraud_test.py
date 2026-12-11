import io

p = r'D:\backend\backend\.agents\worktrees\3982-cert-history-ship\internal\service\search_host_cert_execution_coverage_test.go'
s = io.open(p, encoding='utf-8').read()
add = '''
// TestSearchHostCertLiveInputFraudAlignsPermission 锁定 live 读源与 history/Doris 的
// 垃圾数据可见性口径一致：无 SearchFraud 权限（或权限读取失败）时 live 查询排除垃圾数据。
func TestSearchHostCertLiveInputFraudAlignsPermission(t *testing.T) {
	base := &model.SearchInput{Query: "id==a", Fraud: true}

	noPerm := &searchHostCertExecution{}
	require.False(t, searchHostCertLiveInput(base, noPerm).Fraud, "无权限时必须排除垃圾数据")

	withPerm := &searchHostCertExecution{perm: &model.PermSearchConfig{SearchFraud: true}}
	require.True(t, searchHostCertLiveInput(base, withPerm).Fraud, "有 SearchFraud 权限时保留垃圾数据")

	permErr := &searchHostCertExecution{perm: &model.PermSearchConfig{SearchFraud: true}, permErr: assert.AnError}
	require.False(t, searchHostCertLiveInput(base, permErr).Fraud, "权限读取失败按无权限处理")
}
'''
if 'TestSearchHostCertLiveInputFraudAlignsPermission' not in s:
    s = s.rstrip() + '\n' + add
    io.open(p, 'w', encoding='utf-8', newline='\n').write(s)
    print('test appended')
else:
    print('already exists')
