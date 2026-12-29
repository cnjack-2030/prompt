"""确定性编排控制面公共子模块包（仅依赖 Python 3 标准库）。"""

from __future__ import annotations

STAGES = ("align", "design", "preflight", "code", "audit", "evolve")
STAGE_LABELS = {
    "align": "架构对齐",
    "design": "需求与设计",
    "preflight": "门禁与自证",
    "code": "并发编码",
    "audit": "对抗终审",
    "evolve": "提速与进化",
}
AUTONOMY_LEVELS = ("L0", "L1", "L2", "L3")
MODES = ("main", "branch")
ARCH_BOUNDARY_MODES = ("auto", "arch_lint", "native")
STAGE_STATUSES = ("PENDING", "IN_PROGRESS", "DONE", "SKIPPED", "BLOCKED")
APPROVAL_CATEGORIES = (
    "funding",
    "auth_secret",
    "destructive_data",
    "breaking_contract",
    "dependency",
    "destructive_delete",
    "release",
    "product_tradeoff",
)
APPROVAL_STATUSES = ("PENDING", "APPROVED", "REJECTED")


class FlowError(Exception):
    """控制面参数、路径、状态或守卫校验失败。"""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code
