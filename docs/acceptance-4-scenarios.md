# 四场景真模型验收（早期编号 §9 已废弃）（步骤与证据栏）

> **状态：设计稿 / 计划（非生效规则）** —— 不构成约束。生效规则只有 `orchestrator-protocol.md`、`fleet-operator-playbook.md`、`mr-aicr-protocol.md`。

> 本文件是验收清单，不代表已通过。状态见文末。任何一条没有真实回执就记为「未验证」。

## 0. 环境前置

- 插件已安装到真实 `desktop` profile（`file:D:/dsh-fleet/packages/dsh-fleet`，profile packages/bundles 均已记录）。
- **需要重启一次 DSH Desktop** 才会加载 host 半与客户端半；当前会话是由旧进程托管，重启会中断本会话，因此由用户执行。
- 备份（安装前）：
  - `~/.dsh/profiles/desktop/package.json.bak-fleet-20261124-185446`
  - `~/.dsh/profiles/desktop/pnpm-lock.yaml.bak-fleet-20261124-185446`
- 回滚：
  ```powershell
  dsh plugin --profile desktop remove dsh-fleet
  Copy-Item "$env:USERPROFILE\.dsh\profiles\desktop\package.json.bak-fleet-20261124-185446" "$env:USERPROFILE\.dsh\profiles\desktop\package.json" -Force
  ```

## 1. 主对话自动拆解/派发/汇报/返工

步骤：
1. 重启 Desktop，点侧边栏「⚑ Fleet」，在「会话」页把目标主会话设为「主」，点「启动指挥台」（注入总监工简报）。
2. 在主对话输入：`让 A 在 <测试工作区> 新建 greet.txt 写 hello，B 为该目录写一个校验脚本；完成后按汇报格式汇报。`
3. 观察：是否自动创建/复用 ≥2 个会话；是否出现 `**汇报 · T01 …**`；验收是否逐条 ✅/❌；不通过是否自动返工；汇报末尾是否带 `- **会话**：session-…`（任务卡靠它绑定 worker，缺了会显示未绑定）。

证据要留：主对话汇报正文（含五字段）、左栏任务卡（T 号/状态/轮次/✅❌）、worker 会话 id、耗时。

## 2. 右栏实时下钻 / 插话 / 中断

1. 左栏点任务卡 → 右栏应在 1s 内出现该 worker 的原生流式输出与工具调用。
2. 在右栏 composer 发一句插话，确认在原 worker 会话生效（不是主对话）。
3. 对运行中的 worker 点停止/中断，确认状态变为 interrupted 且主对话有对应汇报。

证据：右栏截图、插话前后消息、中断按钮回执、耗时。

## 3. 重启恢复

1. 造 1 个未完成任务 + 1 个已完成任务，关闭 DSH Desktop 再启动。
2. 重新进 Fleet：任务表、状态、轮次、验收计数、主对话汇报历史应恢复；未完成任务应继续或明确标为中断。

证据：重启前后任务表对照、state.json（`$DSH_HOME/dsh-fleet/state.json`）内容。

## 4. 汇报字段与「下一步」

1. 检查每条汇报：抬头（状态词在枚举内）/ 验收（逐条或「N 项通过，M 项未过」）/ 证据（文件+命令+退出码或耗时）/ 下一步 / 会话（如有 worker）。
2. 「下一步」要么给出已自动执行的动作，要么给出 2–3 个拍板选项（含推荐）。
3. 长任务期间应出现 `⏱ 心跳` 行（>60s 的任务）。

证据：至少 2 条不同类型汇报的原文。

## 状态（2026-11-24 20:05，真实模型隔离验收）

真实模型链路：隔离 home（`.accept-home`，web profile + agent-team bundle，插件与 HEAD 构建同步）通过本机 codex 网关配置里的 relay（`<relay-host>:3000`，`deepseek-flash`）实跑；密钥只在进程环境变量里，未落文件/未打印。这不是 Desktop 进程，但模型、agent-team、工具链路都是真的。

| 场景 | 结果 | 证据 |
|---|---|---|
| 1 自动拆解/派发/汇报 | ✅ | 主对话按简报委派 2 个 Agent Teams worker；`.e2e-workspace` 出现 `greet.txt`（内容 hello）与 `check-greet.ps1`；两条固定汇报（T01 ✅4/❌0，T02 ✅5/❌0）；任务表解析出 T01/T02 且 workerSessionId 指向两个 worker 会话 |
| 2 右栏实时下钻/插话/中断 | ⚠️ 部分 | 点任务卡约 1.4–4s 内右栏 `data-detail=open`；子会话用「会话」行里的 parent+child 构造 continuable 子代理地址后 `retain` 成功，但宿主渲染为「此子智能体暂时只读 / 父会话当前不在线」，插话未生效（旧会话父级历史 corrupt 也会触发）。普通会话 inline 右栏已验证；子会话流式/插话/中断未通过 |
| 3 重启恢复 | ⚠️ 部分 | 多次重启隔离实例后任务表（T01/T02、状态、轮次、验收计数）从 `state.json` v2 恢复；修复 source kind 后新建会话注入+回复+reload 无 corrupt（corrupt=false、回复 ok）。修复前注入的旧会话仍 corrupt（数据残留）；「未完成任务继续/标中断」未构造 |
| 4 汇报字段 | ✅ | 汇报含 抬头/验收/证据/下一步，另带 `- **会话**：session-…`（当时为 v1 五段；现行为 v0.2）；示例见 `spike/accept/scenario1b/cdp-log*.json` 尾部 |

验收中发现并已修的真实缺陷：注入消息 `source.kind` 用了未知值 `fleet`，真实宿主写出 role 缺失的 session 事件导致历史校验失败（改为 `kind:'user'`，reload 复验通过）；任务 worker 绑定、状态否定词、seq 乱序、v1 迁移等问题见 `docs/checkpoint.md`。

补充发现（20:20）：**全新空会话**在未发过任何消息前没有 live agent，`/fleet/api/briefing` 会 409（重试 6 次也无效）；需先在会话里发一条消息，再点「启动指挥台」。插件当前提示仍是「先在左栏点主」，这是待修的 UX 文案。

仍未完成：真实 `desktop` 进程内的 GUI 验收（需重启 DSH Desktop，插件才会加载；当前会话由旧进程托管）；Agent Teams 子会话的右栏内联绑定（宿主公开 API 限制，已做原生侧降级）。
