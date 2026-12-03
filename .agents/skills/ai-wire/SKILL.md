---
name: ai-wire
description: >-
  Fetches and triages breaking overseas news across the full AI value chain —
  upstream chips & compute (Nvidia, Huawei Ascend, TSMC, SMIC, export controls,
  Capex), midstream foundation models (OpenAI, Anthropic, Gemini, DeepSeek,
  Qwen, xAI, ByteDance), and downstream AI applications (AI Agents, coding/SaaS,
  multimodal video, AI glasses/edge, robotics/embodied AI) — from Reuters,
  Bloomberg, FT, WSJ, The Information, Nikkei, DigiTimes, TechCrunch, and Yahoo
  Finance, cross-checked against real-time domestic 7x24 wires to catch
  information gaps before A-share/HK trading sessions. Use this skill when the
  user asks for 盘前 (pre-market), 午盘/午休 (midday break), or 盘后 (post-market)
  overseas AI breaking intel, or wants to update the monitoring watchlist.
---

# ai-wire：海外 AI 全产业链一手讯息交易简报

本 Skill 自包含且跨平台兼容（支持 Antigravity、Claude Code、Codex 等标准 Agent Skills 平台），覆盖 **AI 上游（算力芯片/代工/设备/大厂 Capex）→ 中游（基础大模型/推理降本/融资开源）→ 下游（AI Agent/企业软件与营销/多模态/端侧硬件/具身智能）** 全链条，在每日**盘前**、**午盘休市（11:30–13:00，核心重点）**、**盘后**三个窗口快速捕捉海外一手突发，并量化对比国内 7x24 电报信息差。

## 模式识别

根据用户意图选择对应模式：
- **盘前 (`premarket`)**：用户说「盘前」「早盘前」「隔夜海外消息」等 → 回溯 **16 小时** + 隔夜美股 AI 上下游风向标。
- **午盘休市 (`midday` · 极速优先)**：用户说「午盘」「午休」「中午」「下午开盘前」等 → 回溯 **4 小时**，速度优先，直击 13:00 开盘前的高信息差突发。
- **盘后 (`postmarket`)**：用户说「盘后」「收盘复盘」「下午海外消息」等 → 回溯 **6 小时** + 串联今日盘前/午盘主线。
- **自定义窗口**：如用户指定「过去 2 小时」或「全量重扫」，可附加 `--hours N` 或 `--ignore-seen`。

## 标准执行步骤

> 以下 `<skill_dir>` 指本 `SKILL.md` 所在的实际目录（例如 `.agents/skills/ai-wire` 或 `.claude/skills/ai-wire`）。执行命令时请直接替换为具体路径字面量（不要使用环境变量或 shell 子命令替换）；Windows 使用 `python`，macOS/Linux 可使用 `python3`。

### 第 1 步：并发抓取海外 AI 全链条一手源与国内 7x24 快讯快照
运行抓取脚本 [fetch_intel.py](./scripts/fetch_intel.py)（该脚本需要外网请求海外 RSS/接口，若运行环境默认隔离网络需授权放行外网）：

- 盘前：`python <skill_dir>/scripts/fetch_intel.py --mode premarket`
- 午盘：`python <skill_dir>/scripts/fetch_intel.py --mode midday`
- 盘后：`python <skill_dir>/scripts/fetch_intel.py --mode postmarket`

> 保持上述简洁命令形式（不要嵌套变量或管道），便于用户授权一次后长期流畅执行。

### 第 2 步：检查信源健康度与断网补位
检查脚本返回 JSON 中的 `source_health` 与 `meta.degraded_sources`（脚本已内置 Google News 低并发错峰、429 指数退避重试、连续 429 熔断自动降级至 Bing News RSS，并直连 Bloomberg/FT/WSJ/SCMP/CNBC/TechCrunch/The Verge/EE Times 官方 RSS）：
- 若 `meta.degraded_sources` 中存在**任意** `needs_web_fallback: true` 的核心信源（包括 `gnews:reuters_ai_china_chips`、`gnews:tier1_upstream_chips_controls`、`gnews:asia_supply_chain_scoops`、`gnews:tier1_midstream_ai_models`、`gnews:tier1_downstream_ai_apps_edge_robotics`），立即针对该缺失板块使用当前 Agent 自带的联网搜索能力定向补位检索近几小时的 `site:reuters.com` / `site:bloomberg.com` / `site:digitimes.com` / `site:scmp.com` / `site:theinformation.com` 最新报道；若某 `gnews` 源已成功降级至 `FALLBACK:bing` 且有充足返回，只需在统计栏如实标注即可，不必额外盲搜。
- 若处于 **`postmarket`（盘后）** 模式，检查 `meta.report_file`（当前工作区 `reports/YYYY-MM-DD.md`）是否已存在；若存在，读取当日盘前/午盘已记录的主线事件，便于在盘后串联「传闻 → 发酵/回应/辟谣」时间线。

### 第 3 步：分级研判、精准深挖、信息差与上市状态核查
按需阅读内置参考规则：
- 分级与信息差标准：[scoring_rubric.md](./references/scoring_rubric.md)
- AI 上中下游产业链与标的映射：[industry_map.md](./references/industry_map.md)

按模式控制联网深挖节奏：
1. **将 `overseas_items` 按 P0 / P1 / 噪音分级**，结合每条自带的 `ai_segments`（`上游算力芯片` / `中游大模型` / `下游AI应用与端侧`），重点识别 `status == "ESCALATION_OR_RESPONSE"`（辟谣/官方回应/多源实锤）。
2. **联网补全核心 P0 正文细节**：
   - **`midday` 午盘模式（极速）**：最多仅对 Top **1–2 条**高潜 P0 且标题信息不足的条目使用联网搜索补全关键数字/年份/大厂名单；若标题已足够明确则无需额外搜索，抢时间出结论。
   - **`premarket` / `postmarket` 模式**：可对 Top **3–4 条** P0 条目联网补全正文事实；若正文中点名了 `industry_map.md` 未收录或标注“未上市”的陌生公司，顺带确认其最新上市状态，需精确股票代码时可调用 `python <skill_dir>/scripts/check_ipo.py --lookup "<公司名>"`（午盘模式不阻塞）。
3. **处理脚本返回的 `ipo_alerts`（防映射表过时闭环）**：
   - 检查 `fetch_intel.py` 输出的 `ipo_alerts`；若非空，先做语义核验（确认候选代码确实是该 AI 公司而非同名无关股，必要时联网确认）：
     - **确认为新上市**：自动更新 [industry_map.md](./references/industry_map.md)（将该实体从「未上市 / 生态观察」移入正式上市行并附股票代码）并从 [watchlist.json](./resources/watchlist.json) 的 `unlisted_watchlist` 移出，同时在简报末尾用一行记录 `🆕 映射表已自动更新：...`。
     - **确认为同名假阳性**：运行 `python <skill_dir>/scripts/check_ipo.py --dismiss "<实体名>" "<股票代码>"` 写入忽略表，避免后续反复告警。
4. **确定性比对国内信息差**：直接拿每条 P0 与脚本返回的 `domestic_wire_snapshot` 比对时间与内容，判定为：
   - `🔴 高信息差`（海外已发、国内电报未见覆盖）
   - `🟡 部分扩散`（国内有滞后或遗漏关键量化细节）
   - `🟢 已充分发酵`（国内 7x24 已完整播报）

### 第 4 步：输出交易实战简报
直接向用户输出结构清晰、便于 30 秒扫完的实战简报（中文）：

- **午盘模式 (`midday`) 必带顶部一行结论**：
  `⚡ 13:00 开盘前结论：【有 / 无】高信息差新催化（一句话点明核心事件及所属环节，或确认风平浪静）`
- **盘前模式 (`premarket`) 必带隔夜风向标**：
  按「上游算力 / 中游云与模型 / 下游应用与机器人 / 中概」分块一行汇总 `us_market_pulse`。
- **主体结构**：
  1. **🔥 P0 重大突发 / 辟谣与多源实锤**（若无则明确写「本窗口无 P0 级新增突发」，不要强行凑数）：
     - **[信息差标签] [环节标签：上游算力 / 中游模型 / 下游应用] 标题（中文精准概括）**
     - **一手来源与时间**：`媒体名 (Tier)` · `YYYY-MM-DD HH:MM 北京时间`（距今 X 分钟）· [原文链接](url)（若有多源印证一并列出）
     - **核心事实**：2–3 句讲清谁、做了什么、涉及年份/金额/模型或芯片型号/商业化指标。
     - **国内信息差**：对比国内电报快照的具体情况（如“国内电报暂未检索到”或“华尔街见闻于 XX:XX 转述，滞后 XX 分钟”）。
     - **产业链多空映射**（参考 [industry_map.md](./references/industry_map.md)，严格执行**精简两层式 + 实体守恒**）：
       - **核心直击（原文点名）**：写完「核心事实」后逐一对照其中出现的每一个公司、芯片、模型或子业务，必须 **100% 全部落入**此处的利好/承压名单，禁止遗漏——已上市附代码（如 `燧原科技 688801`）、大厂子业务附上市母公司（如 `平头哥 → 阿里巴巴 9988.HK`）、未上市标明 `未上市/生态链`（如 `华为昇腾生态(未上市)`）。
       - **板块扩散（上下游联动）**：再补充同环节及上下游弹性方向/代表标的，明确与原文点名主体分层。
  2. **📌 P1 重点跟踪**（按「上游算力 / 中游大模型 / 下游 AI 应用」精简列出：时间 + 媒体 + 一句话中文要点 + 方向，控制在 4–8 条内）。
  3. **🔗 今日主线串联**（仅 `postmarket` 模式输出，汇总当日盘前→午盘→盘后同一核心事件的演进与官方回应）。
  4. **📊 抓取与降噪统计**（一行简述：扫描海外原始条数、上/中/下游候选分布、过滤噪音数、跳过已读数、国内电报对照数、异常信源提示；若本轮自动更新了映射表，另起一行附 `🆕 映射表已自动更新：...`）。

### 第 5 步：追加每日归档并提交已读状态（两阶段提交）
1. 将本次简报按分节标题（如 `## 【午盘休市】HH:MM 简报`）追加写入脚本返回的 `meta.report_file`（默认为当前工作区 `reports/YYYY-MM-DD.md`，目录不存在时自动创建）。
2. 在确认简报已生成后，运行本地状态提交脚本 [mark_seen.py](./scripts/mark_seen.py)（纯本地文件操作，无需联网）：
   `python <skill_dir>/scripts/mark_seen.py`

## 维护关注清单
内置默认配置位于 [watchlist.json](./resources/watchlist.json)（随 Skill 一起移植）。如需修改关注的公司、模型/应用方向、芯片型号、媒体黑名单、代理或 `FINNHUB_API_KEY`，直接编辑该文件即可；若希望在特定项目单独覆盖，也可以在项目根目录放置 `config/watchlist.json`（脚本会自动优先读取）。
