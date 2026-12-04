# 安装 fleetcord

两条安装线彼此独立：**DSH bundle** 给指挥台 UI，**CLI** 给任务卡/事件/视图。只装 CLI 也能跑通 `report` / `overview` / `brief`；只装 bundle 则 UI 里看到的卡片来自同一份 `state.json`。

## 0. 前置条件

| 组件 | 版本 | 用途 |
|---|---|---|
| DeepSeek Harness | `>= 0.2.2-rc.5` | bundle 宿主 |
| Node.js | `>= 20` | 构建/运行 bundle |
| Python | `>= 3.10` | CLI |
| `zstandard` | `>= 0.22` | 只有读 DSH 会话日志的命令需要 |

## 1. 安装 DSH bundle

### 1.1 把包放进 profile

本仓库**没有发布到 npm**。用 `file:` 依赖（或先 `npm pack` 得到 tgz 再引用）：

```json
{
  "name": "my-dsh-profile",
  "private": true,
  "dependencies": {
    "fleetcord": "file:../fleetcord/packages/fleetcord"
  },
  "dsh": {
    "bundles": ["fleetcord"]
  }
}
```

`dsh.bundles` 是**数组**，里面写包名；bundle 自己的 `package.json` 声明了挂载点：

```json
"dsh": {
  "bundle": { "patch": "./cordis.patch.yml" },
  "client": { "inject": [], "platform": "web" },
  "manifestVersion": 1
}
```

### 1.2 安装并重启

```bash
# 在 profile 目录
npm install
# 完全退出 DSH 再启动（bundle 不做热加载；重启后才能看到面板）
```

### 1.3 确认已挂载

- DSH 里出现 fleet 面板 / 命令中心；
- 状态文件出现在 `$DSH_HOME/fleetcord/state.json`（默认 `~/.dsh/fleetcord/state.json`）；
- 改 `state.json` 后再开面板，卡片应同步。

## 2. 安装 CLI

### 2.1 取得代码

```bash
git clone https://github.com/4evour/fleetcord.git
cd fleetcord
```

### 2.2 安装可选依赖

```bash
python -m pip install zstandard
```

不装 `zstandard` 时，`report` / `overview` / `brief` / `gc` 仍可用；`send` / `spawn` / `parse-reports` 这些要读 DSH 会话日志或文件桥的命令需要它。

### 2.3 让 `fleetd` 可调用

任选一种：

```bash
# A. 直接调用
python /path/to/fleetcord/tools/fleetd.py --help

# B. shell alias（bash/zsh）
alias fleetd='python /path/to/fleetcord/tools/fleetd.py'

# C. Windows PowerShell 函数
function fleetd { python D:\path\to\fleetcord\tools\fleetd.py @args }
```

### 2.4 第一次配置

```bash
mkdir -p ~/.config/fleetcord
cp examples/config.json ~/.config/fleetcord/config.json
# 编辑其中的 tracker.url / home 等字段；不配也能用默认值
```

默认状态目录：`$DSH_HOME/fleetcord`（`DSH_HOME` 默认 `~/.dsh`）。想放别处：设 `FLEET_HOME`，或在 `config.json` 的 `core.home` 写路径。

### 2.5 验证

```bash
python tools/fleetd.py report --task T01 --status verifying --acceptance 1/2 \
  --owner lead --next-action "补第 2 项验收" \
  --reporter session-00000000-0000-0000-0000-000000000000
python tools/fleetd.py brief --json
```

看到 `T01` 出现在 brief 的「当前在忙」里即安装成功。

## 3. 运行时配置示例

`examples/profile.package.json` 是可直接抄的最小片段。

常驻 watch 的工作区登记表是**本地运行态**，仓库只提供脱敏模板 `examples/targets.example.json`：

```bash
python tools/fleet_targets.py validate examples/targets.example.json
python tools/fleet_targets.py init          # 写到 fleetd watch 读取的 state 路径
```

生成后把 `path` / `session` / `worker` 占位符换成本机值，再跑 `validate --strict`。字段说明见 [examples/README.md](examples/README.md)；这个文件由 watch 每轮重读，`watch --once --json` 可确认已被读到。完整生效流程见 [docs/change-flow.md](docs/change-flow.md)。

## 4. 常见错误

| 现象 | 原因 | 处理 |
|---|---|---|
| 面板不出现 | 没重启 DSH；或 `dsh.bundles` 少写 `fleetcord` | 完全退出 DSH 再启动；检查 profile 的 `dsh.bundles` |
| `npm install` 后仍找不到包 | 用了相对路径但 profile 不在预期目录 | 用绝对 `file:` 路径，或 `npm pack` 后引用 tgz |
| `ModuleNotFoundError: zstandard` | 只影响会话日志命令 | `python -m pip install zstandard` |
| `state.json` 不更新 | CLI 与 bundle 的 `FLEET_HOME` / `DSH_HOME` 不一致 | 两边都不设，或设成同一个值 |
| `fleetd review` 退出 3 | 没有配置 `review.py`（可选门禁） | 设 `FLEET_REVIEW_DIR` 或在 config 里填 `review.dir`；否则不要用该命令 |
| GitLab Tracker 401 | token 无效/过期/权限不足 | 检查 `GITLAB_TOKEN`（或 `tracker.token_env` 指定的变量） |
| Windows 下中文乱码 | 控制台编码 | `chcp 65001`；或加 `--json` 机读 |
| `npm run check` 失败 | `lib/` 或 `client/` 落后于 `src/` | 在 `packages/fleetcord` 跑 `node scripts/build.mjs --sync` 后重试 |
| `tsc: not found` | 没装 devDependency | `cd packages/fleetcord && npm install` |

## 5. 升级 / 卸载

- 升级：`git pull` → `npm install` → 重启 DSH。
- 卸载 bundle：从 `dsh.bundles` 删掉 `fleetcord` 并重启。
- 卸载 CLI：删除仓库目录即可；状态在 `~/.dsh/fleetcord`，不会自动删除。

## 6. 安全提示

- token 只放环境变量或权限受限的 token 文件，不要写进仓库。
- 本仓库的 `.gitignore` 已排除 `state/`、`logs/`、`*.jsonl`、`.env`。
- 公开 issue 里不要贴 `state.json` 或日志原文（可能含本地路径与会话 id）。
