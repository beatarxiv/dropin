"""dropin: vetted, interchangeable drop-in replacements via public-contract TDD, harmlessness auditing, and module swapping."""

from .swap import SwapKind, SwapTarget, parse_swap_spec, resolve_swap_target, run_with_swap
from .targets import TARGET_SCHEMA, TargetSpec, scaffold_target
from .vetting import (
    VETTING_SCHEMA,
    HazardCategory,
    VettingFinding,
    VettingReceipt,
    VettingReport,
    audit_harmlessness,
    compute_tree_sha256,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "HazardCategory",
    "SwapKind",
    "SwapTarget",
    "TARGET_SCHEMA",
    "TargetSpec",
    "VETTING_SCHEMA",
    "VettingFinding",
    "VettingReceipt",
    "VettingReport",
    "audit_harmlessness",
    "compute_tree_sha256",
    "parse_swap_spec",
    "resolve_swap_target",
    "run_with_swap",
    "scaffold_target",
]
