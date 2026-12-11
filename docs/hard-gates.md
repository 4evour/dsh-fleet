# 硬门禁清单

> 判据：下面任一条不满足，**不得声称「可合并 / 已交付」**。
> 清单按执行顺序排列：提交 → 建 MR → 描述校验 → 本地评审 → 推送 → AICR/流水线 → 合并。

```text
写代码
  └─[1] 提交钩子 pre-commit          通过才允许 commit
       └─ 建 MR
            ├─[2] Issue 关联          mr-lint 必须项，exit 0
            ├─[3] 描述必要章节        mr-lint 必须项，exit 0
            └─[4] 本地门禁 review     gate.py 必须留下 exit 0 产物
                  └─[5] 推送钩子 pre-push   通过才允许 push
                        └─ AICR + pipeline 全绿 → 请人合并
```

---

## 1. 提交钩子（pre-commit / pre-push）

| 项 | 内容 |
|---|---|
| 判据 | `pre-commit`：暂存区前端改动 `eslint` + 相关单测 / 后端 `gofmt` + 编译通过；`pre-push`：本地门禁 `gate.py` exit 0 |
| 命令 | 安装：`python tools\gate.py --install-hooks <仓库路径>`；脚本：`tools/precommit-gate.ps1`、`tools/prepush-gate.ps1` |
| 失败处理 | 按提示修到钩子放行；**应急跳过** `SKIP_COMMIT_GATE=1` / `SKIP_PUSH_GATE=1`，并在交付摘要里写明跳过原因 |
| 不能替代 | 钩子只管「提交/推送这一下」，不替代 MR 描述校验与 AICR |

## 2. MR 描述：必须关联 Issue

| 项 | 内容 |
|---|---|
| 判据 | 描述里出现 `Relates to` / `Closes` / `Fixes` 等关联词 + `#<数字>`，或 `Projects_MGMT/... #<数字>`；只写 `#4072`、只贴 issue 链接都不算 |
| 命令 | `python tools\mr-lint.py --project <id> --iid <iid>`（或 `--url <MR 链接>`）→ 检查项 `issue-link` 必须 PASS |
| 失败处理 | 加一行 `Relates to Projects_MGMT/<repo>#<issue>` 或 `Closes #<issue>`，重跑至 exit 0 |
| 背景 | `!571` 初次提交时没有任何 Issue 关联，靠人事后指出；这条现在自动校验 |

## 3. MR 描述：必要章节与标题

| 项 | 内容 |
|---|---|
| 判据（必须） | 有 `## 改动` / `## 变更` / `## 改了什么` 任一；有 `## 验证` / `## 测试` 且正文给出**具体命令或结果**（pytest / vitest / eslint / go test / `exit 0` / `N 用例通过`…） |
| 判据（建议，只 WARN） | 有 `## 已知限制`；标题不是 `fix` / `update` / `修改` 这类单词 |
| 命令 | 同 `mr-lint.py`，检查项 `changes-section` / `verify-section`（`known-limits` / `title` 为建议项） |
| 失败处理 | 按报告里的「怎么修」补小节；`## 修改内容` 不认，改成 `改动/变更/改了什么` |
| 说明 | 章节缺失 / 验证写「都测过了」→ exit 2；只有建议项不达标 → 仍 exit 0 |

## 4. 本地门禁（review 产物）

| 项 | 内容 |
|---|---|
| 判据 | 每次代码改动都要有一条 `python tools\gate.py --repo <仓库根>` 的 **exit 0 产物**（`<git-common-dir>/local-review/<时间戳>/review.json`） |
| 命令 | `python tools\gate.py --repo <仓库根>`；首轮 `--base auto` 全量，之后自动增量 |
| 失败处理 | exit 2 = 需修改；exit 1/3 = 未验证；**没有产物 = 未评审**，不得声称已评审 |
| 细化 | 见 `docs/mr-aicr-protocol.md`「本地 review 产物（硬门禁）」 |

---

## 退出码对照

| 工具 | 0 | 2 | 1 / 3 |
|---|---|---|---|
| `tools/gate.py` | 评审通过（approve） | 需修改（request_changes / prelint fail） | 未评审 / 出错 |
| `tools/mr-lint.py` | 全部必须项通过 | 至少一个必须项失败 | 3 = 未校验（参数/凭据/API 错误） |

## 相关文档

- `docs/mr-lint.md` — 检查项细则、输出、修法、未覆盖风险
- `docs/mr-aicr-protocol.md` — MR/AICR 固定流程、本地 review 产物、需求单双向关联
- `tools/precommit-gate.ps1` / `tools/prepush-gate.ps1` — 钩子实现；安装/卸载用 `python tools\gate.py --install-hooks <repo>` / `--uninstall-hooks <repo>`
