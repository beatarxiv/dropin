"""dropin: vetted, interchangeable drop-in replacements via public-contract TDD, harmlessness auditing, and module swapping."""

from .consumers import (
    ConsumerCheckResult,
    DifflibConsumerSuiteResult,
    run_difflib_consumer_suite,
    verify_doctest_udiff,
    verify_unittest_multiline_diff,
)
from .swap import (
    SWAP_UNEXERCISED_EXIT_CODE,
    SwapKind,
    SwappedModuleInfo,
    SwapResult,
    SwapTarget,
    SwapVerdict,
    parse_swap_spec,
    resolve_swap_target,
    run_with_swap,
)
from .targets import TARGET_SCHEMA, TargetSpec, TargetStatus, activate_target, scaffold_target
from .vetting import (
    VETTING_POLICY_VERSION,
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
    "ConsumerCheckResult",
    "DifflibConsumerSuiteResult",
    "HazardCategory",
    "SWAP_UNEXERCISED_EXIT_CODE",
    "SwapKind",
    "SwappedModuleInfo",
    "SwapResult",
    "SwapTarget",
    "SwapVerdict",
    "TARGET_SCHEMA",
    "TargetSpec",
    "TargetStatus",
    "VETTING_POLICY_VERSION",
    "VETTING_SCHEMA",
    "VettingFinding",
    "VettingReceipt",
    "VettingReport",
    "activate_target",
    "audit_harmlessness",
    "compute_tree_sha256",
    "parse_swap_spec",
    "resolve_swap_target",
    "run_difflib_consumer_suite",
    "run_with_swap",
    "scaffold_target",
    "verify_doctest_udiff",
    "verify_unittest_multiline_diff",
]
