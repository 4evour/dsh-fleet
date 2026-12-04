## Summary

<!-- 2–4 sentences: what changed, why, and the user-visible effect.
     Link the issue here or in Related: Closes #12 / Refs #12. -->

## Changes

<!-- One bullet per changed file, or per tightly related group.
     Describe the behavior, not just the path. Include deleted files and generated artifacts. -->

-

## Verification

<!-- Commands + actual results. "Fixed" without evidence is not accepted.
     For docs-only changes, say which commands are not applicable and why. -->

| Command | Result |
|---|---|
| `python -m pytest tools/tests -q` | |
| `npm run test:bundle` | |
| `node packages/fleetcord/scripts/build.mjs --check` | |
| `git diff --check` | |
| `python tools/fleet_targets.py validate examples/targets.example.json --json` | |

Sanitization scan result:

```text

```

## 生效清单

合并 ≠ 生效。按实际改动勾选；**不涉及**也要勾，并在「证据」里写命令、输出或操作记录。不要只勾不写证据。

### ① fleetd 代码（`tools/` 下的 CLI / 常驻进程）

- [ ] 涉及 —— 已重启受影响的常驻进程（`watch` / `parse-reports` 等）
- [ ] 不涉及

证据（新进程 pid / 启动日志 / 心跳时间 / 命令输出）：

```text

```

### ② bundle 源码（`packages/fleetcord/src/**`、briefing 源文档）

- [ ] 涉及 —— 已跑 `node packages/fleetcord/scripts/build.mjs --check`；已 `--sync` 重建 bundle；已完全退出并重启 DSH
- [ ] 不涉及
- [ ] 涉及 Fleet 面板文档预览 —— 重启后点一条 `docs/*.md` / `state/**/*.md`，面板内出现预览抽屉（Markdown 已渲染），不再弹 `sidebarRight: no session surface`

证据（`--check` 输出 / 重建步骤 / 重启后面板）：

```text

```

### ③ 运行时配置模板（`examples/targets.example.json` / `tools/fleet_targets.py`）

- [ ] 涉及 —— 已提醒使用者在本机重新 `init` 或手改 `state/fleet_watch/targets.json`，并确认 watch 读到新配置
- [ ] 不涉及

证据（`validate --strict` / `watch --once --json` 的 workspaces 数）：

```text

```

### ④ webhook / 外部评审机器人接入

- [ ] 涉及 —— 已部署对应服务或更新 webhook，并完成一次真实回调验证
- [ ] 不涉及

证据（回调日志 / 投递记录 / 部署命令）：

```text

```

## 脱敏检查

- [ ] 无 token / 密钥 / `.env` 内容（本仓库不接收任何凭据）
- [ ] 无内网域名 / 内网 IP / 内部 GitLab 地址
- [ ] 无本机业务仓真实路径、内部系统名、真实用户名
- [ ] 无真实 session UUID、真实项目号 / MR 号
- [ ] 未提交 `state/`、`targets.json`、日志、`*.jsonl`

扫描命令（无输出 = 干净；`grep` 无匹配时退出码为 1）：

```bash
git diff main...HEAD | grep -nEi 'glpat-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY'
```

## Related

<!-- Closes #12 when the PR completes the issue; Refs #12 when it is only related. -->

Closes #
