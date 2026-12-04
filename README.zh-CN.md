# ai-wire

[English](README.md) | [简体中文](README.zh-CN.md)

**面向 A 股 / 港股交易节奏的零依赖、跨平台 Agent Skill，实时捕捉 AI 全产业链海外一手突发讯息，消灭外媒到国内渠道 30–60 分钟的翻译信息差。**

`ai-wire` 让你的 AI Agent（Antigravity、Claude Code、Codex 等）直连海外一线信源（路透社、彭博、FT、WSJ、The Information、日经亚洲、DigiTimes、TechCrunch、Yahoo Finance），并同步并发抓取国内 7x24 实时电报（财联社电报、华尔街见闻、新浪财经、东方财富）做精确时间戳比对，专治“路透已发一小时、国内刚转述、行情已起飞”的痛点。

---

## 核心特性

- **AI 上中下游全产业链覆盖**（内置三层保底配额，避免芯片大新闻日挤占模型/应用催化）：
  - **上游（算力芯片与基础设施）**：英伟达、华为昇腾、台积电、中芯国际、ASML、博通 ASIC、HBM/CoWoS、美国出口管制、中外科技大厂资本开支（腾讯、阿里、字节、微软、Meta、谷歌）。
  - **中游（基础大模型）**：OpenAI、Anthropic（Claude）、Google Gemini、DeepSeek、通义千问、字节豆包/Seedance、xAI Grok、智谱、MiniMax、Kimi 的旗舰发布、降价、开源破圈与大额融资/IPO。
  - **下游（AI 应用、端侧与具身智能）**：AI Agent、编程与企业 SaaS（Palantir、Copilot、Cursor）、AI 营销（AppLovin）、多模态视频、Apple Intelligence / AI 眼镜、人形机器人与自动驾驶（特斯拉 Optimus、Waymo、宇树）。
- **贴合交易习惯的三档模式（无需盘中盯屏）**：
  - `premarket`（盘前，回溯 16h）：覆盖隔夜美股与早间突发，附带 11 只美股 AI 上中下游核心风向标涨跌幅。
  - `midday`（午盘休市 `11:30–13:00` · 极速重点，回溯 4h）：专为午休窗口打造（Google News 查询窗放宽至 `8h` + 本地严卡 `4h` 过滤，避免短窗索引漏召回），顶部一行直接给出 13:00 开盘前是否存在高信息差催化的明确结论。
  - `postmarket`（盘后，回溯 6h）：复盘午后催化，并自动读取当日历史简报串联「早盘传闻 → 午后发酵/官方辟谣」主线时间线。
- **防 429 限流与多级自动降级**：
  - **9 路一线媒体官方直连 RSS**：直接订阅 Bloomberg Tech、FT Tech、WSJ Tech、SCMP Tech、CNBC Tech、TechCrunch AI、The Verge AI、EE Times、Tom's Hardware 官方 RSS，绕过聚合索引延迟与单点依赖。
  - **Google News 控并发、重试与自动切备源**：Google News 独立限 2 并发 + 随机错峰，遇 HTTP 429 最多自动指数退避重试 3 次（连续 429 自动熔断防空等），3 次无果后按赛道自动降级至 Bing News RSS（`fallback_bing_query`）；若仍缺失则在 `meta.degraded_sources` 中标记 `needs_web_fallback: true`，触发 Agent 定向联网补位。
- **确定性国内信息差核查**：单次并发抓齐海外原文时间（北京时间）与国内四大 7x24 电报快照（财联社/华尔街见闻/新浪/东财），精准判定 `🔴 高信息差` / `🟡 部分扩散` / `🟢 已充分发酵`。
- **防误杀的增量去重机制**：两阶段提交已读缓存，跨时段不重复刷屏；但若同一事件出现**官方辟谣/回应**或**第二家 T1 权威媒体独立实锤**，自动放行并高亮标注。
- **实体守恒映射与零成本新股自动巡检**：采用「核心直击（原文点名）+ 板块扩散」两层映射并附子品牌母公司速查表，杜绝点名标的漏报；内置 A/港/美股免费证券查验与 7 天 TTL 缓存（午盘零阻塞），自动捕捉未上市 AI 独角兽 IPO、支持同名假阳性静音并增量回写映射表。
- **零第三方依赖、整包即拷即用**：纯 Python 3.10+ 标准库实现（免 `pip install`），完整内聚在 `.agents/skills/ai-wire/` 目录内。

---

## 目录结构

```text
ai-wire/
├── .agents/skills/ai-wire/       # 100% 自包含、可跨平台移植的标准 Skill
│   ├── SKILL.md                  # 平台无关的 Agent 执行手册
│   ├── resources/
│   │   └── watchlist.json        # 可定制关注词库、未上市观察池、信源查询与代理配置
│   ├── references/
│   │   ├── scoring_rubric.md     # P0/P1/噪音分级与信息差判定规则
│   │   └── industry_map.md       # A股 / 港股 / 美股产业链及子品牌归属映射表
│   └── scripts/
│       ├── fetch_intel.py        # 海外一手 + 国内 7x24 并发抓取与聚类脚本
│       ├── check_ipo.py          # A/港/美股免费查码、7 天 TTL 新股巡检与假阳性静音脚本
│       └── mark_seen.py          # 两阶段已读状态提交脚本（自动清理 7 天前旧记录）
├── README.md                     # 英文文档
├── README.zh-CN.md               # 中文文档
├── LICENSE                       # MIT 开源协议
└── .gitignore
```

每次生成的简报会自动按日期追加归档到当前工作区的 `reports/YYYY-MM-DD.md`（默认已被 `.gitignore` 忽略，不污染仓库）。

---

## 快速上手

### 1. 运行前提
- Python 3.10+（仅用标准库，无需安装任何依赖包）。
- 可访问海外 RSS 的网络环境（自动适配 `HTTP_PROXY`/`HTTPS_PROXY`、Windows 系统代理及 TUN 模式，也可在 `watchlist.json` 显式填写 `"proxy"`）。
- *（可选）* 设置环境变量 `FINNHUB_API_KEY` 即可自动接入 Finnhub 实时公司快讯作为补充源。

### 2. 日常使用（每日新开一个会话）
在当前工作区每天新开一个会话，对应时段直接发一句指令即可：
- **盘前（08:00–09:20）**：发送 `盘前`
- **午盘休市（11:30–12:55，核心重点）**：同一会话发送 `午盘`
- **盘后（15:00 后）**：同一会话发送 `盘后`

### 3. 移植到 Claude Code / Codex
直接复制整个 `.agents/skills/ai-wire/` 文件夹，**无需修改任何代码**：
- **Claude Code**：复制到 `.claude/skills/ai-wire/`（项目级）或 `~/.claude/skills/ai-wire/`（全局）
- **Codex**：复制到 `.agents/skills/ai-wire/`（项目级）或 `~/.codex/skills/ai-wire/`（全局）
- **Antigravity**：当前路径 `.agents/skills/ai-wire/` 已直接就绪

### 4. 命令行独立调试（可选）
```bash
# 盘前模式（16小时 + 隔夜美股风向标）
python .agents/skills/ai-wire/scripts/fetch_intel.py --mode premarket

# 午盘极速模式（4小时）
python .agents/skills/ai-wire/scripts/fetch_intel.py --mode midday

# 自定义回溯 2 小时且忽略已读缓存
python .agents/skills/ai-wire/scripts/fetch_intel.py --mode midday --hours 2 --ignore-seen

# 提交已读状态 / 重置已读缓存
python .agents/skills/ai-wire/scripts/mark_seen.py
python .agents/skills/ai-wire/scripts/mark_seen.py --reset

# 按需查 A/港/美股代码 / 强制扫描未上市观察池 / 静音同名假阳性
python .agents/skills/ai-wire/scripts/check_ipo.py --lookup "燧原科技"
python .agents/skills/ai-wire/scripts/check_ipo.py --check-watchlist --force
python .agents/skills/ai-wire/scripts/check_ipo.py --dismiss "智元机器人" "01392.HK"
```

---

## 自定义配置

直接编辑 `.agents/skills/ai-wire/resources/watchlist.json`（或在特定项目根目录放一份 `config/watchlist.json` 做局部覆盖）即可自由增删：
- 关注的公司、芯片、大模型与应用关键词（`core_entities`、`high_signal_keywords`）
- 未上市 AI 独角兽 IPO 观察池与巡检缓存周期（`unlisted_watchlist`、`ipo_check_settings`）
- 海外媒体定向查询、按赛道 Bing 降级查询与官方直连 RSS 源（`google_news_queries`、`fallback_bing_query`、`direct_rss_feeds`）
- 分模式 Google News 并发、重试与错峰参数（`mode_defaults`：`gnews_max_concurrency`、`gnews_retries`、`gnews_stagger_range`）
- 垃圾/口水财经源黑名单（`noise_publisher_blacklist`）
- 显式代理地址（`proxy`）

---

## 免责声明

本项目仅用于公开财经科技资讯的自动化整理与投研辅助，**不构成任何投资建议**。

## 开源协议

本项目基于最宽松的主流开源协议 [MIT License](LICENSE) 发布。
