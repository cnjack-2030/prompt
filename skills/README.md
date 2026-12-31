# 可复用 Skill 清单

本目录提供面向支持 Skill 发现的代理平台的薄适配入口，所有核心协议单点维护于 [AGENTS.md](../AGENTS.md) 与 [flow/README.md](../flow/README.md)，避免双轨复述；跨项目按需选装的精选外部一手 Skill 速查见 [常用Skill.md](../常用Skill.md)。

## 目录与调用模式

| Skill | 调用模式 | 适用时机 | 入口 |
| :--- | :--- | :--- | :--- |
| `autopilot` | 仅用户触发 | 按 `L0 → L3` 放手阶梯驱动端到端全流程或无人值守闭环 | [SKILL.md](autopilot/SKILL.md) |
| `feature-verify` | 模型可触发 | 建设或维护 `Feature Map`、跑运行态自证与隔离容器自举 | [SKILL.md](feature-verify/SKILL.md) |
| `retro-harden` | 模型可触发 | 单次重复踩坑即时止血，或阶段收口触发全量提速与门禁下沉 | [SKILL.md](retro-harden/SKILL.md) |
| `skill-eval` | 仅用户触发 | 改动规范、流程、Skill 或工具后以真实历史失败做三锁盲评进化 | [SKILL.md](skill-eval/SKILL.md) |

## 引用与使用

- 本目录 Skill 均为薄壳入口，直接依赖同仓协议与脚本，仅原位引用本仓库，禁止单目录复制到目标仓。
- 在对话中指定本仓库对应 `SKILL.md` 路径，或在支持外部目录声明的平台（如 Antigravity）通过 `skills.json` 的 `entries[].path` 指向 `<本仓库>/skills` 原位加载。
- 全部 Skill 均以 [AGENTS.md](../AGENTS.md) 为通用底座，资金、权限、数据删除、破坏性契约与主分支发布红线永久保留。
