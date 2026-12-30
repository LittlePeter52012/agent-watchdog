<p align="right">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <sub><strong><a href="https://agenttools.cc/">Local-First Agent Toolkit</a></strong> · <a href="https://github.com/LittlePeter52012/agent-sync/tree/main/templates/hub">Agent Hub 模板</a> · <a href="https://github.com/LittlePeter52012/agent-sync">agent-sync</a> · <strong>agent-watchdog（监军）</strong> · <a href="https://github.com/LittlePeter52012/skill-router">skill-router</a></sub>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/agent-watchdog-hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/readme/agent-watchdog-hero-light.svg">
  <img alt="agent-watchdog — 基于租约与钩子的跨 Agent 监军工具" src="assets/readme/agent-watchdog-hero-light.svg">
</picture>

<p align="center">
  <strong>双 AI 盯梢验收闭环：CLI 在干活 AI 一轮结束或掉线卡住时发唤醒线索，另一订阅的监军 AI 按内置规则逐条核对需求、打回漏项并复验——全部通过即结案，常规模式下同一问题打回 2 次仍未解决则升级交给你。</strong>
</p>

<p align="center">
  <a href="https://github.com/LittlePeter52012/agent-watchdog/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/LittlePeter52012/agent-watchdog?style=flat-square&color=0d9488"></a>
  <a href="LICENSE"><img alt="Apache-2.0 License" src="https://img.shields.io/badge/license-Apache--2.0-22c55e?style=flat-square"></a>
  <img alt="Python 3.9+ 仅标准库" src="https://img.shields.io/badge/python-3.9%2B%20stdlib%20only-0891b2?style=flat-square">
  <img alt="macOS 与 Linux" src="https://img.shields.io/badge/platform-macOS%20%C2%B7%20Linux-64748b?style=flat-square">
  <img alt="钩子优先 · 本地探活兜底" src="https://img.shields.io/badge/design-hook--first%20%C2%B7%20local%20probe-0f766e?style=flat-square">
</p>

<p align="center">
  <a href="#为什么做-agent-watchdog监军">为什么</a> ·
  <a href="#60-秒快速开始">快速开始</a> ·
  <a href="#支持的工具与预设矩阵">支持工具</a> ·
  <a href="#可迁移的监军智能体与规则预设">可迁移智能体</a> ·
  <a href="#工作原理">工作原理</a> ·
  <a href="#命令参考">命令参考</a> ·
  <a href="#本地优先-agent-工具链系列">工具系列</a>
</p>

---

## 为什么做 agent-watchdog（监军）

把一串复杂需求交给干活的 AI（例如 Claude Code、Antigravity）后，它干完一轮经常会**漏掉其中一两条需求、或者没做真实验证就宣布“已完成”**。如果你手里有**第二个 AI 订阅**（例如用 Codex 盯 Claude Code / Antigravity），可以让第二个 AI 按监军规则独立核对真实交付物，把缺漏合并打回原会话补完并复验——**全部通过即结案；常规模式下，同一问题打回 2 次仍未解决就请你处理**，绝不无限死循环。

<p align="center">
  <img alt="agent-watchdog 双 AI 监军闭环：CLI 在 AI A 结束或掉线时发唤醒线索，AI B 按规则逐条核对需求、打回漏项并复验，全部通过结案或常规模式同错 2 次升级交用户" src="assets/readme/agent-watchdog-story-zh.png" width="100%">
</p>

但把「双 AI 监军闭环」真正跑稳时，临时拼凑的做法往往会踩三个坑：

- **后台死循环轮询**：监军自己写 `sleep` 脚本盯屏，不仅持续消耗上下文与资源，还容易因为“目标刚结束才启动脚本”而死等漏唤醒。
- **顶掉用户输入**：盲目向终端敲字会冲掉正在编辑的草稿，或打断监军自己正在生成的回复。
- **验完一轮就收工**：打回修改后监军会话直接结束，目标修完还要靠人工来回催促复验。

`agent-watchdog` 仅依赖 Python 3.9+ 标准库，没有常驻守护进程。**CLI** 处理租约、钩子、低频探活和只读核验，在授权后可向原 cmux 终端交回意见。监军忙碌或有草稿时，唤醒线索留在队列中。**监军** 按 `SKILL.md` 或规则预设只读验收，合并打回后再复验。常规模式下同一问题打回 2 次仍未解决就请用户处理。明确托管时，同一问题最多打回 6 次或连续 3 轮无实质进展，先到即停。上述数字由监军按问题记录，不会扩大回信权限。

## 核心特点

| 维度 | `agent-watchdog` 的处理方式 |
|---|---|
| **按范围租约** | 支持盯单个 `cmux` 标签或 `tmux` 窗口（`--tab`）、`tmux` 面板（`--pane`）、整个工作区/会话（`--workspace`），以及外部会话 UUID（`--claude-session`、`--codex-session`、`--agy-session`） |
| **钩子优先 + 本地探活兜底** | 轮次结束钩子为主（内置子代理与嵌套/非交互 CLI 调用链过滤、有界 `(session, turn)` 去重与复用终端会话底栏核对），租约计时进程每 2 分钟（`--probe 120`）纯本地只读探活一次（绝不向目标发按键、不调用模型），自动捕获断连报错（如 Codex `stream disconnected`、Claude `API Error: fetch failed`）、漏钩子空闲与停滞（`--stall 1800`，活跃 `Compacting`/`xhigh`/测试宽限 90 分钟），忽略已完成旋转总结行、窗口缩放与 Codex 静置 `↳ Recap:` 刷屏，并支持长寿 `timer` 磁盘脚本更新感知 |
| **多终端互通后端** | 原生支持 **`cmux 2.0+`**（终端与对话标签）、通用 **`tmux`**（macOS/Linux 任意终端：Terminal.app、iTerm2、Ghostty、WezTerm、VS Code 终端、SSH）以及 **普通终端 `inbox`（`wait`/`ack`）** 无复用器模式 |
| **草稿感知与排队** | 键入前校验光标、提示符、分隔线/占位语与 `End` 键回读（兼容 Claude Code IDE `[⧉ ...]` 徽章、多行草稿与附件草稿），检测到草稿或忙碌时先排队，空闲后再补送 |
| **三段式短锁并发** | 登记表短锁 + 每监军独立投递锁 + 序号扣减队列，合并并发唤醒且绝不误删投递期间新到达的事件 |
| **多工具钩子预设** | 内置 **Claude Code**、**Codex**、**Antigravity**、**Gemini CLI**、**Cursor**、**OpenCode** 6 端适配器，支持 `--dry-run`、改前自动备份与无痕 `uninstall` |
| **可迁移监军智能体** | 随仓库提供 Claude Code 插件、通用 `SKILL.md`、Claude 只读子代理、Cursor `.mdc`、Copilot 指令与中英文全局规则预设 |

## 60 秒快速开始

**环境要求：** macOS 或 Linux，Bash、Git、Python 3.9+（仅标准库，macOS 自带 `/usr/bin/python3` 即可运行）。

**多终端后端选择（`--backend auto|cmux|tmux|inbox`）：**

| 后端 | 适用终端 | 能力说明 |
|---|---|---|
| **`tmux`** | macOS/Linux 任意终端（Terminal.app、iTerm2、Ghostty、WezTerm、VS Code、SSH） | 通过 `$TMUX_PANE` 自动识别；支持 `--pane`、`--tab`（窗口多面板）、`--workspace`（会话）、只读 `capture-pane` 探活、草稿/复制模式/`synchronize-panes` 保守拦截与 `send-keys` 唤醒 |
| **`cmux`** | `cmux 2.0+`（支持 `session current snapshot`） | 可向终端和原生对话标签投递唤醒，先验草稿。原终端反馈须单独开启 |
| **`inbox`** | 任意普通终端（无需安装 `cmux` 或 `tmux`） | 配合 `--claude-session <uuid>` / `--codex-session <uuid>` / `--agy-session <uuid>`，唤醒事件写入 `$STATE/inbox/`，不弹系统通知，到期或停盯自动回收孤儿 `wait-*.fifo`/`.lock`，另一终端用 `agent-watchdog wait --ack` 阻塞接收 |

### 1. 安装 CLI

```bash
git clone https://github.com/LittlePeter52012/agent-watchdog.git ~/.local/share/agent-watchdog
mkdir -p ~/.local/bin
ln -sf ~/.local/share/agent-watchdog/bin/agent-watchdog ~/.local/bin/agent-watchdog
export PATH="$HOME/.local/bin:$PATH"   # 如 ~/.local/bin 不在 PATH 中可写入 shell 配置
```

### 2. 预览并安装轮次结束钩子

```bash
# 查看全部 6 端适配器与验证级别
agent-watchdog adapters

# 先只读预览将要修改哪些配置文件（默认 --tools auto）
agent-watchdog install --tools auto --dry-run

# 按本机已检测到的工具幂等安装（修改前自动备份原文件，保留既有钩子）
agent-watchdog install --tools auto

# 自检（裸 doctor 与 install 默认同为 auto 检测范围；可用 --tools 指定范围）
agent-watchdog doctor
```

### 3. 登记一份监军租约

在监军所在的终端（`tmux` 面板、`cmux` 标签/对话或任意普通终端）中运行：

```bash
# 在 tmux 中（macOS/Linux 任意终端通用，自动识别 $TMUX_PANE）
agent-watchdog add --pane "%1"
agent-watchdog add --tab "worker-window"        # 盯守窗口内全部非监军面板

# 在 cmux 2.0+ 中
agent-watchdog add --tab "feature-worker"
agent-watchdog add --workspace "release-prep"

# 在任意普通终端中（无需 cmux/tmux，inbox + wait/ack 模式）
agent-watchdog add --backend inbox --claude-session "11112222-3333-4444-5555-666677778888" --name "ide-fix"
agent-watchdog add --backend inbox --codex-session "33334444-5555-6666-7777-88889999aaaa" --name "codex-fix"
agent-watchdog wait --ack                       # 等待并只确认一条线索

# 盯守外部 Antigravity 桌面 App / IDE 会话（cmux / tmux / inbox 均支持）
agent-watchdog add --agy-session "12345678-1234-1234-1234-123456789abc" --name "release-check"
```

查看状态或随时停盯：

```bash
agent-watchdog list
agent-watchdog stop
```

> [!TIP]
> 设置 `export AGENT_WATCHDOG_LANG=zh` 可启用中文唤醒线索（`【监军唤醒】...`）。

### 给 cmux 原终端发一次合并意见

日常交稿、待验排队和租约到期只留给监军处理。遇到监军不能自行恢复的阻塞、返修次数到上限或确实需要用户决定的事项，再明确告知用户该做什么。

租约默认只读。用户希望把核实的问题发回原终端时，在身份可核实的 cmux 监军终端上，为标签或工作区显式开启回信。用登记时返回的租约编号，核对目标终端编号和完整会话 UUID。

```bash
agent-watchdog add --backend cmux --tab "$TAB" --allow-reply
agent-watchdog cmux-reply --id "$ID" --target "$TERM_ID" --session "$TARGET_UUID"
agent-watchdog cmux-reply --id "$ID" --target "$TERM_ID" --session "$TARGET_UUID" --turn "$TURN" < "$DRAFT"
```

第二条命令只检查。确认仍是刚验过的交付后，把本次令牌填入 `TURN`，从标准输入交一份简短合并意见。使用 UTF-8，最多 3,500 字节，换行会合并为空格。会话、范围或轮次改变，仍在工作、有草稿或身份不明时，禁止发送。在原会话输入中核对编号后才算送达，回执不明不重发。下一次唤醒再验实际交付。续登时去掉 `--allow-reply` 即可撤权。原生对话标签、`tmux` 和 `inbox` 沿用原唤醒流程。

### 唤醒后按租约核验增量

先用 `agent-watchdog list` 核对租约和队列，再运行 `agent-watchdog status-block --id "$ID"`。两个核验命令都只读，不续租、不确认事件、不推进磁盘游标、不开启回信。首次核验时传入实际交付文件和 Markdown 清单，由监军在项目外保存快照。

```bash
BASE=$(mktemp)
agent-watchdog status-block --id "$ID" --file ./report.md --file ./result.csv \
  --checklist "$HOME/review.md" --json > "$BASE"
agent-watchdog diff-since --id "$ID" --since "$BASE"
```

- 要只输入 `--id`，把已核验快照保存为状态目录（默认 `~/.local/state/agent-watchdog`）中的 `review-$ID.json`。多目标指定 `--target`，分别使用 `--since` 文件。快照含本机路径和短摘录，请私下保存。
- 清单示例为 `- [ ] [R=2 N=1] 核对回执`。R 为监军记录的本问题累计打回次数，N 为连续无进展次数，勾选 `[x]` 后退出未过项。程序计数独立展示。传输提交仅表示终端已受理，问号表示未记录。缺失文件、不可用的日志和未配置清单都需要独立核实。
- 初始游标只读本机对应 Codex、Claude 或 Antigravity 会话末尾 256 KiB。增量每页最多读取 1 MiB 新记录，展示最近 3 条助手文字摘要，仅供定位。最多跟踪 64 份文件，设备、inode、大小、修改及状态时间未变时复用 SHA-256。终端最多列出 8 条路径和 8 个未过项，JSON 保留全部指纹。
- 用 `diff-since … --json` 输出到**另一个**私有文件。若 `assistant.more` 为真，以上页快照作为 `--since` 继续读取。`partial` 表示半行留到下次，跳过的损坏行或缺口须查原始证据。日志轮换、截断或目标变化时另存旧基线，重新核验。只在实际核对完这些证据后更新基线。

## 支持的工具与预设矩阵

在临时 cmux 工作区中，用模拟终端和日志回放核对了断连、忙时排队、空闲补送、迟到钩子与跨轮漏报。未主动切断实际模型连接。

[隔离回归测试](tests/)覆盖 6 端适配器和三套终端后端（`cmux` / `tmux` / `inbox`）（临时 `HOME`、封闭模拟 `cmux`/`tmux`、Python 3.9 与 3.12+、含空格路径实跑、兄弟钩子防误删、`tmux` 多面板与草稿/复制模式防护、普通终端 `inbox` `wait`/`ack`、完成行与缩放去重探活、子代理与嵌套 CLI 调用链过滤及有界轮次去重、复用终端 Antigravity 会话核对、Codex `↳ Recap:` 静置防护、孤儿 `wait-*.fifo`/`.lock` 自动清理、长寿 `timer` 磁盘更新感知及外部 `--claude-session` / `--codex-session` / `--agy-session` 状态机）。为避免把私有原版历史实测与独立公开版混淆，下表如实区分来源与公开版当前测试范围：

| 工具 | 适配器 ID | 配置文件 | 钩子事件 | 公开版验证状态与边界 |
|---|---|---|---|---|
| **Claude Code** | `claude` | `~/.claude/settings.json` | `hooks.Stop` | **核心 · 隔离单测已过**（核心逻辑迁移自此前在 `cmux 2.0` 实机验证过的私有原版；抽离后的公开版自身真机 E2E 待补测） |
| **Codex** | `codex` | `~/.codex/hooks.json` | `hooks.Stop` | **核心 · 隔离单测已过**（核心逻辑迁移自此前在 `cmux 2.0` 与 `acpmux` 池实机验证过的私有原版；既有旧会话需重启一次；公开版自身真机 E2E 待补测） |
| **Antigravity** | `antigravity` | `~/.gemini/config/hooks.json` | `agent-watchdog.{Stop, turn-completion}` | **核心 · 隔离单测已过**（核心逻辑迁移自此前在 `cmux 2.0` 及 `--agy-session` UUID 实机验证过的私有原版；公开版自身真机 E2E 待补测） |
| **Gemini CLI** | `gemini` | `~/.gemini/settings.json` | `hooks.AfterAgent` | **扩展预设 · 配置格式与隔离单测已过**（保留已有钩子、毫秒超时 5000ms；真机端到端待测） |
| **Cursor** | `cursor` | `~/.cursor/hooks.json` | `hooks.stop` | **扩展预设 · 配置格式与隔离单测已过**（`version: 1` 格式、保留同类钩子；独立 IDE 非 `cmux 2.0+` 场景退回手工复唤；真机端到端待测） |
| **OpenCode** | `opencode` | `~/.config/opencode/plugins/agent-watchdog.js` | `event: session.idle` | **扩展预设 · 插件接口与隔离单测已过**（带托管标记的 ESM 插件，拒绝覆盖用户自写文件；真机 TUI 实测待补充） |

## 可迁移的监军智能体与规则预设

即便换工具或脱离 `cmux`，你也可以直接把整套**监军工作协议**（先简报、只读核验、明示硬约束逐条严验 + 未明示仅打硬伤的二分标准、同轮合并交回、按监督模式止损、极简状态游标）迁移到任意 AI 编程工具：

- **Claude Code 插件市场**：
  ```text
  /plugin marketplace add LittlePeter52012/agent-watchdog
  /plugin install agent-watchdog@agent-watchdog
  ```
- **通用 Agent Skill（`SKILL.md`）**：直接复制到各工具 `skills/` 目录（[`skills/agent-watchdog/SKILL.md`](skills/agent-watchdog/SKILL.md)），或交给 [`agent-sync`](https://github.com/LittlePeter52012/agent-sync) 一键分发。
- **Claude Code 只读监军子代理**：[`presets/claude-agent/watchdog.md`](presets/claude-agent/watchdog.md)（放入 `~/.claude/agents/watchdog.md`）。
- **中英文全局规则模板**：[`presets/rules/agent-watchdog-rule.zh-CN.md`](presets/rules/agent-watchdog-rule.zh-CN.md) · [`presets/rules/agent-watchdog-rule.en.md`](presets/rules/agent-watchdog-rule.en.md)。
- **Cursor 规则预设**：[`presets/cursor/agent-watchdog.mdc`](presets/cursor/agent-watchdog.mdc)。
- **GitHub Copilot 指令预设**：[`presets/copilot/agent-watchdog.instructions.md`](presets/copilot/agent-watchdog.instructions.md)。
- **OpenCode 插件预设**：[`presets/opencode-plugin/agent-watchdog.js`](presets/opencode-plugin/agent-watchdog.js)。

## 工作原理

`agent-watchdog` 将**唤醒触发（CLI）**与**核验打回（监军 AI 规则）**分层解耦：

1. **先落盘租约、再查终态**：消除“刚检查时还在跑、登记前两秒刚结束”的漏唤醒窗口。
2. **钩子启动**。空租约时 `agent-watchdog hook` 返回退出码 0，不启动后台任务。有租约时先过滤子代理负载与嵌套或非交互 CLI 子任务（`-p`/`exec`/`AGENT_WATCHDOG_SUBTASK=1`），再交给一次性后台进程按 `(session, turn)` 有界去重。
3. **草稿安全门禁**：终端侧核对光标、提示符、分隔线/占位语与 `End` 键回读；对话侧核对 `session-idle-facts-v1`、`hasDraft` 与附件草稿清单，有任何不确定即保守入队并请求关注。
4. **线索与指令分离**：唤醒语明确标注只是线索，不把外部钩子负载当作写操作指令；监军先跑 `agent-watchdog list` 核对租约再只读验收。

### 空租约钩子耗时

2026-12-30 在一台 macOS 27.2.1 arm64 设备上实测，表中为**进程墙钟耗时中位数 / P95，单位毫秒**。每次新建进程，使用临时 HOME 和空租约登记表，一次送入完整 Stop 负载后关闭标准输入。每个入口先预热 2 次，再交错测量各 30 次。直调使用 `python -I …/agent_watchdog.py hook`，安装命令包含程序生成的 `/bin/sh` 包装，CLI 使用默认符号链接 `agent-watchdog hook`。

| 解释器 | 直调 | 安装命令 | CLI |
|---|---:|---:|---:|
| Python 3.9.6 | 62.0 / 63.7 | 66.0 / 67.6 | 71.8 / 74.4 |
| Python 3.12.12 | 37.0 / 39.4 | 41.6 / 42.8 | — |

耗时受机器负载、启动缓存和输入是否就绪影响。此前另一组测量为 108–167 毫秒。表中样本不含活跃租约处理、后台任务和端到端通知耗时。

## 命令参考

| 命令 | 说明 |
|---|---|
| `agent-watchdog adapters [--json]` | 查看全部 6 端适配器、配置路径、安装状态与验证级别 |
| `agent-watchdog install [--tools auto\|core\|all\|a,b] [--dry-run]` | 幂等安装轮次结束钩子（默认 `auto`；支持只读预览与改前自动备份） |
| `agent-watchdog uninstall [--tools all\|a,b] [--dry-run]` | 仅移除本工具钩子，保留同组/同文件中的其他钩子 |
| `agent-watchdog doctor [--tools auto\|core\|all\|a,b]` | 核对目标范围（默认 `auto`）的钩子状态、`cmux`/`tmux`/`inbox` 后端就绪情况、当前租约数与长寿 `timer` 磁盘脚本一致性 |
| `agent-watchdog add --pane <ID> \| --tab <目标> \| --workspace <目标> \| --claude-session <UUID> \| --codex-session <UUID> \| --agy-session <UUID>` | 登记或续期租约（支持 `--backend`、`--ttl`、`--probe`、`--stall`、`--supervisor`、`--name`） |
| `agent-watchdog status-block --id <租约> [--target <键>] [--file <路径>]… [--checklist <清单>] [--json]` | 只读查看末轮游标、文件指纹、未过项和计数 |
| `agent-watchdog diff-since --id <租约> [--since <快照>] [--json]` | 查看上次核验以来新增的助手摘要和变更文件指纹 |
| `agent-watchdog list [--json]` | 执行到期/关闭检查并列出租约、待验队列、`timer` 过期状态与上次唤醒 |
| `agent-watchdog cmux-reply --id <租约> --target <终端> --session <UUID> [--turn <令牌>]` | 检查已开启 `--allow-reply` 的 cmux 原终端，带令牌时从标准输入提交一次合并意见 |
| `agent-watchdog wait [--id <租约>] [--timeout <秒>] [--ack] [--json]` | 按写入顺序读本租约最早一条未确认线索。省略 `--ack` 可重复读取，超时退出码为 `2` |
| `agent-watchdog ack (--id <租约> \| --all)` | 一次确认指定租约或全部租约当前的所有待收线索 |
| `agent-watchdog stop [--id <租约> \| --all]` | 注销租约并回收孤儿 `wait-*.fifo`/`.lock` 文件（不按 PID 盲杀，避免误伤复用 PID 的进程） |
| `agent-watchdog tick` | 仅执行到期、范围关闭与孤儿 wait 文件清理检查 |
| `agent-watchdog version` | 显示版本号 |

**环境变量：**
- `AGENT_WATCHDOG_STATE_DIR`：状态目录（默认 `~/.local/state/agent-watchdog`）
- `AGENT_WATCHDOG_LANG`：唤醒语语言，`en`（默认）或 `zh`（`【监军唤醒】...`）
- `AGENT_WATCHDOG_PYTHON`：指定 Python 解释器路径
- `AGENT_WATCHDOG_SUBTASK`：在自定义包装脚本中设为 `1` 可显式标记子任务调用，防止误继承父终端租约

## 本地优先 Agent 工具链系列

> **一次配置，多端协作，始终可控。**  
> 用 `agent-sync init` 创建自己的私有 **Agent Hub**，由开源的 [`agent-sync`](https://github.com/LittlePeter52012/agent-sync) 将配置同步到各个 AI 编程工具，再用开源的 **`agent-watchdog`** 守护长任务，在需要验收或出现异常时唤醒监军。可选伴侣：[`skill-router`](https://github.com/LittlePeter52012/skill-router) 帮 Agent 在 `<50ms` 内发现本地技能。

<p align="center">
  <img alt="Local-First Agent Toolkit 系列全景：私有 Agent Hub、agent-sync、agent-watchdog 监军与可选伴侣 skill-router" src="assets/readme/toolkit-series-zh.png" width="100%">
</p>

| 组件 | 可见性 | 在系列中的定位 |
|---|---|---|
| [Agent Hub](https://github.com/LittlePeter52012/agent-sync/tree/main/templates/hub)（`~/.config/agent-hub`） | **私有**（留在本机） | **定义**：由 `agent-sync init` 初始化的个人 Skill 白名单、共享 MCP 定义与全局规则正本 |
| [agent-sync](https://github.com/LittlePeter52012/agent-sync) | 开源 | **分发**：从单一私有 Hub 跨 8+ 款 AI 编程工具安全同步 Skills、MCP 服务与全局规则 |
| **`agent-watchdog`**（本仓库 · 监军） | 开源 | **守护**：范围租约 + 钩子自动唤醒、本地断连/停滞探活、草稿保护与可迁移只读验收工作流 |
| [skill-router](https://github.com/LittlePeter52012/skill-router)（`skrt`） | 开源 · 可选 | **发现**：`<50ms` 检索并路由已同步的 300+ 本地 Skills |

> **你的配置始终由你掌握。** 公开仓库只提供通用工具与空白起步模板；`agent-sync init` 在本机创建私有 Hub，凭据留在各产品自有认证环境中。`agent-watchdog` 可完全独立使用，也可借助 `agent-sync` 将其 Skill 与规则预设分发到各端。

## 开发测试与安全

运行全隔离单元测试（临时 `HOME` + 封闭 `cmux`，绝不碰本机真实配置或活跃租约）：

```bash
python3 -m unittest discover -s tests -v
```

安全漏洞报告说明见 [SECURITY.md](SECURITY.md)。

## 开源协议

本项目当前 `main` 分支采用 [Apache License 2.0](LICENSE)（`Apache-2.0`）开源，署名信息见 [NOTICE](NOTICE)。
Copyright © 2026 LittlePeter52012.

依据 Apache License 2.0 第 4 条：仅限本机私下使用或修改不触发再分发通知要求；对外再分发时须附带 [LICENSE](LICENSE) 副本、在修改文件中显著标注变更，并在源码形式中保留适用的版权与署名声明；对外分发衍生作品时，须在随附 `NOTICE` 文件、随附源码或文档、或程序通常展示第三方声明的界面之一中保留 [NOTICE](NOTICE) 内的适用署名信息（`NOTICE` 仅作信息说明，不对许可证附加额外条件）。本协议不授予作者商标权（第 6 条）。此前发布的旧版本（含 `v0.2.1`）继续适用各发布标签对应的原 `AGPL-3.0-only` `LICENSE`。
