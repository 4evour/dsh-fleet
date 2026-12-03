# 贡献指南

感谢你考虑给 fleetcord 贡献代码。这个仓库很小，先把边界说清楚，能省双方很多时间。

## 可以提什么

- Bug：`fleetd` 子命令行为、任务卡状态机、视图输出、bundle 构建/加载问题。
- 文档：协议、安装、示例的可复现性问题。
- 小型增强：新的视图字段、更稳的锁/原子写、Tracker 的错误分类。
- 测试：优先补「当前没有覆盖的真实分支」，而不是重复断言。

## 先别做什么

- 不要在 v0.1 里加第二个 Runner / Tracker 实现（GitHub、Claude Code、Codex 等）。先把一个实现打磨稳。
- 不要重造 agent loop、自动批准权限、或把模型调用塞进内核。
- 不要提交任何真实运行态：`state/`、`logs/`、`*.jsonl`、`.env`、token、真实会话 id、内网地址。
- 不要在没有测试的情况下改 `report` 的写路径（`state.lock` + 原子写 + 乐观重读是一组，拆错会并发写坏）。

## 开发环境

```bash
git clone https://github.com/4evour/fleetcord.git
cd fleetcord
python -m pip install zstandard pytest
python -m pytest tools/tests -q
```

常驻 watch 的运行时配置模板也要一起校验（真实 `targets.json` 只在本地 state，不进仓库）：

```bash
python tools/fleet_targets.py validate examples/targets.example.json
```

完整流程（issue → 分支 → PR → review → 合并 → 按生效清单执行）见 [docs/change-flow.md](docs/change-flow.md)。
给人和 agent 的开发手册（仓库结构、提交规范、验证命令、PR 要求、发布与脱敏红线）见 [docs/development.md](docs/development.md)。

bundle 侧：

```bash
cd packages/fleetcord
npm install
npm run check     # 重新生成到临时目录并逐字节对比
npm test          # node --test
```

## 提交前

1. `python -m py_compile tools/fleetd.py tools/fleet_events.py tools/fleet_adapters/gitlab.py tools/fleet_targets.py`
2. `python -m pytest tools/tests -q`
3. `python tools/fleet_targets.py validate examples/targets.example.json --json`
4. `cd packages/fleetcord && node scripts/build.mjs --check`
5. 如果改了 `src/` 或 `docs/briefing-commander.md`：跑 `node scripts/build.mjs --sync`，把 `lib/`、`client/` 一起提交。
6. 自查泄漏：密钥前缀、内网网段、内部 GitLab 域名、本机业务仓路径、真实 session id、真实需求单号应为 0（合成占位除外）。
7. 改了 `tools/` 或 `packages/fleetcord/src/` 时，PR 里按 `.github/PULL_REQUEST_TEMPLATE.md` 勾「生效清单」：需要重启 watch / 重装 bundle / 本地重新 init 的，写清执行证据。

## 代码风格

- Python：3.10+，4 空格，行宽 ~110，优先标准库。异常信息写「发生了什么 + 怎么修」，不要只抛裸 `Exception`。
- TypeScript：保持 `strict: false` 的现状（宿主类型镜像如此），不要顺手重构 UI。
- 中文注释可以；面向用户的错误信息用中文或英文都行，但同一命令保持一致。

## 提交信息

```
feat: 一句话说清改了什么
fix: 一句话说清修了什么
docs: ...
test: ...
```

正文里写「验证命令 + 退出码」。没有证据的「已修复」不接受。

## 安全

- 发现凭据泄露：不要开公开 issue，先私下联系维护者；同时轮换凭据。
- 提 PR 前确认 diff 里没有 `state.json`、日志、截图里的真实路径。

## License

提交即表示你同意以 MIT 许可证贡献（见 `LICENSE`）。
