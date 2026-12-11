# Fleet 下一阶段实施设计：fleetd report、边车自愈、清单（2026-11-28）

> **状态：设计稿 / 计划（非生效规则）** —— 不构成约束。生效规则只有 `orchestrator-protocol.md`、`fleet-operator-playbook.md`、`mr-aicr-protocol.md`。

> 目标：把「聊天文本解析」升级为显式结构化写入，把「重启后边车全丢」补成无人干预自愈，并给出可排期的实施清单。
> 边界：本文件只做设计与状态记录，不改运行中代码、不重启 DSH、不 push、不删现有 teammate。
> 关联：`docs/agent-teams-cutover.md`（定位与移除路线）、`docs/spawn-b2-design-20261127.md`（spawn 契约）、`docs/fleet-operator-playbook.md`（日常操作）、`requirements.md` §4.2。
> 状态（2026-11-28 验收）：核心写入与恢复链路已落地；唤醒接线、计划任务注册、UI、并发、接管、Teams 移除未落地，逐项见 §0。

## 0. 当前状态：已落地 / 未落地（2026-11-28 验收）

| 项 | 状态 | 证据 | 剩余动作 |
|---|---|---|---|
| N1 `fleetd report` | 已落地 | 提交 `9463f08`；`state.json` 已有 `source="fleetd-report"` 的卡（T06/T09/T10）；`--dry-run`/`--json` 可用 | 观察期后停用聊天汇报块 |
| N2 parser guard | 已落地 | `report-authority.json` + `parse-reports` 跳过 report 卡；回滚开关 `--overwrite-reported`（`tools/ROLLBACK.md`） | 无 |
| N3 边车自愈（脚本层） | 已落地 | `fleet-bootstrap.ps1` + `fleet_identity.py`；guard `verdict=ok`；watcher/watchdog/monitor 三个 identity 各 1 个活进程 | 登录计划任务注册 |
| spawn 契约 | 已落地 | `t90` → `session-735f2300…`；`spawn-result.jsonl` 记 `ok:true`；首条任务书回复 `ok`；`targets.json` 新增且旧 alias 未变 | DSH 升级后重跑 `agent-teams-cutover.md` §5 四条 |
| N4 唤醒 helper（代码+单测） | 已落地 | `waitForSessionCompletion` / `completionNoticeText` 在 `packages/dsh-fleet/src/index.ts`，5 个单测 | 接线（下一行） |
| N4 唤醒接线 | 未落地 | `report` 后不会自动唤醒主对话，仍靠人工查看/轮询 | 插件在 report 后调用 helper |
| 计划任务注册 | 未落地 | `schtasks /Query /TN "DSH-Fleet-Sidecars"` 返回找不到；bootstrap 的 `-Register` 未执行 | 用户执行 `-Register`（见 playbook） |
| N8 UI 展示 | 未落地 | 左栏只透传未知字段，不展示 `evidence`/`source`/`note` | 插件小改 |
| N7 并发队列 | 未落地 | 无 `FLEET_MAX_WORKERS`，`fleetd` 无 `queue` 子命令 | 先定排队/拒绝语义 |
| N6 接管（默认切换） | 未落地 | 规则已写进本文与 `agent-teams-cutover.md`，实际派活仍需按新规则执行并观察 | 连续 2 周无回退使用 |
| N9 Agent Teams 移除执行 | 未落地 | `briefing` / `orchestrator-protocol` / `AGENTS` 仍含 Teams 指令 | P3 执行，保留回退文档 |

**读法**：`已落地` = 今天有真实回执或在线运行证据；`未落地` = 代码/配置/流程仍缺一段，文档不得写成已完成。`fleetd queue` 目前不存在，查排队状态只能用 `status`/`targets`/插件左栏（见 playbook §5）。

## 1. `fleetd report`：用命令替代聊天汇报解析

### 1.1 动机

现链路：主对话输出固定 markdown 汇报块 → `fleetd.py parse-reports --watch` 扫会话日志解析 → 写 `state.json`。
问题：契约藏在自然语言里（必须 `**汇报 · Txx**` 抬头、字段顺序/枚举靠约定），写错即丢卡或错状态；主对话还要为「可解析」牺牲表达。
目标：主对话（或任意脚本）用一条命令写结构化结果；解析器只作为旧会话兜底。

**状态（2026-11-28）：已落地。** `fleetd report` 已是新任务的汇报写入口；`parse-reports` 遇到 `source="fleetd-report"` 的卡会跳过，只兜底旧会话。

### 1.2 参数草案

```text
python tools/fleetd.py report --task T07 --status verifying \
    --acceptance 3/5 --note "AICR 0 blocking，等 pipeline" \
    --evidence D:\local-review\evidence-t07-r3\review.json \
    --evidence D:\local-review\evidence-t07-r3\review.md \
    [--title "MCP 权限配置页 #4036 MR"] [--worker session-…] [--round 2] \
    [--reporter session-…] [--json] [--dry-run]
```

| 参数 | 必填 | 规则 |
|---|---|---|
| `--task Txx` | 是 | 归一化为大写；`^[A-Za-z]+-?\d+$`（与解析器 taskId 同规则） |
| `--status` | 是 | 接受中文/英文枚举，见 1.3 映射；未知词直接报错，不落盘 |
| `--acceptance N/M` | 否 | N=通过项、M=总项，0≤N≤M，落 `{passed:N, failed:M-N}`；省略则保留旧值 |
| `--note` | 否 | ≤2000 字；落 `task.note` + `noteAt`，不进汇报正文 |
| `--evidence PATH` | 否（可重复） | 证据路径（文件/目录），去重、上限 20 条；落 `task.evidence=[{path,recordedAt}]`；不复制内容 |
| `--title` | 否 | 新任务必填（缺省用 task id）；已有任务省略则保留原标题 |
| `--worker ALIAS\|session-…` | 否 | alias（`targets.json`）或真实会话 id；不能等于 reporter；省略保留旧绑定；`--worker ""` 显式解绑 |
| `--round N` | 否 | 正整数；省略保留旧值（新任务默认 1） |
| `--reporter session-…` | 否 | 默认 `state.commanderSessionId`；两者都没有则报错（不猜） |
| `--json` / `--dry-run` | 否 | 机器可读输出 / 只打印将写入的 task，不落盘 |

退出码沿用 fleetd 约定：0 成功；1 参数/校验错误（不写 state）；2 命令行用法错误（argparse）；3 state 不可写/锁超时。

### 1.3 状态映射（与 parse-reports 对齐）

| 输入（中/英） | 内部枚举 |
|---|---|
| 进行中 / 执行中 / running | `running` |
| 验收中 / 评审中 / verifying | `verifying` |
| 已完成 / 已通过 / 通过 / passed | `passed` |
| 失败 / 无法通过 / 中断 / failed | `failed` |
| 已暂停 / 暂停 / paused | `paused` |
| 未通过 / 返工 / rework | `rework` |
| 待拍板 / 需决策 / needs_decision | `needs_decision` |

终态保护：`passed/failed/paused` → 再次写 `running/verifying` 需显式 `--force`，防止误复活旧卡。

### 1.4 写入 state.json 的规则

1. **并发安全**：复用边车既有机制——`state.lock` 跨进程锁 + 读改写 + 原子 `tmp + rename`；读到的 `version` 必须为 1/2（v2 写入）。
2. **按 id upsert**：只改命令显式给出的字段，其余字段（`workspace`、`hiddenSessions`、`briefings`、`lastEventSeqBySession`）原样保留；新任务按 `requirements.md` §3 的 `FleetTask` 形状补齐。
3. **来源标记**：写 `task.source="fleetd-report"`、`task.reportedAt=now`；主对话汇报块解析产生的卡保持无该字段，便于迁移期区分。
4. **reporter 绑定**：`reporterSessionId` 默认当前主会话；任务卡「会话」列与列表按 worker 展示，reporter 只用于审计。
5. **updatedAt**：任务与文件级 `state.updatedAt` 都刷新；不改 `lastEventSeqBySession`（显式报告没有会话事件序号）。
6. **幂等**：同一 `--task` 且 status/acceptance/note 完全相同的重复写入，60 秒内可只刷新 `reportedAt` 不重写文件（实现可先不做，行为等价）。
7. **证据校验**：路径不存在时默认**警告但仍记录**（便于跨机/离线），`--strict-evidence` 才报错退出。
8. **审计**：`~/.dsh/dsh-fleet/state.json.bak-<ts>-report` 保留最近 5 次写前备份（可选，低成本）。

### 1.5 与 parse-reports 的兼容 / 迁移

**兼容性**：`report` 写出的 task 与解析器完全同构（现有插件无需改）；`source/reportedAt/note/evidence` 为新增字段，插件已透传未知字段（`src/client.ts` 注释与实现）。

**冲突规则（迁移期）**：两者都按 task id upsert，后写覆盖先写——不能简单并存。推荐：

- **阶段 A（双轨观察，1 周）**：主对话仍按旧格式汇报；同时用 `report` 写同一任务做对比（`--dry-run` 先比对结果），确认字段一致。
- **阶段 B（report 为主）**：主对话停止发 Txx 汇报块，改用 `fleetd report`；`parse-reports --watch` 保留但**跳过 `source=="fleetd-report"` 的任务**（`--respect-report` 默认开），避免旧块回写。该规则已实现（N2）。
- **阶段 C（收口）**：`parse-reports` 仅作兜底（旧会话/历史日志），默认不再对活跃任务写状态；文档与简报只保留 `fleetd report`。
- **回滚**：`report` 只是 additive 写；停用后解析器恢复全量写；`state.json` 从写前备份恢复。

## 2. 边车自愈：机器重启后无人干预恢复

> 状态（2026-11-28）：脚本层已落地（`fleet-bootstrap.ps1` + `fleet_identity.py`，guard `verdict=ok`）；Windows 登录计划任务尚未注册，重启后仍需手动跑一次 bootstrap。见 §0。

### 2.1 现状与缺口

- 三个进程：`fleetd.py parse-reports --watch`、`fleet_health_monitor.py --interval 90`、`sidecar-watchdog.py`。
- `sidecar-watchdog.py` v2 只守护 **sidecar**（心跳 `fleetd-watch.out.log` + `parse.lock` holder），不守护自己与 health monitor；三者都随机器重启消失（2026-11-27 实测，重启后卡片冻结）。
- 现有资产：watchdog 单实例锁 `watchdog.lock`、monitor pidfile、guard/lint 巡检、`fleetd-watch.out.log` 心跳。

### 2.2 方案 A：DSH 插件 onStart 拉起

插件在宿主生命周期钩子（`onStart`/`ready`，以插件 API 为准）里以 detached 方式启动 `fleet-bootstrap.ps1`（或直接 watchdog），由 bootstrap 再拉起 monitor。

- 优点：随 DSH 启动，零额外安装；DSH 重启即自动恢复。
- 缺点：依赖插件 API 能拉起子进程（该 API 尚未 spike）；DSH 未启动时无 sidecar；插件热重载可能重复拉起，必须用 `watchdog.lock`/monitor pidfile 做单实例。
- 结论：适合作为**补充兜底**，不适合作为唯一方案。

### 2.3 方案 B：Windows 计划任务（登录触发）+ bootstrap 脚本

`tools/fleet-bootstrap.ps1`（已实现；含身份层与 `-Register` 登录自启注册）：
1. 若 `sidecar-watchdog.py` 已在跑 → 跳过；否则以 detached + hidden 启动（写 `bootstrap.log`）。
2. 若 monitor pidfile 对应进程不在 → 启动 `fleet_health_monitor.py --interval 90`。
3. watchdog 按既有逻辑探测 sidecar（2 个确认 down 周期后拉起），因此 30–90 秒内三进程齐活。
4. 所有启动都走现有单实例锁/pidfile，重复执行无副作用。

安装（一次性，普通用户权限，需用户执行）：

```powershell
schtasks /Create /TN "DSH-Fleet-Sidecars" /SC ONLOGON /RL LIMITED `
  /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File D:\dsh-fleet\tools\fleet-bootstrap.ps1" /F
```

- 优点：不依赖插件 API；覆盖机器重启（用户登录后）；复用现有 watchdog 心跳/锁，实施量小。
- 缺点：`ONLOGON` 要等用户登录；如要登录前恢复，需 `ONSTART` + 服务账户（成本更高，暂不做）。
- 备选简化：把同样命令放进 Startup 文件夹快捷方式（免 schtasks，但更难审计/删除）。

### 2.4 推荐

**方案 B 为主 + 方案 A 作为后续增强**：B 立即满足「机器重启后无人干预恢复」，不依赖尚未 spike 的插件拉进程能力；A 在插件 API spike 通过后加上，覆盖「DSH 自行重启但未重登」的场景。两者共用 bootstrap，避免两套启动逻辑。

### 2.5 验收口径（重启实测）

1. 重启并登录后 ≤120s：`python tools/fleet_sidecar_guard.py --json` → `verdict=ok`；
2. 三个进程各 1 个（无重复），`fleetd-watch.out.log` 持续增长（心跳 <10s）；
3. `health-monitor.jsonl` 有新行，`state.json` 随汇报/`report` 持续更新；
4. 连续 3 天无人干预无异常告警。

**已验收部分（2026-11-28）**：bootstrap 幂等拉起 3 个 sidecar；`fleet_sidecar_guard.py --json` → `verdict=ok`，三个 identity 各对应 1 个活进程。**未验收**：登录计划任务（尚未注册），重启后靠手动 bootstrap 恢复。

## 3. 实施清单（优先级 / 预估 / 风险）

> 逐项状态见 §0；下表保留原优先级/预估，不再重复标注。

| # | 事项 | 优先级 | 预估 | 依赖 | 风险 |
|---|---|---|---|---|---|
| N1 | `fleetd report` 命令 + 单测（参数/映射/atomic/校验） | P0 | ~250 行 Python，2–3h | state schema | 与解析器双写冲突；state 字段兼容 |
| N2 | parse-reports 尊重 `fleetd-report`（跳过/`--force` 覆盖） | P0 | ~60 行，1h | N1 | 误跳过旧卡；需回滚开关 |
| N3 | 边车 bootstrap + 计划任务 + README | P0 | ~80 行 PS1 + 安装文档，1–2h | watchdog v2 | 重复拉起（已有锁兜底）；权限 |
| N4 | 完成后唤醒：report 后触发插件刷新/主对话提示 | P1 | 插件小改，0.5d | N1、插件轮询 | 插件刷新时机；避免重复唤醒 |
| N5 | spawn 契约验收（读 DSH 源码子任务结论 → 4 条端到端） | P1 | 1–2d（含重启窗口） | 源码调查结论 | 宿主 API 变动；需人工重启 DSH |
| N6 | 主对话默认切 fleetd spawn（briefing/protocol 更新） | P1 | 文档 + 小改，0.5d | N5 | 不按新规则执行会继续双轨、漏派 |
| N7 | 并发上限可配（`FLEET_MAX_WORKERS`，默认 3） | P2 | ~40 行，0.5d | N1 | 排队/拒绝语义要与协议一致 |
| N8 | 看板展示 evidence/source/note（插件） | P2 | 小改，0.5d | N1 | 字段未知兼容 |
| N9 | 移除 Agent Teams 指令（briefing/orchestrator/AGENTS） | P2 | 文档，0.5d | N5+N6 稳定 2 周 | 回退路径要保留 |

风险总线：DSH 版本升级破坏插件/会话契约（每次升级重跑 N5）；双写冲突未按 N2 收口会错卡；自愈方案若只做 A 会在 DSH 未启动/未登录时无 sidecar；并发上限若在派发侧实现，需同时约束主对话与脚本入口。

## 4. 明确不做（本阶段）

- 不重造 agent loop、不替换 DSH 原生会话页面；
- 不自动批准权限、不自动合并/发布；
- 不新增第二套任务存储（仍以 `state.json` 为唯一事实源）；
- 不在本阶段删除现有 teammate 或关闭 Agent Teams 入口。

## 5. 待定

> 已确认（2026-11-28）：spawn 会话契约字段见 `spawn-b2-design-20261127.md` §2。

- `fleetd report` 是否保留 `--acceptance N/M` 之外的逐条验收模式（可二期加 `--check "1:✅"`）；
- 计划任务用 `ONLOGON`（推荐）还是 `ONSTART`（需服务账户）；
- 报告触发唤醒用插件轮询（5s）还是宿主事件（更实时，但依赖 API）；
- 并发队列的排队/拒绝语义（N7）与 `fleetd queue` 是否单独做子命令。
