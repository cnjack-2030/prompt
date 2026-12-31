---
name: retro-harden
description: Run lightweight immediate retrospective when the same error/rework occurs >= 2 times or review corrections repeat in a task, or route to full post-round optimization and hardening when recurring_defects is non-empty, rework rate exceeds 25%, or CI repeatedly fails. Do not use for one-off bug fixes or normal feature implementation.
---

# 高频缺陷复盘与门禁下沉

严格遵循 [AGENTS.md](../../AGENTS.md) 的四级下沉阶梯（`架构与目录边界 > 类型与静态检查 > 行为测试与运行态自证 > 文字规则`），只沉淀可验证硬资产或删减冗余文本，禁止产出检讨散文或无门禁“经验文档”。

## 两档模式与触发分界

- **轻量即时复盘（单次任务内快速止血）**：
  - **触发条件**：单次任务同类报错或返修 `≥ 2` 次，或当次对话出现重复纠偏。
  - **执行动作**：
    1. 定位本次重复踩坑的最小硬资产落点（优先回归测试、`.arch-rules.json` 规则或 `Feature Map` 坑点）；
    2. 已获写授权且不触及红线时直接落地并跑通对应验证（门禁类附最小反例实测非零退出码并零残留清理）；
    3. 未获写授权时仅输出最小方案；处于流水线控制面内时调用 `flow_ctl.py defect --kind recurring_defect --item <摘要>` 登记待办。
- **重型阶段自进化（系统下沉与提速清淤）**：
  - **触发条件**：满足以下任一项即转入重型路径：
    - `flow_ctl.py telemetry` 检出未消费的 `recurring_defects` 或 `hardening_candidates`；
    - 本轮任务卡返修率 `> 25%`，或连续 `2` 次以上 CI 失败；
    - 跨会话或跨 PR 反复出现同类纠偏，或测试套件显著变慢、Flaky 频发。
  - **执行动作**：直接按 [提速与进化](../../flow/提速与进化.md) 完整执行 `5A–5D`（优先消费 `5C` 四级下沉、反例实证四联闭环与文本瘦身，按需联动 `5A` 遥测提速、`5B` 测试清淤与 `5D` 历史转 Eval）。

## 人工介入条件

触及新增或替换外部依赖、删除既有有效测试或代码、调整已确认业务需求/权限/资金逻辑、大规模架构重排或 Git 发布操作时，立即停报请示（流水线控制面内经 `flow_ctl.py queue add` 挂起）。
