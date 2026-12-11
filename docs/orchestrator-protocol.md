# Fleet 编排协议 v0.1（主对话 = 总监工）

> 依据：用户需求 + `docs/plugin-api-spike.md` 结论。目的：把「自动委派 / 自动验收 / 不满意返工 / 固定格式及时汇报 / 只打扰三类事」写成可执行的协议，插件只做界面与观测，不重造 agent 引擎。

## 0. 架构选择（已定，待 E2 实验确认）

- **主对话**：真实 DSH 会话，原生 composer 发送；插件把 `conversation.content` Factory 嵌进指挥台中栏（E2 验证）。
- **委派（2026-11-30 切换）**：派发一律走 **fleetd / Fleet 自建独立 DSH 会话**——新建 worker 用 `fleetd spawn`，续派/返工用 `fleetd send`（默认 steer；要排队用 `--queue`），上报用 `fleetd report`；插件不伪造 `session/prompt`，模型面工具不再是派发通道。**Agent Teams 已弃用**，只在「历史兼容 / 故障回退」语境保留（判定见 `agent-teams-cutover.md` §0.2）；新任务不得新开 teammate，也不再受 8 个 teammate 名额约束。P0 形态见 `requirements.md` §4.2。
- **右栏**：选中 worker 用宿主内置 `subagentchat` tab（`dsh-resource://subagentchat/session/<id>?parent=&mode=`），流式输出与审批天然可用。
- **左栏/汇报**：插件自绘。任务状态由边车 `tools/fleetd.py parse-reports --watch` 解析主对话汇报并写入 `state.json`（host 不再订阅 `session/event` 解析）；插件只读，不改宿主会话。
- **兜底（E2 失败）**：中栏退化为「打开原主对话」按钮，指挥台变左右两栏；或自绘聊天窗 + 只读事件流（发送走原生页面）。

## 1. 角色

| 角色 | 是谁 | 能做什么 |
|---|---|---|
| 你（用户） | 唯一人类 | 只跟主对话说话；只在决策/权限/失败时被打扰 |
| 主对话（总监工） | 一个真实 DSH 会话 | 拆解、派发、验收、返工、汇报、升级 |
| worker | 主对话创建/收编的子会话 | 执行单一任务；必须有自包含任务书与验收标准 |
| 插件（Fleet） | 观测层 | 展示任务板/实时详情/汇报卡；持久化任务表；不代替模型决策、不自动批准权限 |

### 1.1 角色边界（2026-11-27 补记，产品本质）

主对话 = 用户与子对话之间的桥梁，**只做四件事**：整理需求 → 拆任务 → 派发 → 验收汇报。执行一律派发，不亲自执行（不改代码、不跑长命令、不盯进程、不做数据查询、不写交付物）。

- 允许的例外：派发/验收所需的只读核查（读结果文件、看 exit code、看 MR/评论状态）；线上故障救火（救火须在当轮汇报说明「为什么这次没有派发」）。
- 派发不出去时：明确告知用户「当前会话缺少子对话/委派能力，无法派发」，不得自己顶上去执行。
- 与 requirements 的关系：本节是 `requirements.md` §4.1 的协议落点；P0 自建子对话（spawn）目标见 §4.2，进行中、未验收。

## 2. 任务生命周期

```
queued ──派发──▶ dispatched ──worker开始──▶ running
   ▲                                        │
   │                                   回合结束
   │                                        ▼
   └────rework◀──不通过──────────── verifying
                                           │
                         通过 ─▶ passed ─▶ 归档
                                           │
                     需决策/权限 ─▶ needs_decision ─▶ 用户回答 ─▶ running
                                           │
                     超过返工上限 ─▶ failed ─▶ 汇报升级
```

规则：
- 返工上限默认 2 轮；第 3 轮失败转 `failed` 或 `needs_decision`，必须汇报。
- 单个任务连续 10 分钟无新事件 → 标「疑似卡住」，汇报心跳里带出，不自动杀。
- 同一 worker 同时只跑一个任务；**新任务新开子任务（`fleetd spawn`），不抽走正在跑的 worker**，也不把新活塞进在跑的回合。
- **归档前必须先汇报并等用户确认（T228/R12）**：任何任务/产出归档前先向用户汇报（内容+证据），用户明确确认后才 `fleetd archive`（先 `fleetd confirm --task Txx`，或 `archive --user-confirmed`）；未确认只能保持 `passed/verifying`，`archive` 会拒绝（退出 1）；例外只走 `--force --reason "..."` 并落 `archive-overrides.jsonl` 审计。

## 3. 派发协议（主对话 → worker）

主对话必须为每个任务生成一份**自包含任务书**（worker 看不到主对话上下文）：

```
【任务】<一句话目标>
【工作区】<绝对路径；worker 只能在该目录工作>
【背景】<必要上下文，≤200 字>
【参考资料】先跑 `python D:\dsh-fleet\tools\docs_lookup.py <关键词>`，把命中的 `/raw` URL 贴进来（无命中就写试过的关键词与「无命中」，不得跳过）
【验收标准】
1) <可观察、可执行的标准>
2) ...
【进度心跳】每完成一个主要步骤（改完一处、跑完一条命令）立刻跑 `python D:\dsh-fleet\tools\fleetd.py beat --task <卡id> --note "<一句话进度>"`；至少每 5 分钟一次，不要等回合结束才报。
【紧急插话】要临时改方向用 `python D:\dsh-fleet\tools\fleetd.py interject <alias|session> "<一句话指令>"`（同一 turn 的下一个 step 生效）；普通补充/排到下一轮用 `fleetd send --queue`（`fleetd send` 默认 steer 到当前 turn）。
【约束】不越权审批；不改无关文件；涉及代码提交时，MR 描述必须关联需求单（`Closes <group>/<project>#<iid>` 或 `Relates to <group>/<project>#<iid>`，跨项目写完整路径）；**推送一律走 `python D:\dsh-fleet\tools\fleetd.py push --repo <仓库根>`；禁止直接 `git push`**（当前 head 没有 exit 0 的本地 review 产物会被拒，exit 2）；**推送后立即在 MR 评论 /code-review-by-mr 触发 AICR，不等流水线；AICR 期间继续盯流水线，两边结果都报；MR 触发评审后冻结分支，仅评审返回阻塞才改，改完推一次并立刻重评；评审状态直接查 MR 评论，不用后台脚本代替**；**禁止使用 ask_user_question 或任何等待人类输入的交互**；遇到阻塞立刻 `python D:\dsh-fleet\tools\fleetd.py send lead <一句话阻塞+证据>`，然后继续做能做的部分，不得结束回合干等；完成后必须给交付摘要
【提交规范】按逻辑分批（架构改动/测试/seed 或文档分开），一个修复一个 commit；一轮修复只追加新提交，不改写历史、不 amend、不强推（首次改写历史需用户/总监工确认）；commit 信息带 `(#issue 号)`；推送前跑定向单测 + 函数覆盖率/分支覆盖率 ≥80%（能跑就跑 es9/doris 集成）；合并提交按仓库要求（不 squash、不删源分支，若有）。
【交付摘要格式】
- 结论：通过/未通过/卡住
- 改动文件：path (+增 −减)
- MR：链接 + 关联需求单（贴 `related_merge_requests` 核对结果）
- 验证：命令 + 退出码 + 关键输出尾部 ≤5 行
- 未解决/风险：
```

### 3.0 提交、派发与汇报规范（T215）

- **提交**：按逻辑分批（架构改动 / 测试 / seed 或文档分开），一个修复一个 commit；一轮修复只追加新提交，不改写历史、不 `amend`、不强推（首次改写历史需用户/总监工确认）；commit 信息带 `(#issue 号)`；推送前跑定向单测 + 函数覆盖率/分支覆盖率 ≥80%（能跑就跑 es9/doris 集成）；合并提交按仓库要求（不 squash、不删源分支，若有）。
- **新任务新开子任务不抽人**：新任务一律 `fleetd spawn` 新开 worker，不把正在跑任务的 worker 抽走/复用；同一任务纠偏才用 `fleetd interject`（同卡同 turn 改方向）。
- **seed 口径**：证书类测试复用现有 fixture——`local-dev/seed/assets/assets.jsonl` 只改现有行的列，不新增行；`manifest.json` 不改；需要新场景用运行期注入 + teardown（除用户明确批准）。
- **AICR 触发（R11/T222）**：**push 完立刻在 MR 评论 `/code-review-by-mr` 触发 AICR，不等流水线**（等 success/manual 太慢）；AICR 期间继续盯流水线，两边结果都报。触发后分支冻结，只有 AICR 返回阻塞才改，改完只推一次并立刻重评；本地 review exit 0 不等于 AICR 通过（详见 `docs/mr-aicr-protocol.md`）。
- **用户新要求先落台账**：凡是用户提的 Fleet 要求，先 `fleetd req add --quote "原话" --requirement "可验收的一句话" --card Txxx` 建条目，再开卡派活；只口头答应不建条目 = 要求会丢（见 §11.4）。
- **汇报底部待确认**：每轮汇报末尾固定一段「待你确认」，逐条列未确认的产出/决策项/我替用户做过的动作 **以及要求台账里已落地未确认的条目**（`fleetd req audit`）；无则写「待你确认：无」。
- **归档闸门（T228/R12）**：`fleetd archive` 只接受带 `userConfirmedAt` 的卡；没有就退出 1 并提示先汇报再让用户确认。顺序固定为「汇报（内容+证据）→ 用户明确说可以归档 → `fleetd confirm --task Txx` → `fleetd archive --task Txx`」；一次性到位用 `archive --user-confirmed`。例外只走 `--force --reason "..."`，理由写进 `archive-overrides.jsonl`。

### 3.1 消息契约（主对话 ↔ 子对话）

**下行（主对话 → 子对话）**：一条自包含任务卡，七要素缺一不可——`【任务】【工作区】【背景】【参考资料】【验收标准】【约束】【交付摘要】`（见 §3 模板）。worker 看不到主对话上下文，任务卡即全部输入；投递通道用 fleetd：新任务 `fleetd spawn --task Txx`（建会话 + 投递 + 把新会话写进对应卡片），已在线 worker 续派用 `fleetd send`（默认 steer；要排队用 `--queue`）。

**上行（子对话 → 主对话）**：交付摘要，必须含——结论（通过/未通过/卡住）、改动文件（path +增 −减）、验证（命令 + 退出码 + 关键输出尾部 ≤5 行）、未解决风险、结果证据路径（交付物/日志/报告位置）。只给结论与证据路径，不回传长文。

**运行中通信（心跳 + 插话）**：worker 每完成一个主要步骤、至少每 5 分钟，用 `fleetd beat --task <卡id> --note "<一句话>"` 报一次；主对话用 `fleetd beat --once` / `fleetd inbox` 看「最后活动 12s 前 · 正在 tool/call」并收到 `beat-stale`（>5 分钟）/`beat-dead`（>15 分钟）告警。要临时改方向用 `fleetd interject <alias|session> "<一句话>"`（走 DSH `session/prompt` 的 `mode=steer`，同一 turn 的下一个 step 生效；不可用时降级 cancel+resend 或下一轮 relay，并明确标记 degraded）；普通补充用 `fleetd send --queue`。目标卡在 `ask_user_question` 时 interject 直接报错「建议换人」，不会排队干等。

**主对话不转述子对话长文**：汇报只写结论、验收计数与证据路径；完整内容留在子对话或结果文件里，用「全文」入口/链接指向。

**验收与返工**：验收按 §4 逐条判定；不通过发返工任务书，最多 2 轮；超限转 `needs_decision` 或 `failed` 并升级。

**汇报定式引用关系**：唯一模板是 §5「汇报规范 v0.2」；`briefing-commander.md`「### 汇报（用户定式 v0.2）」与 `requirements.md` §5 均为其镜像，改格式先改本节，再同步两处，不得三处各写一套。

## 4. 验收协议（主对话 → 自己）

worker 回合结束后，插件把「回执事件」注入主对话（来源标记 fleet，不触发新一轮模型回合的注入方式按 E2/E4 结论选）。主对话必须：

1. 读回执：新增输出、改动文件、命令与退出码、耗时、错误尾部。
2. 对照任务书验收标准逐条判定 ✅/❌（不得只写「已通过」）。
3. 不通过 → 生成返工任务书发回同一 worker（或按策略换人），说明具体失败点与期望。
4. 通过 → 标记 passed，**先向用户汇报（内容+证据）并等用户明确确认**；确认后才归档（`fleetd confirm --task Txx` → `fleetd archive --task Txx`），未经确认保持 `passed/verifying`，不得自行归档。
5. 达到上限 → 升级 `needs_decision`，给 2–3 个选项与推荐。

## 5. 汇报规范 v0.2（固定 markdown 模板，主对话直接输出）

原生对话渲染 markdown，不做自定义卡片；边车仍按同一模板解析任务状态。

触发时机：任务开始、每轮验收结论、需要拍板、完成/失败、批次汇总。长任务每 60s 心跳一行。

```
**汇报 · T01 修复登录回调 401** · `进行中` · 14:35:12
- **验收**：2 项通过，1 项未过
- **证据**：src/auth/callback.ts +12 −4 · pnpm test 退出码 1 · 第 2 轮
- **下一步**：已把失败点发回 worker（第 3 轮），预计 3 分钟；超时自动换人。
- **会话**：session-<worker 会话 id>
```

渲染/格式要求：
- 抬头固定：`**汇报 · <TASK> <标题>** · `<状态>` · <时间>`
- 状态词只用解析器认识的枚举：`进行中` / `待拍板` / `已完成` / `已通过` / `失败` / `已暂停`（`未通过`、`返工` 也识别为返工）；自造词会停在「执行中」
- 正文按 验收（逐条或「N 项通过，M 项未过」） / 证据（文件 + 命令退出码 + 轮次） / 下一步 / 会话 排列；结论可选，心跳单行 `⏱ 心跳 · …` 不进汇报主体
- 需要拍板：在「下一步」里给 2–3 个选项并标推荐（`A（推荐）… / B … / C …`）
- 完整输出不进汇报；给「全文」入口
- 不输出 JSON / 自定义标记；边车解析 markdown 兜底
- 用大白话、结论先行、数据用表；不写本地绝对路径；无新进展只回一行（时间 + 各对话状态）
- **汇报末尾固定「待你确认」段**：逐条列未确认的产出/决策项/我替用户做过的动作；无则写 `待你确认：无`（不要省略）。

**写作风格（5 条，来自原 `reporting-style-spec`，现并入本节）**

1. **第一行必须是结论**（做了/没做/能不能/建议什么）；没进展就一句话。
2. **能下判断就下判断**；证据不足写「未验证 + 缺什么证据 + 何时补」，禁止「可能/大概/应该」。
3. **数据用表格**，并带来源（sha / note id / job id / 命令回执）。
4. **说大白话**：术语首次出现加括号解释；不写本地绝对路径、不贴日志原文。
5. **决策项给四件套**：选项 + 各自后果 + 推荐 + 不表态时的默认动作。

## 6. 打扰规则（只找用户三类事）

1. **需要业务决策**：两种方案都可行但取舍不同；需求本身有歧义。
2. **需要权限/凭据**：worker 权限确认；缺 key；需要登录。
3. **彻底失败**：返工上限后仍不通过、或 worker 无法继续。

其余一律自动处理：重试、换人、补用例、跑测试、整理汇报。禁止把「worker 还在跑」当问题来问。

## 7. 实时性

- 任务状态/会话状态：`ctx.sessions.list.subscribe` + `agent/assistant-stream`，目标 <1s。
- 汇报：验收结论产生即输出 `fleet-report`；插件 1s 内渲染。
- 心跳：运行中任务每 60s 一行；连续 3 次心跳无进展 → 标「疑似卡住」。
- 断线：UI 顶部显示「重连中」；重连后用 tail page 修补，不重放历史任务。

## 8. 持久化

- 任务表：`~/.dsh/dsh-fleet/state.json`，由边车 `tools/fleetd.py parse-reports --watch` 写入（tmp + rename + `state.lock`）；增量偏移在 `parse-offsets.json`。host 只保留 `/fleet/api/state` 的读写路由，不再做事件解析。安装/启动/排障见 `packages/dsh-fleet/README.md`、`tools/ROLLBACK.md`。
- 汇报：保留最近 200 条；完整输出引用会话事件 seq，不复制正文。
- 主对话历史：宿主会话日志，插件只读。
- 重启恢复：任务表 + `ctx.sessionPersistence.stat()` 校验会话仍存在；缺失会话标「worker 已丢失，需重新派发」。

## 10. 与验收场景的映射

| 验收场景 | 协议落点 |
|---|---|
| 一句「让 A 改 X，B 写测试」自动派发 | §3 任务书 + `fleetd spawn` |
| 完成立即出汇报卡；不通过自动返工 | §4 + §5 |
| 点任务看实时流；插话；中断 | 右栏 subagentchat + 控件（中断走宿主 control） |
| 重启恢复 | §8 |
| 汇报 5 字段齐全、验收逐条、下一步具体 | §5 模板 + UI 渲染约束 |
| Fleet 自建子对话并接管（P0） | §3.1 + `requirements.md` §4.2（进行中，未验收） |

## 11. 工作区总览与接班（T181 收敛版）

**真实痛点不是「卡片状态机」，而是：同时开多个工作区长期干活，却要来回切会话、切大脑。** 所以这里只做两件事——把「每个工作区现在什么局面」压成一屏文件，和让新会话 30 秒接上。不做排队、不做依赖图、不做状态机。

### 11.1 三条命令

| 命令 | 作用 | 关键参数 | 落盘 |
|---|---|---|---|
| `python D:\dsh-fleet\tools\fleetd.py overview` | **每工作区一行**：`工作区 \| 正在做什么（一句话）\| 是否需要你（是/否+一句话）\| 下一步`；末尾「跨工作区待办」≤5 条。**≤800 字** | `--json`（分组即结构）；`--write` 覆盖写 `state\overview.md`（带生成时间） | 只读 state.json；`--write` 只写 `state\overview.md` |
| `python D:\dsh-fleet\tools\fleetd.py brief` | 接班简报：当前在忙、各工作区状态、待决策、硬规矩、**待你确认（⑦）**。**≤2000 字**（T217 起扩容：新增 4 条硬规矩 + 要求台账段），直接粘成新总监工会话的第一条消息 | `--json` | 只读 |
| `python D:\dsh-fleet\tools\fleetd.py next` | 极简：只列 **3 条**「现在就该问用户 / 就该派」。不排序算法、不做依赖图 | `--limit N`（默认 3）；`--json` | 只读 |

`fleetd situation` 已收敛为 `overview`（旧名保留为别名，打一行提示，不再写 `situation.md`）。

外部事实全部只读、不联网：`state.json`（卡片）+ worker 会话日志尾部（事件类型+时间，按 mtime+size 缓存）+ `state\fleet_watch\state.json`（MR 评审/pipeline 事实）+ `heartbeat.json`（watcher 心跳）+ `state\fleet_watch\targets.json`（工作区登记表，只用它取显示名，采集归 T179）。

### 11.2 卡片只加两个可选字段

- `workspace`：工作区路径或简称（`D:\fofa-frontend-v5`）。`overview` 按它分组；没填就退化为 worker 会话目录名还原。
- `waiting_on`：在等谁——`user`（用户）/`dev`（dev、beta 这类非生产环境）/`prod`（生产）/`none`（不等人）。中英文都收（用户/开发/生产/无）。

```powershell
# 等你拍板的两张卡：workspace + waiting_on=user，选项与推荐写在 note 里（不再有结构化 decision）
python D:\dsh-fleet\tools\fleetd.py report --task T182 --status needs_decision `
  --workspace "D:\fofa-frontend-v5" --waiting-on user `
  --note "推荐 C（两者都做）：先脚本取证再人工复核。备选 A 人工清单 / B 纯自动化…"

# 等环境的卡：dev 验收 / 生产发布
python D:\dsh-fleet\tools\fleetd.py report --task T175 --status paused --workspace "D:\backend\backend" --waiting-on dev
python D:\dsh-fleet\tools\fleetd.py report --task T177 --status paused --workspace "D:\backend\backend" --waiting-on prod
```

`--waiting-on none`（或 `无`）就是「不等人」；两个字段和 note/evidence 一样会镜像进 `report-authority.json`，宿主 `/fleet/api/state` 的 POST 重建卡片后不会丢。

### 11.3 每轮唤醒的固定动作（照抄即可）

```text
1) python D:\dsh-fleet\tools\fleetd.py overview        # 一屏看完全部工作区（或直接读 state\overview.md）
2) 有「是——等你回话」→ 先把用户的话问掉（选项/推荐在卡 note 里），问完 report 回写卡
3) python D:\dsh-fleet\tools\fleetd.py next           # 就 3 件：问用户 / 派卡；照着做，不要自己发明队列
4) 派：复用原 worker 用 fleetd send，新任务用 fleetd spawn（派前 report --worker）
5) 收敛：worker 回合结束后验收，结论用 report 写卡（passed/failed/verifying + note）
6) 收尾：汇报末尾固定「待你确认」段（卡片待确认 + `fleetd req audit` 的要求条目）；没有就写「无」
7) 交班：新开会话时把 brief 的输出当第一条消息，从第 1 步重来
```

**禁止**凭上下文记忆派卡：说不清「现在该问谁 / 该派谁」就先跑 `next`。

### 11.4 用户要求台账与自动审计（T217）

**问题**：用户提的每条 Fleet 要求都散在对话和几份文档里——没有台账、没有审计，规则随对话滚掉，谁也说不清「哪条还没落地」。

**做法**：每条要求先落成 `state\requirements.json` 的一行（与 `state.json` 同目录的独立文件），再谈落地。

```powershell
cd D:\dsh-fleet
python D:\dsh-fleet\tools\fleetd.py req add --quote "用户：心跳汇报要每轮都有" --requirement "每轮汇报带心跳行" --card T203
python D:\dsh-fleet\tools\fleetd.py req list --pending                    # 未落地（pending/blocked）
python D:\dsh-fleet\tools\fleetd.py req landed --id R01 --evidence docs\fleet-operator-playbook.md
python D:\dsh-fleet\tools\fleetd.py req confirm --id R01                   # 只有用户点头才跑
python D:\dsh-fleet\tools\fleetd.py req status --id R02 --status blocked    # 受阻也照实记，不藏
python D:\dsh-fleet\tools\fleetd.py req audit                              # 三类清单 + 「待你确认」一行
```

- **字段**：`{id, sourceQuote, requirement, status: pending|landed|blocked, cardId, evidence[], confirmedByUser, createdAt, updatedAt, landedAt?, confirmedAt?}`；未知字段原样保留（手写文件不吃数据）。
- **写入**：`requirements.lock` 串行化 + tmp/`fsync`/`os.replace` 原子替换；独立文件、独立锁，不动 `state.json`，所以 `report` 与 `req` 能同时跑。
- **审计口径**（`req audit` / brief ⑦ / overview 末行 / watch 共用同一份判定）：未落地 = `pending` + `blocked`；已落地未确认 = `landed && !confirmedByUser`；无证据 = `landed && evidence 为空`。`req landed` 不带 `--evidence` 直接 exit 1，挡住「口头落地」。
- **出口**：`brief` ⑦「待你确认」段（全文末尾固定，卡片待确认 + 要求台账）；`overview` 末尾一行（无内容不出现，保 800 字预算）；`fleetd watch` 每轮都算，但只在待确认集合变化时推一条（签名存 `state\fleet_watch\requirements-audit.json`，重启不重复推，全确认后自动清签名）。
- **用户确认制**：`landed` ≠ 用户确认；确认必须由用户做（用户明确回话后，主对话才能跑 `req confirm`）。台账坏了（JSON 非法）读侧降级为空并打 warn，写侧报错退出、不覆盖原文件。

### 11.5 硬规矩同源（BRIEF_HARD_RULES）

`tools\fleetd.py` 的 `BRIEF_HARD_RULES` 是硬规矩的唯一来源：`fleetd brief` 原样打印，worker 任务书按 §3 模板复制同一套约束；改规矩先改它，再同步本文件 §3/§11 与 `briefing-commander.md`。T217 起固定包含：①用户新要求先落台账 ②新任务新开子任务（不抽走在跑的 worker）③提交/推送规范 ④每轮汇报末尾「待你确认」段 ⑤seed 口径 ⑥推送后立即触发 AICR（不等流水线，T222/R11）⑦归档前必须先汇报并等用户确认（T228/R12）。

## 12. 未决（等实验）
- E2：主对话嵌入方式；失败则切兜底布局。
- E4：审批代答是复用内置审批还是只读+深链（不自动批准是硬约束）。
- E6：`fleetd spawn` 文件桥 vs `session/prompt` 代发；当前只走 fleetd。
- E7：自建子对话（spawn）：已定为默认派发通道——子对话走 Fleet 自建 DSH 会话，不受 8 名额限制；Agent Teams 已弃用，仅历史兼容/故障回退。
