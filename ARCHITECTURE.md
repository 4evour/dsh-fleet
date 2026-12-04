# fleetcord 架构

## 1. 三层内核

```
┌────────────────────────────────────────────────────────────────────┐
│ L3  CLI（唯一入口）                                                  │
│     report / status / targets / register / send / spawn / watch /   │
│     gc / archive / digest / brief / next / overview / patrol        │
│     只做参数解析、退出码与 --json 输出                               │
├────────────────────────────────────────────────────────────────────┤
│ L2  适配器（Ports & Adapters，全部可替换、可关闭）                     │
│     Runner   : spawn / prompt / tail / state     ← 执行体             │
│     Tracker  : mr / pipeline / branch            ← 外部对象事实        │
│     Notifier : stdout / jsonl / webhook（后两者 v0.2）                 │
├────────────────────────────────────────────────────────────────────┤
│ L1  内核（纯 Python，无网络、无宿主、无平台字样）                      │
│     任务卡模型与状态机 · 汇报解析 · 事件 diff 与游标 · 生命周期规则     │
│     视图渲染（overview/brief/next/digest）· 状态存储（原子写＋锁）      │
└────────────────────────────────────────────────────────────────────┘
```

一句话边界：**L1 不认识 DSH、不认识 GitLab；L2 是唯一的「外部世界」；L3 只做参数与输出。**

当前实现把 L1/L2 放在 `tools/` 里，以模块而不是独立包的方式组织：

| 模块 | 层 | 职责 |
|---|---|---|
| `tools/fleetd.py` | L1+L3 | 任务卡、视图、DSH 文件桥、CLI |
| `tools/fleet_events.py` | L1 | 只把「值变化」变成事件，游标持久化 |
| `tools/fleet_lifecycle.py` | L1 | gc、归档、静默判定 |
| `tools/fleet_adapters/gitlab.py` | L2 Tracker | 只读 MR / pipeline / head 事实 |
| `tools/fleet_targets.py` | L3 | 校验 / 生成本机 `state/fleet_watch/targets.json`（运行时配置，不进仓库） |
| `packages/fleetcord` | L2 Runner + UI | DSH 宿主侧文件桥与客户端面板 |

## 2. 任务卡

一张卡是一个 JSON 对象，存在 `<FLEET_HOME>/state.json` 的 `tasks` 数组里：

```json
{
  "id": "T01",
  "title": "把登录回调的 401 修掉",
  "workspace": "D:\\work\\repo-a",
  "workerSessionId": "session-00000000-0000-0000-0000-000000000001",
  "acceptance": { "passed": 2, "failed": 1 },
  "round": 2,
  "status": "verifying",
  "owner": "lead",
  "next_action": "把失败点发回 worker（第 3 轮）",
  "note": "第 2 轮：单元测试过，集成测试 1 项未过",
  "evidence": [{ "path": "evidence/t01/pytest.log", "recordedAt": "2026-01-01T10:00:00+08:00" }],
  "archivedAt": null
}
```

### 2.1 状态机

```
queued ──派发──▶ dispatched ──worker 开始──▶ running
   ▲                                          │
   │                                     回合结束
   │                                          ▼
   └────rework◀──不通过──────────────  verifying
                                              │
                            通过 ─▶ passed ─▶ 归档
                                              │
                需决策/权限 ─▶ needs_decision ─▶ 用户回答 ─▶ running
                                              │
                超过返工上限 ─▶ failed ─▶ 升级
```

规则：

- 返工上限默认 2 轮；第 3 轮失败转 `failed` 或 `needs_decision`，必须汇报。
- 同一 worker 同时只跑一个任务；新任务排队。
- 终态卡超过 `archiveHours`（默认 24h）自动归档；归档是可逆的折叠，不删数据。

### 2.2 写入契约

`fleetd report` 只改「本次命名的字段」，其余字段与文件里其它 key 原样保留。写路径：

1. 取 `state.lock`（Windows `msvcrt` / POSIX `flock`）；
2. 读当前字节，解析；
3. 合并本卡字段；
4. 原子写（同目录 tmp + rename），并带「乐观重读」保护：期间被别的进程改写则不覆盖，返回冲突；
5. 退化路径：`--dry-run` 只打印；`--strict` 缺 `owner` / `next_action` 直接拒绝。

`report-authority.json` 记录「这张卡由 CLI 写入」的镜像，宿主重建卡片后仍能还原 `workspace` / `waiting_on` 等字段。

## 3. 事件层

事件层解决的是「同一个外部对象，值没变就不要重复叫醒人」：

```json
{
  "object": "mr:acme/api!12",
  "kind": "review|pipeline|head|worker",
  "from": "通过",
  "to": "打回",
  "head": "abc12345",
  "at": "2026-01-01T10:00:00+08:00",
  "evidence": "note 42 阻塞 1 建议 2"
}
```

- `diff_facts(state, facts)` 比较本次 facts 与该 object 的上次快照；值不变 → 不出事件。
- 首轮只建基线；`replay=True` 才把现状全部当事件回放。
- 游标持久化在 `events_state.json`；`fleetd watch` 用它做去重，避免每个轮询周期重复通知。

## 4. DSH 是第一个 Runner

DSH 的三件事是三种机制，fleetcord 用文件桥把它们压成 Runner 的四个动词：

| 动词 | DSH 实现 |
|---|---|
| `spawn` | 往 `spawn-queue.jsonl` 追加请求；bundle 侧消费并追加 `spawn-result.jsonl` |
| `prompt` | 往 `relay-queue.jsonl` 追加一行；bundle 侧注入目标会话 |
| `tail` | 按帧增量读 `session.v4.jsonl.zstd`，只取尾部事件 |
| `state` | 由会话日志的 `turn/end` 与心跳推断 running/idle/ended/missing |

文件桥的好处：CLI 升级不需要重启宿主；坏处：投递是「至少一次」，所以需要 `report-notify.jsonl` 去重账本与死信队列。

**DSH 不是内核**：任务卡、事件 diff、视图渲染都能在没有 DSH 的环境里跑；`send` / `spawn` / `parse-reports` 才需要 DSH home。

## 5. Bundle（`packages/fleetcord`）

```
cordis.patch.yml   → 把 fleetcord 插进 profile 的 layer stack
src/index.ts       → 宿主半：HTTP 路由、relay/spawn 文件桥、session/event
src/client.ts      → 浏览器半：任务板、会话列表、总监工面板
lib/, client/      → 已提交的构建产物（DSH 直接加载，不需要构建）
scripts/build.mjs  → 生成 briefing + 编译两半 + --check 字节比对
```

`src/briefing.generated.ts` 的唯一事实源是仓库根目录的 `docs/briefing-commander.md`；改简报只改文档，再跑构建。

## 6. 数据流（一次验收）

```
worker 回合结束
  → bundle/CLI 读会话日志尾部（tail）
  → fleetd report --task T01 --status verifying --acceptance 2/3
  → state.json（原子写） + report-authority.json
  → fleetd brief / overview 读 state.json + 会话尾部 + tracker facts
  → 下一轮：通过 → passed；不通过 → rework（同一 worker）
```

外部事实（MR 评审、pipeline、head 关系）由 Tracker 只读采集成 `facts`，经事件层 diff 后只把变化写进通知账本；不做写操作、不自动批准。

## 7. 扩展点

- 新 Runner：实现 `spawn / prompt / tail / state` 四个动词，注册进 CLI 的 runner 选择。
- 新 Tracker：实现 `facts(spec, repo, ...) -> dict`，返回统一 schema；GitHub 在 roadmap。
- 新 Notifier：实现 `send(target, text, key)`；v0.1 只有 stdout/JSONL 账本。
