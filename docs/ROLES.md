# 角色与边界（Fleet 调度）

本仓库用 `tools\fleetd.py` 向多个 DSH 会话派任务，推进多个 GitLab MR 的修复与合并。参与方只有三种角色：lead、worker、verifier。角色之间只通过任务书（brief）与回报交接，不共享对话上下文。边界按职责切分，不按工作量切分：lead 不写代码，worker 不验收自己，verifier 不改代码。

## 1. 角色总览

| 角色 | 是谁 | 唯一产出 |
|---|---|---|
| lead | 根会话 | 任务书、派发、汇总汇报、MR 层面的推送决定 |
| worker | `fleetd` 派出的子会话 | 限定范围内的代码改动 + 带证据的回报 |
| verifier | 独立子任务 | 用统一脚本复跑出的 verdict 与依据 |

## 2. lead（总调度）

做：

- 拆任务，写 brief，选人派活。
- 收集 worker 回报，决定返工、换人或升级。
- 向用户汇报，需要业务口径时向用户拍板；在 MR 层面决定是否推送。
- 只在汇总层面看结论与改动规模。

不做：

- 不自己逐行复核代码。
- 不自己跑验证命令，也不替 worker 收尾或替 verifier 判分。

## 3. worker（实现者）

做：

- 在 brief 指定的 worktree 与文件范围内实现修复。
- 自测并留存每条命令原文与退出码，按下方格式回报证据。

不做：

- 不 commit、不 push、不跑 `review.py`。
- 不调用 `ask_user_question`，遇阻直接上报 lead。
- 不改 brief 之外的文件，不动共享基础设施层，除非 brief 明确授权。

回报格式（五项，缺一不可）：

1. 结论：完成 / 未完成 / 卡住。
2. 改动清单：每个文件的路径与增删行数。
3. 每条验证命令原文与退出码。
4. 失败摘要：报错首行与定位结论。
5. 未做项与原因。

## 4. verifier（验收者）

做：

- 拿 worker 回报与验收清单，用 `tools\verify-task.ps1` 重跑证据，逐条判 通过 / 不通过并给出 verdict。

不做：

- 不改代码、不修 bug。发现问题只回报 lead，并附证据。

输入与产出：输入为仓库路径、分支、逐条可判定的验收清单、允许的验证命令与参数；产出为 `verify.json` 路径、15 行以内摘要、每条清单项的通过依据（对应 verify.json 的 step 名与 exit code）。

脚本参数：`-Repo <路径> -Kind <go|frontend> -OutDir <目录> -TestRun <正则> -SkipLint -SkipTest`。产出 `<OutDir>\verify.json`，verdict 取 `passed|failed|blocked`，步骤状态取 `passed|failed|skipped|blocked`。
脚本只读，不 commit、不 push；`parallel golangci-lint is running` 判为 `blocked`，属环境冲突，重跑即可，不当代码失败。

## 5. 派活模板

lead 给 worker 的 brief 必含五项：

1. 工作区路径：绝对路径，worker 只在此目录工作。
2. 允许改的文件：文件清单或目录范围，写明不得越界。
3. 验收判据：可观察、可执行，能用命令或 diff 判定。
4. 禁做项：不 commit / push / `review.py` / `ask_user_question`，不动共享基础设施层。
5. 回报格式：第 3 节的五项。

## 6. 验收模板

verifier 必答六项：

1. HEAD 与分支：`git rev-parse --short HEAD` 与 `git rev-parse --abbrev-ref HEAD` 的结果。
2. 改动规模：文件数与增删行，取 `git diff --stat`；与基线对比用 `git diff --stat <base>...HEAD`。
3. 构建 / 静态检查 / 定向测试：各自退出码。
4. 清单逐条结论：通过 / 不通过，各附依据。
5. blocked 项与原因：写清是环境问题还是代码问题。
6. verdict：`passed|failed|blocked` 与 verify.json 路径。

## 6b. 派工通道（硬规则）

所有派工一律走 `python tools\fleetd.py spawn <alias> --cwd <dir> --title <标题> --prompt-file <brief>`，产出独立 DSH 会话（新对话 / 新子任务）。

- 禁止用进程内 subagent（`subagent` / `subagent_fork`）承载任务：它不产生独立会话、不出现在用户对话列表里、与 lead 抢同一上下文，用户无法直接接管或追问。
- 派工前先把 brief 写进 `state\fleet-briefs\<alias>.md`，首行带 `【工作区】` 路径，与 `--cwd` 一致（`--cwd-guard` 默认开启）。
- 复核同样走 spawn：派 verifier 会话，不派 subagent。

## 6c. 命名规则（对用户可见的部分）

派工与汇报一律用**中文任务名**，写清“做什么 + 在哪个仓库/MR”，不要用别名、会话 id 或英文代号。

- 会话标题（`fleetd spawn --title`）必须是中文任务名，例如「后端 !1275 消息删除接口」「验收 · 前端 !564 返工」。
- 汇报表格里的“其他对话”一栏，写「中文任务名 · 一句话当前动作」，可以附会话标题，但不得只写 `fe-564`、`cert-1247b` 这类内部别名。
- 别名只用于 `fleetd.py send` 等命令，不出现在给人看的文本里。

## 6d. 子会话无响应的处理顺序

子会话静默超过 15 分钟没落盘、没回报时，按这个顺序处理，不要干等：

1. 先用消息通道催办（`tools\fleetd.py send <会话> "状态确认：回一行进度 + 是否卡住"`），并在催办里写明「不要只论证，直接落地」。
2. 催办后 10 分钟仍无产出（工作区没有新增改动），换成**新会话**接手：把已完成部分、剩余项、验收口径、允许改的文件写进 brief，明确「不要重做已完成部分」。
3. 旧会话保留不删，只作参考；新会话用新的中文任务名，便于区分。
4. 同一项返工最多两次换人；两次仍无产出就由 lead 自己落地最小改动，再派验收会话复核。

## 7. 何时该升级给用户

只有三类，其余由 lead 自行决断；升级时给三样：卡点一句话、已试方案、需要用户做的决定。

- 业务口径无法自行判断：需求歧义、行为取舍、是否算缺陷。
- 需要凭据或权限。
- 同一处问题连续两轮修不动。
