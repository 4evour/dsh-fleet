# Fleet 操作手册

面向「每天要同时推多个工作区」的操作者。所有命令都在 fleetcord 仓库根目录执行；`python` 指 Python 3.10+。

> 约定：下文用 `fleetd` 代指 `python tools/fleetd.py`。没装 DSH bundle 也能用（`report` / `overview` / `brief` / `gc` 不依赖宿主）。

## 0. 第一次上手

```bash
# 1) 状态目录与配置
mkdir -p ~/.config/fleetcord
cp examples/config.json ~/.config/fleetcord/config.json

# 2) 写第一张卡（首次或未绑定主对话时必须带 --reporter）
fleetd report --task T01 --status running \
  --workspace "D:\work\repo-a" --owner lead \
  --next-action "等 worker 第一轮结果" \
  --reporter session-00000000-0000-0000-0000-000000000000

# 3) 看总览
fleetd overview
fleetd brief
```

默认状态在 `$DSH_HOME/fleetcord`（`DSH_HOME` 默认 `~/.dsh`）。换目录：`FLEET_HOME` 或 config 的 `core.home`。

## 1. 工作区登记（可选）

`overview` 只借登记表取显示名；不登记就按卡片 `workspace` 分组。

```bash
# 模板 -> 本机运行态（已存在时拒绝覆盖）
python tools/fleet_targets.py validate examples/targets.example.json
python tools/fleet_targets.py init
```

`init` 默认写到 `fleetd watch` 实际读取的同一路径（`FLEET_WORKSPACES_FILE` 优先，其次 `FLEET_WORKSPACE` / `core.workspace` / `FLEET_HOME` 回落）。只有在你明确要让 watch 读一个自定义 registry 时，才用 `--dest`，并同时设置 `FLEET_WORKSPACES_FILE` 指向同一路径。

结构（全部字段见 [examples/README.md](../examples/README.md)）：

```json
{"stale_minutes": 20,
 "workspaces": [
  {"name": "web", "path": "<absolute-path>", "session": "<alias-or-id>",
   "worker": "<worker-alias>",
   "mrs": [{"project": "acme/web", "iid": "12"}],
   "notify": "lead", "heartbeat_minutes": 10}
]}
```

`mrs` 只用于把卡片关联到外部对象（MR 评审/pipeline）；Tracker 未配置时这些字段静默跳过。`notify` / `heartbeat_minutes` 是预留字段：当前公开版用 `fleetd watch --notify <alias>` 指定推送目标。

## 2. 派发

### 2.1 新建 worker（DSH Runner）

```bash
fleetd spawn web --cwd "D:\work\repo-a" \
  --title "修登录回调 401" \
  --prompt-file task-brief.md
```

要求：`--cwd` 必须存在；`--prompt` 或 `--prompt-file` 二选一；任务书按 `docs/orchestrator-protocol.md` §2 的模板写。

### 2.2 续派 / 返工

```bash
fleetd send web "第 2 轮：集成测试仍失败，先看 trace 再修；完成后按模板汇报。"
fleetd send web --queue "不急的补充：下一轮再看这个日志"
```

`send` 默认优先走宿主原生 steer，把消息送进**当前回合**；宿主不可用/会话阻塞时自动回退到 relay 队列（下一回合生效），并打印回退原因。`--queue` 强制走队列。投递需要 DSH bundle 正在运行且目标会话在线；离线时宿主会重试（约 30 分钟，至少一次）；`fleetd log` 看每次尝试，过期的行进 `relay-dead.jsonl`。

### 2.3 心跳与插话

```bash
fleetd beat --task T01 --note "已改完回调，正在跑集成测试"
fleetd beat --once                 # 被动扫描所有 worker 的会话日志
fleetd interject web "改方向：先停循环，立刻回报你看到这条消息" --wait-seconds 30
```

- **beat**：worker 每完成一个主要步骤写一句进度，`fleetd inbox` / `threads` 会显示「最后活动 / 当前进度」。
- **interject**：紧急改方向用；原生 steer 在同一个 turn 的下一个 step 生效，失败会降级（明确打印），退出码语义见 `fleetd interject --help`。
- 普通补充/不急的追加仍用 `send`；长文别走 interject。

### 2.3.1 心跳通知策略（默认只报 dead）

心跳是给**总监工**看的诊断通道，不该变成每 10 分钟一条的噪声。默认策略 `dead-only`：

| 模式 | 行为 |
| --- | --- |
| `off` | 完全不通知。常驻 watch 在写台账之前就跳过（所以 `heartbeat-ledger.json` 不会更新）；要看诊断用 `fleetd watch --once --json` 的 `heartbeats.skipped` 或 `fleetd beat --once` 的 `beat-events.jsonl` |
| `dead-only`（默认） | 只在 worker 超过 `dead` 阈值（默认 900s / 15 分钟）时推一条；`beat-stale`（默认 >300s）只写日志 |
| `all` | 旧行为：状态变化推「变化」+ 每 `heartbeat_minutes` 推一条「N分钟」摘要，`beat-stale`/`beat-dead` 都通知 |

任务卡 `failed` / `blocked` 的汇报通知不受影响，照旧推送（见 §3）。

**一键关闭 / 开回来**（写入 `state/fleet_watch/targets.json` 的 `beat_notify`，watch 直接读取，无需改命令行）：

```bash
fleetd beat --config off        # 全部关闭心跳通知
fleetd beat --config dead-only  # 恢复默认：只报 dead
fleetd beat --config all        # 全部开回来（旧行为）
```

其它等价开关（优先级从高到低）：

1. 单次运行：`fleetd watch --beat-notify off|dead-only|all`
2. 环境变量：`FLEET_BEAT_NOTIFY=off|dead-only|all`（覆盖配置文件）
3. 配置项：`state/fleet_watch/targets.json` 顶层 `beat_notify`
4. 默认：`dead-only`

常用别名也接受：`none/no/0/false/disable/mute/dnd` → `off`；`on/1/true/verbose/dead/only-dead` → `all` 或 `dead-only`。

阈值可调：`FLEET_BEAT_DEAD_SECONDS` / `FLEET_BEAT_STALE_SECONDS`，或 `fleetd watch --dead-seconds N`、`fleetd beat --once --dead-seconds N`。

诊断不丢：

- `state/fleet_watch/beat-events.jsonl` 照常记录每个 `beat-stale` / `beat-dead`；被策略拦下的行带 `"suppressed": "mode=dead-only"`，`"notify": null`。
- `state/fleet_watch/heartbeat-ledger.json` 记录每个工作区的 `lastPushedAt` / `lastDeadAt`（`off` 模式不写），`fleetd watch --once --json` 的 `heartbeats.skipped` 会说明这一轮为什么没推（`not dead (idle 320s)` / `beat_notify=off` / `dead already notified`）。
- 常驻 `watch` 的启动行会打印生效策略：`watch start ... beatNotify=dead-only`。

`【心跳·…】` 里的「空闲 N m」按**任务卡**的 `updatedAt` 计算，并被会话日志的 last-event 夹住，不会再把复用旧会话的新任务报成「空闲 7213m」；两者相差很大时改用「本任务 Nm 无新事件」。

### 2.4 查别名

```bash
fleetd targets            # 别名 -> session id
fleetd register web session-00000000-0000-0000-0000-000000000001
```

别名是给人用的短名；`report --owner` 只接受别名，不接受 session id 或一句话。

## 3. 汇报与验收

worker 每轮结束：

```bash
fleetd report --task T01 --status verifying --acceptance 2/3 \
  --note "第 2 轮：单元测试过，集成 1 项未过" \
  --evidence evidence/t01/pytest.log \
  --owner lead --next-action "把失败点发回 worker" \
  --reporter session-00000000-0000-0000-0000-000000000000
```

> `--reporter`：报告者会话 id。省略时回落到 `state.json` 的 `commanderSessionId`；
> CLI-only 场景该字段为空，所以**首次以及未绑定主对话时每次都要带**。

- `--acceptance N/M`：N 通过，M-N 未过。
- `--status`：`running` / `verifying` / `passed` / `failed` / `paused` / `needs_decision` / `blocked`。
- 终态（`passed`/`failed`/`paused`）要复活，加 `--force`。
- 缺 `--owner` / `--next-action` 只警告；`--strict` 直接拒绝写入。
- 不想落盘先 `--dry-run`；机读加 `--json`。

通过：

```bash
fleetd report --task T01 --status passed --acceptance 3/3 --note "验收通过"
```

不通过：发返工任务书（§2.2），最多 2 轮；仍不过转 `needs_decision` 并给用户 2–3 个选项。

## 4. 每天怎么用

```text
早班
  1) fleetd overview          # 一屏：每个工作区在做什么、要不要你、下一步
  2) 有「等你回话」→ 先问用户（选项/推荐在 note 里），问完 report 回写
  3) fleetd next              # 只做 3 件：问用户 / 派卡
  4) 派：续派用 send，新任务用 spawn
  5) 收：worker 回合结束 → 验收 → report 写卡

晚班 / 交班
  6) fleetd brief             # 把输出直接当新会话第一条消息
  7) fleetd digest            # 自上次 digest 以来的完成/失败/阻塞变化
```

**禁止**凭记忆派卡：说不清「现在该问谁 / 该派谁」就先跑 `next`。

## 5. 常驻与清理

### 5.1 增量解析（DSH）

```bash
fleetd parse-reports                 # 扫今天的会话日志，upsert 汇报卡
fleetd parse-reports --watch         # 每 3s 一轮（常驻）
```

`--watch` 是给「解析规则常改」的场景用的；不需要常驻时用 cron/计划任务跑 `fleetd watch --once`。

### 5.2 生命周期

```bash
fleetd gc                    # 默认 dry-run：只归档 passed 超过窗口的卡
fleetd gc --apply            # 真写
fleetd archive --task T01    # 可逆归档
fleetd archive --task T01 --restore
fleetd sweep                 # 卡住/turn-end 检测（只读；--apply 只标 verifying）
fleetd patrol                # 阻塞/未上报/静默检测（--dry-run 不写账本）
```

`gc` 退出码：`0` 干净、`2` 有漂移、`3` 状态错误。**卡住检测不在 gc**：用 `sweep`（turn/end）与 `patrol`（阻塞/未上报/静默）。

## 6. 排障

| 现象 | 先查 |
|---|---|
| `send` 没反应 | bundle 是否加载；目标 session 是否在线；`fleetd log -n 20` |
| 卡片不更新 | CLI 与 bundle 的 `FLEET_HOME` 是否一致；`state.lock` 是否被别的进程占用 |
| `overview` 分组不对 | 卡片 `workspace` 是否为空；登记表是否指向同一路径 |
| `gc` 退出 2 | dry-run 列出可归档的 passed 卡；用 `--json` 看 plan |
| 卡住/静默 | `fleetd sweep --json` / `fleetd patrol --json`；`gc` 不负责这个 |
| `spawn` 超时 | bundle 是否在跑；`spawn-queue.jsonl` 是否被消费；`spawn-result.jsonl` 是否有错误 |
| Tracker 401 | `GITLAB_TOKEN`（或配置的变量名）是否有效；URL 是否是 API 根 |
| `review` 退出 3 | 没配 `review.py`；设 `FLEET_REVIEW_DIR` 或 config `review.dir` |

## 7. 不要做

- 不要手改 `state.json`：并发写会绕过锁；用 `fleetd report`。
- 不要在汇报里写本地绝对路径、token、真实会话 id。
- 不要把 `state/`、日志、`*.jsonl` 提交进 git。
- 不要让 worker 自行点部署/发布；只由总监工决定。
