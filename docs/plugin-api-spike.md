# DSH 0.2.2-rc.1 client 插件 API 调研：自研「指挥台」可行性

> **状态：设计稿 / 计划（非生效规则）** —— 不构成约束。生效规则只有 `orchestrator-protocol.md`、`fleet-operator-playbook.md`、`mr-aicr-protocol.md`。

- 调研人：api-spike（只读子代理）· 时间盒 40 分钟 · 2026-11-24
- 目标：判断「本地三栏指挥台（左=子会话/任务卡片，中=主对话，右=选中子会话实时详情）」能否用一个自研 **client 插件**（可带 host 半边）实现。
- 硬约束遵守情况：**未修改** `C:\Users\yichuancheng\.dsh` 下任何文件；未 `dsh plugin add`；未重启 DSH；未安装 npm 包。写入仅限本文件与 `D:\dsh-fleet\spike\`。
- 证据来源：①profile 内已安装第三方插件的**完整 TS 源码**；②用自写 asar 解析器（`D:\dsh-fleet\spike\asar-ls.mjs`）从 `D:\dsh\resources\app.asar` 只读提取的宿主 `@deepseek-ai/dsh-client-*` **打包后 client.js** 与 **README.md**（asar 内**没有** `.d.ts`，已用 `node asar-ls.mjs list ... '.d.ts'` 验证为 0 条）；③本机 `~/.dsh` 目录结构。

---

## 0. 结论（先给结论）

**判定：能，但不是「纯 client 插件零补丁」——属于「能（client 插件 + 少量未验证点 + 1 个可能需要的宿主/配置配合）」。**

- 三栏里 **左右两栏都是宿主公开 slot 能力**，中间主对话需要把宿主的对话 body 嵌进自绘 main panel（可行性强，但嵌入 API 未在公开 README 写明，**未验证**）。
- 会话列表/状态/事件/新建/派任务的**能力都在**，但「向指定会话投 prompt」在 client 侧没有一键公开方法，需走 `session/prompt` Remote 端点或该会话自己的 composer；后者要求该会话的 SessionProvider 已挂载（**这是最大结构性风险**）。
- 审批「另一个界面看到并代答」技术上就是内置审批插件自己的实现路径（`ctx.remote.$on('approval/request')` + `ctx.uiSession.registerPendingInteraction`），但**与内置 ui-approval 共存/抢单行为未验证**。
- 重启恢复：会话持久化在 `~/.dsh/sessions/<编码后的 cwd>/session-<uuid>/session.v4.jsonl.zstd`，宿主有 `ctx.sessionPersistence` 只读打开 API；任务表要插件自己持久化（宿主有 storage 服务，具体 API **未验证**）。

---

## 1. client 插件如何注册「侧边栏行 + 全屏 main panel」

### 1.1 结论
宿主 slot 服务 `ctx.slots`，两个关键 slot：

| slot | 作用 | 注册形态 |
|---|---|---|
| `sidebar.panellist` | 左侧栏一行（图标+label），点击选中一个 main panel | `{name:'sidebar.panellist', id, order, label, locale}` |
| `main` | 主列全屏面板（keyed），取代 conversation 占据主列 | `{name:'main', key, locale}` |
| `sidebar.panellist.actions` | 该行的菜单动作 | `{name:'sidebar.panellist.actions', ...}` |
| `shell.overlay` | 全 shell 浮层（toast 等） | `{name:'shell.overlay', id, label}` |

**main panel 是常驻页面，不是 dialog**：宿主自己把 Plugins 页迁到侧边栏就是这个用法；`ctx.layout.selectPanel(id)` 选中，`null` 回到 conversation。**重要限制：main panel 会占据主列、conversation 被替换**（见 §2.3 的嵌入方案）。

### 1.2 证据
- dshmarket 同时注册 main + 侧边栏行（第三方插件的标准写法，逐行可抄）：
  `C:\Users\yichuancheng\.dsh\profiles\desktop\node_modules\dshmarket\src\client\index.ts:240-261`
  ```ts
  const sidebarGate = createSectionGate(() => {
    const offPanel = ctx.slots.register({
      name: 'main', key: SIDEBAR_PANEL_ID, locale: NS, inject: () => ({ t }),
    }, () => h('div', { className: css.panelHost }, buildMarketElement({ surface: 'sidebar' }) as ReactNode))
    const offRow = ctx.slots.register({
      name: 'sidebar.panellist', id: SIDEBAR_PANEL_ID, order: SIDEBAR_PANEL_ORDER,
      label: () => t('nav'), locale: NS,
    }, ((owner: { size?: number } = {}) => h(MarketLogo, { size: owner.size ?? 16 })) as () => unknown)
    ...
  ```
- 同一文件 `src/client/index.ts:108-111` 声明注入服务：`export const inject = ['slots','locale','theme']`；`ctx.slots.inject(slot, cb)` 用于「slot 存在才注册」，如 `:231`（settings.section）、`:268`（sidebar.panellist）。
- 宿主契约（打包 README）：`D:\dsh-fleet\spike\extracted\readmes\dsh\node_modules\@deepseek-ai\dsh-client-ui-layout\README.md:36`
  > "Global panels occupy the root-scoped `main` keyed slot; `conversation` is the reserved key for the Conversation. `ctx.layout.selectPanel(id)` selects a registered panel, and `null` selects the Conversation without changing the current Session."
- `ctx.layout` 的完整写面：同 README `:65` — `selectPanel` / `toggleSidebar` / `openRightbar(track, fullscreen)` / `closeRightbar`；`panelInfo` 为选择态 store（dshmarket 用它做 `panelInfo.getSnapshot().activePanelId`，`src/client/index.ts:85-88,257`）。
- 宿主 Plugins 页本身也是这个模式：`...\dsh-client-ui-plugin-manager\README.md:137`
  > "The browser plugin registers the `plugins` sidebar entry and its `main` panel through `ctx.slots.inject()`, so both follow late slot declaration, locale changes and teardown. The page is global and belongs to no Session."
- 常驻性佐证：main panel 的生命周期跟随注册者 fiber（`ctx.slots.register` 返回 disposer，`ctx.effect` 管理），不是一次性 dialog；dshmarket 甚至用它做整页市场 UI（`src/client/index.ts:246`）。

### 1.3 右栏（第三栏）的现成能力
- 宿主右栏（`rightbar`）由 `@deepseek-ai/dsh-client-ui-layout` 提供 track，`ctx.layout.openRightbar(track, fullscreen)` 打开；占用者是 `ui-sidebar-right`（`...dsh-client-ui-layout\README.md:65,78`；`...dsh-client-ui-sidebar-right\README.md:50`）。
- 关键写面（第三方可调，dsh-better-sidebar 实测在用）：
  - `ctx.get('sidebarRightTabs')` → tab 类型注册表 `registerTab()`；`ctx.sidebarRightTabs.register(...)`
  - `ctx.get('sidebarRight')` → `openResource(address, {kind, preferNewPane})` / `openResourceIn(sessionId, address, …)`
  证据：`...\dsh-better-sidebar\src\client\native\index.ts:88,286-287`；`src\client\native\surface.ts:48,61`；`src\client\sidebar-file.ts:70-116`。
- **右栏「子会话实时详情」几乎零成本**：宿主自带子会话对话 tab 类型：
  `...\dsh-better-sidebar\src\client\subagent-chat.ts:25-47`
  ```ts
  export const SUBAGENT_CHAT_KIND = 'subagentchat'
  export const SUBAGENT_CHAT_ADDRESS = 'dsh-resource://subagentchat/session/'
  // 地址: dsh-resource://subagentchat/session/<childId>?parent=<parentId>&mode=<mode>
  ctx.get('sidebarRight').openResource(address, { kind: 'subagentchat', preferNewPane: true })
  ```
  宿主 `ui-subagent` README 证实该 tab 渲染共享对话 Factory、可流式看子会话：`...\dsh-client-ui-subagent\README.md:28-30`。

---

## 2. 会话读写（列表 / 实时状态 / 派任务 / 新建 / 读事件）

### 2.1 client 侧服务：`ctx.sessions`（运行时 ISessions 镜像）
- 列表 store（含 cwd / running / 标题 / 子代理来源）：
  `...\dsh-better-sidebar\src\context-types.ts:537-554`（`SidebarSessionList.byId`、`projectionsBySession`），`:160-170`（`id / cwd / displayTitle / origin / parentId / running`）。
  实际调用：`src\client\Sidebar.tsx:197-198`（`ctx.sessions.list.subscribe / getSnapshot`）、`src\client\use-session-root.ts:181-182`。
- 生命周期与状态：`...\dsh-client-modules` 之外，`@deepseek-ai/dsh-client-ui-session` README 说明 `pendingInteraction` / `running` / `completionUnread` 的统一状态：
  `...\dsh-client-ui-session\README.md:11`（"Running status comes from Host list baselines or status events. Subagent catalog rows … do not establish running status"）；
  运行时快照字段：提取的 `...\dsh-client-ui-session\lib\client.js:1002` → 每会话 `{ pendingInteraction, running, completionUnread }`。
- 每会话绑定/上下文：`ctx.sessions.scope(id)`（拿 Agent 作用域 Context，composer 必需）、`binding(id)`、`open(id)`、`fork({sessionId, atSeq?, increaseTitle?})`、`openSubagent(address)`、`subagentAddress(id)`、`refreshSubagents(parent)`、`scopeOf(owner)`：
  类型镜像 `...\dsh-better-sidebar\src\context-types.ts:611-658`；实际调用 `src\client\SideChatView.tsx:1304-1314`、`src\client\conversation-draft.ts:165`。
  `scopeOf(owner)` 证据：`...\dsh-client-ui-approval\lib\client.js:394`。
- retain/using（保活 + 首次历史打开）：`...\dsh-api-session-controller\README.md:84-86`（`sessions.retain(target,{source,signal})` / `sessions.using` / `binding(id)` / `scope(id)` / `retainInfo(id)`）。

### 2.2 读某个会话的消息/事件（分页 + 流式）
- 客户端 `SessionEventStream`（Gateway RemoteJournalStream）：follow 打开 + 初始页 + `loadOlder()`（Turn 对齐一页）/ `loadThrough(seq)`（跳到指定 seq），只发布连续 `replace/prepend/append/settle-assistant`；断线重连用 tail page 修补。证据：`...\dsh-api-session-controller\README.md:58,71-73`。
- 服务端方法名（Remote 命名空间 `session`）：`events`（含 `throughSeq`、`hasMore`、`cursor`）、`observeEvent`、`follow`、`projections`、`observeProjections`、`state`、`observeState`、`wait`、`control`、`list`、`create`、`prompt`、`fork`、`queue`、`rename`、`search`…：`...\dsh-api-session-controller\README.md:13,36-58`。
- 进程内实时增量（不走 session 事件）：`ctx.on('agent/assistant-stream', ({agent, frame}) => …)`（DSH 0.1.5+ 的 start/chunk/end 帧）——dsh-better-sidebar 的实时聊天就靠它：
  `...\dsh-better-sidebar\src\context-types.ts:924-937`，实现 `src\assistant-live.ts`。
- 会话事件钩子：`ctx.on('<session-event>', (session, event) => …)`（每次 append 都回调，带 live Session 实例）：`src\context-types.ts:930`。

### 2.3 中间「主对话」如何保留（关键设计点）
- `main` keyed slot 会**取代** conversation（§1.2 证据）。要在自绘三栏里保留唯一输入框，需把宿主对话 body 作为「嵌入态 Component Factory」渲染进自己的 panel：
  `...\dsh-client-ui-conversation\README.md:101`：
  > "Its `main.conversation` shell keeps the resident `conversation.header` outside the optional-Session `conversation.content` Component Factory. … an embedded occurrence can replace `views` and omit those handles without rendering the main Header."
  同 README `:30` 说明 `conversation.content` 是共享内容 Factory。
- 另一条已实现的先例：内置子会话 tab 就是「把 `conversation.content` Factory 渲染到右栏」——`...\dsh-client-ui-subagent\README.md:30`（"The tab renders the shared `conversation.content` Factory through `sidebar.chat.conversation`"）。
- 渲染 Factory 的调用形态（第三方可用，ui-approval 在用）：`props.renderFactorySlot('conversation.approval.card', …)`：`...\dsh-client-ui-approval\lib\client.js:176`。
- 结论：**「main panel 内嵌 conversation.content」路线置信度高，但把 `conversation.content` 注册为可被第三方 root panel 渲染所需的 owner props/`SessionProvider` 包裹方式，公开 README 未写明 → 未验证**（见 §7 实验 E2）。

### 2.4 向指定会话「派任务」（prompt）
- Remote 端点 `session/prompt`（含排队/inbox 语义、requestId 去重、附件 receipt）：`...\dsh-api-session-controller\README.md:36,48,60`。
- client 侧没有公开的「prompt(sessionId, text)」一键方法；现有两条真实路径：
  1. **该会话的 composer**：`ctx.get('conversation').input.for(actx)` 只暴露草稿写面（`setDraft` / `insertReference` / 读 `draft/draftRev/phase/occurrences`），**不含 send**——`...\dsh-better-sidebar\src\context-types.ts:704-754`，`src\client\conversation-draft.ts:158-206`。发送要靠该 composer 的 UI 或 `InputActions`（`...\dsh-client-ui-conversation\README.md:183` 只公开 captureInsertion/insertText）。
  2. **多会话/子代理续跑走 `subagents/prompt`**：`...\dsh-client-ui-subagent\README.md:40,70`（"continuable child … sessions routes prompts through `subagents/prompt`"；"every follow-up joins the child's FIFO inbox"）。
- 判定：**「指挥台主对话给子会话派任务」在宿主里天然属于模型面（主 Agent 调 subagent 工具）**，不是 UI 插件该伪造的；若插件 UI 需要「代发」，需以 owner 身份调 `session/prompt` / `subagents/prompt` Remote 端点——**调用形态（`ctx.remote.request(...)` 的确切签名）未验证**，但 `ctx.remote.$on()` 已证实存在（`...dsh-client-ui-approval\lib\client.js:475`），且访问控制对 owner 是放行的（`...\dsh-api-session-controller\README.md:38`）。
- 新建会话并指定 cwd：`session.create`，参数含 `sessionId`（可空、空则新建）、`cwd`/目录、workspace、`agentPreset`；返回实际使用的 Session：`...\dsh-api-session-controller\README.md:48`。client 侧跳转/选中用 `ctx.sessions.open(id)`（`...\dsh-better-sidebar\src\context-types.ts:617-621`）。

---

## 3. host 路由：`/api`、浏览器信任 fence、JSON、SSE

### 3.1 host 插件注册路由（第三方已实测的写法）
- `ctx.webServer.register({ kind: 'exact' | 'prefix', path, handler(req,res) })`，返回 disposer；`ctx.webServer.registerUpgrade({path, handler(req,socket,head)})` 注册 WebSocket upgrade。
  证据（dsh-better-sidebar）：`src\context-types.ts:77-93`（route 类型镜像），`src\bundle-route.ts:139-145`：
  ```ts
  export function registerBundleRoute(ctx, fence) {
    return ctx.webServer.register({ kind: 'prefix', path: '/sidebar/bundle', handler: createBundleRouteHandler(fence) })
  }
  ```
  其余真实路由：`src\index.ts:1542,1591,1629,1682,1707,1777`（HTTP），`:1836,1857,1879`（upgrade/WS）。
- **browser 信任 fence**：直接用宿主自己的准入，别自造：
  `src\index.ts:1411`：
  ```ts
  const fence = (req) => ctx.connection.requestRejection(req) === undefined
  ```
  `ctx.connection.requestRejection` 是宿主公开的 Host/Origin + 登录准入，返回 `401|403|undefined`：`src\context-types.ts:120-128`。
  另一个第三方（dshmarket）走了自建同源判定：`dshmarket\src\http.ts:210-239`（`sameOrigin`），并优先用宿主 gate：`src\http.ts:70-88`（`refuseUnadmitted`）。**照抄 better-sidebar 的 fence 最省事。**
- JSON：handler 是 Node `(req,res)`，自己 `writeHead({content-type:'application/json; charset=utf-8','cache-control':'no-store'}); end(JSON.stringify(...))`：`dshmarket\src\http.ts:10-16`。
- **SSE 是否可行**：handler 拿到的是 Node `ServerResponse`（`res.write(chunk)` / `res.end()` / `destroy?()`，`...\dsh-better-sidebar\src\context-types.ts:60-65`），因此 `text/event-stream` 手写完全可行；**但「按 SSE 推送」在本机两个参考插件里都没有先例**（better-sidebar 用 WebSocket `registerUpgrade`，`src\index.ts:1836-1879`；dshmarket 用轮询 fetch，`src\client\sidebar-entry.ts:128-160`）。→ SSE **机制可行、无现成样例（未验证到实跑）**；推荐先轮询（第三方成熟路径），需要长连接再用 `registerUpgrade`。
- 路由前缀注意：**用插件自己的前缀**（如 `/fleet/api/*`），宿主 `/api/*` 由内置 controller 占用；`dshmarket` 用 `/dsh-market/*`，better-sidebar 用 `/sidebar/*`——两边都出现过「duplicate prefix route」把整棵插件树 boot 失败，见 `dsh-better-sidebar\cordis.patch.yml:26-33`。

---

## 4. 审批代答（worker 卡在权限确认时，另一个界面看到并批准/拒绝）

### 4.1 结论 + 真实机制（这条最有价值）
内置审批 UI 的全部实现只有 ~486 行（提取自 asar），机制是**客户端 Remote 事件瀑布 + Session 级 pending interaction 发布**：

- 拦截：`ctx.remote.$on('approval/request', function (request, next) { return answerApproval(...) })`
  `...\dsh-client-ui-approval\lib\client.js:475-477`（`request` 含 `toolName / callId / reason / displayReason / signal`，`:223-247`）。
- 回答：构造 `PendingApproval`，用户点按钮 → `approval.answer('allowed-once' | 'rejected')`，`answer()` resolve 内部 promise，await 的结果即为瀑布返回值回给宿主：`:259-265`，`:181-182`。
- 未答时委派给下一个监听者：`pending.delegate()` → `next()`：`:266-272`，`:408-414`。
- 让别的界面「看到」：`ctx.uiSession.registerPendingInteraction(precedence)` 返回 `(interaction, delegate) => void` 发布函数；interaction 需 `{sessionId, kind, key, ...}`，发布后进入每会话 `pendingInteraction` 快照，左侧栏行就能显示「等待审批」状态点：
  `...\dsh-client-ui-session\lib\client.js:885-909`；状态快照 `:1002`；宿主左侧栏行的现成呈现规则见 `...\dsh-client-ui-workspace\README.md:74`（"Session rows render the runtime's live pendingInteraction classification: approvals report Waiting for approval, plan reviews Plan awaiting review, questions Waiting for answer…"）。
- 会话归属：`ctx.sessions.scopeOf(owner)`（`:394`）。

### 4.2 风险（必须写进设计）
- 瀑布是「第一个不 delegate 的监听者拿到回答权」。内置 ui-approval 一旦挂载就会 await 用户操作、**不会让位**，因此**两个审批 UI 同时挂载谁生效、顺序如何控制，未验证**。可行方向：指挥台**复用**该机制但**禁用**内置 `@deepseek-ai/dsh-client-ui-approval` 行（profile 配置层，属宿主/配置决定）；或只用 `registerPendingInteraction` 做「只读展示」+ 深链到内置 composer 里点。
- 跨会话/跨 tab：内置 `ctx.remote.$on` 是**本页**身份；「另一个界面」若指同一个 web GUI 页里的右栏 → 可行；若指第二个浏览器 tab → 未验证。

---

## 5. 重启恢复：任务表 / 会话状态在哪、插件怎么读

- 会话持久化（只读观察，未改）：`C:\Users\yichuancheng\.dsh\sessions\<编码后的工作区路径>\session-<uuid>\session.v4.jsonl.zstd`
  实测命令：`Get-ChildItem C:\Users\yichuancheng\.dsh\sessions\--D-plannotator--` → `session-bb7ca6da-…`、`session-e66cd244-…`、`f88b0978-…`；会话目录内单文件 `session.v4.jsonl.zstd`（386,761 B）。
  **目录本身已按工作区 cwd 分组**——正是需求里「按工作区文件夹分组」的天然数据源。
- 其它状态（只读）：`C:\Users\yichuancheng\.dsh\storages\` 下有 `workspace.json`、`schedule.json`、`cost-meter\ledger.json`、`session_projcache\`（宿主服务各自持久化 JSON 的位置）。
- 插件如何读（推荐，不碰文件）：
  1. client 侧：`ctx.sessions.list`（含 `cwd / running / pendingInteraction / displayTitle / origin / parentId`）+ `session` Remote 的 `list / events / projections`，重连自动重建（`...\dsh-api-session-controller\README.md:84-86`）。
  2. host 侧：`ctx.sessionPersistence.open(sessionId, 'read'|'write')` → `{header{cwd,agentPreset}, read(offset,length), close()}`，与 `stat(sessionId)` 只读头部、不解码日志：
     `...\dsh-better-sidebar\src\context-types.ts:502-534`。
- 任务表（指挥台自己的「任务/验收状态」）：宿主没有为第三方准备的任务表；需插件自己持久化。宿主侧有 storage 服务（`@deepseek-ai/dsh-storage`、`-json` 在宿主包清单里：`asar` 列表可见 `dsh-storage`、`dsh-storage-json`），**第三方如何注册/写入的 API 未验证**。稳妥方案：host 半边用自己的 JSON 文件（比照 dshmarket 在 `~/.dsh/dsh-market/` 的写法，`home-paths.ts`），或把状态编码进会话事件；**具体选型未验证**。
- 会话状态本身**不需要插件持久化**：running / pendingInteraction 由宿主重连后重建（`...\dsh-client-ui-session\README.md:42`："Pending interactions are process-local projections — the owning Remote waterfall must replay an outstanding request after a browser reconnect."）。

---

## 6. 最小插件骨架（不安装也能自检）

### 6.1 package.json（照抄 dshmarket，`...\dshmarket\package.json`）
```json
{
  "name": "dsh-fleet-commander",
  "type": "module",
  "main": "lib/index.js",
  "types": "lib/types/index.d.ts",
  "exports": {
    ".": { "types": "./lib/types/index.d.ts", "default": "./lib/index.js" },
    "./client": "./client/client.js",
    "./cordis.patch.yml": "./cordis.patch.yml",
    "./package.json": "./package.json"
  },
  "dsh": {
    "bundle": { "patch": "./cordis.patch.yml" },
    "client": {
      "inject": ["@deepseek-ai/dsh-client-locale", "@deepseek-ai/dsh-client-ui-settings", "@deepseek-ai/dsh-client-ui-theme"],
      "platform": "web"
    }
  },
  "scripts": {
    "build": "tsc -p tsconfig.json && tsdown",
    "typecheck": "tsc -p tsconfig.json --noEmit && tsc -p tsconfig.client.json --noEmit"
  },
  "peerDependencies": { "react": "^18.3.1" }
}
```
- `dsh.bundle.patch` 指向 cordis 补丁（宿主安装时合并进 profile 层栈）；`dsh.client.inject` 是**客户端模块表注入的包名**（这些包由宿主提供，第三方不打包），`platform: "web"`。
- 证据：`...\dshmarket\package.json`（dsh/scripts/exports 全字段）；`...\dsh-better-sidebar\package.json`（`"dsh": {"bundle":{"patch":…},"client":{"inject":[…],"platform":"web"},"manifestVersion":1}`，peerDeps 里 `@deepseek-ai/dsh-client-ui-sidebar-right` 等是 optional 的）。

### 6.2 cordis.patch.yml（最小）
```yaml
# dsh-fleet-commander bundle patch: 把插件行插进 profile 层栈
- insert:
    - id: fleet-commander
      name: 'dsh-fleet-commander'
```
证据：`...\dshmarket\cordis.patch.yml:1-4`（4 行就是全部）；更复杂的自守卫写法见 `...\dsh-better-sidebar\cordis.patch.yml:39-42`。
装配后宿主侧会同时挂这个包的两半：`lib/index.js`（host，可 `ctx.webServer` / `ctx.sessions` / `ctx.connection` / `ctx.sessionPersistence`）与 `client/client.js`（浏览器 `__ModuleLoader__` 工厂，`import react` 等从宿主模块表取）。

### 6.3 构建方式
- dshmarket：host 用 `tsc -p tsconfig.json`，client 用 **tsdown** 打单文件 `client/client.js`（`"build:client": "tsdown && node scripts/normalize-client-banner.mjs"`），另有 `tsconfig.client.json` 只做类型检查：`...\dshmarket\package.json`（scripts）。
- dsh-better-sidebar：`tsc -p tsconfig.build.json && tsdown`，产物 `lib/*.js`（多 chunk 用自家 `/sidebar/bundle/<name>.js` 懒加载）：`...\dsh-better-sidebar\package.json`（scripts.build）+ `src\bundle-route.ts:1-17`。
- 结论：**tsdown + tsc 双轨是生态标准**；client 入口必须打成单文件 ESM 工厂，react 等为 external。

### 6.4 不安装的自检（可执行，本次未执行）
1. `pnpm tsc -p tsconfig.json --noEmit && pnpm tsc -p tsconfig.client.json --noEmit`：类型层面对齐宿主类型。**注意本机 profile 里没有 `@deepseek-ai/dsh-client-*` 的 d.ts**（asar 也不含），需从 npm 拉 `@deepseek-ai/dsh-client-ui-*` 的 `devDependencies`（dshmarket 的 devDeps 正是这些包名，`...\dshmarket\package.json`；better-sidebar 用 `"@deepseek-ai/dsh-client-ui-slots": "0.2.1-rc.1"` 等 pinned）——这一步需要联网装 dev 依赖，不在本次约束内。
2. 替代（零依赖）：用**结构化最小类型**照 dsh-better-sidebar 的 `src/context-types.ts` 写法（它故意不依赖宿主 d.ts，只镜像用到的面），然后 `tsc --noEmit` 只校验自己的代码。
3. 构建产物检查：`node -e "console.log(require('node:fs').statSync('client/client.js').size)"` + 确认 `package.json` 的 `exports['./client']` 指向它。
4. 运行期自检必须装到隔离 DSH_HOME（§7 E1），本次未执行。

---

## 7. 风险清单 + 最小验证实验

### 7.1 风险（按严重度）
1. **中高｜主对话嵌入**：`main` panel 会替换 conversation；需把 `conversation.content` Factory 渲染进自绘 panel（先例存在：内置子会话右栏 tab、ui-approval 的 `renderFactorySlot`），但**第三方 panel 里该 Factory 需要的 SessionProvider/owner props 未验证**（`...dsh-client-ui-conversation\README.md:101`）。
2. **中高｜审批抢单**：内置 ui-approval 常驻，瀑布监听者顺序不可控；要么禁用该插件行，要么只做展示+深链（§4.2，未验证）。
3. **中｜向指定会话投 prompt**：无公开 client 一键方法；`session/prompt` / `subagents/prompt` Remote 调用签名未验证；走 composer 需目标会话已挂载 SessionProvider（`src\client\subagent-chat.ts:17-20` 明确「no session seat mounted 时 write face THROWS」）。
4. **中｜API 无类型契约**：宿主打包无 `.d.ts`，全部是运行时结构镜像；0.2.2-rc.1 内 `src/context-types.ts` 已记录多处跨版本改名（`subagentCatalog`、`setSubagentCatalogOpen` 被删等，`:540-551`、`:107-112`），升级会破。
5. **低｜SSE 无先例**：机制可行但生态没样例，长连接建议 `registerUpgrade`（better-sidebar 已用）或轮询。
6. **低｜路由前缀冲突**：`duplicate prefix route` 可让整棵插件树 boot 失败（`cordis.patch.yml:26-33`）。
7. **低｜任务表持久化**：宿主无第三方任务表；storage 服务 API 未验证，需自带 JSON。
8. **低｜三栏宽度**：左栏若走宿主 sidebar 列（264–420px）够用；若自绘 main panel，宽度自控（`...dsh-client-ui-layout\README.md:30`）。

### 7.2 最小验证实验（写清步骤，本次按要求**不执行**）
- **E0｜隔离环境**：`$env:DSH_HOME='D:\dsh-fleet\spike\home-test'; dsh web --port <free>`（不同 DSH_HOME = 不动真实 profile；注意此命令会起第二个进程，属「验证时」动作）。
- **E1｜hello panel**：最小插件注册 `main` panel + `sidebar.panellist` 行，渲染 `h('div','hello')`；装到隔离 DSH_HOME（`dsh plugin --profile web add file:D:\dsh-fleet\spike\hello-panel`），点侧边栏行 → 主列变 hello 且刷新后仍在（证明「常驻 panel」）。
- **E2｜嵌入主对话**（最关键的未知）：在 hello panel 内渲染 `conversation.content`（参照 ui-approval `props.renderFactorySlot` 与 ui-subagent 右栏 tab），验证：能输入并发送、会话切换后仍可用、切回 `conversation` 面板无冲突。失败 → 需宿主补丁或改设计（左栏保留宿主 conversation，指挥台只做左右两栏）。
- **E3｜会话面板数据**：用 `ctx.sessions.list.subscribe` 渲染子会话卡片（cwd 分组、running、pendingInteraction 点），用 `ctx.sessions.retain()/binding()` 打开某会话历史页，验证重连/刷新后状态正确。
- **E4｜审批**：制造一次权限确认（例如全访问外写文件），分别在「内置 ui-approval 存在」与「profile 禁用 ui-approval」两种配置下试 `ctx.remote.$on('approval/request')` 自绘卡片 → 记录谁生效、能否批准。
- **E5｜host 路由**：注册 `/fleet/api/ping`（`ctx.webServer.register` + `ctx.connection.requestRejection` fence），从浏览器 `fetch('/fleet/api/ping')` 验证 200 JSON 与 403（伪造 Origin）。
- **E6｜派任务**：优先走模型面（主 Agent 的 subagent 工具）；若必须 UI 代发，试 `ctx.remote` 调 `session/prompt`（先抓包内置 composer 发送时的请求名/参数，再仿写），失败则改设计为「点一下把任务注入该会话的 composer 草稿」。
- **E7｜重启恢复**：杀进程重启后验证任务卡片从插件自有 JSON + `ctx.sessionPersistence.stat()` 重建。

---

## 8. 明确「未验证」清单
- `conversation.content` 在第三方 main panel 内的渲染方式/owner props（有先例，无公开契约）
- `ctx.remote` 调用 `session/prompt` / `subagents/prompt` 的确切方法签名与访问控制结果
- 与内置 ui-approval 共存时的瀑布顺序与抢单行为
- SSE（`text/event-stream`）在本机真实跑通（机制上可行，无样例）
- 第三方 storage 服务写入 API（任务表持久化）
- `sidebarRight`/`conversation` 写面在「无 Session 座位挂载」时的异常边界（仅读到源码注释说明会 throw）
- 本机未安装任何验证插件、未启动第二实例、未做 hello-world 实跑

---

## 附录 A：本次只读提取物与工具（可复用）
- 工具：`D:\dsh-fleet\spike\asar-ls.mjs`（自写，零依赖）
  - `node asar-ls.mjs list <app.asar> [substr]` / `cat <app.asar> <inner-path>` / `extract <app.asar> <outdir> <substr>`
  - 该 asar 的头部不是旧格式：JSON 头在 offset 16，长度取 offset 12 的 uint32（脚本注释里有）。
- 已提取（只读副本，均在 `D:\dsh-fleet\spike\extracted\`）：
  - `readmes\dsh\node_modules\@deepseek-ai\*`：589 个包的 README（含 ui-layout / ui-sidebar-right / ui-session / ui-conversation / ui-approval / ui-subagent / api-session-controller / plugin-manager 等契约文档）
  - `client\...\dsh-client-ui-approval\lib\client.js`（486 行）、`dsh-client-ui-session\lib\client.js`（1157 行）
- 列表缓存：`asar-client-list.txt`、`asar-dts.txt`（`.d.ts` 命中 0 条）。
- 参考实现路径（本机已装，可继续精读）：
  - `...\node_modules\dshmarket\src\client\index.ts`、`sidebar-entry.ts`、`src\http.ts`、`package.json`、`cordis.patch.yml`
  - `...\node_modules\dsh-better-sidebar\src\bundle-route.ts`、`src\index.ts:1411,1542-1879`、`src\context-types.ts`、`src\client\subagent-chat.ts`、`src\client\native\*`、`src\client\conversation-draft.ts`
