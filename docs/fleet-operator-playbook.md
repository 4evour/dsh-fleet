# Fleet 操作手册（2026-11-28）

> 读者：主对话/任何按 Fleet 派活的 agent。默认规则：**新任务用 `fleetd spawn` 建独立 DSH 会话**；Agent Teams 只在 Fleet spawn 不可用时临时救火（判定见 `agent-teams-cutover.md` §0）。
> 命令都在 `D:\dsh-fleet` 下执行；`python` 指本机 Python 3（需 `zstandard`）。

## 1. 派活前 30 秒检查

```powershell
cd D:\dsh-fleet
python D:\dsh-fleet\tools\fleetd.py targets                  # alias 是否被占用
python tools\fleet_sidecar_guard.py --json      # verdict 应为 ok
```

- 宿主未运行/插件未部署时 spawn 会退出 4；先修宿主再重试，`--force` 不能解决宿主未运行。
- 一个 alias 只对应一个 session；新任务用新 alias（如 `t91` 起递增），不复用旧 alias。

### 1.1 新增工作区：先登记 local-review config

新工作区（新仓库 / 新 worktree 根）一开始就登记 `D:\local-review\config.json` 的 `repos`（`match` 用父目录前缀，`prelint.steps` 写该仓库的 lint/测试命令；改前备份 `config.json.bak-<时间戳>`）。没登记时会落到 `catch-all`（只跑 `git diff --check`），`fleetd review` 会明确打印「仅有兜底检查」——**能跑但覆盖最弱**，看到这句就补专属条目。

## 2. 派活：`fleetd spawn`

```powershell
python D:\fleetcord\tools\fleetd.py spawn t91 `
  --cwd D:\fleetcord `
  --title "[T91] 文档校对" `
  --prompt-file D:\fleetcord\.tmp\t91-task.md
```

- 先把任务书写到该文件：UTF-8，≤65536 字符；短任务可用 `--prompt "回复 ok"`。
- 成功：退出 0，stdout `spawned t91 -> session-…`，`fleetd targets` 多一行。
- 退出码：2 命令行用法错误；1 alias 冲突/cwd 等校验失败（含任务书【工作区】≠ `--cwd`，见 §2.0）；3 宿主返回 `spawn/<code>`；4 宿主没排空（DSH 未运行/插件未部署）；5 会话已建但日志暂不可寻址。
- 退出 5：alias 已保留，别重复 spawn；查会话日志确认没收到任务书后，再直接 `send`，不要 `register` 抢 alias。
- 重试同一请求用 `--reuse-session-id <原 session-id>`；`--force` 只用于确认旧 alias 废弃时。
- `--title` **必填且必须中文人类可读**：别名只作内部标识，不给标题直接报错并给出建议标题（P1-2，2026-12-11）；`register` 的别名同样强制 `[a-z0-9][a-z0-9_-]{0,31}`，中文只能进标题。

### 2.0 工作区强绑定（T368）

`--cwd` 不是「能跑就行」的目录，而是 **lead 对任务性质的判断**；这个判断必须先写进任务书【工作区】，再原样传给 `spawn`。

| 任务性质 | `--cwd` / 任务书【工作区】应写 |
| --- | --- |
| 改某仓库的代码 | 该仓库的**具体 worktree**，如 `D:\backend\.wt-m1`、`D:\fofa-frontend-v5\.wt-m1`；不要用上位仓 `D:\backend` / `D:\fofa-frontend-v5` 代替 |
| 工具、文档、巡检 | 工具仓 `D:\fleetcord` |
| 评审工具本身 | `D:\local-review` |

硬规则（`spawn` 在写 queue / 占 alias **之前**校验）：

1. **任务书【工作区】必须与 `--cwd` 完全一致**：按 `os.path.normcase(os.path.abspath(...))` 比较；任务书写多个路径时，**第一个必须是 cwd**，其余只作提示；跨仓库任务要在正文写明「其余仓库只读」。模板里的 `【本机路径】` 是同一字段的旧写法，guard 两个都认；新任务书统一写【工作区】。
2. **worker 禁止自行新建目录当工作区**：开工目录只能是任务书第一个路径；需要临时目录时，先在任务书写明用途与路径，交付时清理。
3. **仓库改动只允许落在指定 worktree 内**；跨目录写入必须在任务书里显式授权，没写就是不允许。
4. **违反即拒绝派单**：退出码 1，报错打印 `--cwd` 与【工作区】两个解析结果和建议。不允许用「正文里写了」或口头约定代替参数。
5. 旧任务书没有【工作区】字段：只警告放行（兼容），但 `--cwd` 仍必须存在且是目录；新任务书必须补该字段。

`--cwd-guard` 默认开启；`--no-cwd-guard` 只关闭「路径一致性」校验（`--cwd` 存在性仍校验），仅用于排障/迁移。

```powershell
# 代码任务：任务书第一行必须是同一个 worktree
python D:\fleetcord\tools\fleetd.py spawn t901 `
  --cwd D:\backend\.wt-m1 `
  --title "[T901] 示例" `
  --prompt-file D:\fleetcord\.tmp\t901-task.md
# 任务书里写：【工作区】`D:\backend\.wt-m1`（只允许在此工作）

# 工具/文档任务：cwd 与【工作区】都写 D:\fleetcord
python D:\fleetcord\tools\fleetd.py spawn t902 --cwd D:\fleetcord ...
```

#### 2.0.1 T368 回溯（2026-12-09，9 张卡）

**结论：实际动手目录全部正确，追查未发现错分支/错目录改动。** 9 张卡的 session 初始 cwd 都是 `D:\fleetcord`，其中 5 张代码卡的实际落点是各自 worktree——今天靠 worker 按任务书正文 `cd` 兜住了；这正是要用 `--cwd-guard` 防的「未来漂移」，不是已发生的事故。分类按**实际动手目录**判定；`--cwd` 一列记录当时的 session 初始目录，它与任务书 worktree 不一致正是本任务要修的流程隐患。

| 卡 | 任务性质 | 实际动手目录 · 分支/HEAD（证据） | 当初 spawn 的 `--cwd` | 分类 | 备注 |
| --- | --- | --- | --- | --- | --- |
| T352 | 前端 #4050 批量删除 | `D:\fofa-frontend-v5\.wt-m1` · feature/4050-m1-basic-delete · e6861cb0 | `D:\fleetcord` | 正确 | 任务书列了两个上位仓，新规下应把前端 worktree 写在第一位 |
| T360 | 后端证书 #3982 | `D:\backend\.wt-min` · hotfix/3982-cert-history-min · 4262f5d0b | `D:\fleetcord` | 正确 | worker 已解绑，卡片当前无 `workerSessionId` |
| T361 | dev 造数/脚本 | `D:\fleetcord`（state\perm-design-20261207\retest\t361-src） | `D:\fleetcord` | 正确 | 工具/数据任务 |
| T362 | 后端 #4050 验收 chart | `D:\backend\.wt-acceptance` · feature/4050-acceptance · d08ef9763 | `D:\fleetcord` | 正确 | 任务书首路径是上位仓，新规下应把 `.wt-acceptance` 写在第一位 |
| T363 | 后端 M3 脚本/开关 | `D:\backend\.wt-m3` · feature/4050-m3-release · aa1717050 | `D:\fleetcord` | 正确 | 任务书已写 `.wt-m3` |
| T364 | dev 验收账号 | `D:\fleetcord`（state\acceptance\4050） | `D:\fleetcord` | 正确 | 工具/数据任务 |
| T365 | 修 fleet 未上报误报 | `D:\fleetcord`（tools/fleetd.py + tests） | `D:\fleetcord` | 正确 | 工具任务 |
| T366 | 后端 #4050 去开关 | `D:\backend\.wt-m1` · feature/4050-m1-delete-api · 479f79900 | `D:\fleetcord` | 正确 | 任务书点名 `.wt-4050`，实际同名分支落在 `.wt-m1`；新规下 brief/cwd 必须统一 |
| T367 | local-review 诊断 | `D:\local-review`（IMPROVEMENTS.md / evidence-t367） | `D:\fleetcord` | 正确 | 任务书没有【工作区】，属旧任务书兼容场景，新任务书应补 |

「应换 worktree 却只在上位目录动手」与「worker 自建目录当工作区」两类，今天均未出现；临时/证据子目录都落在指定工作区之内。上表 HEAD 可在对应目录用 `git -C <dir> log -1 --format='%h %s'` 复核。

### 2.1 任务书模板（worker 看不到主对话上下文）

**原则：用「仓库 + 分支 + 改动范围」定义工作单元；worktree 只回答"在哪改"。**

```text
【仓库】fofa/core/backend/backend          # 不涉及仓库写「无」
【分支】feature/4050-m1-delete-api         # 已有；基于 dev；对应 MR !1275
                                          # 新建分支写「基于 <base>」
【本机路径】D:\backend\.wt-m1              # 该分支的 worktree，就在这里改
【任务】<一句话目标>
【背景】<≤200 字必要上下文>
【改动范围】只改：
  - internal/service/message.go（缓存代次）
【不做】<正面边界：例 不改路由注册、不改前端、不加配置项>
【验收】
  1) go build ./... 退出码 0
  2) go test ./internal/service/... 通过
  3) git -C <本机路径> branch --show-current 必须等于【分支】
【进度心跳】每完成一个主要步骤立刻 `fleetd beat --task <卡id> --note "<一句话>"`；至少每 5 分钟一次
【插话】紧急改方向用 `fleetd interject`；普通补充用 `fleetd send --queue`
【约束】禁止调用 ask_user_question（会卡死会话）；禁止自建目录当工作区，临时目录须在此写明用途/路径并在交付时清理；仓库改动只允许在【本机路径】/【工作区】内，跨目录写入须任务书显式授权；不改【改动范围】外的文件；不 push；不合并
【交付摘要】
- 结论：通过/未通过/卡住
- 分支自证：`git -C <本机路径> branch --show-current` 的原始输出
- 改动文件：path (+增 −减) + `git status --porcelain` 原始输出
- 验证：命令 + 退出码 + 关键输出尾部 ≤5 行
- 引用：<标题> · <仓库相对路径> · <raw URL>（至少一条；没引用写原因）
- 未解决/风险：
- 证据路径：
```

**不碰仓库的任务**：`【仓库】无`、`【本机路径】D:\fleetcord`、`【产物】state/xxx.md（只写这个文件）`。**没有第三种含糊状态。**

**三条原则**

1. **用分支定义工作单元**，worktree 只回答"在哪改"；换台机器路径会变，分支不会。
2. **边界用正面清单**：写「只改这几个文件/包」，不要用笼统的否定句兜底；但跨仓库的只读关系必须写明「其余仓库只读」（见 §2.0）。
3. **验收必须含「分支自证」**：交付贴 `branch --show-current`；分支不对立刻暴露，比任何目录禁令有效。

## 2.2 查百科（派单前必查，T186）

「查百科」是派单与干活的固定动作，不是可选项：任务书里的专有名词（组件、报错、环境、接口）先查一遍，把权威原文 URL 贴进【参考资料】，避免 worker 凭记忆猜。

```powershell
cd D:\dsh-fleet
python D:\dsh-fleet\tools\docs_lookup.py "doris 超时"        # 索引标题/摘要 + 本地仓库正文，默认 8 条
python D:\dsh-fleet\tools\docs_lookup.py cert --top 5        # 只看前 5 条
python D:\dsh-fleet\tools\docs_lookup.py "error code" --json # 机读（给脚本/子代理用）
python D:\dsh-fleet\tools\docs_lookup.py 凭据 --raw-only     # 只输出 /raw URL，直接贴任务书
```

- **数据源**：`state\knowledge-lighthouse\index.md`（80 条标题/摘要）+ `<内部资料目录>`（245 篇 md 正文，只读）。工具只读，不写任何文件。
- **排序**：命中全部关键词 > 部分命中；同覆盖率内 标题 > 摘要 > 正文。无命中会给出建议关键词（不返回空结果装成功）。
- **派单前**：把命中的 `/raw` URL 写进任务书【参考资料】；一条都没命中就写「无命中 + 试过的关键词」，不得略过。
- **worker 交付摘要必须写引用**：`引用：<标题> · <仓库相对路径> · <raw URL>`（可多条）。**一条都没引用要写原因**（例：查了 x/y 均无命中，按本仓文档 xxx 实施）；不写引用也不写原因，视为交付摘要不完整，验收不通过。
- 引用口径：只引 `/raw` URL（站点永远指向最新 main）+ 仓库相对路径，不复制百科正文进我们的文档。

## 2.3 派单纪律（禁止交互式提问，防卡死）

今天两次事故（t163 卡 1 小时、t187 卡 8 分钟且代码零改动）根因相同：worker 在回合里调用 `ask_user_question` 后**卡在等人类回答**，会话不会自己恢复；总监工连发 3 条指令也不生效（消息进不去一个正在等输入的回合）。

- **worker 侧（每份任务书【约束】必写）**：**禁止使用 `ask_user_question` 或任何等待人类输入的交互**；遇到阻塞立刻 `python D:\dsh-fleet\tools\fleetd.py send lead "<一句话阻塞 + 证据路径>"`，然后**继续做能做的部分**，不得结束回合干等。
- **总监工侧**：发现 worker 静默（`python D:\dsh-fleet\tools\fleetd.py status` 无新事件 / 回合长时间不结束 / 代码零 diff）→ **先看会话最后是否停在 `ask_user_question`**；是则**直接换人**（新 alias 重新 `spawn`，或换空闲 worker），**不要反复发指令**。
- 换人时写卡：`python D:\dsh-fleet\tools\fleetd.py report --task <T> --status rework --note "worker 卡在 ask_user_question，已换人 <alias>"`，原会话 id 留作证据。
- 这条比任何监控都管用：监控只能发现「静默」，**卡死的会话不会自己恢复**。

## 3. 上报：`fleetd report`

```powershell
# 开始
python D:\dsh-fleet\tools\fleetd.py report --task T91 --title "[T91] 文档校对" --worker t91 --status running --round 1
# 验收中（N/M = 通过项/总项）
python D:\dsh-fleet\tools\fleetd.py report --task T91 --status verifying --acceptance 3/5 --note "3 条过，2 条待补证据"
# 通过
python D:\dsh-fleet\tools\fleetd.py report --task T91 --status passed --acceptance 5/5 `
  --evidence D:\dsh-fleet\docs\fleet-operator-playbook.md `
  --note "行数与逐条对应已核"
```

- `--worker` 可写 alias 或 session id；`--worker ""` 解绑。
- 写前先 `--dry-run` 看 changed 字段；脚本用 `--json`。
- `passed/failed/paused` 再写回 `running/verifying` 需 `--force`，防止误复活旧卡。
- 退出码：0 已写；1 参数/校验错误（不写 state）；2 命令行用法错误；3 state/锁不可写。
- 证据默认只记路径、不复制内容；路径不存在仅警告，`--strict-evidence` 才报错。

## 4. 查状态

```powershell
python D:\dsh-fleet\tools\fleetd.py status     # 每个 alias：最后活动 + 最后事件 + 助手摘要
python D:\dsh-fleet\tools\fleetd.py targets    # alias ↔ session
python D:\dsh-fleet\tools\fleetd.py log -n 20  # relay 投递尝试
python D:\dsh-fleet\tools\fleetd.py report --task T91 --status running --dry-run  # 看卡当前值
```

- 任务卡以 `$env:USERPROFILE\.dsh\dsh-fleet\state.json` 为准，插件左栏是视图；`source="fleetd-report"` 表示命令写入。
- **`fleetd queue` 目前不存在**（并发队列 N7 未落地）。Fleet 侧没有排队/并发上限，spawn 直接建会话；待处理只能看 `targets`、`spawn-pending.jsonl`（重试中的 spawn）和尚未上报的任务。

## 4.1 清理与生命周期（T180）

侧栏不再按「全部/进行中」平铺，而是按生命周期分组：**正在跑 / 待我决策 / 疑似卡住(stale) / 已完成(今日) / 归档(折叠)**；组内先按「有无外部变化」（`objectsChangedAt` → 带 mr/branch/head/worker 对象 → 缺 `next_action`）再按最后活动时间排序。每张卡都显示 `next_action` 与最后活动时间；缺 `next_action` 显示「待补充下一步」。

规则表（`fleetd gc` 与 watch 循环共用同一份实现：`tools/fleet_lifecycle.py`）：

| 卡状态 | 触发条件 | 动作 | 参数 / 环境变量 |
|---|---|---|---|
| `passed` | `updatedAt` 超过归档窗口 | gc/watch 写 `archivedAt`（生命周期视图折叠；卡片与证据都保留，`archive --restore` 可回；人工归档走 §4.1.1 闸门） | `--archive-hours`（默认 24h，`FLEET_ARCHIVE_HOURS`） |
| `running` / `queued` / `dispatched` | 绑定的 worker 会话 >10 分钟无新事件，且最后事件不是 `turn/end` | 卡片写 `stalledAt`（停摆起点=最后事件时间）+ `stalledReason`，`status` 枚举不变；`ls`/`digest`/`next` 显示 `⚠stalled(12m)`；同一停摆只通知 lead 一次；会话有新事件后下一次 sweep/patrol 自动清除 | `--stalled-minutes`（默认 10，`FLEET_STALLED_MINUTES`） |
| 任意非归档卡 | 缺 `owner` 或 `next_action` | 侧栏显示「待补充下一步」 | — |
| 任意卡 | 新的 `fleetd report` | 清掉旧的 `stale`/`staleSince`/`staleReason`（若有） | — |

`gc` 只做「归档 passed」这一条规则；`--stale-minutes` / `--paused-hours` / `--archive-paused` 不是已实现入口，不要依赖。

三条命令：

```powershell
cd D:\dsh-fleet
# 1) 只看：列出将被归档的卡与理由，不改 state（默认就是 dry-run）
python D:\dsh-fleet\tools\fleetd.py gc                       # 退出码 0=无事可做 2=有漂移 3=state/锁错误
python D:\dsh-fleet\tools\fleetd.py gc --json                # 机读
# 2) 落地：改 state.json（先备份，gc 从不删卡）
Copy-Item "$env:USERPROFILE\.dsh\dsh-fleet\state.json" ".backups\state-before-gc-$(Get-Date -Format yyyyMMdd-HHmmss).json"
python D:\dsh-fleet\tools\fleetd.py gc --apply               # 退出码 0=全部落地 2=有卡在扫描后被改动/跳过 3=错误
# 3) 沉默兜底：worker 回合已结束但没写卡 → 连续 2 次命中就自动催办
python D:\dsh-fleet\tools\fleetd.py sweep                    # 默认阈值 3 分钟（--minutes N，FLEET_SWEEP_MINUTES）
python D:\dsh-fleet\tools\fleetd.py patrol --dry-run --json  # patrol/watch 里跑同一套判定，只打印不发消息
# 4) 停摆兜底：worker 还在回合里、但会话 >10 分钟没新事件 → 卡片标 ⚠stalled 并只通知 lead 一次
python D:\dsh-fleet\tools\fleetd.py sweep --apply            # 默认阈值 10 分钟（--stalled-minutes N，FLEET_STALLED_MINUTES）
```

- 沉默兜底：`sweep`/`patrol`（watch 循环每 30s 也跑 patrol）连续 **2 次**（`--strikes N`，`FLEET_SWEEP_STRIKES`）看到同一 worker 仍是 `turn/end` 未上报，就给它 `fleetd send <alias>` 一条强制模板（「请立刻执行 `fleetd report` 写卡并一句话报 lead」），同时给 lead 发「`<alias>` 未上报」；同一个回合结束只催一次（`silence.json` 按 turn-end 记账），worker 有新事件即重新计数。单轮最多催 5 个。
- 停摆兜底（T369）：卡片是 `running`/`queued`/`dispatched`、`workerSessionId` 非空、会话最后一条事件距今 **> 10 分钟**（`--stalled-minutes`，`FLEET_STALLED_MINUTES`），且最后事件**不是** `turn/end`（回合结束仍归沉默兜底管，同一次事故不重复告警）→ 判为 stalled。只在卡上写 `stalledAt`/`stalledReason`，**不改 `status` 枚举**；`ls`（状态列）、`digest`（「停摆」段）、`next`（置顶「换人/催」）都显示 `⚠stalled(12m)`。长任务只要持续有 `tool/call` 等事件就不算停摆。
- 停摆通知只发一次：键是 `taskId + round + 最后事件毫秒`（卡上 `stalledNotifyKey`）。重复 `sweep`/`patrol` 只确认标记，不再发消息。`patrol` 对同一次停摆已经发过 `fleet-block`（`BLOCK:` 键与停摆键同源）时不再补发 stalled 消息，避免 lead 收到两条；`sweep --apply` 没有 block 路径，会自己发一条 `fleet-stalled`。
- 恢复信号：worker 会话出现**任何**新事件后，下一次 `patrol`/`sweep --apply` 清除 `stalledAt`/`stalledReason`（`stalledNotifyKey` 保留用于防重复），不再告警；停摆卡片被改成 `verifying`/终态或归档时同样清除。
- watch 循环每 5 分钟自动跑一次 `gc --apply`（`--gc-interval`，`--no-gc` 可关），超过窗口的 `passed` 卡会被自动折叠（生命周期视图层）；人工「这张完成了、归档」仍走 §4.1.1 的确认闸门。
- 卡片写入侧：`report` 支持 `--owner ALIAS`、`--next-action "一句话"`、`--object mr=<project>!<iid>`（`branch=`/`head=`/`worker=` 同理，可重复）。缺 `owner`/`next_action` 只警告；`--strict` 直接拒写（退出 1，state 不动）。

### 4.1.1 归档确认闸门（T228/R12）

用户原话：「这两个得先跟我汇报再归档……一定得我要确认你再归档」。人工归档（`fleetd archive`）现在有代码闸门：**卡上没有 `userConfirmedAt` 就拒绝，退出 1，state 不动**。

固定顺序：

1. 先汇报：内容 + 证据（验收计数、命令退出码、改动文件/链接）。
2. 用户明确回「可以归档 / 确认」后，才执行：
   ```powershell
   python D:\dsh-fleet\tools\fleetd.py confirm --task T07 --note "用户确认可以归档"   # 落 userConfirmedAt
   python D:\dsh-fleet\tools\fleetd.py archive --task T07                            # 闸门放行
   # 或一次到位（确认 + 归档同一个原子写）：
   python D:\dsh-fleet\tools\fleetd.py archive --task T07 --user-confirmed
   ```
3. 未经确认：卡保持 `passed` / `verifying`，不要为了「看板干净」自行归档。

例外：只允许 `archive --task T07 --force --reason "为什么这次不等确认"`；理由同时写卡（`archiveForceReason`）并追加到 `state\archive-overrides.jsonl` 审计。`--force` 不带 `--reason` 直接退出 1。`--restore` 不受闸门限制（恢复是纠错路径）。

口径：`gc`/watch 的 24h 自动折叠是 lifecycle 的视图行为（不等人工确认，也不改 `passed` 状态）；本条约束的是总监工「这张卡完成了、归档」的人工动作与 `fleetd archive` 命令。

## 4.2 心跳与插话（T203）

### 心跳：worker 不结束回合也能报进度

两层，互相补位：

- **被动心跳（不依赖 worker 配合）**：`python D:\dsh-fleet\tools\fleetd.py beat --once` 对每张非终态卡绑定的 worker 会话，读日志最后事件，算出 `lastEventAt` / `idleSeconds` / `lastEventKind` / `openTools`，一个 worker 一行覆盖写 `state\fleet_watch\beats.jsonl`。`fleetd inbox` 和 `fleetd threads` 会直接显示「最后活动 12s 前 · 正在 tool/call (pwsh)」。
- **主动心跳（worker 一句话）**：每完成一个主要步骤（改完一处、跑完一条命令）就跑
  `python D:\dsh-fleet\tools\fleetd.py beat --task <卡id> --note "<一句话进度>"`，
  写卡 `lastBeatAt`/`lastBeatNote`，同时更新 beats.jsonl 和 inbox 里的最新进度；**至少每 5 分钟一次**。
- **阈值与告警**：`idleSeconds > 5 分钟` → `beat-stale`（警告）；`> 15 分钟` → `beat-dead`（建议换人）。两个事件都会追加到 `state\fleet_watch\beat-events.jsonl`；**默认只把 `beat-dead` 推给用户**，`beat-stale` 只写日志（`"suppressed": "mode=dead-only"`）。同一段空闲只告警一次（按会话 + 最后事件时间记账），worker 一 beat 或有新事件即复位。演练时可临时调小：`--stale-seconds 10 --dead-seconds 20`，或环境变量 `FLEET_BEAT_STALE_SECONDS` / `FLEET_BEAT_DEAD_SECONDS`。
- **范围**：被动心跳只扫「有 `workerSessionId` 的非终态卡」；`verifying` 也会显示，但只有 `queued/dispatched/running/rework` 才告警，避免验收期误报。`--no-notify` 只扫描不推送，`--dry-run` 不落盘。
- **通知开关（T339）**：策略 `beat_notify ∈ {off, dead-only, all}`，默认 **dead-only**。一键关闭/开回来：`fleetd beat --config off|dead-only|all`（写 `state\fleet_watch\targets.json` 顶层 `beat_notify`，常驻 watch 直接读）；也可用单次 `fleetd watch --beat-notify <mode>` 或环境变量 `FLEET_BEAT_NOTIFY`（优先级 CLI > env > 配置 > 默认）。任务卡 `failed`/`blocked` 的汇报通知不受影响。

### 派发、提交与汇报规范（T215）

- **提交**：按逻辑分批（架构改动 / 测试 / seed 或文档分开），一个修复一个 commit；一轮修复只追加新提交，不改写历史、不 `amend`、不强推（首次改写历史需用户/总监工确认）；commit 信息带 `(#issue 号)`。
- **推送前测试**：定向单测 + 函数覆盖率/分支覆盖率 ≥80%（能跑就跑 es9/doris 集成）；没跑或失败不得声称通过。合并按仓库要求：不 squash、不删源分支（若有）。
- **新任务新开子任务不抽人**：新任务用 `fleetd spawn` 新开 worker，不把正在跑任务的 worker 抽走/复用；同一任务纠偏才用 `fleetd interject`。
- **seed 口径**：证书类测试复用现有 fixture——`local-dev/seed/assets/assets.jsonl` 只改现有行的列，不新增行；`manifest.json` 不改；需要新场景用运行期注入 + teardown（除用户明确批准）。
- **AICR 触发（R11）**：**push 完立刻在 MR 评论 `/code-review-by-mr` 触发 AICR，不等流水线**（等流水线到 success/manual 太慢）；AICR 期间继续盯流水线，两边结果都报。触发后分支冻结，只有 AICR 返回阻塞才改，改完只推一次并立刻重评；本地 review exit 0 不等于 AICR 通过（见 `docs/mr-aicr-protocol.md`）。
- **汇报底部待确认**：每轮汇报末尾固定一段「待你确认」，逐条列未确认的产出/决策项/我替用户做过的动作；无则写「待你确认：无」。不要省略这一段。
- **用户新要求先落台账**：用户提的任何 Fleet 要求，先 `fleetd req add` 建条目再开卡；只口头答应 = 会丢（命令与审计口径见 §4.3）。

### 常驻心跳汇报（`fleetd watch`，T212/T339）

`beat`/`beat --once` 是「worker 主动报/读日志」，常驻心跳是**总监工侧**的推送。**T339 起默认 `beat_notify=dead-only`**：只在这一种情况下推用户——worker 超过 `dead` 阈值（默认 15 分钟）没事件，推**一条**「【心跳·dead】」；`beat-stale`、状态变化、每 N 分钟摘要默认都不再进用户会话（诊断留在 `fleetd watch --once --json` 的 `heartbeats.skipped` 与 `beat-events.jsonl`）。没有在跑任务时完全静默。

要恢复旧行为（每次变化 + 每 `heartbeat_minutes` 一条摘要）：`fleetd beat --config all`；要全关：`fleetd beat --config off`。

配置在 `state\fleet_watch\targets.json` 的 `workspaces[]`（不要和 `tools\targets.json` 的 alias 表混淆）：

```json
{
  "stale_minutes": 20,
  "beat_notify": "dead-only",
  "workspaces": [{
    "name": "后端 !1222",
    "path": "D:\\backend\\.wt-r3",
    "worker": "t198",
    "notify": "lead",
    "heartbeat_minutes": 10
  }]
}
```

- `beat_notify`：顶层开关，`off|dead-only|all`，默认 `dead-only`；`fleetd beat --config <mode>` 会写它。
- `notify`：可选，alias 或 session id；缺省用 `state.json` 的 `commanderSessionId`（再回退 `lead`）。
- `heartbeat_minutes`：可选，默认 **10** 分钟；`0` = 对该工作区关闭常驻心跳（与 `beat_notify` 独立）。
- **dead 通知（默认）**：worker 越过 `dead` 阈值 → 一条「【心跳·dead】…已 Nm 无事件（阈值 15m…）」，每个空闲 epoch 只推一次；会话出现新事件、或卡片 `updatedAt` 变化后再次越过阈值，都会重新推。
- **变化推送 / 定期摘要（仅 `beat_notify=all`）**：turn 起止、工具切换、卡片字段变化 → 下一轮（≤30s）推一行「变化」；无变化且距上次推送 ≥ `heartbeat_minutes` → 一行「N分钟」摘要。
- **静默条件**：没有非终态卡、卡片 `passed/failed/paused/cancelled`、状态 `verifying/needs_decision/queued` 或会话不在跑 → 不推；目标卡绑定的 worker 与本工作区 worker 不一致时也跳过（不再张冠李戴）。
- **诊断在哪**：常驻 `watch` 在 `dead-only`/`off` 下不写 `beat-events.jsonl`，原因看 `fleetd watch --once --json` 的 `heartbeats.skipped` 与 `heartbeat-ledger.json`；`fleetd beat --once` 才会把 `beat-stale`/`beat-dead` 写进 `beat-events.jsonl`（被拦下的行带 `"suppressed"`）。
- **idle 口径**：常驻 watch 与 `beat --once` 都用任务卡 `updatedAt`/`reportedAt` 夹取会话 idle，复用的旧会话不会把新卡报成「空闲 7213m」或 `beat-dead`。
- **去重**：`state\fleet_watch\heartbeat-ledger.json` 按 `工作区|session` 记 `lastPushedAt/lastState/lastDeadEpoch`；只有 relay 入队成功才更新，重启后同一状态不会重复推，推送失败下一轮重试。
- 走现有 relay 队列（低优先级，不用 interject，避免打断正在跑的任务）；`fleetd watch --once` 同样生效，`--dry-run` 只打印不写 ledger/不投递。

### 插话：运行中改方向，不换 turn

```powershell
cd D:\dsh-fleet
python D:\dsh-fleet\tools\fleetd.py interject t203 "改方向：立刻停止循环并回报你看到这条消息" --wait-seconds 60
```

- **优先路径（原生 steer）**：走 DSH 的 `session/prompt` + `mode="steer"`：`agent.steer` → `agent/inbox/spliced(target="next-step")`，在**同一个 turn 的下一个 step 边界**生效，不新开 turn。依据：`@deepseek-ai/dsh-agent-loop/lib/index.js:582`（`steer()` = `send("next-step", wakeup=true)`）与 `@deepseek-ai/dsh-api-session-controller/lib/types/commands.js:351`（`if (request.mode === 'steer') agent.steer(message)`）。当前 tool 调用不会被强行打断，下一次 step 开始时模型就能看到新指令。
- **本地鉴权**：侧车读 `%USERPROFILE%\.dsh\.credentials.yaml` 里 `client-connection/browser-session` 的签名密钥，按 DSH `dsh-client-connection` 的 cookie 格式现签一个一小时有效的 localhost cookie，再 `POST /api/session/prompt`；不写 DSH 配置、不重启 DSH、不把密钥发到本机之外。
- **降级路径（明确告知）**：steer 调用失败且目标在跑 → `session/cancel` 后以 `mode="queue"` 重发（这会新开 turn）；连 DSH API 都不可达 → 退回 relay 队列（下一 turn 生效）。两种都会在输出里打 `DEGRADED`、在 `interject.jsonl` 写 `degraded=true`，并以退出码 3 告知调用方。
- **阻塞检测**：目标卡在 `ask_user_question` 时**不投递**，0.x 秒内退出码 2 并打印「该会话被交互式提问阻塞，建议换人（session …）」；不会把指令塞进队列无限排队。检测同时看 DSH `session/list` 的 `userQuestions.active` 和会话日志里未返回的 `ask_user_question` tool/call。
- **记录**：每次调用写 `state\fleet_watch\interject.jsonl`（时间、目标、是否 mid-turn、path、是否降级、splice target、是否出现新 turn、响应摘要、退出码语义）。
- **退出码**：`0` 原生 steer 已注入；`2` 被交互式提问阻塞；`3` 降级投递；`1` 失败。
- **什么时候别用 interject**：普通补充/不急的追加用 `fleetd send --queue`（排到下一轮；不带 `--queue` 会默认 steer 到当前 turn）；长文别走 interject（≤8000 字，且会进入当前 turn 的上下文）。紧急改方向才用。

## 4.3 用户要求台账与审计（T217）

用户提的每条 Fleet 要求都要落成 `state\requirements.json` 的一行，否则规则随对话滚掉。台账与 `state.json` 同目录、独立文件、独立锁（`requirements.lock`），`report` 写卡时不会互相等锁。

```powershell
cd D:\dsh-fleet
python D:\dsh-fleet\tools\fleetd.py req add --quote "用户：心跳汇报每轮都要有" --requirement "每轮汇报带心跳行" --card T203
python D:\dsh-fleet\tools\fleetd.py req list --pending                  # 只列未落地（pending/blocked）
python D:\dsh-fleet\tools\fleetd.py req landed --id R01 --evidence docs\fleet-operator-playbook.md
python D:\dsh-fleet\tools\fleetd.py req confirm --id R01                 # 用户点头后才跑
python D:\dsh-fleet\tools\fleetd.py req status --id R02 --status blocked  # 受阻也照实记
python D:\dsh-fleet\tools\fleetd.py req audit                            # 三类清单 + 「待你确认」一行
```

- **落地必须有证据**：`req landed` 不带 `--evidence` 直接退出 1（口头落地不算）；证据路径不存在只 warn（可能还在生成）。
- **落地 ≠ 用户确认**：`confirmedByUser` 只有 `req confirm` 能置真；「已落地未确认」在 `req audit` 里单独一段。
- **三类审计**：未落地（`pending` + `blocked`）/ 已落地未确认 / 已落地但 evidence 为空。同一份判定进 `brief` ⑦、`overview` 末行、`overview --json` 的 `requirements`。
- **watch 不刷屏**：每轮都算，但只在待确认集合变化时推一条（签名存 `state\fleet_watch\requirements-audit.json`）；重启不重复推；全部确认后自动清签名，不再推「无」。
- **坏文件不连坐**：`requirements.json` 非法 JSON 时，`brief`/`overview`/`watch` 降级为空并打 warn；`req` 写命令报错退出，不覆盖原文件。
- 回填历史要求：`python tools\requirements_backfill.py`（幂等，只补缺的条目）。

## 5. 边车崩溃恢复

```powershell
cd D:\dsh-fleet
python tools\fleet_sidecar_guard.py --json          # 先看 verdict / unverified
powershell -NoProfile -ExecutionPolicy Bypass -File tools\fleet-bootstrap.ps1 -DryRun
powershell -NoProfile -ExecutionPolicy Bypass -File tools\fleet-bootstrap.ps1
```

- bootstrap 幂等，只拉起缺失的 sidecar，不杀进程；日志在 `$env:USERPROFILE\.dsh\dsh-fleet\logs\`。
- 恢复完成判据：guard `verdict=ok`，且 watcher/watchdog/monitor 三个 identity 各 1 个活进程，心跳 <10s。
- `unverified`：先 `python tools\fleet_identity.py status --home "$env:USERPROFILE\.dsh\dsh-fleet"`；确认后用同脚本 `stop` 停一次，再 bootstrap；**不要按进程名批量杀**。
- 登录自启尚未注册：`... -Register -WhatIf` 预览，确认后由用户执行 `-Register`（写计划任务，需授权）。

## 6. 验收证据要求

每条验收都要有外部回执，至少一样：

- **spawn**：退出码 0 + `targets` 行 + `status` 出现 `turn/end` + 首条回复；记下 session id。
- **report**：退出码 0 + 卡片 `source="fleetd-report"` + `evidence` 路径存在；不粘贴正文。
- **自愈**：`guard --json` 的 `verdict` + 三个 identity + 心跳时间。
- **代码/测试**：命令 + 退出码 + 关键输出尾部 ≤5 行。

没跑过、没读到就写「未验证」，不得写「通过」；mock 与单测不能当真实会话验收。

## 7. 失败与回滚

| 现象 | 处置 |
|---|---|
| spawn 退出 4 | DSH 未运行/插件未部署。修宿主后用 `--reuse-session-id` 重试；急事按 `agent-teams-cutover.md` §0.2 临时用 Agent Teams，并在 note 写原因 |
| spawn 退出 5 | 会话可能已建且 alias 已保留：按 session 查日志，别重复 spawn；日志出现后直接 `send` |
| spawn 退出 1/3 | 读 stderr 或 `spawn/<code>`：`cwd` 不存在改路径；alias 冲突换 alias 或 `--force`；`unsupported-host` 查 DSH 版本；`prompt-failed` 查任务书 |
| 卡写错/被旧块覆盖 | 停 sidecar 后从 `state.json.bak-<ts>` 恢复；或 `report --force` 改正 |
| 想停用 report | 停止调用 `report`；重启 watcher 加 `--overwrite-reported`，解析器恢复全量写（`tools/ROLLBACK.md`） |
| 回退 Agent Teams 后 | 修好 spawn 立即切回；P2 门禁要求「连续 2 周无回退使用」 |

- 同类失败连续 2 次：停手，带现象原文/证据路径/已试方案升级，不原样重跑。
- 本手册只做本地文档与操作约定：不改代码、不重启 DSH、不 push、不部署。
