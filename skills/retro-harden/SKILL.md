---
name: retro-harden
description: Run lightweight immediate retrospective when the same error/rework occurs >= 2 times or review corrections repeat in a task, or full post-round hardening when recurring_defects is non-empty, rework rate exceeds 25%, or CI repeatedly fails.
---

# 高频缺陷复盘与门禁下沉

严格遵循 [AGENTS.md](../../AGENTS.md) 与 [工程硬化.md](../../工程硬化.md) 的四级下沉阶梯和反例实证闭环，把“靠审查反复提醒的软规则”压缩为“让 CI 变红的确定性门禁”。

## 两档模式、触发分界与完成标准

- **原则底线**：仅沉淀硬资产（架构边界、静态检查、回归测试、`Feature Map` 坑点）或删减冗余规则，禁止产出检讨散文或无门禁自动累积的“经验/记忆文档”。
- **轻量即时复盘（单次任务内快速止血）**：
  - **触发分界**：单次任务同类报错或返修 `≥ 2` 次，或当次对话出现重复纠偏（不涉及全仓排查）。
  - **完成标准**：给出根因归类；在已获写授权范围内直接补齐 `1` 处最小硬资产（如回归测试、`.arch-rules.json` 规则或 `Feature Map` 坑点）并通过对应验证，未获写授权时仅输出最小下沉方案或记入 `.tmp/` 硬化待办。
- **重型阶段硬化（阶段收口系统下沉）**：
  - **触发分界**：满足以下任一项即触发：
    - `.tmp/**/task_plan.json` 或 `.tmp/code_audit_ledger.md` 中 `recurring_defects` 新增至少 `1` 条；
    - 本轮任务卡返修率超过 `25%`，或连续 `2` 次以上推送后 CI 失败；
    - `.tmp/doc_ledger.md` 存在 `hardening_candidates`；
    - 跨多次 PR 评审或跨会话反复出现同类纠偏意见。
  - **完成标准（重型档全部达成才算完成）**：
    - 全部历史台账、`fix:` 提交与失败日志已完成聚类，并落盘 `.tmp/hardening_report.md`；
    - 至少落定 `1` 条带合成反例实证的机械门禁或公共原语收口（无真实高频缺陷时显式声明 `No hardening needed`）；
    - 新增门禁已接入本地统一验证脚本与 CI 同一入口，且基线全量零误报。

## 执行步骤

### 轻量即时复盘路径

1. 按四级下沉阶梯（`架构与目录边界 > 类型与静态检查 > 行为测试与运行态自证 > 文字规则`）定位本次重复踩坑的最小可验证落点；
2. 已获写授权且不触及下方人工介入条件时，落地该最小硬资产并跑通对应验证（门禁类附最小反例验证）；未获写授权时只输出方案或记入 `.tmp/` 硬化待办，免跑全仓重型流程。

### 重型阶段硬化路径

1. **只读取证与漂移巡检**：
   - 运行 [sync_workspace_rules.py](../../scripts/sync_workspace_rules.py) `--target <当前仓>`、[contract_lint.py](../../scripts/contract_lint.py) `--root <当前仓>` 与 [arch_lint.py](../../scripts/arch_lint.py) `--root <当前仓>`，盘点规则漂移、架构边界缺口与未消费的高频缺陷。
   - 汇总 `.tmp/**/task_plan.json` 的 `recurring_defects`、`.tmp/*ci_failed*.log`、近期 `git log --grep="fix"` 与跨会话/跨 PR 重复纠偏记录，按根因合并为不超过 `5` 个缺陷类。
2. **按四级下沉阶梯定方案**：
   - 严守 [工程硬化.md](../../工程硬化.md) 优先级：`架构与目录边界 > 类型与静态检查 > 行为测试与运行态自证 > 文字规则`。
   - 凡需跨模块反复提醒同一做法的（如 5 个模块重复解包或鉴权），优先收口为唯一公共原语并用静态检查阻断绕过调用。
3. **实施门禁与反例实证四联闭环**：
   - 按 [工程硬化.md](../../工程硬化.md) 执行「登记 `pending_counterexamples` → 构造最小反例并验证非零退出码与修复指引 → 清理反例核验零残留 → 全量基线零误报」。
   - 将本地检查脚本与 CI workflow 绑定到同一权威入口命令，消除本地绿、远端红的口径裂口。
4. **文本瘦身与终验**：
   - 对照 `enforcement_table` 备份并删除已被机械门禁完整封死的文字规则；
   - 运行项目格式化、静态检查、文档校验与测试套件，确认 `pending_counterexamples` 为空后汇报。

## 异常、重试与回滚

- **异常处理**：存量违规过多无法一次清零时，先对新增与变更范围启用 `--diff-base` 或 `--changed-only` 增量拦截，存量登记拆分清零计划。
- **失败重试**：单条规则实现或反例验证失败 `2` 次时，先复盘是否下沉层级选错；满 `3` 次放弃并记入 `deferred_items`，严禁留存半成品误报门禁。
- **回滚机制**：删改文档前备份至 `.tmp/hardening_archive/`，反例临时修改按 `pending_counterexamples` 精确还原；规则代码保持独立变更，出误报时单次还原。

## 人工介入条件

触及以下任一项立即停报，按 [AGENTS.md](../../AGENTS.md#决策分流) 附不能自主定论的原因与推荐交用户审批：
- 新增或替换外部依赖（如引入新三方 linter）；
- 调整已确认业务需求、权限模型、资金逻辑或破坏性公开契约；
- 跨模块大规模架构重排，或执行 Git 提交、推送与合并。
