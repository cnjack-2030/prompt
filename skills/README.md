# 可复用 Skill 清单

本目录沉淀与 [AGENTS.md](../AGENTS.md) 及 4 类编排提示词配套的可复用工作流 Skill，按调用模式区分常驻发现与人工显式触发。

## 目录与调用模式

| Skill | 调用模式 | 适用时机 | 入口 |
| :--- | :--- | :--- | :--- |
| `retro-harden` | 模型可触发 | 单轮返修率高、`recurring_defects` 非空或阶段复盘下沉门禁 | [SKILL.md](retro-harden/SKILL.md) |
| `feature-verify` | 模型可触发 | 建设或维护 `Feature Map`、跑端到端自证与隔离容器自举 | [SKILL.md](feature-verify/SKILL.md) |
| `skill-eval` | 仅用户触发 | 改动 `AGENTS.md`、提示词或 Skill 后做盲评量化回归 | [SKILL.md](skill-eval/SKILL.md) |
| `overnight-autopilot` | 仅用户触发 | 离开电脑前开启受控独立分支的 8 小时无人值守长程执行 | [SKILL.md](overnight-autopilot/SKILL.md) |

## 安装与使用

- **直接使用**：在对话中指定本仓库对应 `SKILL.md` 路径，或按目录复制到目标平台 Skill 目录（如 `~/.agents/skills/<name>/` 或项目 `.agents/skills/<name>/`）。
- **前置规范**：所有 Skill 均以 [AGENTS.md](../AGENTS.md) 为通用底座，涉及资金、权限、数据删除、契约变更与主分支发布的硬审批红线永久保留。
