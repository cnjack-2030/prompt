# 代理工作提示词库

本仓库提供一套端到端、可机械验证的 AI 工程编排系统：由 **1 份通用基座 + 1 套确定性控制面脚本 + 1 条 6 阶段闭环流程 + 4 个薄壳 Skill + 2 份日常速查（短提示与外部 Skill）+ 8 套零依赖脚本** 组成。

- **设计北极星**：以提高质量为目标，以完全放手为最终目的。
- **放手路径**：不靠降低标准或放松审批，而靠确定性状态控制面、事前架构防呆、运行态机械自证、对抗辩护反误杀、遥测提速清淤与缺陷自动下沉持续压缩人工盯梢半径。
- **不变底线**：资金计费、鉴权密钥、不可逆数据变更、破坏性公开契约、外部依赖变更、删除既有代码或测试、未授权主干发布永久保留人工审批红线。

## 自动选择

用户提出任务或直接说出标题时，AI 按以下规则处理：

- **先读规范**：遵守 [AGENTS.md](AGENTS.md)（不要自行复制到目标仓）；目标仓自有规范并存时冲突以目标仓为准，授权与安全取更严格一方。
- **小任务走快车道**：说出 [常用短提示.md](常用短提示.md#速查) 中标题时直达执行；未说出标题的小任务选最贴切一条（标明“仅用户点名触发”除外），说明所选条目后按其完成标准推进。
- **中大型或端到端任务走主流程**：
  - 涉及存量大型架构摸底、多篇文档定稿、开工预硬化、多卡并发实现、全仓对抗终审或系统提速硬化时，推荐 [flow/README.md](flow/README.md) 中对应阶段或全链；
  - 启动前说明是否派子代理、改文件与原子提交，获用户明确同意后由 [flow_ctl.py](scripts/flow_ctl.py) 托管启动。
- **补全占位符与拿不准不改**：上下文可查清的自行补全，缺关键信息才问；两条皆通时先选不改项目文件的那条，无贴切模板则只按 `AGENTS.md` 执行。
- **脚本直跑、产物留目标仓**：优先用目标仓既有校验脚本或 CI，否则按绝对路径调用本仓库 `scripts/`；改动与 `.tmp/` 一律落在目标仓，本仓库只读。

在其他项目中使用时，对 AI 说：

```text
先读 <本仓库路径>/README.md，按里面的规则选流程或短提示。
我要做的是：<一句话说明>
```

## 系统全景

1. **通用基座**：[AGENTS.md](AGENTS.md) — 工程规范、授权边界、决策分流、文档与代码测试标准（跨仓同步唯一事实源）。
2. **端到端闭环流程**：[flow/README.md](flow/README.md) — 唯一权威全生命周期闭环，共用 [总控协议.md](flow/总控协议.md) 与 [flow_ctl.py](scripts/flow_ctl.py)：
   - `align`：[架构对齐.md](flow/架构对齐.md) — 存量大型项目增强版层层递进架构摸底与架构边界落盘；
   - `design`：[需求与设计.md](flow/需求与设计.md) — 需求澄清、四层 DAG 锁稿与 6 类硬契约 3 轮红蓝全量终验；
   - `preflight`：[门禁与自证.md](flow/门禁与自证.md) — 本地等价 CI、跨平台隔离容器自举、`Feature Map` 与正反冒烟；
   - `code`：[并发编码.md](flow/并发编码.md) — 差距盘点、零重叠 DAG 并发实现、双盲变异验收与 `merge_gate` 合拢；
   - `audit`：[对抗终审.md](flow/对抗终审.md) — A/B/C 横切盲审、显式辩护者防误杀、快照批修与分级回归终审；
   - `evolve`：[提速与进化.md](flow/提速与进化.md) — 遥测提速、10x/30 天证据测试清淤、四级下沉瘦身与历史转 Eval。
3. **日常快车道**：[常用短提示.md](常用短提示.md) — 日常单点高频任务短提示（含架构审查、提速清淤、学以致用、突破瓶颈等）。
4. **可复用 Skill**：[skills/README.md](skills/README.md) — 面向平台发现的 4 个本仓薄壳入口（`autopilot`、`feature-verify`、`retro-harden`、`skill-eval`，原位引用）。
5. **精选外部 Skill 速查**：[常用Skill.md](常用Skill.md) — 跨项目按需选装的一手外部 Skill 清单与装配红线。

## 零依赖确定性工具链

全部脚本仅依赖 Python 3 标准库，提供确定性退出码门禁与回归测试：

- [scripts/flow_ctl.py](scripts/flow_ctl.py)：端到端编排控制面（启动体检、工作区防越界快照、批前安全备份与零残留回退、单活阶段流转、异步红线审批队列、脱敏晨报与历史遥测聚合）。
- [scripts/plan_lint.py](scripts/plan_lint.py)：并发编码台账静态校验与 `--start` 发车预检（防成环、写范围重叠、资源互斥冲突与假完工骨架）。
- [scripts/doc_lint.py](scripts/doc_lint.py)：Markdown 链接、锚点、导航可达性、宽表、高密长行及 `SKILL.md` 契约与触发重叠校验。
- [scripts/code_lint.py](scripts/code_lint.py)：跨语言代码与测试体量红线、单测试函数上限、假性拆分与过程标签拦截。
- [scripts/contract_lint.py](scripts/contract_lint.py)：通用契约与跨平台容器运行时红线（Rust 常见契约坑、Shell 静默吞错与硬编码 `docker`）。
- [scripts/arch_lint.py](scripts/arch_lint.py)：基于 `.arch-rules.json` 的声明式跨语言架构边界门禁（层间禁令、兄弟目录隔离、高危 API 禁用与豁免到期检查）。
- [scripts/sync_workspace_rules.py](scripts/sync_workspace_rules.py)：跨仓库 `AGENTS.md` 漂移检测与受控同步、CI 门禁、容器适配及未硬化缺陷巡检。
- [scripts/module_gate.py](scripts/module_gate.py)：Rust/Axum 固定文档结构项目的双基线、路由、数据表、组合根可达性与反骨架交付门禁。
- 回归测试集：[test_flow_ctl.py](scripts/test_flow_ctl.py)、[test_plan_lint.py](scripts/test_plan_lint.py)、[test_doc_lint.py](scripts/test_doc_lint.py)、[test_code_lint.py](scripts/test_code_lint.py)、[test_contract_lint.py](scripts/test_contract_lint.py)、[test_arch_lint.py](scripts/test_arch_lint.py)、[test_sync_workspace_rules.py](scripts/test_sync_workspace_rules.py)、[test_module_gate.py](scripts/test_module_gate.py)。

常用命令：

```sh
python3 scripts/flow_ctl.py doctor --repo <目标仓> --mode main --level L0
python3 scripts/flow_ctl.py telemetry --repo <目标仓> --since-days 30
python3 scripts/doc_lint.py --root . --all-md
python3 scripts/code_lint.py --root <目标仓>
python3 scripts/contract_lint.py --root <目标仓>
python3 scripts/arch_lint.py --root <目标仓> --require-config
python3 scripts/sync_workspace_rules.py --target <目标仓>
python3 scripts/plan_lint.py --plan .tmp/task_plan.json --start A1 A2
python3 scripts/module_gate.py --repo <目标仓> --tier full_module
python3 -m unittest discover -s scripts -p "test_*.py" -v
```
