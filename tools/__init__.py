"""证据源工具层 —— Agent 唯一能看数据的地方。

对外的入口只有连个：
    EvidenceSources(data_dir)   把某个数据快照包成证据源
    TOOLS / call_tool           工具元数据与统一调用边界（带参数校验）
"""

from tools.registry import COST_LEVELS, COST_RANK, TOOLS, Tool, call_tool, validate_args
from tools.sources import EvidenceSources, gap

__all__ = [
    "COST_LEVELS",
    "COST_RANK",
    "TOOLS",
    "EvidenceSources",
    "Tool",
    "call_tool",
    "gap",
    "validate_args",
]
