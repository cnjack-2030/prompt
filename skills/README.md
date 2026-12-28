# 可复用 Skill 清单

本目录沉淀与 [AGENTS.md](../AGENTS.md) 及 4 类编排提示词配套的可复用工作流 Skill，按调用模式区分常驻发现与人工显式触发。

## 目录与调用模式

| Skill | 调用模式 | 适用时机 | 入口 |
| :--- | :--- | :--- | :--- |
| `retro-harden` | 模型可触发 | 单次踩坑即时自主复盘，或返修率高、`recurring_defects` 非空时阶段下沉门禁 | [SKILL.md](retro-harden/SKILL.md) |
| `feature-verify` | 模型可触发 | 建设或维护 `Feature Map`、跑端到端自证与隔离容器自举 | [SKILL.md](feature-verify/SKILL.md) |
| `skill-eval` | 仅用户触发 | 改动 `AGENTS.md`、提示词、Skill 或验证工具后做盲评量化回归与三锁受控进化 | [SKILL.md](skill-eval/SKILL.md) |
| `overnight-autopilot` | 仅用户触发 | 开启基于 L0→L3 放手阶梯的端到端无人值守闭环（编码、跨卡终审与自动硬化） | [SKILL.md](overnight-autopilot/SKILL.md) |

## 安装与使用

- **直接使用**：在对话中指定本仓库对应 `SKILL.md` 路径，或按目录复制到目标平台 Skill 目录（如 `~/.agents/skills/<name>/` 或项目 `.agents/skills/<name>/`）。
- **前置规范**：所有 Skill 均以 [AGENTS.md](../AGENTS.md) 为通用底座，涉及资金、权限、数据删除、契约变更与主分支发布的硬审批红线永久保留。
