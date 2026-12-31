# 常用 Skill

本清单收录跨项目按需选装的**精选外部一手 Skill**，定位与 [常用短提示.md](常用短提示.md) 互补：只留高信任官方或核心维护者源，不把第三方源码拷入本仓，也不写易过期的 Star 数与总数。

- 本仓库自带的 4 个流程薄壳 Skill（原位引用、不复制）见 [skills/README.md](skills/README.md)。
- 引入任何外部 Skill 后，通用安全、授权与脱敏红线仍以 [AGENTS.md](AGENTS.md) 为底线。

## 装配红线

- **控常驻规模**：全局常驻 Skill 宜控制在 `≤ 10` 个，其余按项目或按技术栈临时装，防止上下文膨胀与触发词互抢。
- **只补短板与真工具**：优先引入弥补模型知识滞后（新版 SDK/API）、硬视觉量化约束或绑定确定性工具（MCP/CLI）的技能，不装泛泛而谈的常识提示词。
- **禁方法论双轨并装**：已启用本仓 [AGENTS.md](AGENTS.md) 与 [flow/README.md](flow/README.md) 编排的项目，避免整包并装同类全流程框架（如 `obra/superpowers` 全套），防止多套流程规则与分支守卫打架。
- **先验源后清理**：引入前核实一手仓库、许可与所需凭据；项目级装配优先写入目标仓而非塞进全局，用完及时清理并用 [doc_lint.py](scripts/doc_lint.py) 排查同仓触发重叠。

## 速查

- **通用常驻候选（跨技术栈高频）**：
  - [浏览器运行态调试](#浏览器运行态调试)：`ChromeDevTools/chrome-devtools-mcp` — 真实 Chrome 抓 Trace、LCP、内存泄漏、无障碍与网络瀑布。
  - [前端反平庸设计](#前端反平庸设计)：`google-gemini/demolab` + `vercel-labs/agent-skills` — 反 AI 模板味视觉规范与 Web 界面审查。
  - [深度调研与可视化](#深度调研与可视化)：`google-gemini/demolab` — 并行多源查证报告与减法美学 SVG/图表渲染。
  - [办公文档与 Skill 检索](#办公文档与-skill-检索)：`anthropics/skills` + `vercel-labs/skills` — 文档读写、MCP/Skill 制作与生态检索。
- **按项目与技术栈选装（仅在对应项目引入）**：
  - [Vue 与 Vite 前端栈](#vue-与-vite-前端栈)：`antfu/skills` — 契合本仓默认 Vue/Vite/Nuxt/Pinia/pnpm 前端栈。
  - [React 与 Vercel 前端栈](#react-与-vercel-前端栈)：`vercel-labs/agent-skills` — React/Next.js/React Native 性能与组件组合实践。
  - [Stitch 设计到代码](#stitch-设计到代码)：`google-labs-code/stitch-skills` — Google Stitch 双向设计稿提取与前端代码生成。
  - [Gemini API 与多模态](#gemini-api-与多模态)：`google-gemini/gemini-skills` — 最新 Gemini API、Live 音视频流、RAG 与 Genie 4 开发。
  - [Google Cloud 与 Rust 迁移](#google-cloud-与-rust-迁移)：`google/skills` + `google/agents-cli` — GCP 云架构、ADK 智能体与遗留代码迁 Safe Rust。
  - [移动端与 Firebase](#移动端与-firebase)：`android/skills`、`flutter/agent-plugins`、`dart-lang/skills`、`firebase/agent-skills`。
  - [Workspace 与地图平台](#workspace-与地图平台)：`@googleworkspace/gwscli`、`googlemaps/agent-skills`。

## 通用常驻候选

### 浏览器运行态调试

- **一手来源**：[ChromeDevTools/chrome-devtools-mcp](https://github.com/ChromeDevTools/chrome-devtools-mcp)（Google Chrome DevTools 官方）
- **核心技能**：`chrome-devtools`、`chrome-devtools-cli`、`debug-optimize-lcp`、`memory-leak-debugging`、`a11y-debugging`、`cookie-debugging`、`inspect-in-devtools`
- **适用与边界**：Web 运行态排障、性能 Trace 拆分、弱网与 CPU 降频复测、无障碍与鉴权 Cookie 诊断；纯单元测试或无浏览器需求的后端项目无需装配。
- **前提依赖**：本机安装 Node.js LTS 与 Chrome，配置 `chrome-devtools-mcp`（MCP 或全局 CLI）；默认开启匿名使用统计，可加 `--no-usage-statistics` 关闭。
- **装配方式**：按目标客户端执行插件安装或全局装 CLI，并与本仓 [feature-verify](skills/feature-verify/SKILL.md) 联动：

```sh
# 仅 CLI 控制浏览器（不依赖 MCP 时）
npm i -g chrome-devtools-mcp@latest

# Claude Code / Codex 插件安装示例
# claude: /plugin marketplace add ChromeDevTools/chrome-devtools-mcp
# codex:  codex plugin marketplace add ChromeDevTools/chrome-devtools-mcp
```

### 前端反平庸设计

- **一手来源**：[google-gemini/demolab](https://github.com/google-gemini/demolab)（Google Gemini 团队）、[vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills)（Vercel 官方）
- **核心技能**：`gemini-frontend-design`（整站审美、字号/字体纪律与视觉验收）、`web-design-guidelines`（Web 界面交互与可访问性审查）
- **适用与边界**：新建落地页、独立 Web 应用界面或做设计评审时按需激活；已锁定严格组件库规范的纯后台 CRUD 表单谨慎覆写样式。
- **装配方式**：

```sh
npx skills add google-gemini/demolab --skill gemini-frontend-design
npx skills add vercel-labs/agent-skills --skill web-design-guidelines
```

### 深度调研与可视化

- **一手来源**：[google-gemini/demolab](https://github.com/google-gemini/demolab)（Google Gemini 团队）
- **核心技能**：`deep-research`（并行子代理多源查证与一手引用合成）、`research-visuals`（基于核验数据生成减法美学 HTML/SVG 图表与剖面图）
- **适用与边界**：复杂技术选型、行业对比与带数据图表的长报告；简单单点事实查询勿触发（在遵守本仓禁自动派发子代理规则时需先获用户授权）。
- **前提依赖**：`research-visuals` 渲染独立 HTML/SVG 需本机 headless Chrome，生成透明抠图/插图时需 Nano Banana 3 图像工具或 `GEMINI_API_KEY`。
- **装配方式**：

```sh
npx skills add google-gemini/demolab --skill deep-research
npx skills add google-gemini/demolab --skill research-visuals
```

### 办公文档与 Skill 检索

- **一手来源**：[anthropics/skills](https://github.com/anthropics/skills)（Anthropic 官方）、[vercel-labs/skills](https://github.com/vercel-labs/skills)（`npx skills` 官方）
- **核心技能**：`docx`、`pdf`、`pptx`（结构化文档读写与版面核验）、`mcp-builder`、`skill-creator`、`find-skills`（从 [skills.sh](https://skills.sh/) 检索并核查外部技能）
- **适用与边界**：仅按实际需要挑单个技能安装，避免把整仓库艺术/演示类技能全部装入全局。
- **装配方式**：

```sh
npx skills add vercel-labs/skills --skill find-skills
npx skills add anthropics/skills --skill docx --skill pdf --skill pptx
npx skills add anthropics/skills --skill mcp-builder
```

## 按项目与技术栈选装

### Vue 与 Vite 前端栈

- **一手来源**：[antfu/skills](https://github.com/antfu/skills)（Vue / Vite / Nuxt 核心维护者 Anthony Fu）
- **核心技能**：`vite`、`nuxt`、`pinia`、`nitro`、`pnpm`、`unocss`
- **适用与边界**：直接匹配本仓 [AGENTS.md](AGENTS.md#默认技术栈仅立项或涉及对应栈时按需参考) 默认 Vue 3 + TypeScript + Vite + Nuxt UI + Pinia 前端栈；只挑项目实际用到的包，不装其个人 PR/仓库治理技能以免与本仓规范重叠。
- **装配方式**：

```sh
npx skills add antfu/skills --skill vite --skill nuxt --skill pinia --skill pnpm
```

### React 与 Vercel 前端栈

- **一手来源**：[vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills)
- **核心技能**：`react-best-practices`、`composition-patterns`、`react-native-skills`、`react-view-transitions`、`deploy-to-vercel`、`vercel-optimize`
- **适用与边界**：仅用于 React / Next.js / React Native 或部署到 Vercel 的项目。
- **装配方式**：

```sh
npx skills add vercel-labs/agent-skills --skill react-best-practices --skill composition-patterns
```

### Stitch 设计到代码

- **一手来源**：[google-labs-code/stitch-skills](https://github.com/google-labs-code/stitch-skills)（Google Labs 官方）
- **核心技能**：分 `stitch-design`（`code-to-design`、`extract-design-md`、`generate-design`）、`stitch-build`（`react-components`、`react-native`、`shadcn-ui`、`remotion`）与 `stitch-utilities`（`design-md`、`taste-design`、`stitch-loop`）
- **前提依赖**：必须先配置 Stitch MCP Server（`https://stitch.googleapis.com/mcp`）与 Stitch API Key（密钥仅存全局配置或环境变量，严禁入库）。
- **装配方式**：

```sh
npx skills add google-labs-code/stitch-skills --list
```

### Gemini API 与多模态

- **一手来源**：[google-gemini/gemini-skills](https://github.com/google-gemini/gemini-skills)（Google Gemini 官方）
- **核心技能**：`gemini-api-dev`（Interactions/Decisions API 与 Python/TS SDK）、`gemini-embeddings-rag`、`gemini-live-api-dev`（实时双向音视频流）、`gemini-omni-flash-api`、`genie-4-live-world`、`gemini-api-cli`
- **适用与边界**：接入最新 Gemini SDK 与多模态能力防旧 API 幻觉；Antigravity 用户亦可在「Build with Google」插件架直接启用。
- **装配方式**：

```sh
npx skills add google-gemini/gemini-skills --skill gemini-api-dev
```

### Google Cloud 与 Rust 迁移

- **一手来源**：[google/skills](https://github.com/google/skills)（Google 官方总库）、[google/agents-cli](https://github.com/google/agents-cli)（ADK 智能体 CLI 与技能）
- **核心技能**：
  - 跨云通用亮点：`migrate-to-rust`（分析并将 C/C++/Fortran/Java/Python/Shell 遗留仓迁移为 Safe Rust 含 PGO 调优）、`dpop-adoption`、`sign-in-with-google-web`；
  - GCP 与智能体：`google-cloud-developer` / `sre` / `data-agent-kit` 插件，以及 BigQuery、GKE、Cloud Run、AlloyDB、Spanner、IAM/SecOps、Well-Architected 6 大支柱技能；ADK 脚手架、评测与观测技能。
- **适用与边界**：**切忌全量安装整个 `google/skills`**，务必用交互列表或按具体技能名精确选取。
- **装配方式**：

```sh
npx skills add google/skills --skill migrate-to-rust
npx skills add google/skills --list
```

### 移动端与 Firebase

- **一手来源**：[android/skills](https://github.com/android/skills)、[flutter/agent-plugins](https://github.com/flutter/agent-plugins)、[dart-lang/skills](https://github.com/dart-lang/skills)、[firebase/agent-skills](https://github.com/firebase/agent-skills)
- **核心技能**：
  - Android（专攻评测短板）：`r8-analyzer`、`anr-audit-and-fix`、`bitmap-memory-analyzer`、`agp-9-upgrade`、`migrate-xml-views-to-jetpack-compose`、`navigation-3`、`litert-lm`、`play-policy-insights`；
  - Flutter / Dart：`flutter-fix-layout-issues`、`flutter-add-integration-test`、`dart-fix-runtime-errors`、`dart-use-ffigen`；
  - Firebase：`firebase-security-rules-auditor`、`firebase-firestore`、`firebase-crashlytics`、`firebase-ai-logic-basics`。
- **装配方式**：

```sh
# Android（需 Android CLI）
android skills add r8-analyzer --project=.

# Dart 与 Firebase（按需筛选）
npx skills add dart-lang/skills --list
npx skills add firebase/skills --list
```

### Workspace 与地图平台

- **一手来源**：官方 Google Workspace CLI `@googleworkspace/gwscli`（说明见 [googleworkspace/cli](https://github.com/googleworkspace/cli) 顶部迁移指引）、[googlemaps/agent-skills](https://github.com/googlemaps/agent-skills)
- **适用与边界**：自动化操作 Gmail/Drive/Calendar/Sheets/Docs（需配置 OAuth 凭据与最小权限范围）或开发 Google Maps 地图/路线/环境 API 功能。
- **装配方式**：

```sh
npm install -g @googleworkspace/gwscli
npx skills add googlemaps/agent-skills
```

## 日常维护命令

```sh
# 检索生态已有技能（安装前先查安装量与一手来源）
npx skills find <关键词>

# 项目级安装（默认落当前项目 .agents/skills/，不污染全局）
npx skills add <owner/repo> --skill <skill-name>

# 全局安装（仅限跨项目高频常驻技能）
npx skills add <owner/repo> --skill <skill-name> -g

# 定期更新并清理已废弃技能
npx skills update
```
