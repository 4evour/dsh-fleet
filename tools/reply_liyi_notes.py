import json
import subprocess

def glab(args):
    cmd = ['glab', 'api', '--hostname', 'git.gobies.org'] + args
    out = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', cwd=r'D:\backend\backend')
    return out.stdout, out.stderr

out, err = glab(['projects/784/merge_requests/1199/discussions?per_page=100'])
discs = json.loads(out) if out.strip().startswith('[') else []

wanted = {580832, 580833, 580834}
replies = {
    580834: '已按意见回退（commit a14901be0）：单提交压缩后 base 就是父提交，浅克隆 depth=20 足够覆盖，因此移除 GIT_DEPTH 及其注释。',
    580833: '确认与证书修复无关，是顺手改动；已恢复 logger.level=ALL、database.logger.level=all（commit a14901be0），测试不依赖日志级别。',
    580832: (
        '5 条 = 4 个场景，无冗余，映射如下：\n'
        '- history-route.localdev.example（history 索引）→ TestSearchHostCertOnDemandHistoryOnlyAsset\n'
        '- doris-recovery.localdev.example（history 索引）→ TestSearchHostCertOnDemandDorisRecovery\n'
        '- cert-settle-once.localdev.example（history + live 两条）→ TestSearchHostCertOnDemandSettlesUsageOnceWithLiveEmptyCert\n'
        '- asset-deny.localdev.example（history 索引）→ TestSearchHostCertOnDemandAssetLevelDenyGetsEmptyCert\n'
        '是否作为集成最小集，请 @shangyulong 确认；如要精简，请指定保留哪几个场景，我再删对应 seed 和 tests。'
    ),
}
done = set()
for disc in discs:
    for note in disc.get('notes', []):
        nid = note.get('id')
        if nid in wanted and nid not in done:
            body = replies[nid]
            out2, err2 = glab([
                f"projects/784/merge_requests/1199/discussions/{disc['id']}/notes",
                '--method', 'POST', '--field', 'body=' + body,
            ])
            ok = '"id"' in out2
            print('reply', nid, 'disc', disc['id'][:10], 'ok=', ok, (err2[:100] if not ok else ''))
            done.add(nid)
print('done', sorted(done))
