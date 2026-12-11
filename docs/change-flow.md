# 变更流程：从 issue 到「确实生效」

这个仓库有三层东西会变，而它们的生效方式完全不同：

| 层 | 例子 | 合并后还要做什么 |
|---|---|---|
| CLI / 常驻进程 | `tools/fleetd.py`、`tools/fleet_lifecycle.py` | 重启常驻 `watch` / `parse-reports`（旧进程不会热加载 Python 代码） |
| DSH bundle | `packages/fleetcord/src/**`、briefing 文档 | `build.mjs --check` → 重装 bundle → 完全重启 DSH |
| 运行时配置 | `state/fleet_watch/targets.json` | 本机重新 `init` 或手改；watch 下一轮重读 |

最常见的「合并了但没生效」不是 review 漏了，而是第三层：仓库里的模板变了，本机的运行态没变；或者第一/二层改了，进程没重启。这个流程就是为了让每一步都有明确的动作和证据。

## 铁律：运行时配置只在本地 state

- 真实的 `targets.json` 只活在本机、不进仓库（两个同名文件别混：登记表在仓库根的 `state/`，别名表在 `$FLEET_HOME`）：
  - 工作区登记表：`$FLEET_WORKSPACE/state/fleet_watch/targets.json`，默认 `<仓库根>/state/fleet_watch/targets.json`（与 `sidecar-watchdog` 启动的 `watch` 同一路径）。旧版默认在 `$FLEET_HOME` 下的登记表不会再被读取：请重新 `init`，或把 `FLEET_WORKSPACES_FILE` 指回旧文件；
  - 别名表：`$FLEET_HOME/targets.json`（`别名 -> session id`，和工作区登记表不是同一个文件）。
- 仓库里只放**脱敏模板** `examples/targets.example.json`。它和真实配置同构，但不含任何本机路径、真实会话 id、真实 MR 或内部项目号。
- `.gitignore` 已排除 `state/`、`logs/`、`*.jsonl`；不要用 `git add -f` 绕过。
- 需要新增字段时，先改模板和 `tools/fleet_targets.py` 的校验规则，再让使用者在本机 `init` / 手改。**不要**为了「让配置生效」把真实 `targets.json` 提交进仓库。

## 完整流程

### 1. Issue

先有一个可验收的问题描述，至少包含：

- 现象与复现步骤（命令、期望、实际）；
- 影响面：只影响 CLI？bundle？还是运行时配置；
- 验收标准（例如「pytest 新增 3 条」「`watch --once --json` 的 workspaces 数正确」）。

没有 issue 号的小改动（错别字、注释）可以跳过，但 PR 里要写清为什么不需要。

### 2. 分支

从最新 `main` 切分支，不直接在 `main` 上提交：

```bash
git switch main
git pull --ff-only
git switch -c feat/<short-name>
```

命名建议：`feat/`、`fix/`、`docs/`、`test/`、`chore/` 前缀 + 简短英文。一个分支只做一件事；确实要混做时，按逻辑拆成多条提交。

### 3. 开发与本地验证

提交前在仓库根目录跑：

```bash
python -m pytest tools/tests -q
node packages/fleetcord/scripts/build.mjs --check     # 改了 bundle 时必跑
git diff --check
python tools/fleet_targets.py validate examples/targets.example.json --json
```

再加一轮脱敏自查（见下方「提交前检查」）。正文里写命令 + 退出码；「已修复」不算证据。

### 4. PR

推送分支后在 GitHub 开 PR，套用 `.github/PULL_REQUEST_TEMPLATE.md`。PR 描述里必须：

- 链接 issue（`Fixes #12` / `Refs #12`）；
- 逐项回答「生效清单」的 ①–④，涉及项写执行证据，不涉及项写「不涉及」；
- 列出验证命令与退出码；
- 如果改了运行时配置模板，写清使用者需要执行的迁移动作（`init` / 手改哪些字段）。

### 5. Review

reviewer 至少确认：

- 变更与 issue 一致，没有顺手夹带无关重构；
- 「生效清单」四项都有结论，涉及项的证据能复现；
- 没有真实运行态 / 凭据 / 内网信息；
- 新增行为有测试，或说明了为什么不加；
- 文档里的命令能照着跑。

Review 意见用新提交修复，不要 force-push 覆盖别人正在看的提交（除非分支只有你一个人且已说明）。

### 6. 合并

- 合并前确认 CI / 本地验证仍为绿；
- 合并方式跟随仓库现状（squash 或 merge commit 均可），合并后删除远程分支；
- 合并**不等于**生效，继续第 7 步。

### 7. 按生效清单执行

| # | 改了什么 | 必须执行 | 证据 |
|---|---|---|---|
| ① | `tools/` 下的 CLI / 常驻进程代码 | 重启对应的常驻进程（`watch`、`parse-reports` 等） | 新进程 pid / 启动日志 / 心跳文件时间 |
| ② | `packages/fleetcord/src/**` 或 briefing 源文档 | `build.mjs --check` → `npm install` 重装 bundle → 完全退出并重启 DSH | `--check` 输出、bundle 版本或面板出现 |
| ③ | `examples/targets.example.json` / `tools/fleet_targets.py` | 在本机重新 `init`，或手动把新增字段/默认值同步进 `state/fleet_watch/targets.json` | `validate --strict` 通过、`watch --once --json` 读到新配置 |
| ④ | webhook / 外部评审机器人接入 | 部署对应服务或更新 webhook 地址，并发一次真实回调 | 回调日志 / 事件投递记录 |

只改文档、测试、注释时，四项都可以勾「不涉及」，但仍要在 PR 里写明。

`init` 的默认行为是**拒绝覆盖**已存在的本机配置：

```bash
# 先看差异，再决定是否覆盖
python tools/fleet_targets.py validate examples/targets.example.json
python tools/fleet_targets.py init                 # 已存在会失败，不会静默覆盖
python tools/fleet_targets.py init --force         # 确认要重置时才用
```

### 8. 验证生效

```bash
# CLI 侧：新代码是否在跑（重启后看启动时间/心跳）
python tools/fleetd.py watch --once --json

# 运行时配置：本机 targets.json 是否合法、是否被读到（默认在仓库根 state/fleet_watch/）
python tools/fleet_targets.py validate state/fleet_watch/targets.json --strict

# bundle 侧：改动是否已构建、已挂载
node packages/fleetcord/scripts/build.mjs --check
```

`watch --once --json` 输出里的 `workspaces` 数、`events` 和 `errors` 是最直接的证据：配置写错会在这里暴露，而不是等到下一次汇报才发现。

## 提交前检查

- [ ] 测试：`python -m pytest tools/tests -q`（exit 0）
- [ ] 构建：`node packages/fleetcord/scripts/build.mjs --check`（exit 0；未改 bundle 可写「不适用」）
- [ ] 空白：`git diff --check`（exit 0）
- [ ] 模板：`python tools/fleet_targets.py validate examples/targets.example.json --json`（exit 0）
- [ ] 脱敏：没有内网域名 / 内网 IP、内部 GitLab 地址、本机业务仓真实路径、真实 session UUID、真实项目号、内部系统名、真实用户名、密钥形状
- [ ] 运行时配置：没有把 `state/`、`targets.json`、日志、`.env` 加进提交

## 回滚

- 代码回滚用 `git revert <sha>`，不要改写已合并的历史；
- 运行时配置回滚：把本机 `targets.json` 恢复为上一版（`init --force` 会重置为模板，**不是**回滚到上一版，慎用）；
- bundle 回滚后同样要重装 + 重启 DSH，否则旧产物仍在加载；
- 回滚也要在 PR / issue 里写清验证证据。
