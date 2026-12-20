"""通用证据管理接口和可选的内存实现。"""

from .manager import EvidenceManager, EvidencePolicy, ToolMapping
from .store import EvidenceStore
from .types import (
    Evidence, EvidenceAdapter, EvidenceBatch, EvidenceValidator, Observation, ValidationResult,
)

__all__ = [
    "Evidence", "EvidenceAdapter", "EvidenceBatch", "EvidenceManager", "EvidencePolicy",
    "EvidenceStore", "EvidenceValidator", "Observation", "ToolMapping", "ValidationResult",
]
