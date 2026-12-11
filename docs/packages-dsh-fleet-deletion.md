# `packages/dsh-fleet` 文件“被删除”排查报告（只读）

- 排查时间：2026-12-11 11:53–12:05（Asia/Shanghai）
- 工作区：`D:\fleetcord`（只读；本报告是本次任务唯一新增文件，未修改任何既有文件，未 commit / push / restore）
- 结论置信度：高（有 12-08 18:49:50 的原始工具调用与成功输出；目录时间戳、profile 安装路径、公共仓库三方互证）

---

## 0. 结论（一句话）

**不是误删，也不是 12-10/12-11 的 worker 干的；是 2026-12-08 18:49:50 由会话 `session-a5812977-cbfd-4f23-85f1-19a092ac0b26` 执行 `Move-Item D:\dsh-fleet\packages\dsh-fleet → D:\dsh-fleet\packages\fleetcord` 的改名动作（dsh-fleet → fleetcord 开源改名的一部分），随后 12-09 09:47 整个工作区被 `robocopy` 复制为 `D:\fleetcord`。旧 git 索引仍跟踪 `packages/dsh-fleet`，所以 `git status` 显示 17 个 `D`；文件内容都在 `packages/fleetcord`（17/17 存在，其中 8 个字节完全相同、9 个是后续更新版），没有丢失。**

---

## 1. 先纠正任务描述里的两处事实偏差

| 任务描述 | 实测 | 说明 |
|---|---|---|
| “19 个文件状态 D” | **17 个 D + 2 个 `??` = 19 行** | `git status --porcelain -- packages` 共 19 行；其中 17 行 ` D`，另 2 行是 `?? packages/dsh-skill-intent-restatement/`、`?? packages/fleetcord/`。`git ls-files --deleted` 是 17。 |
| “最近一次涉及它们的提交是 `0497193`” | **`976c712`（2026-12-04 11:56:48）** | `0497193` 是 2026-11-24 17:24 的提交，之后还有 `853f022`、`62bcd9b`、`976c712` 等多次提交改过旧路径。 |

另：任务说“这些文件在 git 里是被跟踪的”正确，但“目录已不存在”应表述为“**旧路径不存在，内容已在新路径**”。

---

## 2. 时间线（可复现）

| 时间 | 事件 | 证据 |
|---|---|---|
| 2026-11-24 17:24 | `0497193` 修改 `packages/dsh-fleet`（不是最近一次） | `git show --stat 0497193` |
| 2026-12-04 11:56 | `976c712` 是**最后一次**改旧路径的提交 | `git log -1 -- packages/dsh-fleet` |
| 2026-12-08 18:44:25 | 第一次 `Move-Item` 旧→新，并把 `package.json.name` 改成 `fleetcord` | `.tmp-session.jsonl` L23969–L23971（owner `session-a5812977…`） |
| 2026-12-08 18:46:16 | **回滚**：`Move-Item` 新→旧，`package.json`、`cordis.patch.yml` 从 `.bak-rename` 还原 | `.tmp-session.jsonl` L24070–L24072 |
| **2026-12-08 18:49:50** | **第二次 `Move-Item` 旧→新，成功**；输出 `目录 → packages/fleetcord`、`name: fleetcord`、`patch 含 dsh-fleet: False`；随后 profile 依赖与 bundles 改为 `fleetcord` | `.tmp-session.jsonl` L24166–L24183 |
| 2026-12-09 09:47:11 | `Rename-Item D:\dsh-fleet D:\fleetcord` **失败**（访问被拒绝）；先把旧 `D:\fleetcord` 归档为 `D:\fleetcord-old-20261204` | `.tmp-session.jsonl` L27492–L27496 |
| 2026-12-09 09:47:31 | 改用 `robocopy D:\dsh-fleet D:\fleetcord /E ...` 复制工作区 | `.tmp-session.jsonl` L27506–L27508 |
| 2026-12-09 09:47:32 | `D:\fleetcord` 被创建 | `Get-Item D:\fleetcord` → `CreationTime=2026-12-09 09:47:32` |
| 2026-12-09 10:23:20 | `git checkout`：`feat/fleet-next-phase → t344/public-sync`（`2bf2f1b`） | `git reflog --date=iso`；`.git/logs/HEAD` |
| 2026-12-09 18:42:19 | HEAD 到 `c989c20`；此后再无 checkout/reset | `git reflog --date=iso` 顶部 |
| 2026-12-10 10:11 起 | 多个 worker 在 `D:\fleetcord` 跑（T394/T396 等），**没有**移动/删除旧包 | `~/.dsh/sessions` 最早日志 12-10 10:12；定向扫描 0 命中 |
| 2026-12-11 11:53 | 本报告 | — |

---

## 3. 证据清单（命令 + 输出摘要）

### E1. 状态行数：17 D，不是 19 D
```powershell
git -C D:\fleetcord status --porcelain -- packages
# 19 行：17 行 " D packages/dsh-fleet/..." + 2 行 "?? packages/dsh-skill-intent-restatement/" "?? packages/fleetcord/"
git -C D:\fleetcord ls-files --deleted | Measure-Object -Line
# 17
```

### E2. 旧路径确实在 HEAD 里，且没有 skip-worktree/sparse
```powershell
git -C D:\fleetcord ls-tree -r HEAD --name-only -- packages/dsh-fleet | Measure-Object -Line
# 17
git -C D:\fleetcord ls-files -v -- packages/dsh-fleet
# 全部是 "H"（无 S 稀疏标记）
git -C D:\fleetcord config --get core.sparseCheckout
# False
```

### E3. 没有任何提交删除过这 17 个文件/目录
```powershell
git -C D:\fleetcord log --diff-filter=D --stat -- packages/dsh-fleet
# 只有 40ad634（2026-11-24 17:03）：删除 packages/dsh-fleet/build/client.js 1 个文件
git -C D:\fleetcord log --all --diff-filter=D --oneline -- packages/dsh-fleet
# 同样只有 40ad634
```
结论：目录级删除**从未进入 git 历史**，是纯工作区事件。

### E4. reflog 没有 reset / rm / clean
```powershell
git -C D:\fleetcord reflog --date=iso -n 40
# 顶部 c989c20 2026-12-09 18:42:19
# 2026-12-09 10:23:20 checkout: moving from feat/fleet-next-phase to t344/public-sync
# 其余全是 commit，没有 reset/checkout -- . / rm
```

### E5. 目录时间戳：mtime 早于创建时间，说明是“带时间戳的复制”，且删除发生在复制之前
```powershell
Get-Item D:\fleetcord, D:\fleetcord\packages | Select-Object CreationTime, LastWriteTime
# D:\fleetcord            CreationTime 2026-12-09 09:47:32
# D:\fleetcord\packages   CreationTime 2026-12-09 09:48:01  LastWriteTime 2026-12-08 18:49:50
```
`packages` 的 `LastWriteTime = 2026-12-08 18:49:50` **正好等于** E6 中 `Move-Item` 成功事件的时间；且早于它自己的 `CreationTime`（12-09 09:48:01），证明该时间戳是 12-09 robocopy 从源目录带过来的。删除/改名子目录会更新父目录 mtime，因此 **12-09 09:48 之后 `packages` 下没有再发生增删**，12-10/12-11 的会话不可能造成这次删除。

### E6. 直接证据：12-08 18:49:50 的 `Move-Item` 与会话 id
`D:\fleetcord\.tmp-session.jsonl`（48,692,473 字节，27,572 行，2026-12-04 14:12:25 → 2026-12-09 09:53:08）是 12-09 前后主会话的解压日志，保留了 `~/.dsh/sessions` 里已缺失的 12-08/12-09 记录。

```text
L23969 2026-12-08 18:44:25  pwsh  Move-Item $old $new   # 第一次
L24070 2026-12-08 18:46:16  pwsh  Move-Item $new $old   # 回滚
L24166 2026-12-08 18:49:50  pwsh  Move-Item $old $new   # 第二次（成功）
       owner = session-a5812977-cbfd-4f23-85f1-19a092ac0b26
L24169 tool/result:
       "  目录 → packages/fleetcord"
       "package.json bytes: 1047  BOM: False"
       "name: fleetcord"
       "patch 含 dsh-fleet: False"
L24183 tool/result:
       "=== 1) 包能否被 Node 解析并 import ==="
       "OK exports: BRIEFING_VERSION,CLAIMED_NOTIFY_STATES,..."
L27492 2026-12-09 09:47:11  Rename-Item 'D:\dsh-fleet' 'D:\fleetcord'  # 失败：访问被拒绝
L27507 2026-12-09 09:47:31  robocopy 'D:\dsh-fleet' 'D:\fleetcord' /E ...
```

关键命令原文（节选，路径与变量名保持原样）：
```powershell
$pkgRoot='D:\dsh-fleet\packages'
$old="$pkgRoot\dsh-fleet"; $new="$pkgRoot\fleetcord"
if((Test-Path $old) -and -not (Test-Path $new)){ Move-Item $old $new; "  目录 → packages/fleetcord" }
```

### E7. 内容没丢：17/17 都在 `packages/fleetcord`
```text
对 HEAD 中 packages/dsh-fleet 的 17 个路径逐一检查 packages/fleetcord/<相对路径>：
  tracked = 17
  same    = 8   （字节完全相同）
  diff    = 9   （后续继续修改，非丢失）
  missing = 0
```
另外 `packages/fleetcord/package.json` 的 `name=fleetcord`、`repository=https://github.com/4evour/fleetcord.git`；目录里保留了 `*.bak-rename`（2026-11-24 的改名备份）。

### E8. 运行中的 DSH 已指向新路径
`C:\Users\yichuancheng\.dsh\profiles\desktop\package.json`：
```json
"dependencies": { "fleetcord": "file:D:/fleetcord/packages/fleetcord" }
"dsh": { "profile": { "bundles": ["...", "fleetcord", "..."] } }
```
`node_modules/fleetcord` 存在（2026-12-10 10:33 安装）。即当前 Fleet 面板加载的是 `packages/fleetcord`。

### E9. 仓库根脚本也已指向新路径
`D:\fleetcord\package.json`（**untracked**，来自公共仓库布局）：
```json
"test:bundle": "node --test \"packages/fleetcord/tests/*.test.mjs\"",
"check:bundle": "node packages/fleetcord/scripts/build.mjs --check"
```

### E10. `check-fleetcord-install.ps1` 的前后顺序证明新路径是主路径
`tools/check-fleetcord-install.ps1:40-43`：
```powershell
$srcCandidates = @(
  (Join-Path $repoRoot 'packages\fleetcord\src\client.ts'),   # 首选（新）
  (Join-Path $repoRoot 'packages\dsh-fleet\src\client.ts')    # 兜底（旧）
)
```
公共仓库 `b9993db`（2026-12-09 15:27，`fix(tools): warn on dsh-fleet migration leftovers instead of silently failing (#T344)`）新增的逻辑更明确：**如果 `packages\dsh-fleet` 仍存在，提示“旧包残留（迁移未完成）”**。也就是“旧目录不存在”才是迁移完成态。

### E11. 公共仓库与 GitHub 远端
- `D:\fleetcord-pub` 是 `https://github.com/4evour/fleetcord.git` 的克隆，`git status --porcelain -- packages` 为空；`origin/main` 的 `packages` 树是 **20 个文件全部在 `packages/fleetcord/`**（无 `packages/dsh-fleet`）。
- 公共仓库关键提交：`7026e2c`（2026-12-02，fleetcord v0.1.0）、`37d6baf`（2026-12-08 20:25，`chore(fleetcord): 同步本地实现（插件改名 fleetcord…） (#17)`）。
- `git ls-remote --heads` 同时请求 `4evour/dsh-fleet` 与 `4evour/fleetcord`，返回的 head 哈希**完全一致** → GitHub 已把旧仓库名重定向到新仓库。当前 `D:\fleetcord` 的 `origin` 仍写着旧 URL，`origin/main`（`2bf2f1b`，2026-12-04）是未 fetch 的旧引用。

### E12. 12-10/12-11 的 worker 会话没有相关破坏动作
- `~/.dsh/sessions` 共 59 份日志，最早 2026-12-10 10:12；12-08/12-09 的日志不在这里（所以 E6 用 `.tmp-session.jsonl`）。
- 对 59 份日志逐行解析 `tool/call`：含 `dsh-fleet` 且含 `Move-Item|Rename-Item|git mv|git rm|git clean|rm -rf|Remove-Item|robocopy` 的调用共 17 条；逐条核对全部是：本任务自身的排查命令、`Remove-Item .tmp_*.py` 之类临时文件清理、`~/.dsh/dsh-fleet/state.json` 运行时路径，**没有一条**指向 `packages/dsh-fleet`。
- 结论：12-10 之后的 worker 未参与；删除/改名发生在 12-08 18:49:50，早于这些会话。

---

## 4. 影响面（哪些脚本/构建会坏）

**不会坏（运行时/构建已指向新路径）**
- DSH `desktop` profile：依赖与 bundle 都是 `fleetcord`，实际加载 `D:/fleetcord/packages/fleetcord`。
- 根 `package.json` 的 `test:bundle` / `check:bundle` 都指向 `packages/fleetcord`。
- `tools/check-fleetcord-install.ps1` 首选 `packages/fleetcord`，能通过；旧路径只是兜底。

**只会坏“文档/旧引用”（不是构建依赖）**
| 位置 | 问题 |
|---|---|
| `tools/check-fleetcord-install.ps1:42` | 旧路径兜底；新目录存在时无害，但会误导“旧包仍需要” |
| `packages/fleetcord/README.md:97,113,126,135` | 安装/构建说明仍写 `cd packages/dsh-fleet`、`file:<repo>/packages/dsh-fleet` |
| `docs/orchestrator-protocol.md:159` | 指向 `packages/dsh-fleet/README.md` |
| `docs/requirements.md:92,114` | 说实现/排障在 `packages/dsh-fleet` |
| `docs/briefing-commander.md:6,75` | 说构建校验在 `packages/dsh-fleet/scripts/build.mjs` |
| `docs/acceptance-4-scenarios.md:9` | 安装路径写 `file:D:/dsh-fleet/packages/dsh-fleet` |
| `docs/spawn-b2-design-20261127.md:161-204` | 设计稿仍按旧路径描述，并提到旧 junction |
| `tools/ROLLBACK.md:105` | 回滚说明引用 `packages/dsh-fleet/src/index.ts` |
| `.github/workflows/ci.yml:135` | `D:\\dsh-fleet` 只是“允许的路径前缀”白名单，不是构建输入，不坏 |

**真正的风险在 git 层**
- `git status` 长期脏：17 D + 一个未跟踪的新包目录，容易在 `git add -A` / `git stash` / `git clean` 时被误操作。
- 若有人 `git restore packages/dsh-fleet`，会在 `packages/fleetcord` 之外重新出现一份**旧名字的重复包**（且内容落后 9 个文件），profile 仍只认 `fleetcord`，只会造成混淆。
- 若直接 `git add -A && commit`，会把 17 D 与整个 `packages/fleetcord`（含 node_modules/build-staging 等，取决于 ignore）一起暂存，需要先确认 `.gitignore`。

---

## 5. 这 17 个文件是否还需要？

**内容需要；旧路径不需要。**

- 需要的是 `packages/fleetcord` 下的同一批文件：17/17 都在，且 9 个已更新；当前 profile、根脚本、公共仓库都用新路径。
- `packages/dsh-fleet` 这个**旧路径**只剩 `tools/check-fleetcord-install.ps1:42` 的兜底引用和一批过期文档；公共仓库 `b9993db` 已经把“旧目录还在”定义为**迁移未完成**并给出 WARN。
- 因此“19 个文件是否还需要”的准确回答是：**旧路径的 17 个文件不再需要；不要为了它们做 `git restore`。**

**推荐处理：承认改名，不要恢复。**
1. 若要修 git 账：在允许写的工作副本里 `git add -A -- packages`（记录 17 D + 新目录），提交 `refactor: rename packages/dsh-fleet to packages/fleetcord`；随后把上表旧引用改到 `packages/fleetcord`，并删掉 `check-fleetcord-install.ps1:42` 的旧兜底（或保留但加注释）。
2. 更省事：这个 `D:\fleetcord` 是旧 `dsh-fleet` 仓库的克隆（`origin` 仍指旧名），而团队已在用公共 `4evour/fleetcord`；直接以 `D:\fleetcord-pub`（或重新 clone `4evour/fleetcord`）为准，别在这个旧克隆里补历史。

---

## 6. 三条恢复建议

1. **`git restore` 恢复旧路径（仅取证/临时，不推荐长期保留）**
   ```powershell
   git -C D:\fleetcord restore --source=HEAD --worktree -- packages/dsh-fleet
   git -C D:\fleetcord ls-files packages/dsh-fleet | Measure-Object -Line   # 应为 17
   ```
   注意：这会重新生成旧名字的重复包；验证完应删除，且**不要 commit**。本任务只读，未执行。

2. **从 GitHub 拉回**
   ```powershell
   git clone https://github.com/4evour/fleetcord.git D:\fleetcord-restore
   # 旧 URL https://github.com/4evour/dsh-fleet.git 会 301 到新仓库（已用 ls-remote 验证两边 head 相同）
   ```
   当前 `main` 里是 `packages/fleetcord`（20 个文件），**没有**旧路径；要旧路径只能取旧提交（如本仓库 HEAD `c989c20` 或 `origin/main` 旧引用 `2bf2f1b`）：
   ```powershell
   git -C D:\fleetcord archive c989c20 packages/dsh-fleet | tar -x -C D:\fleetcord-restore-old
   ```
   （`git archive` 只读，不会改工作区。）

3. **确认已改名后补一个提交（推荐）**
   ```powershell
   # 在允许写的工作副本执行；本任务未执行
   git -C D:\fleetcord add -A -- packages
   git -C D:\fleetcord commit -m "refactor(package): rename packages/dsh-fleet to packages/fleetcord"
   ```
   这会把 17 个 D 与新包目录记成一次 rename，git 状态恢复干净；随后修 §4 的过期文档。若不想污染旧仓库，就在 `4evour/fleetcord` 的克隆里继续，把这个旧克隆归档。

---

## 7. 仍不确定 / 排除项

- **仍不确定**
  - `session-a5812977…` 的会话标题未在 `session_projcache` 的 identity 里保留；只能确定其 id、`cwd=D:\dsh-fleet`、时间跨度 2026-12-04 14:12 → 12-09 09:53，以及它当时是主控/lead 会话（日志里直接回应用户“不就是文件夹改名”）。
  - 12-09 之后为什么没有把这次改名提交进旧仓库（推测是团队转去公共 `4evour/fleetcord`，旧克隆只作为过渡工作区；没有找到明确的决策记录）。
  - 旧 `origin/main`（`2bf2f1b`）是未 fetch 的旧引用；`git fetch` 后本地 ref 会怎样更新（历史可能已重写）未验证。
- **已排除**
  - 不是 12-10/12-11 的 worker 会话：日志最早 12-10 10:12，定向扫描 0 命中；且 `packages` mtime 早于 12-10。
  - 不是 `git clean` / `git rm` / `git reset`：reflog 无相关条目，diff-filter=D 历史里没有目录删除。
  - 不是脚本自动清理：`tools/`、`scripts/`、`.github/` 里没有删除/搬迁 `packages` 的逻辑；唯一的“搬迁”是 12-08 的交互式 `Move-Item`。
  - 不是磁盘丢失：17/17 文件都在 `packages/fleetcord`，且当前运行中的 profile 正在使用它。

---

## 附：17 个旧路径文件（全部能在 `packages/fleetcord/` 找到）

`README.md`、`client/client.js`、`cordis.patch.yml`、`lib/briefing.generated.js`、`lib/index.js`、`package.json`、`scripts/build.mjs`、`src/briefing.generated.ts`、`src/client.ts`、`src/index.ts`、`src/node-shims.d.ts`、`tests/build.test.mjs`、`tests/client.test.mjs`、`tests/host.test.mjs`、`tests/path-tsc.test.mjs`、`tsconfig.client.json`、`tsconfig.json`。
