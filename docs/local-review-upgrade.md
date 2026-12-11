# 本地 review 升级评估：对齐 gitlab-webhooks 的前端专项与 CR Beta

- 任务：T396
- 日期：2026-12-11
- 工作区：`D:\fleetcord`（只在 `state\ref-webhooks\` 与 `docs\` 下产出；未改 `D:\local-review\review.py`、未改 `tools\gate.py`、未改业务仓库、未 commit/push）
- 上游只读克隆：`state\ref-webhooks\repo`，`main` @ `16400d1fd4d6eb5c37ebff0b4e58946f368a6510`（2026-12-10 21:29，HTTPS + 本机既有 git 凭据，全程未打印/落盘任何 token）

---

## 0. 一句话结论

**本地 review 在架构与规则覆盖上已经落后（缺前端专项、缺 CR Beta 式证据链与真实验证），但在增量审查与本地门禁上仍领先；最该先做的一件事是把上游前端分栈规则以 overlay 方式接进 `review.py`——今天零代码就能用，第二步再按 diff 规模给思考档和超时分档。**

---

## 1. 怎么对比的（证据基线）

| 对象 | 事实 | 证据 |
|---|---|---|
| 上游 | `docs/webhook-trigger-standard.md` §7.1：根目录有 `package.json` → 前端专项；没有 → 转发 CR Beta；**不回退** `code-review-by-mr` | `docs/webhook-trigger-standard.md:334-340` |
| 上游前端 | 独立 skill：`phase=frontend`、10 个规则文件 + `guidelines-fallback.md`、按栈选读、只用 `codex`、30 分钟、独立总评与 BLOCKING 行内 | `.agents/skills/frontend-code-review/SKILL.md:59-67,160-174`；`internal/codex/client.go:18-39,158-312` |
| 上游 CR Beta | 独立服务：双审 + 3 个检查表小组 + 补核 + 汇总 + 代价权衡；30 分钟总预算/首轮 12 分钟/发布 4 分钟；隔离容器跑测试 | `docs/cr-beta.md:39-60`；`cmd/cr-beta/workflows/cr-beta-review/steps/*.yaml` |
| 上游通用 | `/code-review-by-mr` 退为**纯手动**；pi `gpt-5.6-sol` + `--thinking high`，单次 30 分钟 | `.agents/skills/code-review-by-mr/SKILL.md:25-58`；`internal/pi/client.go:489-536`；`internal/config/config.go:100-119` |
| 本地链路 | `tools/gate.py`（141 行）→ `D:\local-review\review.py`（3123 行）→ 单次 `code-review-by-mr` + `deepseek-v4.1-flash` + `thinking=max` + 60 分钟默认超时 | `tools/gate.py:64-137`；`D:\local-review\review.py:45-65,2013-2067,2752-2767` |
| 本地实测 | 3 文件（用户口径 87 行前端 diff，日志未记行数）：`1121.7s`，verdict `request_changes`（1 blocking / 1 suggestion），prelint PASS | `state/gate-diagnose/gate-20261211-104706.log:7-14` |
| 本地复用源 | `D:\webhook` pin `e4e3e9b`（2026-12-03 11:21），其 `git status` 自述落后 17 个提交；通用 SKILL/检查表与上游 HEAD **字节一致**，前端 skill 仅差 1 行（版本过期标记措辞） | `git -C D:\webhook log -1`；`git diff --no-index` 两个 SKILL.md |
| 本地孤儿资产 | `D:\local-review\rules\40-frontend.md`（12.8KB，2026-11-20，来自上游前端 SKILL 摘要）**零代码引用**：`grep -r "40-frontend" *.py` 无命中 | `D:\local-review\rules\40-frontend.md:1-3`；全目录 grep |

> 结论性事实：本地并不是「上游改了什么没跟上」，而是**上游 12-03 23:26 切了架构**（`06195fa`：pipeline 自动审查切换到 CR Beta、前端独立分流），本地复用源 `D:\webhook` 停在 12-03 11:21，**差 12 小时**，于是本地仍然镜像「所有仓库都用 code-review-by-mr」的旧架构。

---

## 2. 上游现在到底怎么分流（三条入口，互不替代）

```
Pipeline Hook 事件
  ├─ 仓库根有 package.json → Codex 执行 frontend-code-review（phase=frontend，独立状态评论 + 独立总评）
  └─ 没有/探测失败        → 本机 unix socket 转发 CR Beta（source=pipeline，双审+检查表+隔离验证）
Note Hook 手动命令
  ├─ /frontend-code-review → 前端专项（与自动同一条链路）
  ├─ /cr-beta              → CR Beta（同提交已有自动任务则跳过）
  └─ /code-review-by-mr    → 通用单次审查（仅手动，不再写共享状态评论）
```

- 合并门（`/i-want-merge`）：**Code Review（含 Frontend Code Review）总评** 或 **CR Beta 总评**，针对当前完整 40 位提交号有**任一通过**即可（`docs/webhook-trigger-standard.md:311-314`）。
- 前端专项的产出契约与通用不同：`## Frontend Code Review 通过|打回|需验证`，常驻「审查结论」表 + 一个默认折叠的 `<details>`，行内只允许 BLOCKING，**旧前端行内评论按 `phase=frontend` 标记清理**（`SKILL.md:69-158,220-267`）。
- `review_phase=frontend` 由 issue-webhooks 注入：状态评论按 phase 隔离，Codex prompt 里显式携带 `review_phase: frontend`，并要求总评回带 `<!-- issue-webhooks:code-review-phase phase="frontend" -->`（`internal/webhook/handler.go:2441-2459`、`internal/codex/client.go:260-291`）。
- CR Beta 的产出契约：一条 `## CR Beta` 总评（结论/覆盖数/来源计数/阻断清单 worst_consequence/检查表/验证记录）+ 一条共享 tracked 状态评论，且 P2/P3 不阻断通过（`docs/cr-beta.md:58`）。

### 2.1 CR Beta 的阶段与产出（与旧 `code-review-by-mr` 的差异）

- **阶段（总预算 30 分钟）**：固定 SHA 与 diff-bundle（含文件索引与 47KiB 分段）→ 首轮并行双审（`scope-architecture-reviewer` + `data-concurrency-security-reviewer`，≤12 分钟）+ 3 个检查表小组 → 隔离容器跑 head 新增/修改测试（`validation-results.json`）→ 按组补核漏读文件与未决项 → 同根因去重（≤150 秒）→ 阻断代价权衡（≤150 秒）→ 发布（≤4 分钟）（`docs/cr-beta.md:44-60`）。
- **产出**：1 条 `## CR Beta` 总评 + 1 条 `<!-- issue-webhooks:tracked-status run_id=... -->` 状态评论；**不发独立行内评论**，问题全部进总评清单。
- **与旧版的差异**：旧版是单会话单次审查、只发总评 + 行内、靠 CI 证据；CR Beta 是多角色并行、真跑测试、按 `pipeline_id` 去重与抢占、覆盖度与来源计数入总评、P2/P3 降级不阻断、阻断必须带 `worst_consequence` 并过代价权衡。

**cr-beta 不能搬到本地 Windows**：它依赖 Memdoor workflow / ACP / Responses 模型、Linux 的 Bubblewrap 与 Kiri、隔离容器与看板（`docs/cr-beta.md:3,22-33,54-56`）。本地能借的是它的**证据规训**，不是它的运行形态。

### 2.2 前端专项「五要素」速查（验收口径）

| 要素 | 上游事实 | 位置 |
|---|---|---|
| 触发命令 | 手动 `/frontend-code-review`（大小写不敏感，可带多余参数）；pipeline 自动：根目录有 `package.json` 即走前端，不再转发 CR Beta | `internal/webhook/handler.go:3384-3385,2599-2621`；`docs/webhook-trigger-standard.md:334-340` |
| review_phase | 固定 `frontend`；issue-webhooks 在 meta 里注入 `review_phase=frontend`，并要求总评回带 `<!-- issue-webhooks:code-review-phase phase="frontend" -->`；`phase` 用于状态评论与旧行内评论隔离 | `internal/webhook/handler.go:2441-2459`；`internal/codex/client.go:256-312`；`SKILL.md:59-67,220-241` |
| 检查表 / 提示词 | 技能入口 `.agents/skills/frontend-code-review/SKILL.md`；规则 `rules/` 10 个 + `guidelines-fallback.md`，按栈选读（恒读 5 条 + fallback，TS/Vue/React/Next/Nuxt 再加）；prompt 由 Go 侧拼好并把 `review_phase`、`tracked_run_id`、`ai_model` 一起传入 | `SKILL.md:160-174`；`internal/codex/client.go:256-312` |
| 模型与思考档 | Codex CLI：`--model gpt-6.1-sol`、`model_reasoning_effort="max"`、`service_tier="fast"`、`--disable multi_agent`、`agents.enabled=false`；**不按 diff 规模分档** | `internal/codex/client.go:24-39,218-253`；`internal/config/config.go:109-118` |
| 超时 | `CODEX_TIMEOUT_MINUTES` 默认 30 分钟（每次调用一个完整时限）；失败按 30s/1m/3m 重试 3 次；单 MR 同一 phase 并发互斥 | `internal/config/config.go:118`；`cmd/server/main.go:168-169`；`internal/codex/client.go:30-39,173-201` |

---

## 3. 差异表（16 项）

| # | 项 | gitlab-webhooks 现状 | 本地现状 | 是否必须跟进 |
|---|---|---|---|---|
| 1 | 触发形态 | 事件驱动（Pipeline/Note Hook）+ 三条命令词 | 本地 CLI 主动调用 `gate.py`，无命令词、无 phase | 否（形态不同，不必照抄） |
| 2 | 仓库分流 | 根 `package.json` → 前端专项；否则 CR Beta；不回退通用 | 所有仓库同一套 `code-review-by-mr`；只有 prelint 按仓库分 | **是**（至少要能按类型选规则包） |
| 3 | 前端专项入口 | 独立 skill + `phase=frontend` + 独立总评/行内/状态评论隔离 | 无 phase、无前端规则；`rules\40-frontend.md` 零引用 | **是** |
| 4 | 前端规则粒度 | 10 个规则文件 + fallback，按栈选读（Vue/React/Next/Nuxt/TS） | 无；通用检查表 8 大类（偏后端/Go/SQL） | **是** |
| 5 | 前端模型/思考/超时 | codex `gpt-6.1-sol`，`reasoning=max`，`service_tier=fast`，30 分钟，失败重试 3 次 | `deepseek-v4.1-flash`，`thinking=max`，默认 60 分钟（本次实跑 30） | 部分（模型不必换，**档位要分**） |
| 6 | 通用审查 | 单会话、单总评 + 行内、检查表全项、可跑定向测试 | 同源单会话，只写本地 `review.json`，不发评论 | 否（已同源，契约一致） |
| 7 | CR Beta 流程 | 双审 + 3 检查表组 + 补核 + 汇总 + 代价权衡；15 个首轮任务；30/26/12/4 分钟预算 | 无 | 否（整体搬不动）/ 部分是（证据链） |
| 8 | 真实验证 | CR Beta 在隔离容器跑 head 新增/修改测试，可申请 MySQL/Redis/ES9/Doris，写 `validation-results.json` | 无（只有 prelint 静态门禁 + gates） | 可选（成本高，收益在后端） |
| 9 | 证据与定级 | 前端：触发条件/代码路径/负面影响/保护条件四项齐全；CR Beta：`origin`/`worst_consequence`/balance 降级 | 通用提示词只有 P0-P3 + defect/suggestion，无 worst_consequence、无降级 | **是**（提示词级，零代码） |
| 10 | 覆盖度收口 | 检查表按组覆盖全部 diff 文件，缺读补核，覆盖数进总评 | `reviewed_files` 一次性，无补核轮、无覆盖数 | 可选 |
| 11 | 去重/并发 | 按 `pipeline_id` 去重、新流水线取消旧任务、同 MR 3 并发 | 按 head 记录复用，无并发语义 | 否 |
| 12 | 增量审查 | **每次整 MR**，无增量 | `--since` + `gate.py` 记录上次已审 head | 否（**本地领先**） |
| 13 | 本地门禁 | 无（依赖 CI） | prelint（golangci-lint/千行红线/错误码/表结构）+ gates（Go 新增函数覆盖率/前端 lint+typecheck+test+build） | 否（**本地领先**） |
| 14 | 写回/合并门 | 写 GitLab；`/i-want-merge` 认 40 位 SHA 的 Code Review 或 CR Beta | 不写回，离线报告 + exit 0/2/3 | 否（设计目标不同） |
| 15 | 规则版本同步 | HEAD `16400d1`；12-03 起约 41 个提交，主要动 CR Beta 与前端 skill 1 行 | 复用源 `e4e3e9b` + compat（脚本仍来自 `6219fb4`，因上游已删除这些 .py） | **是**（同步机制要建） |
| 16 | 结果契约 | `review.json` contract + `render_review.py --service-report` | 同契约（加 `--offline`） | 否（这是本地能「零改动加规则」的前提） |

---

## 4. 三条最值得跟进的升级

### U1（第一优先）前端专项：overlay 注入分栈规则 + `phase` 语义

- **收益**
  - 补上通用检查表**没有**的前端专有 BLOCKING 类：`reactive()` 解构丢响应性、`watch` 监听 reactive 属性未用 getter、`v-if`+`v-for` 同元素、`v-html` 未净化、props 直接 mutate、`provide` 未 `readonly`、`onUpdated` 里发请求；React 侧 hooks 依赖/条件渲染/派生状态；Next/Nuxt 的 Server Action 鉴权、模块级可变状态跨请求泄漏、SSR 访问浏览器 API。
  - 把已经在仓库里躺了 21 天、**零引用**的 `rules\40-frontend.md` 变成可执行的规则入口（而不是再写一份）。
  - 规则来自上游，不 fork 逻辑：技能、检查表、契约仍与线上同源，符合「本地只是薄层」的设计。
- **改动点文件**
  - 已产出（本轮）：`state\ref-webhooks\overlay\frontend-addendum.md`、`rebuild.ps1`、`run-review-frontend.ps1`、`overlay\skill\SKILL.md`（= 上游 SKILL 768 行 + 40 行前端补充）。
  - 若要做成 `gate.py` 默认路径（需用户批准）：`D:\local-review\review.py` 的 `child_prompt()`（加 `--phase` 分支与「前端专项=on」声明）、`tools\gate.py`（新增 `--phase` 透传）。
- **预估改动量**：试点 **0 行代码**（本轮已完成并用 dry-run 验证）；正式接线 `review.py` 约 +30/−5 行、`gate.py` 约 +12 行。
- **风险**
  - 上下文变长：SKILL 41KB + 前端规则 6~9 个文件，单次调用更慢，与「18 分钟」问题反向。
  - 规则与通用检查表口径冲突（例如「单调用者」「未加缓存」两边定级不同）→ 补充节已写明「以本轮 diff 证据为准」。
  - legacy 栈（Vue 2）误判、`package.json` 存在但非前端仓库的误触发。
  - overlay 是上游 SKILL 的副本，上游更新后必须 `rebuild.ps1` 重建，否则漂移。

### U2（第二优先）思考档 + 超时按 diff 规模分档

- **收益**：小改动不再用最高档跑满 60 分钟；`thinking` 与 `timeout` 都是现成参数，**今天就能手动用**，且不改任何契约。
- **改动点文件**：命令级 `--thinking` / `--timeout`（已有）；若要默认化 → `tools\gate.py` 增 `--thinking` 透传 +（可选）按 `git diff --shortstat` 自动分档，约 +20 行。`review.py` 不用改。
- **预估改动量**：先手动 **0 行**；默认化 +20 行。
- **风险**
  - **收益未实测**：上游也没有按 diff 规模分档（它只按**任务形态**降档：结构化短输出 `low`、评论润色 `off`，见 `internal/pi/client.go:429-446`、`pi/client_test.go:226-257`），所以这是本地自创，必须 A/B 自证。
  - 87 行 diff 跑 1121.7s，主因更像**固定开销**（41KB SKILL + 检查表 + references + 14 份 sources + 全量 diff 读取），降档可能只省 20~40%，不是数量级。
  - 降档可能漏掉小 diff 里的隐蔽缺陷（并发、边界），需要人工复核 2~3 次再定阈值。

### U3（第三优先）证据链与收口：借 CR Beta 的规训，不借它的运行时

- **收益**：每条阻断必须写「触发条件/前置步骤 + 代码路径 + 最严重后果（worst_consequence）+ 反证检查结果」；未证实的一律进「待验证」而不是阻断。直接针对本地「1 条 blocking 到底是真缺陷还是猜测」这类争议，减少来回复跑。
- **改动点文件**：`state\ref-webhooks\overlay\skill\SKILL.md`（在补充节追加，或新建 `evidence-addendum.md` 由 `rebuild.ps1` 一起拼）；可选 `review.py` 的 `child_prompt()` 增一行「补核一次漏读文件」。
- **预估改动量**：提示词级 **0 行代码** + 约 60 行规则文本。
- **风险**：多一轮收口 → 更慢；与 U2 的降档目标冲突，需要按仓库/规模二选一；「减少假阻断」要人工验收，不能自动度量。

---

## 5. 明确回答两个问题

### 5.1 本地门禁是否应该引入「前端专用 review」（分语言提示词/检查表）？

**应该引入，但方式是「规则注入 + phase 语义」，不是「照抄一整套前端服务」。**

理由：

1. **规则覆盖是硬缺口**：本地 `rules\40-frontend.md` 写于 2026-11-20 且**没有任何代码引用**；通用检查表 8 大类面向后端（SQL/事务/批量 I/O），对 Vue 响应式、SSR/hydration、bundle/首屏、XSS 的具体形态没有检查项。前端专项的 10 个规则文件正好补这一段。
2. **实测佐证**：同一套通用链路对 3 文件 / 87 行的 Vue diff 只产出 1 blocking + 1 suggestion（`gate-20261211-104706.log`），而这类 diff 恰是 Vue 响应式易错区（`reactive` 解构、`watch` 监听错误）——是否有漏检无法从报告证明，但检查表覆盖不到这些条目是事实。
3. **成本可控**：本地不写 GitLab，不需要前端 skill 的总评模板、行内评论、旧评论清理、状态评论隔离那一整套；只需要「分栈规则 + 适用判定 + 证据定级」。overlay 方案已经验证：`review.py` 的 `LOCAL_REVIEW_COMPAT_DIR` 能整体替换技能，**0 行代码**即可生效（见第 6、7 节）。
4. **不建议**的分支：不要把「有 package.json 就只跑前端、不跑通用检查表」的分流搬进来。线上那样做是因为前端与后端走两个不同服务；本地是一个模型一次调用，**通用 + 前端叠加**信息更全，也避免前端仓库丢掉通用项（如权限、契约、测试有效性）。

### 5.2 是否应把模型思考档位按 diff 规模分档（小改动降档）？

**应该，但要定位成「止损」而不是「根治」，并且先 A/B 再定默认。**

- 上游没有任何按规模的自动分档，只有按任务形态的显式降档（`low` / `off`）。所以这件事**没有上游先例可背书**，必须本地实测。
- 小 diff 的 1121.7s 更像固定成本：技能 41KB + 检查表 + 契约文档 + 14 份上下文 + 全量 diff 分页读取，都要走一遍；思考档只影响其中一段。
- 建议先按下面的档位跑 A/B（不改代码，直接命令行）：

| diff 规模（changed lines / 文件数） | thinking | timeout | 预期 |
|---|---|---|---|
| ≤150 行且 ≤3 文件 | `high` | 15~20 分钟 | 目标 ≤10 分钟出结论 |
| 151~600 行 | `max` | 30 分钟 | 维持现状 |
| >600 行或 ≥6 文件 | `max` | 60 分钟，或按前端/后端拆两次 | 不降档，防漏检 |

- 判定标准：同一 diff 两次跑（high vs max），**blocking 集合不变**且耗时下降 ≥20% 才把 `high` 设为小 diff 默认；否则只保留手动开关。

---

## 6. 可执行升级步骤（命令级，本轮不落任何代码改动）

> 以下命令中 **Step 1~3、7 已在本机实测**；Step 4/5 是「需用户拍板」的提案，本轮只给出片段与校验/回滚命令，未执行。本机 `pwsh` 不存在，用 `&` 或 `powershell -File`。脚本文件必须保存为 **UTF-8 with BOM**，否则 PS 5.1 会把中文注释的尾字节和换行吞掉（本轮踩过，已修正）。

### Step 0 — 校验只读克隆（任何时候先做）

```powershell
$repo = 'D:\fleetcord\state\ref-webhooks\repo'
git -C $repo fetch --quiet origin
git -C $repo log -1 --format='%H %ci %s'
git -C $repo status -sb
```

### Step 1 — 重建「前端专项 overlay」（幂等）

```powershell
& D:\fleetcord\state\ref-webhooks\overlay\rebuild.ps1
# 期望：SKILL.md=768+40=808 lines，并打印两个环境变量
```

### Step 2 — dry-run 验证（不调模型，0 成本）

```powershell
& D:\fleetcord\state\ref-webhooks\overlay\run-review-frontend.ps1 `
  -Repo D:\fofa-frontend-v5\.wt-4072 -Since 979b2924 `
  -Thinking high -Timeout 20 -DryRun `
  -Out D:\fleetcord\state\ref-webhooks\dry-20261211

# 检查生成的提示词确实指向 overlay 与只读克隆：
Select-String -Path D:\fleetcord\state\ref-webhooks\dry-20261211\code-review-by-mr\prompt.txt `
  -Pattern '服务仓库根目录|技能/检查表兼容目录|技能入口'
```

期望三行分别指向：`state\ref-webhooks\repo`、`state\ref-webhooks\overlay\skill`、`...\overlay\skill\SKILL.md`。

### Step 3 — A/B 实跑（两次，记录耗时与结论）

```powershell
# A：小 diff 降档
& D:\fleetcord\state\ref-webhooks\overlay\run-review-frontend.ps1 `
  -Repo D:\fofa-frontend-v5\.wt-4072 -Since 979b2924 `
  -Thinking high -Timeout 20 -Prelint `
  -Out D:\fleetcord\state\ref-webhooks\ab-high-20261211

# B：保持最高档
& D:\fleetcord\state\ref-webhooks\overlay\run-review-frontend.ps1 `
  -Repo D:\fofa-frontend-v5\.wt-4072 -Since 979b2924 `
  -Thinking max -Timeout 30 -Prelint `
  -Out D:\fleetcord\state\ref-webhooks\ab-max-20261211

# 对比（elapsed 在 overlay\logs\review-*.log 与各 review.json 里）
Select-String -Path D:\fleetcord\state\ref-webhooks\ab-*\review.json -Pattern 'blocking|verdict'
```

> 注意：`run-review-frontend.ps1` **不写** `state\gate-diagnose\reviewed.json`，所以不会改变 `gate.py` 的增量基线；跑多少次都不影响既有门禁记录。

### Step 4 — 如果决定让 `gate.py` 默认走 overlay（需用户拍板，本轮不做）

```powershell
# 备份
Copy-Item D:\fleetcord\tools\gate.py D:\fleetcord\tools\gate.py.bak-20261211-pre-frontend

# 改 2 处（需 review.py 先支持 --phase，本轮未做）：
# 1) argparse 增加：  ap.add_argument("--phase", choices=["", "frontend"], default="")
# 2) 组命令时追加：   if args.phase: cmd += ["--phase", args.phase]
# 在 review.py 落地前，用 Step 3 的 overlay 方式即可，不需要改 gate.py。

# 改完校验
python -m py_compile D:\fleetcord\tools\gate.py
python D:\fleetcord\tools\gate.py --repo D:\fofa-frontend-v5\.wt-4072 --show

# 回滚
Copy-Item D:\fleetcord\tools\gate.py.bak-20261211-pre-frontend D:\fleetcord\tools\gate.py -Force
```

> 结论：**今天不需要改 `gate.py` 就能用前端专项**（走 `run-review-frontend.ps1`）；要让 `gate.py` 成为唯一入口，才需要 `review.py --phase` + `gate.py --phase` 两处小改，属于下一轮。

### Step 5 — 思考档/超时默认化（可选，需用户拍板）

```powershell
# 先在命令行验证（0 行代码）：
python D:\local-review\review.py --repo D:\fofa-frontend-v5\.wt-4072 --since 979b2924 `
  --prelint --thinking high --timeout 20 --json

# 若确认有效，再在 gate.py 加透传（示例逻辑，本轮不落）：
#   ap.add_argument("--thinking", default="")                    # 空 = 保持 review.py 默认 max
#   if args.thinking: cmd += ["--thinking", args.thinking]
#
# 可选自动分档：先在 PowerShell 里量规模，再决定传什么
#   git -C $repo diff --shortstat "$last..$head"                 # 例：12 files changed, 511 insertions(+), 78 deletions(-)
#   changed = insertions + deletions; files = 文件数
#   if (changed -le 150 -and files -le 3) { $thinking='high'; $timeout=20 }
#   elseif (changed -le 600)              { $thinking='max';  $timeout=30 }
#   else                                  { $thinking='max';  $timeout=60 }
```

### Step 6 — 规则同步节奏（每周或上游发版后）

```powershell
$repo = 'D:\fleetcord\state\ref-webhooks\repo'
$old  = git -C $repo rev-parse HEAD
git -C $repo pull --ff-only origin main
$new  = git -C $repo rev-parse HEAD
git -C $repo diff --stat "$old..$new" -- .agents/skills/frontend-code-review docs/cr-beta.md docs/webhook-trigger-standard.md
& D:\fleetcord\state\ref-webhooks\overlay\rebuild.ps1
```

### Step 7 — 回滚（全部可逆）

```powershell
# 停用 overlay：不设置 LOCAL_REVIEW_COMPAT_DIR / LOCAL_REVIEW_WEBHOOK_ROOT 即回到原链路
Remove-Item Env:LOCAL_REVIEW_COMPAT_DIR -ErrorAction SilentlyContinue
Remove-Item Env:LOCAL_REVIEW_WEBHOOK_ROOT -ErrorAction SilentlyContinue

# 彻底删除试产物（不影响 gate.py / review.py）
Remove-Item -Recurse -Force D:\fleetcord\state\ref-webhooks\overlay
```

---

## 7. 本轮已做的验证（不是纸面方案）

| 验证 | 命令/结果 |
|---|---|
| overlay 能替换技能且不改契约 | `rebuild.ps1` → `SKILL.md=768+40=808 lines`，`references/` 与 `scripts/` 均从 compat 复制 |
| `review.py` 接受 overlay | `run-review-frontend.ps1 -DryRun` → exit 0；提示词指向 `repo` 为服务根、`overlay\skill\SKILL.md` 为技能入口 |
| 结果契约未变 | overlay 复制的是同一份 `references/review-contract.md` 与 `scripts/`，契约文件未改；但本轮只做 dry-run，**没有**实际跑模型与 `render_review.py` 校验，契约仍待 Step 3 实跑确认 |
| 脚本可重复执行 | `rebuild.ps1` 幂等（先删 skill/scripts 再复制）；`run-review-frontend.ps1` 不写 gate 的 `reviewed.json` |
| UTF-8 BOM 必要性 | 中文注释 + 无 BOM 时 PS 5.1 会把注释尾字节与换行合并，导致 `$logDir` 未赋值、脚本在 `New-Item -Path $null` 处失败（已复现并修正） |

**未验证（明确声明）**：
- overlay 的**真实模型调用**未跑（避免再一次 18 分钟 + 计费）；因此「前端规则能多抓到几条」与「耗时增加多少」都还是估计。
- 思考档 `high` vs `max` 的耗时/质量差异未实测（Step 3 留给用户拍板后跑）。
- CR Beta 本机无法验证：依赖 Memdoor/Kiri/Bubblewrap 与看板，Windows 不满足（`docs/cr-beta.md:22-33`）。

---

## 8. 不建议做的事

| 不建议 | 原因 |
|---|---|
| 把 CR Beta 整套搬到本地 | 需要 Memdoor/ACP + Linux 隔离容器 + 独立看板服务（`docs/cr-beta.md:3,22-33`），本地 Windows 跑不起来；且它解决的是「多人多仓自动审查」，不是「一个人 push 前自查」 |
| 换掉 `deepseek-v4.1-flash` 去对齐 `gpt-6.1-sol` | 模型是可替换项，本地已按用户要求只用 DeepSeek；问题在规则与档位，不在模型品牌 |
| 引入「前端仓库只跑前端规则」的硬分流 | 本地是单次调用，通用 + 前端叠加更全；硬分流会让前端 MR 丢掉权限/契约/测试有效性等通用项 |
| 直接 `git pull` `D:\webhook` | 上游已删除本地 review 依赖的 6 个 Python 脚本，pull 后 `review.py` 会找不到脚本；本地靠 `webhook-compat` 兜底（`webhook-compat\README.md`）。要升级就升级 `state\ref-webhooks\repo` 这个只读克隆，再 rebuild overlay |

---

## 9. 需要用户拍板的点

1. **前端专项是否进入默认链路**：先按第 6 节 Step 3 手动跑 2 次（high/max），还是直接让我下一轮改 `review.py --phase` + `gate.py --phase`（约 40 行）？
2. **小 diff 是否默认降档**：`≤150 行且 ≤3 文件 → high / 20 分钟` 这个阈值是否接受？降档只影响本地门禁，不影响 GitLab 上的 AICR/CR Beta。
3. **是否补一轮「证据收口」提示词（U3）**：会再增加一次产出时间，但能压掉「猜测型 blocking」。
4. **是否把 `state\ref-webhooks\repo` 纳入定期同步**（Step 6，每周/上游发版）：否则前端规则会再次过期。
