# Fleet 环境地址与凭据口径（A1）

> 2026-12-01 新建 · 任务 T186 · 依据 `state/knowledge-lighthouse/adoption.md` 的 A1 采用建议
> 定位：Fleet 派单/干活时「环境用哪个、凭据从哪来、失败怎么办」的**唯一口径**。
> **红线：本文件只写地址口径与凭据来源，永不写任何真实密码、token、私钥、Cookie、登录态。** 一旦出现具体值，按事故处理：立即删除、轮换该凭据、写卡上报。

## 1. 环境台账（地址口径）

| 环境 | 用途 | 地址 | 责任人 | 访问方式 | 凭据来源 |
|---|---|---|---|---|---|
| dev | 日常开发/联调、dev 验收 | `dev.fofa.info`；内网 `<dev-host>:3000` | `<待指定>` | 浏览器；按需 ssh / jumpserver | 用户提供，或本机环境变量 `FOFA_*` |
| beta2 | 预发布、业务验收 | `beta2.fofa.info` | `<待指定>` | 浏览器（以只读核对为主） | Vaultwarden 条目（条目名由用户给），或用户临时提供 |
| prod（生产） | 线上只读观察 | `fofa.info` | `<待指定>`（发布须用户批准） | 只读；**禁止在生产做写操作、造数、压测** | 不常备；需用户明确授权并现场提供 |

口径说明：

- 地址只写主机/端口这一层；**协议、路径、登录方式以实际跳转为准**，任务书不要自造 URL。
- **dev ≠ beta2 ≠ prod**：不共用登录态、不跨环境复制 Cookie/Token；在 dev 验过不等于 beta2 过。
- `<dev-host>:3000` 是 dev 的内网入口（同一环境，不是生产）；`9443` 是下载任务端口、`8443` 是 trace，别与业务 API 混用（口径见百科 `docs/team-assets/soft-assets.md`）。
- 责任人暂为占位：派单时由 lead 指定并在任务卡 `owner` 写清；**不猜责任人、不按旧卡推定**。

## 2. 凭据唯一来源

| 来源 | 怎么用 | 边界 |
|---|---|---|
| 环境变量 | 进程启动前由用户/宿主机注入，变量名统一 `FOFA_*`（例：`FOFA_DEV_TOKEN`） | 只存在于运行环境；**不写进 `.env` 提交、不写进任务书** |
| Vaultwarden（团队密码库） | 任务书只写**条目名**，值由人取出后注入环境变量；仓库有 `scripts/vault_read.py` 时优先用脚本读取 | 禁止把解密代码片段复制到别的脚本；禁止把读出的值落盘 |
| 用户当场提供 | 一次性的值只用于当次命令/会话 | 用完即弃；不进汇报、不进 `state/**`、不进日志 |

- 检查变量是否就绪（**只判有无，不打印值**）：

  ```powershell
  if ($env:FOFA_DEV_TOKEN) { '已配置（值不打印）' } else { '未配置：停止并上报' }
  ```

- 凭据出现位置禁令（任一出现即违规）：任务书、交付摘要/汇报、MR 描述与评论、`state/**`、日志与命令回显、截图、Shell 历史、提交记录。
- 需要凭据时按 `docs/briefing-commander.md` 的「三类打扰」第 2 类（权限/凭据）**直接上报用户**，不自己找、不翻别人旧卡。

## 3. 认证失败：立即停（fail-fast）

认证/凭据失败只有三步：**① 立即停 → ② 原样贴出错误（含状态码/错误串，去掉凭据值）→ ③ 上报用户**。

**明令禁止**（摘自百科 `docs/ai-infrastructure/common/fail-fast.md`，原文列为错误做法）：

- 试空密码、默认密码、常见弱口令；
- 改完连接配置后静默重试；
- 在 SSH / HTTPS 之间、账号 / 凭据之间来回换着重试；
- 把「查不到」当「没有结果」，继续空等或绕过。

常见失败串（出现即按上三步处理，不要重试）：

| 场景 | 典型错误串 |
|---|---|
| Git | `Authentication failed`、`403 Forbidden`、`repository not found` |
| 数据库 | `Access denied for user`、`WRONGPASS` |
| HTTP | `401 Unauthorized`、`403 Forbidden` |
| Vaultwarden | `BW_CLIENTID` / `BW_CLIENTSECRET` / `BW_PASSWORD` 未设置 |

> 百科原文（只读引用）：`https://book.fofa.info/raw/docs/ai-infrastructure/common/fail-fast.md`、`https://book.fofa.info/raw/docs/ai-infrastructure/resources/password-manager.md`

## 4. 责任人占位

| 范围 | 责任人 | 备注 |
|---|---|---|
| dev 环境 | `<待指定>` | lead 派单时指定；变更地址/入口需在此登记 |
| beta2 环境 | `<待指定>` | 验收结论只写环境 + 版本，不写凭据 |
| 生产环境 | `<待指定>` | 发布/回滚须用户批准；AI 不自动操作生产 |
| 凭据库（Vaultwarden） | `<待指定>` | 条目新增/轮换由责任人执行并留记录 |

## 5. 与流程的接线

- 派单：任务书【背景】或【参考资料】里写清「用哪个环境 + 凭据从哪来」；缺凭据时直接写「需用户提供」，不在任务书里留空让人猜。
- 干活：先跑第 2 节的存在性检查；认证失败按第 3 节停手上报，不把失败重试包装成「进行中」。
- 验收：交付摘要里的「引用」可引本文件作为环境口径依据；引百科用 `/raw` URL，不复制正文。
- 治理：本文件是环境与凭据主题的唯一口径；后续 `docs/fleet-truth-sources.md`（A7）收录本文件为事实源。

## 6. 变更记录

| 日期 | 变更 | 来源 |
|---|---|---|
| 2026-12-01 | 新建：环境表 + 凭据唯一来源 + fail-fast + 责任人占位 | T186；百科 `team-assets/*`、`resources/password-manager.md`、`common/fail-fast.md` |
