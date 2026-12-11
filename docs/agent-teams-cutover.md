# Agent Teams 收口：Fleet 定位与移除路线（2026-11-28）

> **状态：设计稿 / 计划（非生效规则）** —— 不构成约束。生效规则只有 `orchestrator-protocol.md`、`fleet-operator-playbook.md`、`mr-aicr-protocol.md`。

> 用户拍板：**Fleet 下一阶段优先优化，逐步移除 Agent Teams**，吸收其精髓（命名 worker、独立上下文、发消息/唤醒、任务看板、完成后汇报、并发上限）。
> 状态（2026-11-28 更新）：**P2 已具备条件**。`fleetd spawn` 已真实建独立 DSH 会话（`t90` → `session-735f2300…`，首条任务书回复 `ok`），`fleetd report` 与边车自愈脚本已上线。本文由设计稿转为**派发规则**：新任务默认走 Fleet 会话，Agent Teams 降为故障回退。

## 0. 切换判定（2026-11-28 起生效）

| 场景 | 默认动作 |
|---|---|
| 新任务、需要新 worker | `fleetd spawn <alias> --cwd <目录> --title "<标题>" --prompt-file <任务书>`，建独立 DSH 会话 |
| 已有 worker 续派/返工 | `fleetd send <alias> "<任务书或返工说明>"` |
| Fleet spawn 不可用 | Agent Teams 临时救火，仅限 §0.2 两种情形 |
| 需要超过 8 个并行 worker | 直接 spawn Fleet 会话；不受 8 人上限约束 |

**判定顺序**（不要反过来）：

1. 先试 `fleetd spawn`；退出 0 即默认通道成功，不再开 teammate。
2. 退出 3/5 先读 `spawn/<code>` 与宿主/会话状态，能修就修，不立即回退。
3. 只有退出 4（宿主未排空：DSH 未运行、插件未部署或未重启）或正在救火的事故，才允许用 Agent Teams。
4. 用 Agent Teams 必须在任务 note 里写原因与持续时间；故障恢复后回到 Fleet，不长期双轨。

### 0.1 8 人上限只属于 Agent Teams

- Agent Teams 的 8 个名额是 **teammate 名额**；Fleet worker 是独立 DSH 会话，不占该名额，也没有 8 个上限。
- 不要因为「Teams 满了」而拒绝或推迟任务；改为 `fleetd spawn`。
- 现有 teammate 只减不增，用完即弃，不再新开。

### 0.2 Agent Teams 仅限两种用途

1. **Fleet spawn 不可用**：DSH 未运行、插件未部署/未重启、宿主 API 不兼容。
2. **临时救火**：需要立即有人接手，而修复 spawn 链路会错过处置窗口。

除此之外不新开 teammate；能用 `fleetd send` 续派的，不新建会话。

## 1. 决策与边界

- Agent Teams 是**过渡方案**，不是架构依赖；Fleet 不把 8 个 teammate 名额当约束（已写入 `requirements.md` §4.2 第 4 条）。
- **默认委派规则已切换**为 Fleet 自建会话（本文 §0 起生效）；实际接管按 P2 观察期推进，进度见 `fleet-next-phase.md` §0；不再基于 Agent Teams 设计新功能。
- 目标终态：**只保留 DSH 原生会话**，Fleet 负责登记、调度、归集、恢复——不重造 agent loop，不替代 DSH 原生会话页面。
- 本阶段只做文档与操作规则；不重启 DSH、不改运行中代码、不 push、不删现有 teammate。

## 2. Fleet 的定位：任务桥梁 + 会话调度层

主对话仍是用户与子对话之间的桥梁（四件事：整理需求 → 拆任务 → 派发 → 验收汇报，见 `requirements.md` §4.1）。在此之上，Fleet 作为**会话调度层**承担四项职责：

| 职责 | 内容 | 现状落点 |
|---|---|---|
| **任务登记** | 任务卡（id/title/workspace/worker/reporter/status/round/acceptance）落盘并可查询 | `state.json` + 插件左栏 |
| **会话调度** | 建会话、命名 alias、投递任务、唤醒/续跑、并发排队 | `fleetd spawn`（已实测）、`fleetd send`、`targets.json`；并发排队未落地 |
| **汇报归集** | 把 worker 结果收敛成任务状态与证据，主对话只读结论与证据路径 | `fleetd report`（已上线，新任务优先）；`parse-reports` 兜底旧会话/未迁移任务 |
| **可恢复** | 机器/DSH 重启后任务表、会话绑定、边车自动恢复 | `state.json` + `fleet-bootstrap.ps1`（登录计划任务尚未注册） |

不变量：

1. 所有会话都是 DSH 原生会话；Fleet 不持有第二套会话实现。
2. 一个任务绑定一个 worker 会话（`workerSessionId` 一对一）；换人必须显式改绑（`fleetd report --worker`）并留痕。
3. 主对话不做执行（不改代码/不跑长命令/不查数据），派发与验收是唯一动作面（`briefing-commander.md`「角色边界」）。

## 3. 移除路线（三阶段，带门禁）

```text
P1 并存（已完成，2026-11-27）
  Agent Teams 与 fleetd spawn 并存
  ├─ 新任务优先走 fleetd spawn；teammate 只减不增
  ├─ 现有 teammate 用完即弃，不再新开
  └─ 门禁：以 spawn 契约为切换前提（2026-11-28 已满足）；P1 期间保留 Agent Teams 作为稳定回退

P2 接管（已具备条件，2026-11-28 起）
  ├─ 主对话默认用 fleetd spawn 建 worker；Agent Teams 仅按 §0.2 故障回退
  ├─ fleetd report 成为汇报唯一新写入口；parse-reports 降级兜底
  ├─ 边车 bootstrap 已上线，重启后可恢复（登录计划任务注册待做）
  └─ 门禁：连续 2 周无回退使用、任务卡/汇报无丢失，才允许进 P3

P3 移除（稳定期后）
  ├─ 从 briefing / orchestrator-protocol / AGENTS 说明中移除 Agent Teams 指令
  ├─ 删除仅服务于 Agent Teams 的兼容逻辑
  └─ 终态：Fleet 调度 + DSH 原生会话
```

退出/回滚条件：任一阶段出现任务丢失、无法唤醒、状态错乱 → 回到上一阶段；P2/P3 不删除回退文档与 `parse-reports` 兜底能力。

## 4. 要吸收的 Agent Teams 能力（映射到 Fleet）

| 能力 | Agent Teams 做法 | Fleet 目标契约 | 状态 |
|---|---|---|---|
| **命名 worker** | teammate 有名字 | `targets.json` alias（`t07` 等），`fleetd register/spawn` 维护；alias 稳定、可枚举 | 已有 |
| **独立上下文** | 每个 teammate 独立上下文 | 每个 worker = 独立 DSH 会话；任务书自包含（`orchestrator-protocol.md` §3.1） | 已实测（t90） |
| **每任务一 worker** | teammate 承载任务 | `task.workerSessionId` 一对一；换人用 `report --worker` 显式改绑 | 规则已定 |
| **发消息 / 唤醒** | send / 唤醒 teammate | `fleetd send`（relay 1.5s 注入、离线约 30 分钟重试、at-least-once）；无独立 `resume` 子命令 | 已有 |
| **完成后唤醒** | 完成事件通知父会话 | helper `waitForSessionCompletion` / `completionNoticeText` 已实现并有单测；**尚未接线到 report 流程** | 部分落地 |
| **任务看板** | teammate 列表/状态 | `state.json` + 插件左栏（卡片/状态过滤/实时详情） | 已有 |
| **完成后汇报** | teammate 结果回传 | `fleetd report` 写结构化任务卡；交付摘要只给结论/证据路径 | 已上线 |
| **并发上限** | teammate 名额上限 | **未实现**：曾设想 `FLEET_MAX_WORKERS`（默认 3），代码中不存在；并发由 lead 自行控制，不是生效规则 |

## 5. 会话契约：已验收（2026-11-28）

spawn 的宿主侧依赖（`sessionController.create/resolveAgent/rename/prompt`）与文件桥队列已实现并在真实宿主验收：

| # | 契约验收点 | 结果与证据 |
|---|---|---|
| 1 | `fleetd spawn` 退出 0，`targets.json` 新增 alias 且原有 alias 不变 | 通过：`t90`，`spawn-result.jsonl` 记 `ok:true` |
| 2 | 命名会话可寻址，首条任务书真实收到 | 通过：标题 `[T90] Fleet 契约验收`；`fleetd status` 显示 `t90 last=turn/end ok`；GUI 渲染未单独截图 |
| 3 | worker 结果能被主对话读取并产出任务卡状态/汇报 | 通过：`fleetd report` 已写出 `source="fleetd-report"` 的卡（T06/T09/T10） |
| 4 | 唤醒休眠会话、并发上限排队两条路径可复现 | 部分：`send` 可投递离线会话；**唤醒接线与并发排队未落地** |

结论：**spawn 主链路（建会话 + 命名 + 首条投递 + 可寻址）已验收**，可以作为 P2 默认通道；唤醒接线、并发排队仍是 P2 观察期内的缺口。

## 6. 风险

- DSH 客户端/宿主 API 非稳定公开契约，升级可能破坏 spawn 与插件；升级后必须重跑 §5 契约验收。
- 双轨期两套写入口（汇报块解析 vs `fleetd report`）可能互相覆盖 → 已由 `report-authority.json` + `--overwrite-reported` 收口，但回滚窗口内仍要盯 `skipped_report_source`。
- 机器重启后边车全丢（2026-11-27 已实际发生）→ bootstrap 已能恢复，但**登录计划任务尚未注册**，重启后仍需手动跑一次。
- alias 泄漏/重复、会话绑定失效（旧卡曾出现 worker uuid 写错）需靠 `fleetd report` 的校验与 `fleet_sidecar_guard`/`fleet_state_lint` 巡检兜住。
- 回退到 Agent Teams 若不写 note，会变成长期双轨；P2 门禁必须看「无回退使用」的连续性。

## 7. 关联文档

- `requirements.md` §4.1（主对话职责）、§4.2（P0 自建子对话，名额已定）
- `orchestrator-protocol.md` §1.1（角色边界）、§3.1（消息契约）
- `briefing-commander.md`（角色边界与工具面）
- `spawn-b2-design-20261127.md`（B′ 文件桥 spawn 接口与验收）
- `fleet-next-phase.md`（已落地/未落地状态、`fleetd report`、边车自愈、实施清单）
- `fleet-operator-playbook.md`（派活/上报/恢复/验收的日常操作）
