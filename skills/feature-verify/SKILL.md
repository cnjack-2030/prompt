---
name: feature-verify
description: Build, execute, or maintain a behavioral Feature Map and end-to-end self-verification loop (including macOS Apple container / Linux docker isolated infra bootstrap) so agents verify real runtime behavior instead of guessing or relying on string-match tests.
---

# 端到端自验证与 Feature Map 闭环

严格遵循 [AGENTS.md](../../AGENTS.md) 与 [代码编写.md](../../代码编写.md) 实证要求，解决“没有自验证闭环时人类被迫当验证器、前端靠静态字符串匹配造假绿灯、容器未起导致静默跳过”三类根因瓶颈。

## 三类触发分支

- **`create`（建图与造验证入口）**：项目尚无 `Feature Map` 或缺少跨平台隔离容器测试入口时执行。
- **`verify`（端到端运行态自证）**：改完前端交互、API 链路、后台任务或修缺陷后，按真实用户入口跑实证并留证。
- **`maintain`（随改动同步防漂移）**：改动路由、页面入口、DOM 标识或测试设施端口后，同步核验 `Feature Map` 零漂移。

## 执行步骤

### 分支 1：`create`（建设 `Feature Map` 与容器自举）

1. **盘点真实入口**：扫描路由定义、CLI 子命令、API 契约与核心页面组件，梳理用户可达子功能清单。
2. **编写精简行为级 `Feature Map`**（位置沿用项目约定，无约定时置 `docs/feature-map.md` 并接入目录 `README.md`）：
   - 每项仅保留 4 个可核验字段：`子功能`、`用户入口（路由/命令/快捷键）`、`稳定定位标识与实证断言（DOM 属性、API 状态码、真实数据面副作用）`、`已知坑点`。
   - 禁止写入样式细节或换到任意项目都成立的空话。
3. **补齐跨平台隔离基础设施自举脚本**：
   - 按 [AGENTS.md](../../AGENTS.md#工具链与运行时) 适配 Linux `docker` 与 macOS Apple `container` CLI（使用前核实 `container --version` 与 `container system status`）。
   - 仅操作 `<project>-ci-*` 隔离前缀资源与 `127.0.0.1` 独立高位端口，禁止触碰宿主机其他容器。
   - 校验本地门禁脚本禁止用 `2>/dev/null` 吞错跳过容器环境加载（可运行 [contract_lint.py](../../scripts/contract_lint.py) 核验）。

### 分支 2：`verify`（执行运行态自证）

1. **实例归属与新鲜度预检（Fail-Fast）**：
   - 先核对被测构建产物时间、监听端口、进程路径与数据目录归属当前工作区；确认不了立即停报，禁止对错实例或旧产物下结论。
2. **启动依赖并按问题形态留证**：
   - 拉起或确认 `<project>-ci-*` 隔离数据面容器就绪，容器不可用直接失败退出，绝不静默降级跳过。
   - 按形态取证并脱敏存 `.tmp/verify/`：静态页面布局留截图，时序/滚动/流式问题留连续画面或时序日志，后端/队列/任务副作用核验数据库、缓存与对象存储真实状态。
3. **完成标准**：给出可复现命令、真实前后观察结果与 `.tmp/verify/` 证据路径；禁止以仅编译通过或静态源码正则匹配代替行为验证。

### 分支 3：`maintain`（同步维护防漂移）

1. 对比本次变更的路由、接口、页面控件或容器端口与 `Feature Map` 逐项核对；
2. 同步更新失效路径、新增入口与坑点记录，并跑一次受影响入口的定向 `verify` 确认零漂移。

## 异常、重试与回滚

- **异常处理**：容器守护进程未运行、端口被非本项目容器占用或无可用浏览器时，打印精确诊断与修复命令后非零退出。
- **失败重试**：容器健康探活指数退避最多重试 `3` 次（上限 `30s`）；同一交互或业务断言连续失败 `2` 次立即停手查根因，禁止盲点重试。
- **回滚机制**：全部临时截图、追踪与日志放 `.tmp/verify/`，测试退出自动关闭本轮拉起的临时服务与隔离测试数据，零污染正式数据与宿主机容器。

## 人工介入条件

- 需要访问真实支付沙箱、外部付费服务或生产环境凭据；
- 需要授予 macOS 系统级权限（如录屏、辅助功能）或启动停机的宿主机系统服务；
- 变更已确认公开契约、权限边界或生产部署拓扑。
