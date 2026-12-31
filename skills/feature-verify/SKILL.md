---
name: feature-verify
description: Build, execute, or maintain a behavioral Feature Map and end-to-end self-verification loop (including macOS Apple container / Linux docker isolated infra bootstrap) so agents verify real runtime behavior instead of guessing or relying on string-match tests. Do not use for pure unit tests, static linting, or doc-only changes.
---

# 运行态自验证与 Feature Map 闭环

严格遵循 [AGENTS.md](../../AGENTS.md) 与 [门禁与自证](../../flow/门禁与自证.md)，确保代理以真实运行态副作用和可观测终态自证，彻底消除“人工当验证器、静态字符串假绿灯、容器未起静默跳过”。

## 三类触发分支

- **`create`（建图与造入口）**：项目尚无 `Feature Map` 或缺少跨平台隔离容器测试入口时，按 [门禁与自证](../../flow/门禁与自证.md) 步骤 3–4 建设并跑通正反冒烟。
- **`verify`（端到端运行态自证）**：修缺陷前只读复现，或改完前端交互、API 链路与后台任务后按真实入口验证并留证。
- **`maintain`（随改动同步防漂移）**：改动路由、入口、DOM 标识或测试端口后同步核验 `Feature Map` 零漂移。

## `verify` 执行清单

1. **实例归属与新鲜度预检（Fail-Fast）**：
   - 核对被测构建产物时间、监听端口、进程路径与数据目录归属当前工作区，确认不了立即停报。
2. **隔离设施与按形态留证**：
   - 拉起 `<project>-ci-*` 隔离容器（Linux 用 `docker`，macOS 用 Apple `container` CLI 且先核验 `container system status`），容器异常直接非零退出；
   - 静态页面布局留截图，时序/滚动/流式问题留连续画面或时序日志，后端与队列验数据库/缓存/对象存储真实状态，脱敏存 `.tmp/verify/`；
   - Web 前端与性能验证优先复用已接入的浏览器工具（如 `chrome-devtools-mcp` / `chrome-devtools` CLI 或 Playwright），抓取真实 Trace、Console/Network 错误及弱网或 CPU 降频复测，无浏览器环境时明示未验；
   - 流式输出与异步任务须轮询可观测终态，禁止用固定 `sleep` 判定完成；
   - 命中已登记 `性能与资源预算` 路径时按同口径单变量实测，超预算及波动冗余即判失败。
3. **异常、重试与清理**：
   - 容器探活指数退避最多 `3` 次（上限 `30s`），同一业务断言连败 `2` 次立刻停手查根因；
   - 退出自动关闭临时服务并清理临时数据，零污染正式数据与宿主机容器。

## `maintain` 同步与人工介入

- 每次改路由、入口或控件后对照源码同步更新 `Feature Map` 并定向重跑 `verify`，禁止为过关静默放宽性能预算。
- 涉及真实支付沙箱、外部付费服务、生产凭据、系统级授权或变更公开契约时立即停报请示。
