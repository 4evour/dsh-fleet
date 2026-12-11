# 汇报规范落地记录（2026-11-26，task-15）

> **状态：设计稿 / 计划（非生效规则）** —— 不构成约束。生效规则只有 `orchestrator-protocol.md`、`fleet-operator-playbook.md`、`mr-aicr-protocol.md`。

> 用户拍板：1A（采纳规范）+ 2A（同步改 2 技能 + 2 文档）。
> 本文件是「改了什么 / 怎么验证 / 怎么回滚」的清单；规范正文见 `reporting-style-spec-20261126.md`，改写样例见 `reporting-style-samples-20261126.md`。

## 1. 结论

4 个文件已按已批准的 diff 草案落地；**Fleet 解析字段零触碰**（抬头、状态枚举、`- **验收**`、`- **会话**`、验收计数格式全部原样）。
验证结果：PASS（详见 §3）。回滚：把 `.bak-20261126-reporting` 覆盖回原文件即可（§4）。

## 2. 改动清单

| # | 文件 | 位置 | 改动摘要 | 备份（同目录） | 行变化 |
|---|---|---|---|---|---|
| 1 | `progress-brief` 技能（`SKILL.md`） | 「输出模板」与「规则」段 | 模板改为：结论 → 状态表 → 卡点 → 决策表 → 下一步 → 未验证；时间线改为可选（用户说"分时段"才写）；新增无进展一行、判断规则、含糊词黑名单、表格规则、不写本地路径、Fleet 卡片仍走 briefing-commander 的说明 | `SKILL.md.bak-20261126-reporting` | +48 行净变化（模板重排 + 6 条规则） |
| 2 | `night-unattended` 技能（`SKILL.md`） | §6「汇报节奏」 | 六段结构改为：3 行判断 → IS 表 → 卡点与异常 → 决策（选项+后果+推荐+默认）→ 下一步（含检查点）→ 未验证；新增汇报规则（大白话/不写绝对路径/无进展一行） | `SKILL.md.bak-20261126-reporting` | 14 行（1 段） |
| 3 | `night-watch-runbook.md` | §五「早晨总结（08:50）」 | "固定六段"改为"结论先行的固定结构"（3 行判断 → IS 表 → 卡点 → 待拍板 → 上午三件 → 未验证）；保留原有待拍板格式块 | `night-watch-runbook.md.bak-20261126-reporting` | 1 行 |
| 4 | `briefing-commander.md` | §汇报 第 4 条 | 仅在"全用大白话…"后补一句：**结论先行、数据用表、不写本地绝对路径；无新进展只回一行（详见第 6 条）** | `briefing-commander.md.bak-20261126-reporting` | 1 行（第 38 行） |

备份 sha256（与改前原文件一致）：

| 文件 | sha256 |
|---|---|
| progress-brief `SKILL.md.bak-20261126-reporting` | `4a3a8f1f22d9c2dde3b4096e3352e86395aa60b93a05b1364144ed0b41f6808c` |
| night-unattended `SKILL.md.bak-20261126-reporting` | `a8b5425219981385005b977dd00098d1a38b7755e50333a6b546aec331b633c8` |
| `night-watch-runbook.md.bak-20261126-reporting` | `daa71a5c63ec4084fe6c3b64be644b72e98e5fa18de5b40fa5dbe2250f76781e` |
| `briefing-commander.md.bak-20261126-reporting` | `23070110119160b954e161640a37d8d5f24d17d42b8a0dabca1971445f3ef42c` |

## 3. 验证结果（PASS）

| 检查项 | 结果 |
|---|---|
| 文件可打开 / UTF-8 合法 / 无 BOM / 无替换字符 | 4/4 通过 |
| 技能 YAML frontmatter 仍可解析（name 未变） | progress-brief / night-unattended 均通过 |
| **Fleet 解析字段是否被触碰** | **无**。`briefing-commander.md` 逐行对比仅第 38 行（§汇报第 4 条）变化；抬头示例、状态枚举、`- **验收**`、`- **证据**`、`- **下一步**`、`- **会话**`、验收计数格式全部原样 |
| 注入版长度（briefing-commander ≤1500 字） | 1335 字（改前 1293），仍在上限内 |
| 改动范围 | night-watch-runbook 仅 §五 1 行；night-unattended 仅 §6；progress-brief 仅模板+规则；无其他段落被改 |
| `fleetd.py` / 插件 / 运行态 | 未改任何代码，无需重启边车或插件 |
| Fleet 解析兼容（用 `fleetd.parse_reports` 实测 4 个模板） | 全部解析正确：`待拍板`→needs_decision、`已完成`→passed、`失败`→failed、`进行中`+1 项未过→verifying；taskId / 验收计数（5 通过 1 未过）/ 轮次 / `session-…` 均正确 |

diff 回执：4 个文件对备份的 unified diff 已逐条核对，只包含上表所述段落（无意外改动）。

## 4. 回滚方式（逐文件，1 分钟）

```powershell
# 技能（用户级）
Copy-Item "$env:USERPROFILE\.dsh\skills\progress-brief\SKILL.md.bak-20261126-reporting" "$env:USERPROFILE\.dsh\skills\progress-brief\SKILL.md" -Force
Copy-Item "$env:USERPROFILE\.dsh\skills\night-unattended\SKILL.md.bak-20261126-reporting" "$env:USERPROFILE\.dsh\skills\night-unattended\SKILL.md" -Force
# Fleet 文档
Copy-Item 'D:\dsh-fleet\docs\night-watch-runbook.md.bak-20261126-reporting' 'D:\dsh-fleet\docs\night-watch-runbook.md' -Force
Copy-Item 'D:\dsh-fleet\docs\briefing-commander.md.bak-20261126-reporting' 'D:\dsh-fleet\docs\briefing-commander.md' -Force
```

回滚后核对：`Get-FileHash <file> -Algorithm SHA256` 应等于 §2 表中的备份 sha。

## 5. 生效方式与后续

- 技能文件：下一次技能被加载时生效，无需重启 DSH。
- `briefing-commander.md`（注入版）：用户下一次点「启动指挥台」时按新文本注入；已注入的会话需重新启动指挥台才更新。
- Fleet 边车/插件：未改，无需重启。
- **未验证（1 项）**：已用 `fleetd.parse_reports` 对 4 个模板做解析级验证（全部正确），但还没有用一条真实新汇报走完「会话日志 → 边车 → state.json → 卡片」的端到端刷新；建议下一条真实汇报按新模板发出后确认卡片状态/会话跳转（预计无风险，Fleet 字段未动）。

## 6. 与规范的关系

- 规范：`reporting-style-spec-20261126.md`（v1.0）
- 样例：`reporting-style-samples-20261126.md`（附 A 的 diff 草案已在本文件落地）
- 本落地记录只覆盖"格式与写作规则"，不改变任务流程、授权边界与证据要求。
