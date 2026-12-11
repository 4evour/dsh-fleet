# Fleet 自建子对话并接管（方案 B′）设计与接口

> **状态：设计稿 / 计划（非生效规则）** —— 不构成约束。生效规则只有 `orchestrator-protocol.md`、`fleet-operator-playbook.md`、`mr-aicr-protocol.md`。

- 日期：2026-11-27
- 状态：源码 + 单测完成，**等待统一部署**（重启 DSH 一次才生效）
- 目标：`fleetd spawn <alias> --cwd DIR --title TITLE --prompt TEXT` 一条命令完成
  「建会话 → 等可寻址 → 写 targets.json → 投递首条任务书 → 输出 session id」。

## 1. 为什么是文件桥（不是 HTTP）

`/fleet/api/*` 全部经过 `ctx.connection.requestRejection`，请求必须带 GUI 的签名 cookie；
launch token 只存在于宿主进程内存/Electron IPC，不落盘，所以 `fleetd.py` 这类本地 CLI 拿不到。

可行路径：在 **dsh-fleet host 插件**里放一个文件队列，由插件在宿主进程内调用内部
`sessionController` 服务建会话。插件与 CLI 通过文件交换请求/结果，与现有 relay 队列
（`relay-queue.jsonl`/`relay-log.jsonl`）同一信任级，但**文件独立**，互不影响。

```
fleetd spawn ──append──> spawn-queue.jsonl
                              │  (host plugin drains every 800ms)
                              ▼
                   sessionController.create({sessionId, cwd})
                              ▼  resolveAgent(sessionId)
                              ▼  rename({sessionId, title})       [sessionTitle]
                              ▼  prompt({sessionId, content, requestId})
                              ▼
fleetd <──read── spawn-result.jsonl ──等日志可寻址──> register_alias → tools/targets.json
```

先例：`dsh-schedule` 在宿主内用
`ctx.get('sessionController').create({sessionId, cwd, agentPreset})` →
`ctx.waterfall('schedule/resolve-agent', sessionId, ...)` →
`ctx.get('sessionTitle').rename(agent.session, title)` →
`agent.followup(createUserMessage(...))`（asar `dsh-schedule/lib/index.js:1499-1506`、`:1381-1393`）。
本实现沿用同一组公开服务方法，但用 `controller.resolveAgent/rename/prompt`，不直接拼 Agent 消息。

## 2. 文件与格式

目录：`<DSH_HOME>/dsh-fleet/`（默认 `C:\Users\<user>\.dsh\dsh-fleet\`）。

| 文件 | 写入方 | 读方 | 用途 |
|---|---|---|---|
| `spawn-queue.jsonl` | `fleetd spawn`（append） | host 插件 | 新建请求，一行一个 JSON |
| `spawn-queue.processing.jsonl` | host 插件 | host 插件 | 原子 rename 出来的批次；崩溃后回灌 |
| `spawn-result.jsonl` | host 插件（append） | `fleetd spawn`（按 offset 读新行） | 每个请求一行结果 |
| `spawn-dead.jsonl` | host 插件 | 人工排查 | 无法解析/没有 id 的行 |

### 2.1 队列行（请求）

```json
{
  "id": "spawn-20261127-151117-2018b608",
  "alias": "t16",
  "cwd": "D:\\dsh-fleet",
  "title": "T16 新子对话",
  "prompt": "任务书正文……",
  "sessionId": "session-b3943493-4596-4645-9f2f-6a8653886085",
  "createdAt": "2026-11-27T15:11:17+08:00"
}
```

| 字段 | 必填 | 约束 |
|---|---|---|
| `id` | 是 | 1..128 字符；`fleetd` 自动生成；同时用于 prompt 幂等键 `fleet-spawn-<id>` |
| `alias` | 是 | 1..32，`[a-z0-9][a-z0-9_-]{0,31}`（小写）；只用于结果回显与 fleetd 写 targets |
| `cwd` | 否 | 绝对路径；必须已存在且是目录，否则 `spawn/cwd-not-found`；省略用宿主默认 cwd |
| `title` | 否 | 1..200 字符；走 `sessionTitle.rename` |
| `prompt` | 是 | 去空白后非空，≤ 64 KiB（65536 字符）；首条任务书 |
| `sessionId` | 否 | 1..128，建议 `session-<uuid>`；`fleetd` 总会带，用于重试幂等 |
| `createdAt` | 否 | 原样回显为 `requestedAt` |

### 2.2 结果行

成功：

```json
{
  "id": "spawn-20261127-151117-2018b608",
  "alias": "t16",
  "ok": true,
  "sessionId": "session-b3943493-4596-4645-9f2f-6a8653886085",
  "title": "T16 新子对话",
  "agentPreset": "danger-full-access",
  "requestedAt": "2026-11-27T15:11:17+08:00",
  "completedAt": "2026-11-27T15:11:18+08:00"
}
```

失败：`ok:false`，带 `code` 与 `message`；建会话之后失败的还带 `sessionId`。

### 2.3 失败码（稳定值）

| code | 含义 | 宿主侧是否可能已有会话 |
|---|---|---|
| `spawn/invalid-request` | 字段缺失/类型错/超长 | 否 |
| `spawn/cwd-not-found` | `cwd` 不存在/不是目录 | 否 |
| `spawn/unsupported-host` | 宿主没有 `sessionController` 或缺少 create/resolveAgent/rename/prompt | 否 |
| `spawn/create-failed` | `sessionController.create` 抛错（如 `session/conflict`/`session/agent-busy`） | 否 |
| `spawn/resolve-failed` | create 后 resolveAgent 抛错 | 是 |
| `spawn/rename-failed` | rename 抛错（标题未生效） | 是 |
| `spawn/prompt-failed` | prompt 被拒/抛错（首条任务书未确认） | 是 |
| `spawn/timeout` | 某一步超过 120s | 视步骤而定 |
| `spawn/internal` | 未归类的宿主异常 | 视步骤而定 |

宿主只把「解析不了的行/没有 id 的行」写 `spawn-dead.jsonl`；其余所有失败都写结果行，
保证 `fleetd` 能拿到明确错误而不是无限等待。

## 3. host 插件行为

- 由 `ctx.inject(['sessionController'], ...)` 注册；宿主没有该服务时**不排空队列**（旧宿主行为）。
- 每 800ms 一次：把 `spawn-queue.jsonl` 原子 rename 为 `spawn-queue.processing.jsonl`，
  逐行处理；结束后写 `spawn-result.jsonl` 并删除 processing。崩溃留下的 processing 下一拍回灌。
- 单进程串行（`spawnDrainInFlight`），不会两个 drain 交叉。
- 每步 120s 超时（`withSpawnTimeout`），避免宿主卡死时队列永久占住。
- 至少一次：重试同一 `id` 时，`create` 复用同 id 的空白会话，`prompt` 的
  `requestId='fleet-spawn-<id>'` 由 controller 去重（`hasPromptRequest`）。
- 宿主日志：成功不打印；失败打印 `[dsh-fleet] spawn <id> failed (<code>): <message>`。

## 4. fleetd 命令签名

```text
python D:\dsh-fleet\tools\fleetd.py spawn <alias>
    --cwd <目录> --title <标题>
    (--prompt <任务书> | --prompt-file <UTF-8 文件>)
    [--reuse-session-id session-...]   重试时复用同一保留会话（create/prompt 幂等）
    [--timeout 180]                    等宿主结果的秒数
    [--address-timeout 60]             等会话日志可寻址的秒数
    [--force]                          允许移走已有 alias / 重命名已登记会话
    [--dry-run]                        只打印将写入的请求，不写队列
    [--json]                           机器可读输出
```

退出码：

| 码 | 含义 |
|---|---|
| 0 | 成功：会话已创建、命名、首条任务书已投递、`targets.json` 已新增 alias |
| 1 | 参数/校验/alias 冲突（argparse 或 `SystemExit`） |
| 3 | 宿主返回失败结果（看 `code`/`message`） |
| 4 | `--timeout` 内没等到结果（宿主没排空：DSH 未运行、插件未部署/未重启） |
| 5 | 会话已创建，但 `--address-timeout` 内会话日志未出现（`register` 还不可寻址） |

`targets.json` 只**新增/覆盖本次 alias**，不会动其它条目；默认拒绝冲突，`--force` 才移动。
`--dry-run` 不写队列、不建会话，可用于在未部署宿主上验证参数与队列路径。

## 5. 可观察验收点

1. `--dry-run` 输出一行请求 JSON，退出 0，磁盘无 `spawn-queue.jsonl`（已实测）。
2. 部署并重启 DSH 后：`fleetd spawn t16 --cwd D:\dsh-fleet --title "T16 测试" --prompt "回复 OK"`
   - 退出 0，stdout 打 `spawned t16 -> session-…`；
   - `fleetd targets` 出现 `t16  session-…`，原有 alias 不变；
   - GUI 会话列表出现标题 `T16 测试` 的新会话，且它收到 `回复 OK`；
   - `fleetd status` 能看到该会话活动。
3. 失败路径：`--cwd` 不存在 → 退出 1（CLI 直接拒绝）；宿主侧失败 → 退出 3 且 stderr 带 `spawn/<code>`；
   宿主未重启 → 约 180s 后退出 4，提示检查插件部署。

## 6. 部署（用户统一执行；重启需用户批准）

改动文件（都在 `D:\dsh-fleet`，`profiles\desktop\node_modules\dsh-fleet` 是指向
`packages\dsh-fleet` 的 junction，**不要改 junction**）：

| 文件 | 说明 |
|---|---|
| `packages/dsh-fleet/src/index.ts` | host 插件新增 spawn 队列实现（+ 约 400 行） |
| `packages/dsh-fleet/src/node-shims.d.ts` | 补 `randomUUID`/`statSync`/`isAbsolute` 声明 |
| `packages/dsh-fleet/lib/index.js` | 由 `node scripts/build.mjs` 重新生成（已生成并通过 `--check`） |
| `packages/dsh-fleet/tests/host.test.mjs` | 新增 7 个 spawn 单测 |
| `tools/fleetd.py` | 新增 `spawn` 命令与队列/结果读写 |
| `tools/tests/test_spawn.py` | 新增 18 个 CLI 单测 |
| `docs/spawn-b2-design-20261127.md` | 本文件 |

```powershell
cd D:\dsh-fleet\packages\dsh-fleet
node scripts/build.mjs            # 重新生成 lib/index.js（client 不变）
node scripts/build.mjs --check    # 应输出 "... match a fresh build"
node --test "tests/*.test.mjs"    # 66 pass / 0 fail / 1 skipped
cd D:\dsh-fleet
python -m unittest discover -s tools/tests -p "test_spawn.py" -v   # 18 OK
# 最后由用户批准并重启 DSH 一次（当前会话会中断，历史不丢）
```

`fleetd.py` 是独立 sidecar CLI，改完即可用；**只有 host 插件需要重启 DSH**。

构建的顺带产物（同一套 `scripts/build.mjs` 必然产生，已在下方改动清单中说明）：

- `src/briefing.generated.ts` / `lib/briefing.generated.js` 会被同步到当前
  `docs/briefing-commander.md`（该文档 14:57 已被主对话更新，改前产物是旧的）；部署后注入的简报文本
  会随该文档更新。
- `build/client.js` 是 `client.ts` 的编译中间产物，改前已落后于 `client.ts`；本次构建把它同步了。
  真正随包发布的 `client/client.js` 内容未变（sha 相同）。
- `tools/targets.json` **未改动**（构建与测试都不写它；spawn 只在成功时新增 alias）。

## 7. 回滚

备份目录：`D:\dsh-fleet\.backups\20261127-1520-spawn-b2\`（改前 `src/index.ts`、`lib/index.js`、
`tests/host.test.mjs`、`tools/fleetd.py`、`tools/targets.json` 等，文件名用 `__` 代替路径分隔符）。

```powershell
cd D:\dsh-fleet
Copy-Item .backups\20261127-1520-spawn-b2\packages__dsh-fleet__src__index.ts packages\dsh-fleet\src\index.ts -Force
Copy-Item .backups\20261127-1520-spawn-b2\packages__dsh-fleet__src__node-shims.d.ts packages\dsh-fleet\src\node-shims.d.ts -Force
Copy-Item .backups\20261127-1520-spawn-b2\packages__dsh-fleet__lib__index.js packages\dsh-fleet\lib\index.js -Force
Copy-Item .backups\20261127-1520-spawn-b2\packages__dsh-fleet__tests__host.test.mjs packages\dsh-fleet\tests\host.test.mjs -Force
Copy-Item .backups\20261127-1520-spawn-b2\tools__fleetd.py tools\fleetd.py -Force
Remove-Item tools\tests\test_spawn.py, docs\spawn-b2-design-20261127.md -Force
# 回滚后不需要 rebuild（lib 已回到旧产物）；重启 DSH 一次生效
```

`tools/targets.json` 不需要回滚（spawn 只新增 alias；若测试过，可手工删掉新 alias 行，
但不要动已有条目；备份里有改前快照）。

## 8. 风险与限制

1. **内部 API 依赖**：`sessionController`、`sessionTitle` 不是稳定公开 API，DSH 升级可能改签名；
   失败码 `spawn/unsupported-host` 会暴露这类变化。
2. **信任边界**：能写 `spawn-queue.jsonl` 的本地进程就能在 desktop profile 下建全权限会话；
   与 relay 队列同级。若需收紧，应在宿主侧加 ACL/令牌，而不是只依赖文件权限。
3. **新会话预设**：沿用 profile 的默认 preset（当前 desktop 为 `danger-full-access`）；
   spawn 不额外提权也不降权。
4. **至少一次语义**：极端崩溃窗口内可能重复处理同一行；`sessionId` + `requestId` 已做幂等，
   但可能出现重复结果行（fleetd 读到第一条匹配即返回）。
5. **未在真实宿主上端到端跑过**：本轮按约束不改 junction、不重启 DSH，只用 mock 单测 +
   dry-run 验证；部署后需按 §5 做一次真实 spawn 验收。
6. 既有 `test_parse_reports.py` 有 2 个失败（worker 绑定）在本改动前的备份 `fleetd.py` 上同样失败，
   属既有问题，不在本次范围。

## 9. 预计剩余工时

- 用户批准重启 + 部署：5 分钟（重建已就绪，只需重启 DSH 一次）。
- 部署后真实验收（1 次 spawn + GUI/status 核对 + 失败路径抽查）：10～15 分钟。
- 若验收发现问题需要修复：按问题另计，通常 15～30 分钟一轮。
