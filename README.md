# 代理工作提示词库

本仓库维护面向 AI 编码代理的通用工作规范、4 类全生命周期编排提示词、工程硬化提示词、常用短提示、可复用 Skill 与零依赖校验脚本。

- **设计北极星**：以提高质量为目标，以完全放手为最终目的。
- **放手路径**：不靠降低标准或放松审批，而靠事前架构防呆、运行态机械自证、爆炸半径隔离与缺陷自动下沉持续压缩人工盯梢半径。
- **不变底线**：资金、鉴权/密钥、不可逆数据变更、破坏性公开契约与未获显式授权的发布红线永久保留。

## 自动选择

用户提出任务或直接说出提示词标题时，由 AI 按以下规则处理：

- **先读规范**：遵守本仓库的 [AGENTS.md](AGENTS.md)，不要自行复制到目标项目；目标项目有自己的规范（如 `AGENTS.md`、`CLAUDE.md`）时一并遵守，冲突处以目标项目为准，但授权与安全要求取更严格的一方。
- **说标题直达**：用户直接说出 [常用短提示.md](常用短提示.md#速查) 中的标题（含常见等价写法，如“3轮清零”“修 Bug”）时，直接按对应短提示执行，省略的字段按下方规则自行补全。
- **小任务直接选**：未说出标题时，按 [常用短提示.md](常用短提示.md#速查) 的速查列表选最贴切的一条（标明“仅用户点名触发”的除外），用一句话告诉用户选了哪条，再按该条的完成标准与停止条件执行。
- **每件事选一次**：一句话包含多件事时，按先后各选一条；追问沿用当前这条；从看、查、定方案转为动手时，再为动手选一条。
- **自己补全占位符**：从用户的话和项目里取得；只有缺了会影响结果的信息才问，其余写明假设后继续。
- **拿不准先不改**：两条都说得通、而其中一条不改项目文件时，先选不改的那条。
- **不硬套**：没有合适的短提示时，只按 `AGENTS.md` 执行。
- **大任务只推荐**：需要多篇文档、多张任务卡、文档大改后全仓代码对齐、全量文档审查、全仓代码审查或工程硬化时，推荐下方对应的编排提示词，说明理由以及它会不会派子代理、改文件和自动提交；用户明确同意执行该文件后才启动。
- **校验脚本直接用**：优先用目标项目自己的校验脚本或 CI；没有时在目标项目根目录按绝对路径运行本仓库 `scripts/` 下的脚本。
- **产物放目标项目**：改动与 `.tmp/` 都写在用户的目标项目里；除非目标项目就是本仓库，否则本仓库只读。

在其他项目中使用时，对 AI 说：

```text
先读 <本仓库路径>/README.md，按里面的规则选提示词。
我要做的是：<一句话说明>
```

## 通用基座

- [AGENTS.md](AGENTS.md)：通用工作基座，约定授权边界、文档标准、代码与测试规范，每次任务必读。

## 主链路使用顺序（4 类）

按「文档生产 → 文档终审 → 代码生产 → 代码终审」正交拆分：

1. [文档编写.md](文档编写.md)：需求澄清与目标对齐、分层拆篇、双方案对比、推演落盘与逐篇双盲审核锁稿。
2. [文档审查.md](文档审查.md)：提取 6 类硬契约只读基线，对全量文档执行跨篇一致、源码核验与减法瘦身的 3 轮红蓝收敛。
3. [代码编写.md](代码编写.md)：依据已确认文档执行差距盘点与 DAG 拆卡、滑动窗口并发实现、主控实测 + 逐卡双盲验收、本地精准提交与合拢门禁（同时适用于新开发与文档大幅更新后的存量代码全量对齐）。
4. [代码审查.md](代码审查.md)：对存量或阶段收口代码执行三维横切只读审计、实锤生存门禁、授权内根因批修与分级回归终审。

## 横向工程支撑

- [工程硬化.md](工程硬化.md)：接手仓库开工前磨刀，或在 [文档审查.md](文档审查.md) / [代码编写.md](代码编写.md) / [代码审查.md](代码审查.md) 暴露出可机械化条款或高频缺陷后复盘，将软约束四级下沉为确定性门禁并瘦身 Agent 文本。

## 日常小任务

- [常用短提示.md](常用短提示.md)：按动手前、动手、检查与收尾排列的短提示，可说标题直达或复制使用，开头附速查列表。

## 可复用 Skill

- [skills/README.md](skills/README.md)：配套可复用工作流 Skill 清单，包含 `retro-harden`（高频缺陷下沉）、`feature-verify`（端到端自证与 `Feature Map`）、`skill-eval`（规范与 Skill 盲评 Eval）与 `overnight-autopilot`（L0→L3 端到端无人值守长程编排协议）。

## 校验工具

- [scripts/doc_lint.py](scripts/doc_lint.py)：纯 Python 3 标准库 Markdown 文档机械校验脚本。
- [scripts/code_lint.py](scripts/code_lint.py)：纯 Python 3 标准库跨语言代码与测试体量及命名红线校验脚本，支持 4 类文件上限、单测试函数上限、假性拆分与过程标签拦截及局部/增量扫描。
- [scripts/contract_lint.py](scripts/contract_lint.py)：纯 Python 3 标准库跨项目通用契约与跨平台运行时红线脚本，拦截 Rust `Option<Option<T>>` 缺反序列化器、OpenAPI `ToSchema` 同名覆盖、门禁脚本静默跳过容器环境及 `scripts/` 硬编码 `docker`。
- [scripts/arch_lint.py](scripts/arch_lint.py)：纯 Python 3 标准库声明式跨语言架构边界门禁脚本，基于 `.arch-rules.json` 强制层间依赖禁令、兄弟功能目录隔离、高危 API 禁用、共享根防膨胀与窄豁免到期审查。
- [scripts/sync_workspace_rules.py](scripts/sync_workspace_rules.py)：纯 Python 3 标准库跨仓库规范漂移、CI 门禁与容器运行时基线巡检脚本，支持保留项目定制段的受控 `AGENTS.md` 同步与自动备份。
- [scripts/plan_lint.py](scripts/plan_lint.py)：[代码编写.md](代码编写.md) 台账校验与发车预检脚本，拦截依赖成环、写范围重叠、资源互斥冲突、越过门禁发车与 `full_module` 硬指标缺失。
- [scripts/module_gate.py](scripts/module_gate.py)：Rust/Axum + 固定文档目录结构（`docs/requirements/`、`docs/design/`）零配置专项交付门禁，直接以文档、`contracts/openapi*.json`、`Cargo.toml` 与源码为唯一事实源对账需求/设计双基线、路由、数据表、组合根可达性与反骨架占位。
- 脚本回归测试：
  - 基础校验：[scripts/test_doc_lint.py](scripts/test_doc_lint.py)、[scripts/test_code_lint.py](scripts/test_code_lint.py)、[scripts/test_contract_lint.py](scripts/test_contract_lint.py)、[scripts/test_arch_lint.py](scripts/test_arch_lint.py)；
  - 编排与同步：[scripts/test_sync_workspace_rules.py](scripts/test_sync_workspace_rules.py)、[scripts/test_plan_lint.py](scripts/test_plan_lint.py)、[scripts/test_module_gate.py](scripts/test_module_gate.py)。

常用命令：

```sh
python3 scripts/doc_lint.py --root .
python3 scripts/code_lint.py --root <目标仓>
python3 scripts/contract_lint.py --root <目标仓>
python3 scripts/arch_lint.py --root <目标仓>
python3 scripts/sync_workspace_rules.py --target <目标仓>
python3 scripts/plan_lint.py --plan .tmp/task_plan.json --start A1 A2
python3 scripts/module_gate.py --repo <目标仓> --tier full_module
python3 -m unittest discover -s scripts -p "test_*.py" -v
```
