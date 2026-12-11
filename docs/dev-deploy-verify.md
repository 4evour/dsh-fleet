# dev 部署与验收方式（沉淀）

> 适用范围：后端 `fofa/core/backend/backend`、前端 `fofa/core/frontend/fofa-frontend-v5`。
> 本文所有结论都来自读仓库 CI 与脚本（`.gitlab-ci.yml`、`scripts/ci/build-preview-frontend.sh`、
> `scripts/ci/preview-frontend-branch.sh`），不是记忆或推测。最后核对：2026-12-10。

## 1. 先记住三条硬事实

| 事实 | 证据 | 含义 |
|---|---|---|
| 往 `dev` 分支 push **不会触发流水线** | `.gitlab-ci.yml` 的 `workflow.rules` 第一条 `if: $CI_PIPELINE_SOURCE == "push" && $CI_COMMIT_BRANCH == "dev"` → `when: never` | dev 正在下线，新基线是 `next/v6.0`（v6.0 上线后成为新 dev） |
| 分支流水线**没有**“自动部署 dev 环境”的 job | 全仓 deploy job 只有 `deploy-test-k8s`（MR 场景 manual）、`deploy-prod`、`preview-deploy-mr` | 合并到分支不会自动更新测试环境，要么用 MR 预览环境，要么新加分支部署 job |
| 预览环境的前端是**按分支名现场拉源码构建** | `scripts/ci/build-preview-frontend.sh:32` 用 `refs/heads/${PREVIEW_FRONTEND_BRANCH}` clone | **前端 MR 不必先合并**就能进联调环境 |

## 2. MR 预览环境（唯一现成的联调环境）

### 2.1 它长什么样

| 项 | 值 |
|---|---|
| 部署 job | 后端 MR 流水线里的 `deploy-test-k8s`（`stage: deploy_test_env`，`when: manual`，`allow_failure: true`） |
| 环境名 | `preview/mr-<MR_IID>` |
| 访问地址 | `https://mr-<MR_IID>.preview.fofa.dev` |
| 后端 | 该 MR 的 head commit（`CI_COMMIT_SHA`） |
| 前端 | 变量 `PREVIEW_FRONTEND_BRANCH` 指向的前端分支（**job 默认 `main`**） |
| 生命周期 | `auto_stop_in: never`；MR 关闭时由 `preview-stop-mr` 停掉 |
| 并发保护 | `resource_group: preview-k8s-dispatch-<MR_IID>-<branch slug>` |

### 2.2 联调时把前端换成 MR 分支（零 CI 改动）

`PREVIEW_FRONTEND_BRANCH` 是 job 级变量，**play 的时候可以覆写**，不需要改 YAML：

```python
# 触发带变量的手动 job（GitLab API）
POST /api/v4/projects/<project_id>/jobs/<job_id>/play
{
  "job_variables_attributes": [
    {"key": "PREVIEW_FRONTEND_BRANCH", "value": "feature/4050-m1-basic-delete"}
  ]
}
```

分支名会过两道校验（`preview-frontend-branch.sh`）：

1. 正则 `^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$`
2. `git check-ref-format --branch <name>`

> 注意：前端是**部署当时**从分支拉源码构建的。验证期间前端分支又推了新提交，环境不会自动更新，
> 必须重新 play 一次 `deploy-test-k8s`。

### 2.3 前后端联调的标准动作顺序

| # | 动作 | 命令/操作 |
|---|---|---|
| 1 | 确认后端 MR head 是待验版本 | `git -C <worktree> log --oneline -1`，与 MR `sha` 对照 |
| 2 | 确认前端分支 head 是待验版本 | `git -C <frontend worktree> log --oneline -1` |
| 3 | play `deploy-test-k8s` 并覆写 `PREVIEW_FRONTEND_BRANCH` | 见 2.2 |
| 4 | 等 job success，打开 `https://mr-<IID>.preview.fofa.dev` | — |
| 5 | 按第 4 节验收清单逐条过 | — |
| 6 | 前端/后端任一改动 → 回到第 1 步重新部署 | — |

## 3. 合并与评审规则

| 事项 | 规则 |
|---|---|
| 后端评审命令 | `/cr-beta`（2026-12-10 起；旧的 `/code-review-by-mr` 停用） |
| 前端评审命令 | `/frontend-code-review` |
| 合并触发命令 | **`/i-want-merge`**（从最近 12 个已合并后端 MR 的评论里统计得出，`!1271` 用过 2 次） |
| 合并门槛 | AICR 通过 + 关键流水线 job 绿（`lint` / `build-test-slot-*` / `integration-test-mixed` / `preview-chart-validation`） |
| 合并顺序 | **先前端、后后端**（后端预览环境默认配前端 main；前端先合，后端合并后环境组合才自洽） |
| 合并目标分支 | 后端 `next/v6.0`；前端 `main` |
| 回退 | 后端 revert 合并提交（一个 commit）；前端 revert main 上的合并提交。因为 v6.0 是共享分支，回退后要通知同分支上的其他人 |

## 4. 验收清单（每次联调照此过）

### 4.1 后端：站内消息批量删除（!1281 / #4050）

| # | 用例 | 期望 |
|---|---|---|
| 1 | 未登录调用 `POST /v1/m/message/delete` | 401/403，且不泄露消息是否存在 |
| 2 | 登录 A 账号，删 B 账号的消息 id | 不删任何行，返回成功但影响 0 行（或明确拒绝） |
| 3 | 合法 JSON `{"ids":[已存在的未读 id]}` | 200，该消息 `status=deleted` |
| 4 | 空 body / multipart / 非 JSON / 超限 body | 400（不允许 500） |
| 5 | `application/json; charset=utf-8` | 通过（不应被媒体类型判定误杀） |
| 6 | 先读列表与未读 → 删除 → 再读 | 列表少一条、未读数少一 |
| 7 | 删除后旧缓存窗口内（未读 1 小时 / 计数 30 分钟） | 允许短暂不一致，这是已确认可接受的产品口径 |

### 4.2 前端：通知未读与红点（!564 / #4050）

| # | 用例 | 期望 |
|---|---|---|
| 1 | 从「全部」切到「未读」 | 列表只显示未读，分页组件在未读视图卸载 |
| 2 | 未读列表返回 2 条 | Header 红点同为 2（不能是旧计数） |
| 3 | 删除 1 条且红点请求失败、列表请求成功 | 列表 1 条、红点 1（不能停在 0） |
| 4 | 打开未读 → 列表请求未返回时点「全部已读」 | 已读写入成功后，旧响应返回**不得**把消息塞回、红点保持 0 |
| 5 | 空页删除后 | 回到可重载态，不是空白页 |
| 6 | 末页并发删空 | 页码校正不吞掉刷新 |

### 4.3 证书历史（!1282 / #3982）

| # | 用例 | 期望 |
|---|---|---|
| 1 | `search.es_history_route_enabled` 关闭 | 只返回 live 结果，不查 ES history |
| 2 | 该开关缺失/读不出 | 服务端错误（不是静默降级） |
| 3 | live 与 Doris 读源 | 继承入口的在线过滤，不得硬编码关闭 |
| 4 | ES 部分响应（分片失败/超时）+ 候选命中拒绝词 | 返回拒绝（终态），不被后续来源覆盖 |
| 5 | 两个 history 索引查询 | 单次批量读取，总超时不随索引数叠加 |

## 5. 已知缺口（要不要补需要拍板）

| 缺口 | 影响 | 可选做法 |
|---|---|---|
| `next/v6.0` 没有自动部署测试环境的 job | 合并后测试环境不会自动更新 | 新增一个分支部署 job（复用 `deploy-test-k8s` 脚本，`when: on_success`），一次性投入 |
| 预览环境前端默认 `main` | 每次联调都要手动覆写变量 | 可给联调场景约定：先按本文 2.2 覆写，不改默认值 |
| `dev` 分支流水线被 `when: never` 关掉 | 旧 dev 上任何 push 都无 CI | v6.0 上线后把规则里的 `dev` 换成新基线即可 |

## 6. 相关文档

- `docs/mr-aicr-protocol.md` — 评审命令、30 分钟死线、合并前 5 条核对
- `docs/playbooks/error-corpus.md` — 提交前 7 问自查
- `state/aicr-history/report.md` — 1850 个 MR 的打回模式统计

---

## 目标约定（2026-12-10 夜间目标）

| 项 | 约定 |
|---|---|
| 目标 | 两个前端 MR（!564 消息删除、!563 证书区三态）各自推到线上 AICR 通过（0 阻断），再部署独立 k8s 环境验收；**不合并** |
| 修复轮次 | 每个 MR **按推送次数算 3 轮**；同一轮内多条阻塞仍算 1 轮；3 轮用完即停止，不再自动改 |
| 环境 | 用 MR 流水线的 `deploy-test-k8s`（手册 `docs/knowledge/preview-env-design.md` 第 7 节）：`!564 → mr-1281 环境`（前端分支 `feature/4050-m1-basic-delete`）、`!563 → mr-1282 环境`（前端分支 `fix/4072-cert-empty-state`）；**两个环境同时起** |
| 流水线权限 | 允许 play `deploy-test-k8s`（含覆写 `PREVIEW_FRONTEND_BRANCH`）与 `integration-test-all` |
| 验收判定 | 我用接口脚本 + headless 截图给出结论，用户回来复核签字 |
| 夜间打扰 | **不留言**（用户看不到），只写状态文件与报告，早上汇总 |
| 推送前 | 先跑 `tools/gate.py`（有基线时走增量），通过才推 |
