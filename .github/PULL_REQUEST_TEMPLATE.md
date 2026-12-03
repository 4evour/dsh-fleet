## 变更说明

<!-- 一句话说清改了什么、为什么；关联 issue：Fixes #12 / Refs #12 -->

-

## 生效清单（必填）

合并 ≠ 生效。按实际改动勾选；**不涉及**也要勾，并在「证据」里写命令、输出或操作记录。不要只勾不写证据。

### ① fleetd 代码（`tools/` 下的 CLI / 常驻进程）

- [ ] 涉及 —— 已重启受影响的常驻进程（`watch` / `parse-reports` 等）
- [ ] 不涉及

证据（新进程 pid / 启动日志 / 心跳时间 / 命令输出）：

```text

```

### ② bundle 源码（`packages/fleetcord/src/**`、briefing 源文档）

- [ ] 涉及 —— 已跑 `node scripts/build.mjs --check`；已重装 bundle；已完全退出并重启 DSH
- [ ] 不涉及

证据（`--check` 输出 / 重装步骤 / 重启后面板）：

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

## 验证

- [ ] `python -m pytest tools/tests -q`（exit 0）
- [ ] `node packages/fleetcord/scripts/build.mjs --check`（exit 0；未改 bundle 可写「不适用」）
- [ ] `git diff --check`（exit 0）
- [ ] `python tools/fleet_targets.py validate examples/targets.example.json --json`（exit 0）
- [ ] 脱敏自查：无内网域名 / 内网 IP、内部路径、真实 session UUID、真实项目号、内部系统名、真实用户名、密钥形状

## 评审提示

- 运行时配置只存在本地 state，**不要**把真实 `targets.json`、`state/`、日志或凭据放进 PR。
- 改动模板时，请说明使用者的迁移动作（新增字段的默认值、是否需要 `init --force`）。
- 流程全文见 [`docs/change-flow.md`](docs/change-flow.md)。
