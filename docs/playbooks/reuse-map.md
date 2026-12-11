# 复用地图：仓库里已经有的能力（先查这里，再决定自己写）

> 规则：任何新代码在动手前，先在本表里查一遍同类能力。有可复用的，就在 brief 的「复用清单」里写明用哪个、为什么不能复用；没有，说明为什么真的没有。

## 后端（`D:\backend`）

| 能力 | 现成实现 | 典型误用 |
|---|---|---|
| 媒体类型判定 | `internal/controller/user_message.go:73 isJSONMediaType`；`internal/controller/user_sub_controls_decode.go:25`（`ParseMediaType` + `r.GetBody()` + `encoding/json` 自解码） | 各入口各写一套字符串子串判断，导致口径分叉（今天被打回的那条） |
| 严格 JSON body 解析 | `newStrictJSONObject` / `decodeMessageDeleteIDs` / `decodeSubAccountControlJSON` 这一族 | 重新发明 body 解析与错误码 |
| 批量 ID 校验与去重 | `normalizeMessageBatchIDs`（message.go） | 每个入口再写一遍循环校验（AICR 建议 shrink 的那条） |
| 错误信封与错误码 | `internal/service/error` 的 `fofaerr.Error.New(...)`，以及 controller 的状态映射 | 直接 `g.Error`/裸 `errors.New`，导致 400/500 混乱 |
| 消息缓存键与清理 | `goFrameSelectCacheKey`（message.go:30）+ 各业务 cache helper | 直接删裸键删不掉（#3254 踩过） |
| 中间件式的入口守卫 | `internal/service/middleware_message_delete.go` 模式：绑定前收口 + 替换 body 供日志阶段解析 | 把校验写在 controller 里，框架先绑定导致 500 |
| 真实库测试框架 | `internal/service/testdata/db/*.yml` + `requireXxxDB(t)` 的 skip 约定 | 自己起一套 fixture，绕开 skip 约定导致 CI/本地行为不一致 |
| ES/Doris 归并语义 | `searchHostCertFallbackClassify` / `searchHostCertReadError` / `firstErr` 归并族 | 新写一条错误归并分支，把配置错误与读源不可用混在一起 |
| 路由开关读取 | `esHistoryRouteEnabled(ctx)`（`search_es_history_routing.go`） | 新路径直接绕过开关（今天被打回的那条） |

## 前端（`D:\fofa-frontend-v5`）

| 能力 | 现成实现 | 典型误用 |
|---|---|---|
| 共享请求层与过期请求处理 | `app/utils/request.ts` 的 `sessionGuard`（`isCurrent` + token 回退 cookie） | 页面独立请求不接 guard，旧请求 500 弹全局错（今天被打回） |
| 消息/未读状态 | `app/store/message.ts`（`fetchUnread`、`invalidateUnread`、`refreshAfterDelete`、有界重试） | 页面里另写一套轮询与失效逻辑 |
| 列表分页与空态 | Element Plus 分页 + 页面 `changeTableLists` 既有约定 | 改动时序时忽略分页校正事件（今天被打回） |
| 详情取数 | `app/api/index.ts` 既有 `getNotifications` 等 | 直接拼后端分页参数、自己算页码 |

## 怎么用这张表

1. 写 brief 时把相关行贴进「复用清单」段，要求 worker 逐条回答“用/不用 + 理由”。
2. 提交前对照：新增的 helper 是否与表中某项重复；重复就合并，不允许两套并存。
3. 每次发现新的可复用能力，补一行进表；每次发现两套并存，补一行进 `error-corpus.md` 的「重复造轮子」章节。

## 历史复用缺失回填（来自 1255 条 AICR 历史阻塞）

> 口径：本表只回填「有明确现成实现（函数/常量名）+ 有文件行号」的条目；`位置` 给的是**现成实现**所在处，行号按 2026-12-10 的仓库快照核对，不是当年被评审的行号。缺现成实现或落点未定的列在文末「待确认」。

| 场景（被另写的东西） | 现成实现（函数/常量名） | 位置（文件:行） | 出处 MR |
|---|---|---|---|
| 搜索/输出字段名（含 version）的 canonical 定义 | `consts.ApiSearchFieldsMapping`（由 `ApiSearchFields` 注册表在 `init` 建索引）；取 `["version"].Name`，不要另定 `apiFieldVersion` 这类字面量 | `internal/consts/field_mapping.go:1409`、`internal/consts/field_mapping_init.go:9` | backend !1152 |
| 分页 sk（翻页缓存键）生成 | `searchNextES` 内的 `sk := getMD5(in.Query + in.QueryBase64 + "\|" + fieldsStr)` | `internal/service/search.go:6690`（同文件 `:6606` 是另一套两参格式，勿混用） | backend !606 |
| 支付类型是否国际支付（美元/美分）判定 | `model.IsInternationalPayType` | `internal/model/order.go:19` | backend !835 |
| 子账号绑定资格判定（父子关系/角色/上限/占用） | `canBindSubAccount`；改级写入走 `Roles.SetSubAccountRole` | `internal/service/user.go:3535`、`internal/service/roles_info.go:352` | backend !1217 |
| 限流检查里的角色读取（读一次、复用给限流键与限额判定） | `User.GetRoleInfo` 取一次，再把同一 `role` 传给 `RoleInfo.GetAccessLimit`；限流键用 `buildRateLimitKeys` | `internal/service/middleware.go:651`、`internal/service/middleware.go:660`、`internal/model/roles_info.go:563` | backend !935 |
| 证书回查的资产在线过滤 | `AssetFilterOpt.Online = true`（列表入口设置，证书回查继承，不硬编码 `Online=false`） | `internal/service/search.go:540` | backend !1247 |

## 待确认（未回填）

| # | 条目 | 缺口 |
|---:|---|---|
| 1 | 账号类型（邮箱/手机号）判定收敛（backend !1115） | 报告写的 `service.FofaSoValidEmail` / `service.FofaSoValidMobile` 在当前仓库 grep 无命中；现存判定在 `internal/controller/fofa_so_auth.go:126`（`fofaSoParseAccountType`）与 `:18`（`fofaSoEmailRegex`），而评审要求把它收敛到 service。落点与导出名未定，暂不回填，避免指向已被要求删除的 regex |
| 2 | 付款账号套餐按请求/批次复用（backend !1150） | 属**新增**机制，仓库里没有现成实现可指；`internal/service/user_data_payment.go:101` 的 `userGetCurrentRoleInfoFunc` 是逐次读取入口，不是可复用缓存 |
| 3 | 攻击面记录保存/编辑合并（frontend !421） | 现有两个包装 `saveAssetsRecordApi`（`app/api/index.ts:195`）与 `editAssetsRecordApi`（`:200`）同指 `POST /m/tasks/asset_helper/save`；评审要求的合并函数 `saveOrUpdateAssetsRecordApi` 尚不存在，合并方案待确认 |
