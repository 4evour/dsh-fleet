# Fleet 体验问题清单与落地（backlog）

> 日期：2026-12-11 · 范围：`D:\fleetcord\tools\`、`D:\fleetcord\docs\`（未动业务仓库、未改 `.dsh` 配置；修复逐项 commit，不 push）
> 用途：把老板抱怨的三类体验问题拆成**可判定、可验证、有证据**的条目，并记录本轮已落地的硬机制。
> 分级：**P0 = 阻断体验**（老板每天都卡在这里）／**P1 = 频繁痛**（每周撞几次）／**P2 = 打磨**。
> 每条固定五段：现象 / 证据 / 影响 / 候选改法 / 预估改动量。带「本轮已落地」的实现附验证命令。

## 0. 结论摘要

| # | 问题 | 级别 | 本轮状态 |
|---|---|---|---|
| P0-1 | 会话名是 `fe-563b`／`cert-1282c`，看不出在干什么 | P0 | **已落地**（spawn 中文默认标题 + status/targets 中文标题列） |
| P0-2 | 总监工长时间静默，20–30 分钟没有进展上报 | P0 | **已落地**（patrol 双阈值升级为 `【需处理】` 一行 + 修正 turn/end 判据） |
| P0-3 | 总监工忘记派活、自己改代码/改数据 | P0 | **已落地**（`fleet_lead_boundary.py` 扫 lead 会话硬执行动作 + patrol 集成） |
| P1-1 | 别名表是坟场：259 条 alias，225 条没有会话日志 | P1 | **已落地**（`tools/aliases_gc.py`：默认 dry-run，只删别名不删卡） |
| P1-2 | `spawn` 与 `register` 两套别名策略（中文只能靠 register 塞进去） | P1 | **已落地**（共用 ascii 别名规则；标题必须中文，spawn 缺 `--title` 直接报错） |
| P1-3 | `fleetd status` 每条 alias 全文件解压、死链也扫一遍 | P1 | 部分缓解（标题扫描封顶 16MB，全量 2.3s） |
| P1-4 | DSH 会自动改写会话标题，lead 给的 `--title` 会被冲掉 | P1 | 部分缓解（展示优先用卡片标题） |
| P1-5 | provider 400 空转：会话看着在跑，其实每轮都报错 | P1 | **已落地**（连续 2 轮同类 400 → 「建议停止并重派」+ 可执行命令） |
| P2-1…P2-5 | 表格对齐、排序、空输出语义、heredoc 误报等 | P2 | 部分落地（P2-3 显示宽度对齐、P2-4 heredoc 降噪） |

**已修不再报**（避免重复计账）：`tools/aicr-watch.py` 判重（created/updated 取新、标题分类、`BOT_HINTS` 补账号、已有结论不重发）、`tools/gate.py` 增量、`tools/deploy-preview.py`。

---

## P0-1 会话名是英文别名，老板看不出在干什么

**现象**
老板在 GUI 和汇报里看到的是 `fe-563b`、`cert-1282c`、`be-1275`；问「这是哪个任务」要 lead 每次口头翻译。`spawn` 的 `--title` 是必填项，于是调用方为了让参数校验过，直接把别名再抄一遍当标题。

**证据**
- `tools/fleetd.py:255`：`SPAWN_ALIAS_RE = ^[a-z0-9][a-z0-9_-]{0,31}$`，别名只能是 ascii；`tools/fleetd.py:1206-1210` 在 `build_spawn_request` 里拒绝中文别名——中文只可能出现在 `--title`。
- `tools/fleetd.py` 本轮改动前 `spawn.add_argument("--title", required=True)`（`git diff tools/fleetd.py` 可见改成 `default=None`）：必填但没有「人类可读」的约束，等于强制抄别名。
- `tools/targets.json` 实测：**259 条 alias，218 条是 ascii 句柄（`fe-563b`/`cert-1282c`/`be-1275`…），41 条是中文**（`dns垃圾桶与滥用`、`双视角-权限门`…）——同一个表里两种命名法并存，说明策略本身不统一（见 P1-2）。
- 展示侧（改动前）：`command_status` 只打 `alias + 时间 + last=`，`command_targets` 只打 `alias + session id`（`tools/fleetd.py:570`、`:692`），没有任何一列是中文。
- 中文标题其实一直存在，只是没和别名挂钩：`state.json` 里 T380 的标题是「BE !1275 写路径旧缓存清理」，它的 `workerSessionId` 正是 `be-1275`（`session-ef3182ea…`）；但改动前的 `fleetd status` 那行只显示 `be-1275`。另一侧，DSH 自己会给会话起中文标题（`zhengshu-qian` 的 `session/title` 是「补全证书前端：B1行响应性 + B2请求超时」），也没有任何工具把它和 alias 一起打出来。

**影响**
- 老板要多问一轮「这是哪个」，lead 每次汇报都要手工翻译 → 沟通成本按会话数线性增长。
- 错认会话 → 催错人／派错活；`fe-564` / `fe-564b` / `fe-564c` 这种后缀编号，人和模型都会混。
- 会话结束几天后回看日志，`cert-1282c` 完全无法复原当时在干什么。

**候选改法（硬机制，不靠"记得起好名字"）**
1. `spawn --title` 可省；缺省时按「卡片标题 > 任务书 `【任务】` 行 > 诚实占位 `未命名任务（alias）`」生成中文标题，并在 stderr 说明标题来源。**本轮已落地**（`tools/fleetd.py:1194` `derive_default_spawn_title`、`:1160` `_truncate_title`）。
2. 显式 `--title` 若是别名形状（`cert-1282c`）→ stderr 警告「老板只会又看到一个英文名」。**本轮已落地**（`tools/fleetd.py:1620`）。
3. 展示侧把别名翻成中文：`fleetd status` 每行带 `「中文标题」`；`fleetd targets --titles` 输出 `alias  session  中文标题`。来源优先级 = 卡片 `workerSessionId` 绑定 > 会话日志里的 `session/title`（DSH 的 GUI 标题）。**本轮已落地**（`tools/fleetd.py:469-568`、`:570`、`:692`）。
4. 别名降级为内部标识：spawn 时明示「别名只作内部标识」，文档里把 alias 描述成 session 句柄而不是任务名。**本轮已落地**（stderr 文案）。
5. 未做：`spawn` 成功后把 `alias → title` 落到独立索引 `state/alias-titles.json`（不改 `state.json` 结构），供 GUI/汇报直接取，免得每次都去解压日志。

**预估改动量**
已落地约 200 行（fleetd.py 标题工具 110 行 + spawn 默认标题 64 行 + 接线与 argparse 约 26 行）；剩余第 5 项约 40 行 + 一个索引文件。

---

## P0-2 总监工长时间静默：会话在跑，20–30 分钟没有进展

**现象**
worker 会话还在跑，但 20–30 分钟没有任何进展上报；老板不知道卡在哪，只能反复问 lead。真正卡死的会话（provider 400、`blocked` 等回答）要很久才被发现。

**证据**
- 会话内最长空档实测（**本轮新增的复现命令**）：`python tools/session-patrol.py --gaps`，53 份日志里 12 个会话 ≥ 23 分钟无任何事件：

  | alias | 最长空档 | 空档结束时刻 | 当时被判为 |
  |---|---:|---|---|
  | fe-563 | 781.0m | 12-11 09:35 | SILENT |
  | xmas-tree | 119.4m | 12-10 17:44 | SILENT |
  | verify-fe3 | 78.8m | 12-10 14:27 | DONE |
  | cert-1247 | 76.0m | 12-10 12:00 | SILENT |
  | be-1275 | 55.1m | 12-10 11:52 | ERRORED |
  | cert-1247c | 47.5m | 12-10 15:05 | DONE |
  | fe-564 | 45.3m | 12-10 13:40 | SILENT |
  | cert-1247b | 36.1m | 12-10 11:33 | ERRORED |
  | fe-564b | 32.9m | 12-10 16:33 | SILENT |
  | verify-fe | 32.5m | 12-10 12:00 | DONE |
  | aicr-history | 31.3m | 12-10 15:14 | DONE |
  | fe-564c | 23.0m | 12-10 18:19 | DONE |

  lead 自己也有 19.9 分钟的会话内空档（`--gaps` 输出了 `lead … 19.9m`）。
- **判据 bug（结构性）**：改动前 `tools/session-patrol.py` 用 `last_turn_end == "end"` 判断"干净收尾"，但 DSH 实际写的是 `completed` / `aborted` / `error` / `blocked`——53 份日志统计为 **completed 313、aborted 8、error 41、blocked 1**，`"end"` 一次都没出现。于是 `DONE` 是**死分支**，所有静默会话一律落进 `SILENT`/`IDLE`，既不能区分"干完了"与"卡死了"，也没有任何可贴进汇报的产物。
- 改动前静默只用 `--silent-min` 一个阈值，且没有「最后一句是不是交付摘要」的概念：`python tools/session-patrol.py` 的输出里，老板拿不到"该催谁、催什么"。
- 现有兜底不够：`fleetd watch` 的 heartbeat 默认 `beat_notify=dead-only`，只在 15 分钟无事件时推一条「【心跳·dead】」（`docs/fleet-operator-playbook.md:268`），不带「标题 + 卡在哪 + 建议动作」，也不是给老板看的汇报句式。操作手册里的静默处置是**人肉流程**（`docs/fleet-operator-playbook.md:148-150`：先看是不是停在 `ask_user_question`，是就换人）。
- 静默判定用文件 mtime：复制/触碰日志会骗人，不能作为"最后活动"。

**影响**
- 老板在 20–30 分钟的黑箱里反复追问 → 打断 lead，也打断不了正在空转的 worker。
- 卡死与"正在长跑"不可区分 → lead 往往"再等等"，最坏等 781 分钟（fe-563）。
- provider 400 这类错误轮（实测 lead 会话 `errors=5`，`last_error` 是 `400 … reasoning_content … must be passed back`）在静默期里完全没有出口。

**候选改法（硬机制）**
1. 双阈值：`--silent-min 15` 判状态，`--escalate-min 20` 才升级；输出**一行可直接贴进汇报**的
   `【需处理】<中文标题>（<alias>） · 静默 N 分 · 建议动作：<action>`。**本轮已落地**（`tools/session-patrol.py:261`）。
2. 修 turn/end 判据：`CLEAN_TURN_ENDS = {completed, end}`；`DONE` 与 `SILENT` 的分界线是「最后一句话是不是交付摘要」。**本轮已落地**（`tools/session-patrol.py:66`、`:235`）。
3. 交付摘要判定要**先看否定词**：`未落地`/`未完成`/`未通过` 一律不算摘要——"把卡死判成已交付"比"把已交付判成待处理"贵得多。**本轮已落地**（`tools/session-patrol.py:69-76`、`:158`）。
4. 只在**一线卡片**上升级（`state.json` 里非归档、状态 `running/verifying/needs_decision/rework/blocked/paused` 且绑定 worker），否则 259 条历史 alias 会把报告淹掉。**本轮已落地**（`tools/session-patrol.py:131` `load_active_sessions`）。
5. 静默按**最后一个事件的时间戳**算，而不是 mtime。**本轮已落地**（`tools/session-patrol.py:210`）。
6. 未做（下一步）：把升级行自动 steer 给 lead（`fleetd send <lead> "【需处理】…"`），或写进当天的巡检卡；本轮刻意不自动建卡——任务号是稀缺资源，乱建卡比不建更糟。

**预估改动量**
已落地约 240 行（session-patrol.py 161 → 399 行：判据修正 + 升级 + 空档视图 + 一线卡过滤）；第 6 项约 60 行。

---

## P0-3 总监工越界：该派出去的活自己干

**现象**
本该 `spawn`/`send` 给 worker 的活（改代码、改数据、跑仓库写操作），lead 自己上手做，违背「只统帅不执行」。

**证据**
- 新增检测工具实测（**本轮的复现命令**）：

  ```
  python tools/fleet_lead_boundary.py
  【需处理】lead 越界：lead 出现 46 次硬执行动作（改代码/改库/仓库写操作），派活信号 59 次 · …
    执行明细：硬:git-add×25, 硬:git-apply×2, 硬:git-checkout×4, 硬:git-commit×3,
              硬:git-merge×1, 硬:git-push×8, 硬:git-rebase×3,
              软:PowerShell-写×341, 软:edit×10, 软:git-fetch×4, 软:write×36, …
    18:52:26  [硬] git commit: git commit -F (Join-Path $env:TEMP 'fe-563.txt') 2>
    19:36:38  [硬] git push: git push origin HEAD 2>
    19:37:03  [硬] git push: git push --force-with-lease origin HEAD 2>
  派活信号：report×1, send×28, send_message×2, spawn×24, subagent×4（共 59 次）
  ```

  （上面是快照；lead 会话还在跑，写完这篇后重跑已是 **47 硬 / 462 软**，口径不变。）

  统计口径：lead 会话（`session-752fc0c4…` / alias `lead`，1180 次 `tool/call`）里 `write`/`edit` 工具、`git add|commit|push|checkout|apply|rebase|merge`、SQL 写、删除、就地改文件 = **硬执行 46 次（快照）**；写 fleet 自己的 `docs/`、`state/`（写卡、写证据）算软写入，不计越界。
- 结构原因：**没有任何地方检查 lead 有没有执行**。`docs/orchestrator-protocol.md` 只有文字规则；`session-patrol.py` 只看 worker 静默；`fleetd` 的 `preflight` 是推送前的 Go 仓库门禁（`tools/fleetd.py:11616`），不是行为边界检查。
- 危险已经发生过：`tools/fleetd.py` 文件头注释记录了 T180/T181/T184 在同一时间多个 worker 编辑同一文件导致 `report` 崩、`ls`/`watch` 未实现（`tools/fleetd.py:2-5`）——lead 自己上手改同一个仓库，正是这类并发写风险的上游。
- 同一份日志里 lead 的会话标题是「Fleet 会话文件缺失报错」，而它当天在跑 `git push --force-with-lease`：从标题看不出 lead 在干活还是在派活（与 P0-1 同源）。

**影响**
- lead 变成"最慢的 worker"：上下文被代码细节占满，失去全局监督与验收视角。
- lead 与 worker 抢同一工作区 → 并发写、互相覆盖（历史事故见上）。
- 越界动作**不可见**：老板只看到"进度慢"，看不到"谁在做"。

**候选改法（硬机制：检出，而不是提醒）**
1. `tools/fleet_lead_boundary.py`：从 lead/commander 的会话日志里数执行动作，区分**硬**（改业务代码/仓库/数据）与**软**（写 fleet 自己的报告、脚本、日志），输出判决 + 明细，`--max-exec 0` 为默认容忍度（`tools/fleet_lead_boundary.py:215` `classify_tool_call`、`:248` `scan`）。**本轮已落地**。
2. 接进巡检报告：`python tools/session-patrol.py --lead-boundary` 会追加「lead 边界检查」段（`tools/session-patrol.py:270` `lead_boundary_lines`）。**本轮已落地**。
3. 未做（下一步，**唯一能"拦住"而不是"事后统计"的机制**）：`fleetd lead-check` 子命令 + 落盘自检清单 `docs/lead-preflight.md`——lead 在第一次 `write`/`edit`/`git` 前必须跑一次；它读当前会话最后 N 个 `tool/call`，发现硬执行就退 10，并打印「这活该 spawn 给谁」。
4. 未做：把 lead 会话的 cwd 收窄成"业务仓库只读"，需要 DSH 侧 sandbox 配置，超出 `tools/` 范围。

**预估改动量**
已落地约 410 行（fleet_lead_boundary.py 379 行 + patrol 集成约 25 行 + 回归用例）；第 3 项约 80 行 + 一份清单文档。

---

## P1-1 别名表是坟场：259 条 alias，225 条没有会话日志

**现象**
`fleetd status` 225 行 `(log not found)`；"现在在跑哪些"要人工过滤。

**证据**
- 实测：`tools/targets.json` 259 条 alias，只有 **34 条**能在 `~/.dsh/sessions` 找到会话日志（**225 条死链，87%**）。命令：`python tools/session-patrol.py | Select-String "UNKNOWN" | Measure-Object`。
- `register_alias`（`tools/fleetd.py:743`）只增不删；`load_targets` 不剪枝。

**影响**
- 老板/lead 找活线要人工过滤；patrol 大部分时间在扫死链（本轮加了 `--only` / 一线卡过滤缓解）。
- 新 alias 撞名风险；`targets.json` 越写越大，`status` 越跑越慢。

**候选改法**
`fleetd targets --alive`（有日志或有卡绑定）+ `fleetd prune-aliases --dry-run/--apply`（无日志、无卡绑定、最后活动 >30 天才删）；或给 `targets.json` 每条加 `lastSeen`（**不动 `state.json` 结构**）。

**本轮已落地（2026-12-11）**
新增 `tools/aliases_gc.py`，把「别名」与「任务卡」彻底分开：

- 默认 dry-run：打印**将删除的别名清单** + **每个保留项的理由**；`--apply` 才写 `targets.json`。
- 保留规则（按优先级）：指挥官路由 → 任意卡片 `workerSessionId` 绑定（含归档卡）→ 会话目录存在但日志未落盘 → 有 `session.v4.jsonl.zstd`。其余才删。
- 只改 `targets.json`：**从不改 `state.json`、从不删卡**；与 `fleetd` 共用 `targets.json.lock`，写前在锁内重读，期间新增/改绑的 alias 一律保留。
- 安全闸：`sessions` 树任一子目录读不了就整体拒绝（exit 3），绝不把「读不到」当「全是死链」。
- 本机实测：265 条 alias，保留 40，将删除 225（`--json` 同口径），与清单里的 225 条死链吻合。

**预估改动量** 新增工具 ~300 行 + 回归 9 条；一次人工确认的 `--apply`。

---

## P1-2 `spawn` 与 `register` 两套别名策略

**现象**
`spawn` 只收 `[a-z0-9][a-z0-9_-]{0,31}`，`register` 却什么都能塞（包括中文）。

**证据**
- `tools/fleetd.py:1210`：`build_spawn_request` 严格校验别名。
- `tools/fleetd.py:743`：`register_alias` 只做 `strip().lower()`，**没有**别名正则 → 41 条中文 alias 就是这么进来的。
- `docs/fleet-operator-playbook.md:15` 写的是「一个 alias 只对应一个 session；新任务用新 alias（如 `t91` 起递增）」，与表里 41 条中文 alias 不符。

**影响**
同一概念两种写法；文档与数据不一致；跨工具（patrol / watch / verify）对"合法别名"的判断各不相同。

**候选改法**
二选一并写进协议：① `register` 也走 `SPAWN_ALIAS_RE`，中文一律进 title（推荐，与 P0-1 一致）；② 反向放开，别名允许 CJK，但内部 id 用短 uuid。同时补一条「别名只作内部标识」的说明。

**本轮已落地（2026-12-11，选①）**
- **一条策略、两个入口**：`validate_alias()` 同时被 `spawn`（`build_spawn_request`）和 `register`（`register_alias`）调用；别名强制 `[a-z0-9][a-z0-9_-]{0,31}`，大小写归一为小写。`register` 收到中文/空格/超长别名直接 exit 1，并提示「中文请写进 --title」。
- **标题强制中文人类可读**：`spawn` 不给 `--title` 从「静默复制别名/占位」改成**用法错误**（exit 1）。报错里带一条按「卡片标题 > 任务书【任务】行 > 诚实占位」现算的建议标题，复制即可用；`--json` 下输出 `code=usage/missing-title` + `suggestedTitle`。
- `--title` 为别名形状（`fe-563b`）或纯 ascii（无中文）同样 exit 1；别名只作内部标识。
- **兼容性说明**：这是本轮唯一一处刻意改变的 CLI 语义（`spawn` 不传 title：静默默认 → 报错），已写进 `docs/fleet-operator-playbook.md` §2；其余子命令行为不变。

**预估改动量** ~40 行（fleetd.py 校验与报错）+ 命名回归 10 条；存量中文 alias 由 P1-1 的 GC 清理，不批量改绑。

---

## P1-3 `fleetd status` 每条 alias 整文件解压

**现象**
`fleetd status` 259 条 alias、34 份会话日志，全量 2.3 秒；`status` 还是 `_worker_status_map` 的数据源（`tools/fleetd.py:10523`），跑得越多越慢。

**证据**
- `command_status`（`tools/fleetd.py:570`）对每条有日志的 alias 解压整份日志（本轮改成 `scan_session_log`，扫描封顶 16MB，`tools/fleetd.py:509`）。
- 实测：`status` 2.29s、`targets --titles` 1.97s（本机 34 份日志 / 30MB）。

**影响**
巡检频率受限（watch 循环每 30s 跑 patrol 时会叠加）；`_worker_status_map` 又被 watch 用，慢会拖住心跳判断。

**候选改法**
`--alive-only`；给日志建 mtime 索引（`state/session-index.json`，不改 state.json）；`status --json` 让上层不再二次解析文本。

**预估改动量** ~30 行（部分已由 16MB 封顶缓解）。

---

## P1-4 DSH 会自动改写会话标题，lead 给的 `--title` 会被冲掉

**现象**
`spawn --title "T393 · 补全证书前端"` 建出来的会话，过一会儿 GUI 标题可能变成别的东西。

**证据**
- lead 会话日志里 `session/title` 事件出现 3 次：`1` → `Session 1` → `Fleet 会话文件缺失报错`；配套 `session/title-llm-request` 的 system prompt 明确要求「Generate the session title from the supplied human messages」——即 DSH 用**首条用户消息**重新生成标题。
- 因此"派单时给的中文标题"只保证建会话那一瞬间，之后由 DSH 的 title-llm 接管。

**影响**
老板看到的标题可能是 `Session 1` 或与任务无关的句子；也正是 P0-1 里"标题不可靠"的一半原因。

**候选改法**
展示侧优先用**卡片标题**（本轮已落地：`fleetd.py:556` `display_session_title` 卡片 > 日志）；进一步在 spawn 的首条 prompt 里放固定题头（`# T393 · <标题>`），让自动标题至少有正确语料；是否需要关掉自动标题属 DSH 配置，本轮不动。

**预估改动量** ~10 行（已落地大半）。

---

## P1-5 provider 400 空转：会话看着在跑，其实每轮都报错

**现象**
会话 turn 没结束、日志还在写，但每一轮都因为 provider 错误失败。

**证据**
- 53 份日志里 `turn/end reason.kind == "error"` 共 **41 次**；lead 会话 `errors=5`，`last_error` 为 `400: {"message":"The reasoning_content in the thinking mode must be passed back to the API…"}`；`cert-1247b` 整个会话就是 ERRORED 收尾。
- 改动前 patrol 只把 ERRORED 当普通状态统计，不进汇报。

**影响**
静默期里没人知道 worker 已经死了（与 P0-2 同源），白等。

**候选改法**
ERRORED 直接升级成 `【需处理】`（**本轮已落地**）；下一步做错误分类白名单（400 参数类不自动重试、429/5xx 自动重发一次并标注 `degraded`）。

**本轮已落地（2026-12-11，第二轮）**
- `inspect()` 现在保留**每轮结果**（`turn_errors`：`None`=该轮正常结束，字符串=该轮 error 原文），不再只留最后一条。
- `classify_provider_error()` 把错误归成稳定类：`400/reasoning_content`、`400/context_length`、`400/invalid_request`、`400/other`、`429/rate_limit`、`5xx/server`。只有**同一类 400** 才可能触发「连续」。
- `repeated_provider_error()`：最近连续 N 轮（默认 2，`--provider-repeat N`）同类 400 → 立即升级（**不**等 `--escalate-min`，因为每轮都在失败，等 20 分钟没有意义）。
- 升级行固定包含「**建议停止并重派**」+ 一条可直接执行的 `fleetd send <alias> --queue "【停止并重派】…"` 建议命令；**只打印，不自动执行**。429/5xx 仍走旧的「重发上一条指令」，不催换人。
- 本机实测：`be-1275` 的 `turn_errors` 末尾正是两条 `400 … reasoning_content … must be passed back`，`python tools/session-patrol.py --only be-1275 --escalate` 输出含「建议停止并重派」的升级行，exit 10。

**预估改动量** `session-patrol.py` +约 90 行（分类/连续判定/升级行/`--provider-repeat`）+ 回归 12 条；自动重发仍**不做**（400 参数类重发不会变好，429/5xx 的自动重发另行设计）。

---

## P2 打磨

| # | 问题 | 证据/位置 | 候选改法 | 预估 |
|---|---|---|---|---|
| P2-1 | 升级行的句式没有进协议，汇报模板与 patrol 输出各写各的 | `docs/orchestrator-protocol.md` §汇报模板 | 把 `【需处理】标题 · 静默 N 分 · 建议动作` 写进协议，作为固定汇报行 | 5 行 |
| P2-2 | `--escalate` 在没有一线卡时输出为空，容易被读成"没事" | `tools/session-patrol.py` 的 `--escalate` 分支 | 空时打一行「当前无需处理」 | 3 行 |
| P2-3 | patrol 表格用 `%-14s` 对齐，中文列会错位 | `tools/session-patrol.py` 打印表 | 按显示宽度（wcwidth）补空格 | 15 行 |
| P2-4 | `fleet_lead_boundary` 的软/硬判定是启发式，heredoc 里的文本会被误当命令 | 实测 `PowerShell-写` 341 次中含 here-string 内容 | 解析 `arguments.command` 时剥掉 `@'…'@` / `<<'EOF'` | 20 行 |

**本轮已落地（P2-4，2026-12-11）**
`fleet_lead_boundary.py` 在匹配前先 `strip_heredoc_bodies()`：

- PowerShell here-string `@'…'@` / `@"…"@`（开符行尾、闭符行首，含缩进容错）；
- bash/sh heredoc `<<EOF` / `<<-EOF` / `<<'EOF'` / `<<"EOF"`，忽略 `<<<` 与引号里的 `<<`；
- 只剥正文、保留命令行，所以 **heredoc 前后的真实 `git commit`/`git push` 仍判硬**；正文里的 `Set-Content`、`git commit`、`fleetd spawn` 不再计入软/硬/派活信号。

软/硬规则写死在模块 docstring：**硬** = 改业务代码/业务仓库/数据（write/edit 落在 fleet 根之外、git 写子命令、SQL 写、删除/移动、就地改文件）；**软** = 写 fleet 自己的 docs/state、`Set-Content`/`Out-File`/重定向、依赖安装、内联脚本写；**不判定** = 只读 git 与 here-string/heredoc 正文。

验证：`python -m pytest tools/tests/test_lead_boundary_heredoc.py -q`（13 条，含 here-string/heredoc/`<<<`/前后真实命令的对照）。
| P2-5 | `fleetd targets` 只按码位排序，中文与 ascii 混排 | `tools/fleetd.py:692` | `--sort alive\|recent\|name` | 15 行 |

**本轮已落地（P2-3，2026-12-11）**
`session-patrol.py` 的表格不再用 `%-14s` 数码位，改为按**显示宽度**对齐：`display_width()` 用 `unicodedata.east_asian_width` 把 W/F（东亚宽/全角）算 2 列、组合字符算 0 列；`format_table_row()` 补空格，文本列超宽时按显示宽度截断（加 `…`），右对齐的数字列只 pad 不截断（避免改数值语义）。中文 alias / 中文标题与 ascii 行从同一显示列开始，`--gaps` 表同样处理。

验证：`python tools/session-patrol.py --only be-1275 --only lead`，两行的 `last` 列与 `标题：` 行起点对齐；回归见 `tools/tests/test_patrol_table.py`（9 条）。

---

## 比「记得更勤快点」更硬的机制：对照表

| 机制 | 触发点 | 拦截还是事后 | 本轮状态 |
|---|---|---|---|
| 中文默认标题（卡片 > 【任务】行 > 诚实占位） | `spawn` 时 | **前置** | 已落地 |
| 别名只作内部标识（status/targets 中文列） | 每次看板/巡检 | 前置 | 已落地 |
| 双阈值静默升级 `【需处理】… 建议动作` | 静默 20 分钟 | 事后（20 分钟窗口） | 已落地 |
| 交付摘要判据（先看否定词） | 静默分类时 | 防"假完成" | 已落地 |
| 只升一线卡片（非归档、非终态） | 升级时 | 降噪 | 已落地 |
| 静默按最后事件时间戳而非 mtime | 分类时 | 防误判 | 已落地 |
| lead 越界扫描（硬/软分级 + 明细） | 每轮巡检 | 事后 | 已落地 |
| lead 执行前自检清单 + `fleetd lead-check` | 第一次 write/edit/git 前 | **拦截** | 未做（P0-3 第 3 步，最该补） |
| lead 会话 cwd 收窄（业务仓库只读） | 会话创建时 | 拦截 | 未做（需 DSH 配置） |
| 别名剪枝 / `--alive` | 巡检前 | 降噪 | 未做 |

---

## 本轮落地与验证命令

改动文件（均在允许范围内）：

| 文件 | 改动 | 规模 |
|---|---|---|
| `tools/fleetd.py` | spawn 中文默认标题（`--title` 可省）、别名形状标题警告、`status` 中文标题列、`targets --titles`、标题工具函数 | **+约 200 行**（新建 174 行工具 + 接线 26 行），改 2 处老逻辑 |
| `tools/session-patrol.py` | turn/end 判据修正（completed/aborted/error/blocked）、交付摘要+否定词、双阈值升级、一线卡过滤、`--gaps` 空档视图、`--lead-boundary` 集成 | **161 → 399 行**（+238） |
| `tools/fleet_lead_boundary.py` | **新增**：lead/commander 越界执行检测（硬/软分级、明细、退出码 0/10/2、纯文本 fixtures） | **新增 379 行** |
| `tools/tests/test_fleet_experience.py` | **新增**：22 条回归（命名/静默/越界） | **新增 244 行** |
| `docs/fleet-experience-backlog.md` | **新增**：本文件 | **新增 351 行** |

验证命令与退出码（本机实跑，UTF-8 控制台）：

```
# 1) 三项改动的回归（22 passed）
python -m pytest tools/tests/test_fleet_experience.py -q
# → exit 0

# 2) 全量工具回归，确认没有回归（616 passed, 44 subtests）
python -m pytest tools/tests -q
# → exit 0

# 3) 命名：status 带中文标题；targets --titles 出中文列
python tools/fleetd.py status | Select-String "^cert-1282c"
# → cert-1282c  12-10 17:16  last=turn/end  「证书 !1282 五条阻塞（二次接管）」  …   exit 0
python tools/fleetd.py targets --titles | Select-String "^fe-563b"
# → fe-563b  session-99bcbceb-…  前端 !563 第4轮 B1响应性+B2超时                exit 0

# 4) 命名：不给 --title 也生成中文标题（dry-run 不产生副作用）
python tools/fleetd.py spawn t704-probe --cwd D:\fleetcord --prompt "【任务】优化 Fleet 体验：先出问题清单`n【工作区】D:\fleetcord" --dry-run
# → stderr: spawn: 未给 --title，默认标题「优化 Fleet 体验：先出问题清单」（来源：任务书【任务】行）
# → exit 0

# 5) 静默升级：一行可直接贴报告（分钟数会随时间增长，下面是快照）
python tools/session-patrol.py --only cert-1282c --only fe-563b --escalate
# → 【需处理】证书 !1282 五条阻塞（二次接管）（cert-1282c） · 静默 1049 分 · 建议动作：…
# → 【需处理】前端 !563 第4轮 B1响应性+B2超时（fe-563b） · 静默 57 分 · 建议动作：…
# → exit 10（有 SILENT，符合约定）

# 6) 静默证据：会话内最长空档
python tools/session-patrol.py --gaps
# → 12 个会话 ≥ 23 分钟无事件；lead 自身 19.9m；exit 0（诊断视图）

# 7) 越界检出：lead 自己 push/commit
python tools/fleet_lead_boundary.py --tail 3
# → 【需处理】lead 越界：46 次硬执行动作 / 派活信号 59 次；exit 10

# 8) 越界检出接进巡检报告
python tools/session-patrol.py --lead-boundary --only lead
# → 表格 + 「lead 边界检查：」段；exit 0（巡检退出码仍只表达静默，避免拖累 watch 循环）

# 9) 语法门禁
python -m py_compile tools/fleetd.py tools/session-patrol.py tools/fleet_lead_boundary.py
# → exit 0
```

---

## 本轮追加落地：P1/P2 五项（2026-12-11 第二轮）

五项独立 commit（只 add `tools/` 与 `docs/`，不 push；`packages/` 一律不动）：

| 文件 | 改动 |
|---|---|
| `tools/aliases_gc.py` | **新增**：别名表 GC——默认 dry-run、输出将删清单与保留理由、只删 alias 不删卡、锁内重读防并发误删 |
| `tools/tests/test_aliases_gc.py` | **新增**：9 条回归（保留/删除规则、dry-run 不写盘、apply 不动 state、读不到 sessions 拒删） |
| `tools/fleetd.py` | **P1-2**：`validate_alias()` 统一 spawn/register；`validate_human_title()` 强制中文标题；spawn 缺 `--title`/别名形状/纯 ascii 标题 exit 1，报错带建议标题；register 中文别名 exit 1 |
| `tools/tests/test_naming_policy.py` | **新增**：10 条命名回归（别名规则、register 拒绝中文、spawn 三种标题错误、JSON 错误形状） |
| `tools/session-patrol.py` | **P1-5**：按轮保留 error、`classify_provider_error()`、`repeated_provider_error()`、`--provider-repeat`、升级行「建议停止并重派」+ 可执行命令 |
| `tools/tests/test_patrol_provider.py` | **新增**：12 条 provider 回归（分类、连续/中断、升级行、真实 zstd 会话端到端） |
| `tools/session-patrol.py` | **P2-3**：`display_width()`/`format_table_row()`，按东亚显示宽度补空格；超宽文本截断、数字列不截断 |
| `tools/tests/test_patrol_table.py` | **新增**：9 条对齐回归（ascii/CJK/全角/组合字符、last/title 同列、数字不截断） |
| `tools/fleet_lead_boundary.py` | **P2-4**：`strip_heredoc_bodies()` 剥 here-string/heredoc 正文；软/硬规则写进 docstring；真实命令（前后）仍检出 |
| `tools/tests/test_lead_boundary_heredoc.py` | **新增**：13 条降噪回归（PS/bash heredoc、`<<<`、前后真实命令、scan 计数） |

验证命令与退出码（本机实跑，UTF-8 控制台）：

```
# 10) 别名 GC：dry-run 只打印，不写 targets/state
python tools/aliases_gc.py
# → aliases-gc: 265 个别名 · 保留 40 · 将删除 225（dry-run，未写 targets.json；只删别名，不删任务卡）
# → exit 2（有可删除项；与 fleetd gc 的 drift 口径一致）

# 11) 别名 GC 的机器口径
python tools/aliases_gc.py --json | python -c "import json,sys; d=json.load(sys.stdin); print(d['total'], len(d['keep']), len(d['prune']))"
# → 265 40 225（exit 2；--apply 才写）

# 12) P1-2：spawn 不给 --title -> 用法错误 + 建议标题（不再静默复制别名）
python tools/fleetd.py spawn fe-563b --cwd D:\fleetcord --prompt "【任务】前端 !563 第4轮 B1 响应性`n【工作区】D:\fleetcord" --dry-run
# → stderr: spawn: 缺少 --title：标题必须中文人类可读，别名 fe-563b 只作内部标识。
#            建议：--title "前端 !563 第4轮 B1 响应性"（来源：任务书【任务】行）
# → exit 1

# 13) P1-2：register 拒绝中文别名（用一个真实 session id，确保走到别名校验）
python -c "import json,subprocess,sys; sid=json.load(open('tools/targets.json',encoding='utf-8'))['lead']; sys.exit(subprocess.call([sys.executable,'tools/fleetd.py','register','中文别名',sid]))"
# → stderr: register: alias '中文别名' 不合法 — 别名只作内部标识：必须匹配 [a-z0-9][a-z0-9_-]{0,31}；中文请写进 --title（人类可读标题）
# → exit 1（校验在写 targets 之前）

# 14) P1-5：连续 2 轮同类 provider 400 -> 建议停止并重派 + 可执行命令
python tools/session-patrol.py --only be-1275 --escalate
# → 【需处理】BE !1275 写路径旧缓存清理（be-1275） · provider 连续 2 轮同一类 400/reasoning_content（…） · 建议停止并重派 · 建议命令：python tools\fleetd.py send be-1275 --queue "…"
# → exit 10（ERRORED 仍按原约定）

# 15) P2-3：中文 alias 与 ascii alias 的 last/title 从同一显示列开始
python tools/session-patrol.py --only be-1275 --only lead
# → alias 列宽按显示宽度补齐；两行 last 列与「标题：」行对齐（中文一行不再右移）

# 16) P2-4：here-string 正文不误报，前后真实命令仍检出
@'
import sys, json
sys.path.insert(0, "tools")
import fleet_lead_boundary as m
def hit(cmd):
    call = {"type": "tool/call", "data": {"name": "pwsh", "arguments": json.dumps({"command": cmd})}}
    return m.classify_tool_call(call)[1]
print("here-string:", hit("$m = @'\ngit push origin HEAD\n'@"))
print("real:", hit("git push origin HEAD"))
'@ | python -
# → here-string: None / real: git-push（exit 0）
```

---

## 最该先做的 3 项（我认为的顺序）

1. **P0-3 的拦截版：`fleetd lead-check` + `docs/lead-preflight.md` 自检清单。**
   理由：三项里只有"越界"是**根因级**的——lead 一旦自己下场，静默和命名都会恶化（它没空巡检、它自己的会话名也不反映在派活）。而本轮做的是"事后统计"，属于**能看见但不能阻止**；把检查前移到 `write`/`edit`/`git` 之前，才能真拦住。成本 ~80 行，收益是把"记得只统帅"换成"做不到就报错"。

2. **P0-2 的第 6 步：升级行直接推给 lead（`fleetd send`）+ 写进协议的固定汇报行。**
   理由：升级行现在**已经能生成**，但还停在"谁跑 patrol 谁看见"。老板抱怨的是"20–30 分钟没进展"，只有让这条行自动进 lead 的会话/汇报模板，20 分钟窗口才真的闭合；否则机制依赖 lead 记得跑 patrol——又回到"记得勤快点"。成本 ~60 行 + 协议 5 行。

3. **P1-1 别名剪枝（`targets --alive` + `prune-aliases --dry-run`）。**
   理由：259 条 alias、225 条死链是**噪声底座**——它让 patrol/status/任何看板都不可读，也是老板"看不出在干什么"的一部分（表里一大半是幽灵）。剪枝不改变行为，但让剩下 34 条活线一眼可读，前面两项机制的信号才不被稀释。成本 ~60 行，风险低（dry-run 先行）。

> 补充说明：P0-1 之所以不在这三项里，是因为**本轮已经落地**，只剩 P1-4（title 被 DSH 改写）这类打磨；P0-2/P0-3 的**检出侧**也已落地，上面 1、2 是它们的"拦截侧/闭环侧"。

---

## 不建议做（否决项，避免下次重复讨论）

- **不**自动给静默 worker 建新任务卡：任务号是稀缺资源，自动建卡会让看板失去可信度；改用 `fleetd send` 催 + 人工决定。
- **不**在 `state.json` 里加字段存标题/静默阈值：本轮硬约束是不改结构；标题可现算（卡片 > 日志），阈值走 CLI 参数。
- **不**让 patrol 的退出码兼任"越界门禁"：`watch` 循环依赖 `10 = 有静默`，混入越界会把心跳判断带偏；越界用自己的工具/自己的退出码。
- **不**靠 prompt 里加一句"记得派活"：本轮三处证据（`--gaps` 的 12 条长空档、46 次硬执行、218 个 ascii 别名）都说明**行为规则需要外部检查**，不是措辞问题。
