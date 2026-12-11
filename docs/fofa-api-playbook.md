# FOFA 接口使用手册（Playbook）

> 目标：下次任何人（包括 AI）不用再猜 FOFA 该调哪个接口。
> 本文所有结论都标了证据等级：**【源码】**（本地仓库 `D:\backend\backend`，只读，给 `文件:行`）、**【实测】**（本次只读调用返回，给 `state/audit-20261129/api-ref/raw/` 下的原始响应文件名）、**【推断】**（有支撑但无直证）、**未验证**（没测过，别当结论用）。

**一句话结论：要「证书正文」有三条路 ——**
1. 单条、点开看：`GET /v1/search/hosts/cert?id=<资产id>`（Web JWT，id 必须来自 `/v1/search` 列表返回的 `data.assets[].id`）；
2. 单条/批量、走 API key：`GET /api/v1/search/all?fields=host,cert&q=...`（本次实测拿到完整证书文本）；
3. 批量落盘：`POST /api/v1/search/download`，`fields` 里带 `cert`（白名单含 `cert`）。
**不要**指望 `/v1/search` 列表给 `cert`：它永远不带该字段（实测 + 源码双重确认，见 §6 第 5 条）。

**目录：** §1 两套入口 · §2 检索类 · §3 明细类（证书/正文/历史，重灾区）· §4 导出类 · §5 辅助类 · §6 坑与限制（20 条）· §7 决策表 · §8 curl/PowerShell 示例 · §9 证据索引 · §10 未验证清单 · §11 凭据自查

---

## 0. 怎么读、在哪测的

| 项 | 值 |
| --- | --- |
| 文档日期 | 2026-11-29 |
| 实测环境 | 生产 `https://api.fofa.info`、Beta `https://apibeta2.fofa.info` |
| 账号背景 | `category=user`、`isvip=true`、`vip_level=12`、`expiration=2026-12-23`（实测 [01_api_infomy_key.json](../state/audit-20261129/api-ref/raw/01_api_infomy_key.json)） |
| 凭据来源 | 运行时读 `~/.dsh/fofa-keys.txt`（API key 1 个、Web JWT 2 个），不落盘、不打印 |
| 调用预算执行情况 | 共 **39** 次调用（37 次只读 GET + 2 次创建导出任务 POST，`limit=1`），间隔 ≥3.5s，**未触发 429** |
| 机读清单 | `state/audit-20261129/api-ref/endpoints.json`（29 个接口条目） |
| 原始响应 | `state/audit-20261129/api-ref/raw/`（敏感字段已打码） |
| 源码快照 | `state/audit-20261129/api-ref/source/`（34 个被引用源码文件的只读副本 + `MANIFEST.json`）；后端仓库在本手册编写期间有未提交改动，**本文行号以该快照为准** |
| 重要前提 | 【源码】引用的是**本地工作区**（含未提交改动），不保证等于线上部署版本；线上行为以【实测】为准，两者冲突时以实测为准。详见 §10 第 14 条 |

同一台机器同时挂两套路由：`/v1` 是 Web（JWT），`/api/v1` 是开放 API（key）——【源码】`internal/cmd/server_builder.go:508-518`。

---

## 1. 两套入口：`/api/v1/*` 与 `/v1/*`

### 1.1 速查

| 对比项 | `/api/v1/*`（开放 API） | `/v1/*`（Web） |
| --- | --- | --- |
| 鉴权 | `key=`（或 `email`+`key`），可只传 key | `Authorization: <JWT>`（裸 token） |
| 凭据放哪 | query 或 body；**不放 Authorization 头** | **只认 Authorization 头**（`JwtCheck` 不读 cookie） |
| 响应信封 | `{"error":bool,"size":...,"results":...}` | `{"code":0,"message":"","data":{...}}` |
| 错误形态 | `{"error":true,"errmsg":"[-700] 账号无效"}` | `{"code":51,"message":"[51] size字段值 1 字段大小应当为2到100","data":""}`（原文用反引号包住值） |
| 业务错误 HTTP 码 | 通常 **200**（解析 body） | 通常 **200**（解析 body） |
| 支持 `fields` | **是**（`/api/v1/search/all`、`stats`、`download`） | 列表 `/v1/search` **否**；`/v1/search/stats` 有 `fields`（聚合字段） |
| 中间件 | `ApiAuth` + `WrapAccessLimit("api")` + `RateLimit` | `JwtCheck`（+ 业务内 `LoginAuth` 等） |
| 谁在用 | 脚本、cli、第三方 | 浏览器前端 |

【源码】API 路由中间件：`internal/cmd/cmd.go:250-264`；Web 路由中间件：`internal/cmd/cmd.go:367-378`；下载路由：`internal/cmd/cmd.go:593-605`。

### 1.2 `/api/v1/*`：API key

- 取凭据顺序：query 的 `email`/`username`/`key`/`apikey` → JSON/form body（【源码】`internal/service/middleware_api_auth.go:63-85`、`:44-61`）。
- key 为空或无效：`ApiAuth` 直接回写 `AccountInvalid`（【源码】`internal/service/middleware_api_auth.go:144-165`；错误码 -700 定义在 `internal/service/error/code.go:98`）。
- **【实测】**：把 Web JWT 当 API 凭据打 `/api/v1/search/all` → `{"error":true,"errmsg":"[-700] 账号无效"}`（[05_webjwt_on_api_searchall.json](../state/audit-20261129/api-ref/raw/05_webjwt_on_api_searchall.json)）。
- 只传 `key` 就够（本次全部 API 实测都只传 key），`email` 不是必需。
- 常见错误码：

| 码 | 含义 | 证据 |
| --- | --- | --- |
| -700 | 账号无效（没 key / key 不对 / 用 JWT 打 API） | 源码 code.go:98；实测 raw/05 |
| 820001 | 没有该字段/关键字的查询权限（如 `fields=id`） | 源码 `internal/service/search.go:4248-4262`；实测 [03b](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json) |
| -403 | 访问权限不足（如 puredns 没权限） | 实测 [16_api_puredns.json](../state/audit-20261129/api-ref/raw/16_api_puredns.json) |
| 45012 + HTTP 429 | 请求频率超限，带 `Retry-After` | 源码 `internal/service/error/code.go:157`、`internal/service/middleware.go:627-639` |
| -509 | 限额/每日次数用尽（不可 F 点突破时） | 源码 `internal/service/middleware.go:764-767`、code.go:70 |
| 820014 | body/icon 字段超过 `size` 允许的最大条数 | 源码 `internal/service/search.go:4267-4276`、code.go:224 |

### 1.3 `/v1/*`：Web JWT

- JWT 放 `Authorization` 头，**裸 token**（不加 `Bearer`），服务端 `JwtAuth` 直接解析该串（【源码】`internal/service/middleware.go:443-445`、`internal/service/middleware/jwt.go:183-200`）。
- Cookie `fofa_token` 不是 `/v1/*` 的鉴权来源；它只被 `/download/*` 的 `DownloadCookie` 中间件读取并转成 Authorization（【源码】`internal/service/middleware.go:376-395`）。下载链路还要求 `user` cookie。
- 响应信封 `code/message/data`；`code=0` 为成功。
- 常见错误码：

| 码 | 含义 | 证据 |
| --- | --- | --- |
| 51 | GoFrame 参数校验失败（本例 `size` 越界） | 实测 [04](../state/audit-20261129/api-ref/raw/04_web_search_size1.json) |
| 824004 | 历史分析权限不足（商业版会员及以上） | 实测 [15](../state/audit-20261129/api-ref/raw/15_web_histories.json)；源码 code.go:255 |
| -701 | 未登录 | 源码 code.go:99、`internal/service/middleware.go:503-517` |
| 820050 | 数据被内容过滤，不予展示 | 源码 `internal/service/search_host_body.go:76-87`、code.go:265 |
| 820001 | 关键字/时间范围无权限 | 源码 `internal/service/perm.go:124-151`、code.go:210 |

> 注意：`code` 是**业务码**，HTTP 状态经常是 200。脚本里必须先判 `error`/`code`，再判 HTTP 状态。

### 1.4 交叉使用会怎样

- **【实测】**：Web JWT → `/api/v1/search/all` ⇒ `[-700] 账号无效`（raw/05）。
- **未验证**：API key → `/v1/search`。按源码它会被 `JwtCheck` 判为非法 JWT（`AuthTokenInvalid`，业务码 -23），本次没测。

---

## 2. 检索类

### 2.1 `qbase64` 怎么编

- `qbase64 = base64( UTF-8(查询语句) )`，然后把结果做 URL 编码（`+` `/` `=` 必须转义）。
- 【源码】查询语句解码入口：`internal/service/time_based_engine_router.go:209-212`；`q` 非空时优先用 `q`，`qbase64` 只在 `q` 为空时生效。
- 各语言生成：

```bash
# bash
QB=$(printf '%s' 'app="nginx"' | base64 -w0)
curl -G 'https://api.fofa.info/api/v1/search/all' --data-urlencode "qbase64=$QB" --data-urlencode 'key=<TOKEN>'
```

```powershell
$QB = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('app="nginx"'))
$QB   # 直接拼到 URL 时再做 [uri]::EscapeDataString($QB)
```

> 反向：结果里的 `r_code`、`query`、`qbase64` 字段拿到的是 base64，解码即查询片段（实测 [13](../state/audit-20261129/api-ref/raw/13_web_tip.json)、[14](../state/audit-20261129/api-ref/raw/14_web_rules.json)）。

### 2.2 `/api/v1/search/all`（API 主检索）

参数（【源码】`apiv1/api/search.go:14-17`、`:43-69`；官方文档 `docs/api/user_api.md:5-18`）：

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `qbase64` / `q` | string | — | 查询语句；两者都给时 `q` 优先 |
| `fields` | csv | `host,ip,port` | 返回列；受角色字段权限约束，允许字段见 `docs/api/user_api.md:20-117`（含 `cert`、`body`） |
| `size` | int | 100 | **1..10000**，本页条数 |
| `page` | int | 1 | 页码 |
| `full` | bool | false | false=近一年，true=请求全量（语义见 §2.4） |
| `fraud` | bool | false | 是否含垃圾数据 |
| `r_type` | string | 空 | 空/array=二维数组；json=对象数组 |
| `similar` | int | — | 相似度 |
| `skip_count` | bool | false | 跳过 count 计数加速 |

- **【实测】**：`size=2&fields=host,ip,port` 返回 `results` 为二维数组、`size=657343654`（**该 `size` 是总命中数，不是本页条数**）——[02](../state/audit-20261129/api-ref/raw/02_api_searchall_size2.json)。
- **【实测】**：`size=1` 合法，返回 1 条——[03](../state/audit-20261129/api-ref/raw/03_api_searchall_size1.json)。（`size=1` 被拒的是 Web 入口，不是这里。）
- **【实测】**：`fields=host,id` ⇒ `[820001] 没有权限搜索id字段`——[03b](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json)。**`id` 是 API 的禁用字段**，要从 Web 列表取 id。
- **【实测】**：`fields=host,cert,cert_sn` 正常返回，证书开头是 `Version: v3 / Serial Number: ...`——[07b](../state/audit-20261129/api-ref/raw/07b_api_searchall_cert_stace.json)。
- **注意**：`filter_type` **不是**本接口声明的参数（请求结构体没有该字段），API 侧时间窗只认 `full` 或查询语句里的 `after=`/`before=`——【源码】`apiv1/api/search.go:43-55`、`internal/controller/api.go:151-170`。传了会不会报错：**未验证**（本次实测传 `filter_type=all` 未报错，raw/31）。

### 2.3 `/v1/search`（Web 列表）

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `qbase64` / `q` | string | — | 查询语句 |
| `size` | int | 10 | **2..100**，越界回 `code 51` |
| `page` | int | 1 | 页码 |
| `full` | bool | false | 是否全量 |
| `filter_type` | string | 空 | `all/last_year/last_month/half_year/last_week/custom` |
| `filter_start_time`/`filter_end_time` | string | — | 仅 `custom` 生效，`YYYY-MM-DD` |
| `fraud` / `similar` | bool/int | — | — |

- 返回：`data.assets[]`、`data.page{num,size,total}`，另有 `data.actual_filter_type` / `data.locked_filter_type`（访客回退/时间语法锁定时出现）。
- **不支持 `fields`**：请求结构体里没有该字段（【源码】`apiv1/search.go:7-18`）。
- **【实测】**：`size=1` ⇒ `{"code":51,"message":"[51] size字段值 1 字段大小应当为2到100"}`（原文用反引号包住值）——[04](../state/audit-20261129/api-ref/raw/04_web_search_size1.json)。
- **【实测】**：`size=2&full=true&filter_type=all` 返回 2 个资产，`data.page.total=3279105691`——[06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)。
- 归口：`Source="page"` 并标记 `WithESHistorySearchRoute`（【源码】`internal/controller/search.go:34-91`）。

### 2.4 `full` / `filter_type` 与「是否查历史索引」

源码事实链：

1. 历史索引只由 `full=true` 或 `filter_type=all` 触发（【源码】`internal/service/fofa_es_proc_filter_time.go:19-21`）。
2. 最近时间窗（`last_year/last_month/half_year/last_week`）只查 **4 个 live 索引**；`full/all` 才走 **live+history 6 个索引**（【源码】`internal/service/search_es_history_routing.go:230-260`）。
3. Web 默认补 `last_year`（访客/非 API 来源），`full=true` 时补 `all`（【源码】`internal/service/search_filter_default.go:52-65`、`:102-132`）。
4. API 侧未显式选时间范围时：`full ? all : last_year`（【源码】`internal/service/search_filter_default.go:63-65`，调用点 `internal/service/search.go:4760-4761`）。
5. 明细接口（cert/content）**跳过** web 默认近一年注入（【源码】`internal/service/search_filter_default.go:69-82`，调用点 `internal/service/search_host_cert.go:51`、`search_host_body.go:71`）；工作区源码里 live 未命中正文时还会再强制做一次 **live+history** 补取（见 §3.1/§3.2；线上是否已部署该分支**未验证**）。
6. `filter_type=custom` 时由 `filter_start_time`/`filter_end_time` 追加 `after`/`before` 条件（【源码】`internal/service/fofa_es_proc_filter_time.go:48-68`、`internal/service/doris_preprocess_helpers.go:95-140`）。

**实测对比（同一语句 `app="nginx"`，同一天同一分钟量级）：**

| 调用 | 参数 | 返回的总数 |
| --- | --- | --- |
| API | 无 full（默认近一年） | 657,343,654（[02](../state/audit-20261129/api-ref/raw/02_api_searchall_size2.json)） |
| API | `full=true` | 657,350,896（[30](../state/audit-20261129/api-ref/raw/30_api_searchall_full_true.json)） |
| API | `filter_type=all`（无 full） | 657,351,147（[31](../state/audit-20261129/api-ref/raw/31_api_searchall_filtertype_all.json)） |
| Web | `full=true&filter_type=all` | **3,279,105,691**（[06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)） |

**结论（带标号）：**
- 【实测】Web 入口带 `full=true&filter_type=all` 的总数与 API 相差约 5 倍（3.27B vs 0.657B），说明**两者命中的索引集合不同**。
- 【实测】API 侧 `full=true` 相对默认只多约 7 千条（657,343,654 → 657,350,896），在索引每分钟更新的波动范围内**无法证明 API 的 full 真的扩到了历史索引**。
- 【推断】该部署的 API 路径未按源码预期切换到 live+history（受服务端开关 `search.es_history_route_enabled` 或引擎路由影响；具体原因未验证）。
- **实践建议**：要「全量/历史」视图优先用 **Web 入口** `full=true&filter_type=all`；API 想补历史，用查询语句里的 `after="YYYY-MM-DD"`（这个条件会参与时间路由，源码 `internal/service/fofa_es_proc_filter_time.go:23-35`）。

### 2.5 分页、深翻页与去重

- `page`×`size` 是常规翻页；深翻页/大结果集用 `/api/v1/search/next`（`next` 游标，【源码】`apiv1/api/search.go:137-163`）。页数上限与深翻页截断：**未验证**。
- 去重行为（分引擎）：
  - ES：用户检索跨 live/history 按资产 id 去重；内部按 id/host 补证书或补正文时会强制 **live+history** 并关闭跨索引去重（`DedupeDisabled`），避免空 live 快照遮挡历史正文——【源码】`internal/service/search_es_history_routing.go:85-107`、`internal/service/fofa_es_proc.go:670-692`。
  - Doris host 查询：按 `port` 去重、保留第一条——【源码】`internal/service/doris_postprocess.go:43-74`。
  - puredns：按 `Rrname`（域名）去重——【源码】`internal/service/search.go:5320-5324`。
  - 「同一 ip:port 不同协议是否合并」由 `collapse` 控制，具体键**未验证**（【源码】`internal/service/fofa_es_proc.go:744-749`）。

### 2.6 统计与额度

- `GET /api/v1/search/stats`：`fields` 为聚合字段（csv），`size` 默认 5，另有 `uniq_count`、`detail`、`fast`、`sort`。**【实测】**：`fields=port` 返回 `distinct.ip=49143728` 与 `aggs.port[{name,count}]`——[12](../state/audit-20261129/api-ref/raw/12_api_stats.json)。
  - 文档写 `size` 最小 5（`docs/api/user_api.md:223`），结构体写 `between:1,10000`（`apiv1/api/search.go:95`）——**两者冲突，未验证**到底几；稳妥用 ≥5。
- `GET /v1/search/stats`：Web 版，返回 `data.ranks/countries/domains/distinct`（【源码】`apiv1/search.go:90-114`），本次未实测。
- `GET /api/v1/info/my`：额度/会员唯一入口，返回 `fofa_point`、`remain_free_point`、`remain_api_query`、`remain_api_data`、`vip_level`、`expiration`（【源码】`apiv1/api/info.go:7-30`；**【实测】** [01](../state/audit-20261129/api-ref/raw/01_api_infomy_key.json)）。

---

## 3. 明细类（本单踩坑重灾区）

### 3.0 先纠一个路径

`/v1/search/hosts/{host}` **不存在**：实测 HTTP 404、body 为 `Not Found`（[90](../state/audit-20261129/api-ref/raw/90_web_search_hosts_host_404.json)）。明细类真实存在的是：

| 想拿 | 正确路径 | 入参 |
| --- | --- | --- |
| 证书正文 | `/v1/search/hosts/cert` | `id`（资产 id） |
| 网页正文 | `/v1/search/hosts/content` | `host` |
| 单 host 端口/产品详情 | `/v1/host/{host}` | path host + `single=true&detail=true` |
| 主机端口列表 | `/v1/hosts/{host}` | path host |

`/v1/host/{host}` 实测 200，返回 `data.ports[]`（含 product/protocol/update_time）——[91b](../state/audit-20261129/api-ref/raw/91b_web_host_plain.json)、[91c](../state/audit-20261129/api-ref/raw/91c_web_host_encoded.json)。

### 3.1 `GET /v1/search/hosts/cert` —— 证书正文

| 项 | 内容 | 证据 |
| --- | --- | --- |
| 入参 | `id`（必填，资产 id，形如 `https://www.stace.co.uk` 或 `157.185.177.109:88`） | 源码 `apiv1/search.go:161-170` |
| id 从哪来 | `/v1/search` 的 `data.assets[].id`（API 的 `fields=id` 是 820001） | 实测 [06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)、[03b](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json) |
| 内部查询 | `id=="<id>"`，`Size=1`，`Fraud=true`，跳过 web 默认近一年过滤 | 源码 `internal/service/search_host_cert.go:32-51` |
| 索引顺序 | ES live（Size=1）→ ES **live+history**（需「全部时间」权限；关闭去重、候选 `Size=20`，挑第一条带 cert 的快照）→ Doris recent | 源码 `search_host_cert.go:123-137`、`:192-228`、`:265-287` |
| 返回 | `{"code":0,"message":"","data":{"cert":"<证书原文>"}}` | 实测 [10](../state/audit-20261129/api-ref/raw/10_web_hosts_cert_live.json)（2664 字符，`Version: v3 …`） |
| 取不到时 | `{"code":0,"message":"","data":{"cert":""}}`，HTTP **200**，**不是错误** | 实测 [08](../state/audit-20261129/api-ref/raw/08_web_hosts_cert_bogus.json)；源码 `search_host_cert.go:58-60` |
| 部署差异 | 上表「live+history」分支来自工作区未提交改动；本次实测只覆盖 live 命中（[10](../state/audit-20261129/api-ref/raw/10_web_hosts_cert_live.json)），历史分支未实测 | 源码 + 实测边界 |

**返回空代表什么（重要）：** 只代表「按这个 id，在 live、live+history（有权限时）、Doris recent 三处都没取到证书正文」。它**不等于**「该资产没有证书」，也**不等于**「接口坏了」。常见原因（逐项排除，不是结论）：该 id 只存在历史索引而调用方没有全部时间权限（guest/register 受限，源码 `search_host_cert.go:87-92`）、该资产本身无证书、或 cert 未采集。注意：若 ES live 读取成功但历史补取失败、且最终仍无证书，接口会向上返回该错误而不是空（源码 `search_host_cert.go:184-188`）。判断方法见 §3.4。

### 3.2 `GET /v1/search/hosts/content` —— 网页正文

| 项 | 内容 | 证据 |
| --- | --- | --- |
| 入参 | `host`（完整 URL 或 host:port） | 源码 `apiv1/search.go:151-159` |
| 内部查询 | `type="subdomain" && host=="<host>"`，`Size=1`，跳过 web 默认近一年 | 源码 `internal/service/search_host_body.go:51-71` |
| 引擎 | ES live → ES live+history（有权限时）→ Doris recent | 源码 `search_host_body.go:134-166`、`:184-221`、`:223-252` |
| 返回 | `{"code":0,...,"data":{"html":"...","js_files":[...]}}`，**【实测】** 577 字符 HTML | [11](../state/audit-20261129/api-ref/raw/11_web_hosts_content.json) |
| 正文为空 | `code=0` + `html=""`（200，不是错误） | 源码 `search_host_body.go:96-98` |
| 内容过滤 | 命中过滤返回 820050 | 源码 `search_host_body.go:76-87` |

**索引范围：** ES live → ES live+history（仅当调用方有「全部时间」权限；关闭去重、候选 `Size=5`，挑第一条带 body 的快照）→ Doris recent（【源码】`search_host_body.go:134-166`、`:184-221`、`:223-252`）。若历史补取失败且最终仍无正文，会返回该错误而不是空（`search_host_body.go:247-250`）。该 live+history 分支属于工作区未提交改动，线上是否已部署**未验证**。

### 3.3 历史类

| 接口 | 入参 | 返回 | 索引范围 | 证据 |
| --- | --- | --- | --- | --- |
| `GET /v1/search/histories` | `type`（必填 subdomain/service/all）+ `host`/`ip`/`id`/`_row_id`（port 在缺 id 时必填）+ `time_range`（30d/6m/1y/all，默认 30d） | `data.list/total/first_seen/last_updated/mapping` | 历史表（不是 live 索引） | 源码 `apiv1/search_histories.go:18-37` |
| `GET /v1/search/histories/{_row_id}` | path `_row_id` **必填** + query `id` **必填**（两个都要） | `data.header/banner/body/cert.cert_content/cname` | 历史快照（按 `_row_id` 定位） | 源码 `apiv1/search_histories.go:110-140` |

- **【实测】**：`GET /v1/search/histories?type=subdomain&host=https://example.com` ⇒ `{"code":824004,"message":"[824004] 权限不足，商业版会员及以上使用"}`——[15](../state/audit-20261129/api-ref/raw/15_web_histories.json)。历史分析是**商业版及以上**能力。
- `histories/{_row_id}` 是少数直接给 `cert.cert_content`（证书原文）的接口，但同样受上述权限限制；本次未实测。

### 3.4 判读「返回空」的决策树

```
空结果
├─ code!=0 或 error=true ──► 先看码：-700(key/JWT 混用) / 820001(字段/关键字权限) / 824004(历史商业版权限) / 51(参数越界) / 820050(内容过滤)
├─ /v1/search/hosts/cert 返回 cert="" ──► 换来源：① 确认 id 来自当前 /v1/search 列表（不要用 ip/host 拼 id）
│                                          ② 用 /api/v1/search/all?fields=host,cert&q=id=="<id>" 交叉验证
│                                          ③ 批量用 download（fields 含 cert）
├─ /v1/search/hosts/content 返回 html="" ──► 该 host 无 subdomain 正文记录；换 host 形态（加/不加 scheme、带端口）重试
└─ /v1/search 总数为 0 ──► 时间窗问题：换 full=true&filter_type=all（Web）或加 after/before
```

---

## 4. 导出类

### 4.1 `POST /api/v1/search/download`（API 导出）

- 入参（JSON body，【源码】`apiv1/api/download.go:5-19`）：`fields[]`、`format`（**必填** `csv|json`）、`limit`（**必填**，`-1` 为全部）、`qbase64`/`query`、`full`、`filter_type`、`filter_start_time`、`filter_end_time`、`file_name`、`is_fraud`、`similar`。
- 返回：`{"id": <任务id>}`（**对象**，不是裸数字）。**【实测】** [18b](../state/audit-20261129/api-ref/raw/18b_api_download_create_beta.json)。
- 查进度：`GET /api/v1/download/status?id=<任务id>&key=<TOKEN>` ⇒ `progress/target_num/rule_info/result_file/state`。**【实测】**：`state="已导出"`、`target_num=1`、`result_file=https://apibeta2.fofa.info/download/...csv.gz`——[19b](../state/audit-20261129/api-ref/raw/19b_api_download_status_1.json)。
- `state` 取值：未执行/Waiting、正在导出/Running、已导出/Success、下载失败/Failed、已过期/Expired（【源码】`apiv1/api/download.go:35`、`internal/service/download_records.go:62-97`）。

**字段白名单（cert/body 是否包含）：**

| 问题 | 答案 | 证据 |
| --- | --- | --- |
| `cert` 能导出吗 | **能**。下载字段表 `DownloadFields = ApiSearchFields`，其中含 `cert` | 源码 `internal/consts/field_mapping.go:1053`、`:1270-1275` |
| `body` 能导出吗 | **能**（同表含 `body`），另受大字段上限约束 | 源码 `field_mapping.go:1180-1185`；`internal/service/download.go:628-630` |
| 没权限的字段会报错吗 | **不会**，被**静默丢弃**（只保留 `APIAllowedFields` 命中的） | 源码 `internal/service/download.go:623-641` |
| 默认导出列 | `model.DownloadLimitedFields`（另一套默认字段） | 源码 `download.go:586-600` |
| 导出文件怎么取 | `result_file` 是 `/download/...` 的绝对 URL，**需要浏览器会话 cookie（`user` + `fofa_token`）**；只用 JWT 头取会 404 | 源码 `internal/service/middleware.go:376-395`；实测 [20b](../state/audit-20261129/api-ref/raw/20b_download_file_fetch.json)、[20c](../state/audit-20261129/api-ref/raw/20c_download_file_retry.json) |

**能不能当「读证书正文」的旁路？** 能，而且是最适合**批量**的一条：`fields:["host","cert"]` + `limit:-1`，任务完成后在文件里取（【源码】白名单 + 实测创建/完成）。但**单条读取**用 `/v1/search/hosts/cert` 更省事。注意两点：① 字段没权限会被静默丢弃，导出文件里会直接少一列；② 文件下载本身要浏览器 cookie。

**实测残留问题：** 导出文件的**内容**没取到（缺 `user` cookie，`result_file` 404），所以「CSV 里 cert 列的实际值」这一条标 **未验证**；但「接口接受 `cert` 字段并生成任务、账号具备 cert 权限」是实测过的（[18b](../state/audit-20261129/api-ref/raw/18b_api_download_create_beta.json)、[07b](../state/audit-20261129/api-ref/raw/07b_api_searchall_cert_stace.json)）。

> 另：生产环境 `POST /api/v1/search/download` 本次**一次返回 HTTP 502、空 body**（[18](../state/audit-20261129/api-ref/raw/18_api_download_create.json)），换 beta 成功。是否偶发：**未验证**，建议重试 + 落到 beta 排查。

### 4.2 Web 导出

- `POST /v1/search/download`（JWT）：参数同 API 版但 `limit` 最小 1（不能 -1），返回 `code` + 任务 id（【源码】`apiv1/download.go:5-21`、`internal/controller/download.go:24-41`）。字段权限与 API 下载共用。
- `POST /v1/search/puredns/download`（JWT）：puredns 导出，**列固定** `host,ip,lastupdatetime`，**不含 cert/body**（【源码】`apiv1/download.go:63-72`、`internal/service/download.go:882-926`）。

---

## 5. 辅助类（一句话）

| 接口 | 用途 | 证据 |
| --- | --- | --- |
| `GET /v1/search/tip?q=` | 关键字→指纹/规则补全（返回 name/company/r_code） | 源码 `apiv1/search.go:76-79`；实测 [13](../state/audit-20261129/api-ref/raw/13_web_tip.json) |
| `GET /v1/search/rules?keyword=` | 规则/产品名列表，`code` 为 base64 查询片段 | 源码 `apiv1/search.go:140-149`；实测 [14](../state/audit-20261129/api-ref/raw/14_web_rules.json) |
| `GET /api/v1/search/rules?product=` | 产品名的「新名称」映射（与上面不是一回事） | 源码 `apiv1/api/rule.go:7-18` |
| `GET /v1/search/icons/more` | 更多相似 icon 聚合 | 源码 `apiv1/search.go:193-206` |
| `GET /v1/search/similar?similar=75..99` | 相似资产（icon/相似度） | 源码 `apiv1/search.go:54-65` |
| `GET /v1/search/similar/dom?host=&similar=` | DOM 相似 | 源码 `apiv1/search.go:67-74` |
| `GET /v1/search/dom/{name}` | DOM 相似（路径版，已声明未使用） | 源码 `apiv1/search.go:184-188` |
| `GET /v1/search/stat/filter`（+`/confirm`） | 单字段嵌套聚合过滤与确认 | 源码 `apiv1/search.go:116-138` |
| `GET /v1/help/search/{keyword}` | 帮助中心搜索（无匹配返回 `data:[]`） | 源码 `apiv1/help.go:16-21`；实测 [17](../state/audit-20261129/api-ref/raw/17_web_help_search.json) |
| `GET /v1/search/puredns` / `/api/v1/search/puredns` | 子域名补充（puredns） | 源码 `apiv1/search.go:208-222`、`apiv1/api/search.go:120-125`；实测 [16](../state/audit-20261129/api-ref/raw/16_api_puredns.json) |
| `GET /api/v1/search/suggestion` | 热搜推荐 | 源码 `apiv1/api/search.go:110-113` |
| `GET /api/v1/search/uniq/{field}`（field=ip 或 domain） | 唯一字段值列表 | 源码 `apiv1/api/search.go:165-181` |
| `GET /api/v1/stream/search/all` | 流式检索（一行一条 JSON） | 源码 `apiv1/api/search.go:19-33` |
| `GET /api/v1/search/next` | search-after 深分页 | 源码 `apiv1/api/search.go:137-163` |

---

## 6. 坑与限制清单（每条都有证据）

1. **429 不是业务码，是真的 HTTP 429**：响应头带 `Retry-After`，body 是 `ErrFReqOutOfLimit`（45012）。【源码】`internal/service/middleware.go:627-639`。官方文档写企业版 1 秒 6 次（`docs/api/user_api.md:5`）。本次按 ≥3.5s 间隔调用 39 次，未触发。
2. **`size` 两套范围**：Web `/v1/search` 是 **2..100**（源码 `apiv1/common.go:13`；实测 `size=1` → code 51，[04](../state/audit-20261129/api-ref/raw/04_web_search_size1.json)）；API `/api/v1/search/all` 是 **1..10000**、默认 100（源码 `apiv1/api/search.go:16`；实测 `size=1` 成功，[03](../state/audit-20261129/api-ref/raw/03_api_searchall_size1.json)）。**照抄 Web 的经验去调 API，或反过来，都会翻车。**
3. **`fields=id` 无权限（820001）**：API 不能用 `id` 字段，必须从 Web 列表拿 id。【源码】`internal/service/search.go:4248-4262`；实测 [03b](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json)。
4. **Web JWT 打 API 路由会被拒**：`[-700] 账号无效`，因为 `ApiAuth` 只认 `key`。【源码】`internal/service/middleware_api_auth.go:144-165`；实测 [05](../state/audit-20261129/api-ref/raw/05_webjwt_on_api_searchall.json)。
5. **Web 列表不返回 `cert` 字段**：即使角色配了 cert 也会被排除（`isExcludedWebDefaultExtraField` 只排除 `cert`），且 `/v1/search` 根本没有 `fields` 参数。【源码】`internal/service/fields_mapping.go:15-17`（`kwCertField="cert"`，`internal/service/search_keyword_perm.go:31`）、`apiv1/search.go:7-18`；实测 [06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)（资产键含 `cert_sn`/`certs_*`，**不含 `cert`**）。
6. **空证书返回 200 不是错误**：`{"code":0,"data":{"cert":""}}`。【源码】`internal/service/search_host_cert.go:58-60`；实测 [08](../state/audit-20261129/api-ref/raw/08_web_hosts_cert_bogus.json)。
7. **默认近一年窗口**：Web 非 API 来源、未显式选时间 ⇒ `last_year`；`full=true` ⇒ `all`。【源码】`internal/service/search_filter_default.go:102-132`、`:52-65`。API 侧同样是 `full ? all : last_year`（`search_filter_default.go:63-65`）。想查历史：Web 用 `full=true&filter_type=all`，API 用 `full=true` 或查询语句里的 `after=`/`before=`。
8. **API 的 `full=true` 不一定扩窗**：实测总数只比默认多 7 千（657,343,654 → 657,350,896，[02](../state/audit-20261129/api-ref/raw/02_api_searchall_size2.json)、[30](../state/audit-20261129/api-ref/raw/30_api_searchall_full_true.json)），而同语句 Web `full=true&filter_type=all` 是 3.27B（[06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)）。原因**未验证**；别假设 API full 已覆盖历史。
9. **`filter_type` 不是 `/api/v1/search/all` 的参数**：请求结构体没声明；API 侧时间控制用 `full` 或查询语句 `after/before`。【源码】`apiv1/api/search.go:43-55`、`internal/controller/api.go:151-170`。传了是否报错**未验证**（实测传了没报错）。
10. **API 返回的 `size` 是总命中数**，不是本页条数（本页条数看 `results` 长度）。【源码】`apiv1/api/search.go:75`（`Total → json:"size"`）；实测 [02](../state/audit-20261129/api-ref/raw/02_api_searchall_size2.json)（`size=657343654`，results 2 条）。
11. **业务错误 HTTP 200**：`-700`/`820001`/`51`/`824004` 都是 200 + body 错误。实测 [05](../state/audit-20261129/api-ref/raw/05_webjwt_on_api_searchall.json)、[04](../state/audit-20261129/api-ref/raw/04_web_search_size1.json)、[03b](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json)、[15](../state/audit-20261129/api-ref/raw/15_web_histories.json)。脚本只判 HTTP 状态会漏错。
12. **导出字段「静默丢弃」**：请求了无权限字段不报错，文件里直接少列。【源码】`internal/service/download.go:623-641`。
13. **导出文件下载要浏览器 cookie**：`/download/*` 走 `DownloadCookie`，要求 `user` + `fofa_token` cookie；只带 JWT 头会 404。【源码】`internal/service/middleware.go:376-395`、`internal/cmd/cmd.go:593-605`；实测 [20b](../state/audit-20261129/api-ref/raw/20b_download_file_fetch.json)、[20c](../state/audit-20261129/api-ref/raw/20c_download_file_retry.json)。
14. **历史分析是商业版权限**：`/v1/search/histories` 返回 `824004`。【源码】`internal/service/error/code.go:255`；实测 [15](../state/audit-20261129/api-ref/raw/15_web_histories.json)。
15. **puredns 是单独权限**：本次 key 调 `/api/v1/search/puredns` 返回 `[-403] 访问权限不足`。实测 [16](../state/audit-20261129/api-ref/raw/16_api_puredns.json)。
16. **`/v1/search/hosts/{host}` 不存在**（实测 404，[90](../state/audit-20261129/api-ref/raw/90_web_search_hosts_host_404.json)）；单 host 详情用 `/v1/host/{host}`（实测 200，[91b](../state/audit-20261129/api-ref/raw/91b_web_host_plain.json)）。
17. **`q` 优先于 `qbase64`**：两者同时传时只看 `q`。【源码】`internal/service/time_based_engine_router.go:209-212`。
18. **cert 接口的 id 必须是资产 id**，形如 `https://host` 或 `ip:port`；内部按 `id=="<id>"` 精确查（【源码】`search_host_cert.go:32`）。【推断】拿 `host` 或裸 IP 当 id 会查不到（不是报错，是空 `cert`）——因为精确匹配 `id`，而 service 资产的 id 形如 `ip:port`。
19. **内容过滤会导致 820050**：正文命中过滤规则时不是空，而是错误码。【源码】`internal/service/search_host_body.go:76-87`、code.go:265。
20. **`body`/`icon` 字段有 `size` 限制**：超过 `ApiBodyMaxSize` 返回 820014。【源码】`internal/service/search.go:4267-4276`、code.go:224。

---

## 7. 决策表：「我想知道 X」→ 用哪个接口

| 我想知道 | 用哪个接口 | 关键参数 | 注意点 |
| --- | --- | --- | --- |
| 某语句命中的资产（分页列表、指定列） | `GET /api/v1/search/all` | `qbase64`/`q`、`fields`、`size`（1..10000）、`page` | 返回 `size` 是总数；`fields=id` 会 820001；`filter_type` 不是本接口参数（别传） |
| 资产列表 + 每条证书序号/有效期摘要 | 同上 | `fields=host,cert.sn,cert.not_after,cert.is_valid` 等 | 摘要字段在 API 字段表内；`cert`（正文）另算 |
| **某资产证书正文（单条）** | `GET /v1/search/hosts/cert?id=<id>` | `id` | id 来自 `/v1/search`；空 `cert` 不是错误；看 §3.1 |
| **证书正文（API key / 批量交叉验证）** | `GET /api/v1/search/all` | `fields=host,cert`、`q=id=="<id>"` | 实测可拿到完整证书文本 |
| **证书正文（批量落盘）** | `POST /api/v1/search/download` → `GET /api/v1/download/status` | `fields:["host","cert"]`、`format`、`limit` | 白名单含 cert；文件取回要 `user`+`fofa_token` cookie |
| 网页正文（单条） | `GET /v1/search/hosts/content?host=<host>` | `host` | 空 `html` 是 200；820050 是内容过滤 |
| 网页正文（批量） | `POST /api/v1/search/download` | `fields:["host","body"]` | body 在下载白名单里；内容未实测 |
| 某资产现在还在不在 live | `GET /v1/search`（默认 `last_year` 即 live-only） | `q=host="<host>"` 或 `q=ip="<ip>"` | 返回非空=在 live；查不到别急着判死，用 `full=true&filter_type=all` 看历史 |
| 某资产的全部历史快照 | `GET /v1/search/histories` | `type`、`host/ip/id/_row_id`、`time_range` | 商业版权限（824004） |
| 某快照的正文/证书原文 | `GET /v1/search/histories/{_row_id}?id=<id>` | path `_row_id` + query `id` | 两个参数都要；同受商业版权限 |
| 导出数据（CSV/JSON） | `POST /api/v1/search/download`（API）/ `POST /v1/search/download`（Web） | `fields`、`format`、`limit`、`qbase64` | 字段无权限静默丢弃；文件下载要 cookie |
| 导出子域名 | `POST /v1/search/puredns/download` | `limit`、`qbase64` | 列固定 host,ip,lastupdatetime |
| 查额度/会员到期 | `GET /api/v1/info/my` | `key` | `fofa_point`/`remain_api_query`/`remain_api_data`/`expiration` |
| 某 host 的端口与产品栈 | `GET /v1/host/{host}?single=true&detail=true` | path host、`single`、`detail`、`fields` | 不是 `/v1/search/hosts/{host}` |
| 主机端口列表 | `GET /v1/hosts/{host}` | path host | 与上一条不同接口 |
| 某关键字的指纹/规则候选 | `GET /v1/search/tip?q=` | `q` | 返回 `r_code` 是 base64 查询片段 |
| 产品名新映射 | `GET /api/v1/search/rules?product=` | `product` | 与 Web 的 `/v1/search/rules`（规则列表）不同 |
| 相似 icon 资产 | `GET /v1/search/icons/more` | `q/qbase64`、`name`、`filter_type` | — |
| 相似资产/IP 特征 | `GET /v1/search/similar`、`/v1/search/similar/dom` | `similar`（75..99） | — |
| 聚合统计（端口/国家/标题 …） | `GET /api/v1/search/stats` | `fields`、`size`（≥5）、`uniq_count` | `size` 语义是每字段返回条数 |
| 唯一 IP/域名清单 | `GET /api/v1/search/uniq/{field}`（field=ip 或 domain） | path field、`qbase64` | 只能 ip/domain |
| 大结果集滚动/流式 | `GET /api/v1/search/next`、`/api/v1/stream/search/all` | `next`、`size` | 本次未实测 |
| 帮助文档 | `GET /v1/help/search/{keyword}` | path keyword | 无匹配返回 `data:[]` |

---

## 8. 示例速查（curl + PowerShell）

约定（示例里全是占位符，**不要**填真实值）：

```bash
BASE_API='https://api.fofa.info'
BASE_WEB='https://apibeta2.fofa.info'
KEY='<TOKEN>'
JWT='<JWT>'
```

```powershell
$BASE_API = 'https://api.fofa.info'
$BASE_WEB = 'https://apibeta2.fofa.info'
$KEY = '<TOKEN>'
$JWT = '<JWT>'
$QB = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('app="nginx"'))
$H = @{ Authorization = $JWT }          # Web 入口
$QBID = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('id=="https://www.stace.co.uk"'))
```

> PowerShell 5.1 的 `Invoke-RestMethod` 会把 UTF-8 响应按 ANSI 解码，中文会花；需要中文时用 `HttpClient` 读字节再 `UTF8.GetString`（本次 raw 就是这样抓的）。

### 8.1 检索类

```bash
# API 搜索（key）
curl -sS -G "$BASE_API/api/v1/search/all" --data-urlencode "key=$KEY" --data-urlencode "qbase64=$QB" --data-urlencode 'fields=host,ip,port' --data-urlencode 'size=10'
# Web 搜索（JWT）
curl -sS -G "$BASE_WEB/v1/search" -H "Authorization: $JWT" --data-urlencode "qbase64=$QB" --data-urlencode 'size=10' --data-urlencode 'full=true' --data-urlencode 'filter_type=all'
```

```powershell
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/all?key=$KEY&qbase64=$([uri]::EscapeDataString($QB))&fields=host,ip,port&size=10"
Invoke-RestMethod -Uri "$BASE_WEB/v1/search?qbase64=$([uri]::EscapeDataString($QB))&size=10&full=true&filter_type=all" -Headers $H
```

### 8.2 统计 / 额度

```bash
curl -sS -G "$BASE_API/api/v1/search/stats" --data-urlencode "key=$KEY" --data-urlencode "qbase64=$QB" --data-urlencode 'fields=port' --data-urlencode 'size=5'
curl -sS -G "$BASE_API/api/v1/info/my" --data-urlencode "key=$KEY"
```

```powershell
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/stats?key=$KEY&qbase64=$([uri]::EscapeDataString($QB))&fields=port&size=5"
Invoke-RestMethod -Uri "$BASE_API/api/v1/info/my?key=$KEY"
```

### 8.3 明细类

```bash
# 证书正文（单条）
curl -sS -G "$BASE_WEB/v1/search/hosts/cert" -H "Authorization: $JWT" --data-urlencode 'id=https://www.stace.co.uk'
# 网页正文
curl -sS -G "$BASE_WEB/v1/search/hosts/content" -H "Authorization: $JWT" --data-urlencode 'host=https://example.com'
# API 读证书（交叉验证/批量）
curl -sS -G "$BASE_API/api/v1/search/all" --data-urlencode "key=$KEY" --data-urlencode 'qbase64=aWQ9PSJodHRwczovL3d3dy5zdGFjZS5jby51ayI=' --data-urlencode 'fields=host,cert' --data-urlencode 'size=1'
# 单 host 详情
curl -sS -G "$BASE_WEB/v1/host/www.stace.co.uk" -H "Authorization: $JWT" --data-urlencode 'single=true' --data-urlencode 'detail=true'
# 历史列表 / 快照
curl -sS -G "$BASE_WEB/v1/search/histories" -H "Authorization: $JWT" --data-urlencode 'type=subdomain' --data-urlencode 'host=https://example.com' --data-urlencode 'time_range=30d'
curl -sS -G "$BASE_WEB/v1/search/histories/<ROW_ID>" -H "Authorization: $JWT" --data-urlencode 'id=<ASSET_ID>'
```

```powershell
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/hosts/cert?id=$([uri]::EscapeDataString('https://www.stace.co.uk'))" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/hosts/content?host=$([uri]::EscapeDataString('https://example.com'))" -Headers $H
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/all?key=$KEY&qbase64=$([uri]::EscapeDataString($QBID))&fields=host,cert&size=1"
Invoke-RestMethod -Uri "$BASE_WEB/v1/host/www.stace.co.uk?single=true&detail=true" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/histories?type=subdomain&host=$([uri]::EscapeDataString('https://example.com'))&time_range=30d" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/histories/<ROW_ID>?id=$([uri]::EscapeDataString('<ASSET_ID>'))" -Headers $H
```

### 8.4 导出类

```bash
# 创建导出（API）
curl -sS -X POST "$BASE_API/api/v1/search/download?key=$KEY" -H 'Content-Type: application/json' \
  -d "{\"fields\":[\"host\",\"cert\"],\"format\":\"csv\",\"limit\":1,\"qbase64\":\"$QB\"}"
# 查进度/拿文件地址
curl -sS -G "$BASE_API/api/v1/download/status" --data-urlencode "key=$KEY" --data-urlencode 'id=<TASK_ID>'
# Web 导出创建
curl -sS -X POST "$BASE_WEB/v1/search/download" -H "Authorization: $JWT" -H 'Content-Type: application/json' \
  -d "{\"fields\":[\"host\",\"cert\"],\"format\":\"csv\",\"limit\":10,\"qbase64\":\"$QB\"}"
# puredns 导出
curl -sS -X POST "$BASE_WEB/v1/search/puredns/download" -H "Authorization: $JWT" -H 'Content-Type: application/json' \
  -d "{\"format\":\"csv\",\"limit\":10,\"qbase64\":\"$QB\"}"
```

```powershell
Invoke-RestMethod -Method Post -Uri "$BASE_API/api/v1/search/download?key=$KEY" -ContentType 'application/json' -Body (@{ fields=@('host','cert'); format='csv'; limit=1; qbase64=$QB } | ConvertTo-Json -Compress)
Invoke-RestMethod -Uri "$BASE_API/api/v1/download/status?key=$KEY&id=<TASK_ID>"
Invoke-RestMethod -Method Post -Uri "$BASE_WEB/v1/search/download" -Headers $H -ContentType 'application/json' -Body (@{ fields=@('host','cert'); format='csv'; limit=10; qbase64=$QB } | ConvertTo-Json -Compress)
Invoke-RestMethod -Method Post -Uri "$BASE_WEB/v1/search/puredns/download" -Headers $H -ContentType 'application/json' -Body (@{ format='csv'; limit=10; qbase64=$QB } | ConvertTo-Json -Compress)
```

### 8.5 辅助类（一行一条）

```bash
curl -sS -G "$BASE_WEB/v1/search/tip" -H "Authorization: $JWT" --data-urlencode 'q=ngi'
curl -sS -G "$BASE_WEB/v1/search/rules" -H "Authorization: $JWT" --data-urlencode 'keyword=nginx'
curl -sS -G "$BASE_API/api/v1/search/rules" --data-urlencode "key=$KEY" --data-urlencode 'product=nginx'
curl -sS -G "$BASE_WEB/v1/search/icons/more" -H "Authorization: $JWT" --data-urlencode "qbase64=$QB"
curl -sS -G "$BASE_WEB/v1/search/similar" -H "Authorization: $JWT" --data-urlencode "qbase64=$QB" --data-urlencode 'similar=90' --data-urlencode 'size=10'
curl -sS -G "$BASE_WEB/v1/search/similar/dom" -H "Authorization: $JWT" --data-urlencode 'host=https://example.com' --data-urlencode 'similar=90' --data-urlencode 'size=10'
curl -sS -G "$BASE_WEB/v1/search/stat/filter" -H "Authorization: $JWT" --data-urlencode "qbase64=$QB" --data-urlencode 'fields=title' --data-urlencode 'nest_fields=ip' --data-urlencode 'size=5' --data-urlencode 'nest_size=3'
curl -sS -G "$BASE_WEB/v1/help/search/%E8%AF%81%E4%B9%A6" -H "Authorization: $JWT"
curl -sS -G "$BASE_WEB/v1/search/puredns" -H "Authorization: $JWT" --data-urlencode "qbase64=$QB" --data-urlencode 'size=10'
curl -sS -G "$BASE_API/api/v1/search/puredns" --data-urlencode "key=$KEY" --data-urlencode 'domain=example.com' --data-urlencode 'size=10'
curl -sS -G "$BASE_API/api/v1/search/suggestion" --data-urlencode "key=$KEY" --data-urlencode 'count=5'
curl -sS -G "$BASE_API/api/v1/search/uniq/ip" --data-urlencode "key=$KEY" --data-urlencode "qbase64=$QB"
curl -sS -G "$BASE_API/api/v1/stream/search/all" --data-urlencode "key=$KEY" --data-urlencode "qbase64=$QB" --data-urlencode 'size=1000'
curl -sS -G "$BASE_API/api/v1/search/next" --data-urlencode "key=$KEY" --data-urlencode "qbase64=$QB" --data-urlencode 'size=1000'
curl -sS -G "$BASE_WEB/v1/search/stats" -H "Authorization: $JWT" --data-urlencode "qbase64=$QB" --data-urlencode 'fields=port'
curl -sS -G "$BASE_WEB/v1/hosts/www.stace.co.uk" -H "Authorization: $JWT"
```

```powershell
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/tip?q=ngi" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/rules?keyword=nginx" -Headers $H
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/rules?key=$KEY&product=nginx"
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/icons/more?qbase64=$([uri]::EscapeDataString($QB))" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/similar?qbase64=$([uri]::EscapeDataString($QB))&similar=90&size=10" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/similar/dom?host=$([uri]::EscapeDataString('https://example.com'))&similar=90&size=10" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/stat/filter?qbase64=$([uri]::EscapeDataString($QB))&fields=title&nest_fields=ip&size=5&nest_size=3" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/help/search/$([uri]::EscapeDataString('证书'))" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/puredns?qbase64=$([uri]::EscapeDataString($QB))&size=10" -Headers $H
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/puredns?key=$KEY&domain=example.com&size=10"
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/suggestion?key=$KEY&count=5"
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/uniq/ip?key=$KEY&qbase64=$([uri]::EscapeDataString($QB))"
Invoke-WebRequest -Uri "$BASE_API/api/v1/stream/search/all?key=$KEY&qbase64=$([uri]::EscapeDataString($QB))&size=1000" -UseBasicParsing
Invoke-RestMethod -Uri "$BASE_API/api/v1/search/next?key=$KEY&qbase64=$([uri]::EscapeDataString($QB))&size=1000"
Invoke-RestMethod -Uri "$BASE_WEB/v1/search/stats?qbase64=$([uri]::EscapeDataString($QB))&fields=port" -Headers $H
Invoke-RestMethod -Uri "$BASE_WEB/v1/hosts/www.stace.co.uk" -Headers $H
```

---

## 9. 证据索引（实测 → 结论）

### 9.1 关键【实测】清单（验收口径）

1. 【实测】Web JWT 打 API 路由 ⇒ `[-700] 账号无效`：[05](../state/audit-20261129/api-ref/raw/05_webjwt_on_api_searchall.json)
2. 【实测】Web `/v1/search?size=1` ⇒ `code 51`、`size 2..100`：[04](../state/audit-20261129/api-ref/raw/04_web_search_size1.json)
3. 【实测】`POST /api/v1/search/download` 接受 `fields=["host","cert"]` 并成功导出（任务 4479421，`state=已导出`）：[18b](../state/audit-20261129/api-ref/raw/18b_api_download_create_beta.json)、[19b](../state/audit-20261129/api-ref/raw/19b_api_download_status_1.json)；文件内容未取到（[20b](../state/audit-20261129/api-ref/raw/20b_download_file_fetch.json)）
4. 【实测】`/v1/search/hosts/cert` 空响应格式 = `{"code":0,"message":"","data":{"cert":""}}`（HTTP 200）：[08](../state/audit-20261129/api-ref/raw/08_web_hosts_cert_bogus.json)
5. 【实测】API `/api/v1/search/all?size=1` 成功（API 下限是 1）：[03](../state/audit-20261129/api-ref/raw/03_api_searchall_size1.json)
6. 【实测】Web 列表资产键**不含 `cert`**（含 `cert_sn`/`certs_*`）：[06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)
7. 【实测】API `fields=host,id` ⇒ `[820001] 没有权限搜索id字段`：[03b](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json)
8. 【实测】API `fields=host,cert` 能拿到完整证书正文：[07b](../state/audit-20261129/api-ref/raw/07b_api_searchall_cert_stace.json)
9. 【实测】`/v1/search/histories` ⇒ `824004`（商业版权限）：[15](../state/audit-20261129/api-ref/raw/15_web_histories.json)
10. 【实测】`/api/v1/search/puredns` ⇒ `[-403] 访问权限不足`：[16](../state/audit-20261129/api-ref/raw/16_api_puredns.json)
11. 【实测】`/v1/search/hosts/{host}` ⇒ 404：[90](../state/audit-20261129/api-ref/raw/90_web_search_hosts_host_404.json)
12. 【实测】`/v1/host/{host}?single=true&detail=true` ⇒ 200、返回 ports/产品：[91b](../state/audit-20261129/api-ref/raw/91b_web_host_plain.json)
13. 【实测】API `full=true` 与默认近一年的总数几乎相同（无法据此判定历史索引扩窗）：[30](../state/audit-20261129/api-ref/raw/30_api_searchall_full_true.json)、[02](../state/audit-20261129/api-ref/raw/02_api_searchall_size2.json)
14. 【实测】Web `full=true&filter_type=all` 总数 3,279,105,691：[06](../state/audit-20261129/api-ref/raw/06_web_search_list.json)

### 9.2 全量证据表

> 注：`raw/20b`、`raw/20c` 实际是 404 HTML 页面，为保持引用路径稳定仍用 `.json` 扩展名；`raw/18` 是 502 的空 body。

| 原始响应 | 关键内容 | 支撑的结论 |
| --- | --- | --- |
| [01_api_infomy_key.json](../state/audit-20261129/api-ref/raw/01_api_infomy_key.json) | 账号/会员/额度字段，email 服务端打码 | `/api/v1/info/my` 查额度 |
| [02_api_searchall_size2.json](../state/audit-20261129/api-ref/raw/02_api_searchall_size2.json) | 二维数组；`size`=总命中数 | API 返回格式与 `size` 语义 |
| [03_api_searchall_size1.json](../state/audit-20261129/api-ref/raw/03_api_searchall_size1.json) | `size=1` 成功 | API `size` 下限是 1 |
| [03b_api_searchall_fields_id.json](../state/audit-20261129/api-ref/raw/03b_api_searchall_fields_id.json) | `[820001] 没有权限搜索id字段` | id 字段无权限 |
| [04_web_search_size1.json](../state/audit-20261129/api-ref/raw/04_web_search_size1.json) | `code 51`，size 2..100 | Web size 下限 2 |
| [05_webjwt_on_api_searchall.json](../state/audit-20261129/api-ref/raw/05_webjwt_on_api_searchall.json) | `[-700] 账号无效` | JWT 打 API 被拒 |
| [06_web_search_list.json](../state/audit-20261129/api-ref/raw/06_web_search_list.json) | 资产键无 `cert`；`page.total=3279105691` | Web 列表无 cert；Web 全量总数 |
| [07_api_searchall_fields_cert.json](../state/audit-20261129/api-ref/raw/07_api_searchall_fields_cert.json) | `fields` 含 cert 被接受，该资产 cert 值为空 | cert 字段可用（值为空不等于字段不支持） |
| [07b_api_searchall_cert_stace.json](../state/audit-20261129/api-ref/raw/07b_api_searchall_cert_stace.json) | 完整证书正文 | API 可读证书正文 |
| [08_web_hosts_cert_bogus.json](../state/audit-20261129/api-ref/raw/08_web_hosts_cert_bogus.json) | `{"code":0,"data":{"cert":""}}` | 空证书格式 |
| [10_web_hosts_cert_live.json](../state/audit-20261129/api-ref/raw/10_web_hosts_cert_live.json) | 2664 字符证书 | cert 接口成功形态 |
| [11_web_hosts_content.json](../state/audit-20261129/api-ref/raw/11_web_hosts_content.json) | 577 字符 HTML | content 接口成功形态 |
| [12_api_stats.json](../state/audit-20261129/api-ref/raw/12_api_stats.json) | `distinct.ip`、`aggs.port` | stats 返回结构 |
| [13_web_tip.json](../state/audit-20261129/api-ref/raw/13_web_tip.json) | `name/company/r_code` | tip 用途 |
| [14_web_rules.json](../state/audit-20261129/api-ref/raw/14_web_rules.json) | `rules[].code` + `page` | rules 用途 |
| [15_web_histories.json](../state/audit-20261129/api-ref/raw/15_web_histories.json) | `824004` 商业版权限 | 历史权限 |
| [16_api_puredns.json](../state/audit-20261129/api-ref/raw/16_api_puredns.json) | `[-403] 访问权限不足` | puredns 单独权限 |
| [17_web_help_search.json](../state/audit-20261129/api-ref/raw/17_web_help_search.json) | `data:[]` | help 搜索形态 |
| [18_api_download_create.json](../state/audit-20261129/api-ref/raw/18_api_download_create.json) | HTTP 502 空 body | prod 导出创建偶发失败（未验证） |
| [18b_api_download_create_beta.json](../state/audit-20261129/api-ref/raw/18b_api_download_create_beta.json) | `{"id":4479421}` | 导出创建成功形态 |
| [19b_api_download_status_1.json](../state/audit-20261129/api-ref/raw/19b_api_download_status_1.json) | `state=已导出`、`target_num=1`、`result_file` | 导出状态/文件地址 |
| [20b_download_file_fetch.json](../state/audit-20261129/api-ref/raw/20b_download_file_fetch.json) | 404（openresty） | 文件下载需浏览器 cookie |
| [20c_download_file_retry.json](../state/audit-20261129/api-ref/raw/20c_download_file_retry.json) | 重试仍 404 | 同上 |
| [30_api_searchall_full_true.json](../state/audit-20261129/api-ref/raw/30_api_searchall_full_true.json) | API `full=true` 总数 657,350,896 | full 未显著扩窗 |
| [31_api_searchall_filtertype_all.json](../state/audit-20261129/api-ref/raw/31_api_searchall_filtertype_all.json) | API 传 `filter_type=all` 未报错 | filter_type 非声明参数（是否生效未验证） |
| [90_web_search_hosts_host_404.json](../state/audit-20261129/api-ref/raw/90_web_search_hosts_host_404.json) | 404 `Not Found` | `/v1/search/hosts/{host}` 不存在 |
| [91b_web_host_plain.json](../state/audit-20261129/api-ref/raw/91b_web_host_plain.json) | 单 host 端口/产品详情 | `/v1/host/{host}` 可用 |
| [91c_web_host_encoded.json](../state/audit-20261129/api-ref/raw/91c_web_host_encoded.json) | 编码完整 URL 也可用 | 同上 |

---

## 10. 未验证清单（别当结论）

1. JWT 的获取/刷新流程（登录接口本次没调；只用了现成 token）。
2. API `full=true` 是否真的检索 history 索引，以及服务端开关 `search.es_history_route_enabled` 的取值。
3. API `/api/v1/search/stats` 的 `size` 最小到底是 1 还是 5（文档与结构体冲突）。
4. 导出文件里 `cert`/`body` 列的**实际内容**（缺 `user` cookie，文件 404）。
5. 429 的实际阈值（本次间隔 3.5s，未触发）。
6. `/api/v1/search/next`、`/api/v1/stream/search/all`、`/api/v1/search/uniq/*` 的实测行为（仅源码）。
7. `/v1/search/download`、`/v1/search/puredns/download` 的实测行为（仅源码）。
8. cert 接口的 Doris 回退分支是否覆盖历史数据（源码有回退，未单独实测）。
9. 页数上限/深分页截断行为。
10. `/api/v1/search/rules` 与 `/v1/search/rules` 的字段差异细节（仅源码）。
11. 生产 `POST /api/v1/search/download` 一次 502 的原因。
12. Web `/v1/search/stats` 的返回结构（仅源码，未实测）。
13. API key 调 `/v1/search` 的结果（未测）。
14. 线上部署版本与本地工作区源码是否一致：工作区在 2026-11-29 19:20–19:25 有未提交改动（`search_host_cert.go`、`search_host_body.go`、`search_es_history_routing.go`、`fofa_es_proc.go`），本次实测只证明接口契约与 live 分支行为，历史分支（live+history）未实测。

---

## 11. 凭据自查

- 方法：对 `docs/fofa-api-playbook.md` 与 `state/audit-20261129/api-ref/**`（含 `raw/`、`source/`、`endpoints.json`、`probe-summary.json`、`probe*.ps1`）共 **49** 个文件扫描：API key/JWT/登录邮箱/口令的**原文精确匹配**、`eyJ...` JWT 三元组正则、`fofa_token=` 取值正则。
- 结果：**0 命中（PASS）**（见 `state/audit-20261129/api-ref/credential-selfcheck.txt`）。
- 原始响应中的敏感字段已替换为 `<REDACTED>` / `<REDACTED_JWT>` / `<REDACTED_EMAIL>`；`info/my` 的 email 本身由服务端掩码为 `y****t`。

---

### 附：常用字段速记（API 字段名）

- 资产定位：`host`、`ip`、`port`、`domain`、`link`、`type`
- 证书摘要：`cert.sn`、`cert.subject.cn`、`cert.issuer.cn`、`cert.not_before`、`cert.not_after`、`cert.is_valid`、`cert.is_match`、`cert.is_expired`
- 证书正文：`cert`（导出/API 可用，Web 列表不可用）
- 网页：`title`、`header`、`body`、`body_hash`、`status_code`
- 指纹：`fidv2`、`icon_hash`、`product`、`product_category`、`protocol`、`banner`
- 地理/归属：`country`、`region`、`city`、`asn`、`org`、`isp`、`cloud_name`
（字段全集与「旧版兼容名」见 `D:\backend\backend\docs\api\user_api.md:20-117`。）
