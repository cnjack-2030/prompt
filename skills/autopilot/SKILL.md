---
name: autopilot
description: Run an authorized, bounded end-to-end engineering pipeline (align, design, preflight, code, audit, evolve) governed by flow_ctl.py and the L0-L3 autonomy ladder while preserving hard human approval queues. Do not use for small single-file edits, ad-hoc Q&A, or unauthorized runs.
disable-model-invocation: true
---

# 全流程自动编排入口

本 Skill 是 [全流程总控](../../flow/总控协议.md) 与 [flow_ctl.py](../../scripts/flow_ctl.py) 的薄触发入口，仅在用户显式授权时启动。所有放手准入标准、双盲实锤门禁、永久人工红线与熔断回滚规则以 [全流程总控](../../flow/总控协议.md) 为唯一事实源。

## 启动前四步确认

1. **确认任务路径与起止阶段**：
   - 绿地或新需求全链：`design,preflight,code,audit,evolve`（`L1` 业务口径由用户拍板后再放手后半段）；
   - 存量接手或大重构全链：`align,design,preflight,code,audit,evolve`（先完成人机架构对齐再放手）；
   - 指定区间（如仅后半段无人值守）：`code,audit,evolve`。
2. **确认前置授权清单**：放手级别（`L0`/`L1`/`L2`/`L3`）、专用工作分支名（`L1–L3` 禁主分支）、时长与轮次预算、隔离分支原子提交授权，以及 `L3` 白名单路径与自动回滚命令。
3. **运行确定性准入体检**：
   - 执行 `python3 <本仓库>/scripts/flow_ctl.py doctor --repo . --mode <main|branch> --level <L0..L3>`（原生边界可加 `--arch-boundary native`）；
   - 未通过硬准入时自动降级或拒绝开启无人值守，禁止无证跳级。
4. **初始化或续跑控制面**：
   - 首次运行执行 `flow_ctl.py init --repo . --stages <阶段列表> --mode <mode> --level <level>`（`L3` 必填 `--l3-path <路径...>`）；
   - 已存在未完结 `.tmp/flow_state.json` 时先执行 `flow_ctl.py verify-workspace` 确认无外部变动再续跑。

## 端到端串联执行

按 [flow/README.md](../../flow/README.md) 顺序逐阶段推进，每阶段进出均经 `flow_ctl.py stage` 校验：

- `align` → [架构对齐](../../flow/架构对齐.md)
- `design` → [需求与设计](../../flow/需求与设计.md)
- `preflight` → [门禁与自证](../../flow/门禁与自证.md)
- `code` → [并发编码](../../flow/并发编码.md)
- `audit` → [对抗终审](../../flow/对抗终审.md)
- `evolve` → [提速与进化](../../flow/提速与进化.md)

命中永久人工红线时一律 `flow_ctl.py rollback` 并经 `flow_ctl.py queue add` 挂入异步审批队列，仅锁定依赖分支、其余无关分支不停摆。收口时执行 `flow_ctl.py finish`（若无挂起项）并生成 `.tmp/flow_brief.md` 脱敏晨报交付。
