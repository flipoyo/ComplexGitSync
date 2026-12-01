"""ComplexGitSync package: deterministic distributed workspace synchronization over Git trees."""

__version__ = "8.18.1"

#: The build counter: bumped by `pixi run bump-build` on every change to
#: `src/`, independently of `__version__`. See .agent/.local/.dev/Versioning.md
#: (*Where the two numbers live*) — SemVer says what the project promises; this
#: says which build produced a given ledger entry. Carried over unchanged from the
#: pre-SemVer `YYYY.XX` counter, not reset, when SemVer was cut over at
#: `__version__` 3.0.0.
__build__ = "0004.59"

# --- Tier 1 — Public Errors (errors.py) ---
# --- Cross-cutting document definitions ---
from .errors import (
    ComplexGitSyncError,
    ConfigValidationError,
    DataNotReadyError,
    GitSyncError,
    NestedConfigDiscoveryError,
    TreeNotReadyError,
    UnsupportedSnapshotFormatError,
)

# --- Tier 1 — Core State (git_repo.py) ---
from .git_repo.git_repo import (
    CANONICAL_GIT_PROVIDERS,
    KNOWN_PROVIDER_HOSTS,
    AccessProtocol,
    DiscoveryState,
    GitProvider,
    GitRepo,
    NodeType,
    RefKind,
    RepoAddress,
    RepoLifecycleState,
    SyncState,
    WorkingRepo,
    validate_git_provider,
)
from .orchestre import ComplexGitSyncClient, Orchestre
from .tree.cgs_format import (
    CgsDocument,
    normalize_cgs,
    parse_cgs,
    parse_repo_id,
    parse_repository_identifier,
    repo_identifier,
)
from .tree.config_document import ConfigDocument
from .tree.git_runner import GitRunner

# --- Tier 1 — Core State + Tree Utilities (git_tree.py) ---
from .tree.git_tree import (
    ROOT_REPO_ID,
    GitTree,
    ProjectTreeState,
    TreeLifecycleState,
    WorkingGitTree,
    find_strongly_connected_components,
    fix_circularities,
    iter_tree,
    iter_tree_leaf_first,
    topological_sort,
)
from .tree.gts_document import GtsDocument
from .tree.master import MasterConfig

# --- Tier 2/3 — Actions + Client (orchestre/) ---
from .tree.memory import LocalGitRegister, SyncLedger
from .tree.memory.integrity import Finding, VerificationReport

# --- Tier 2 — Actions (operations/) ---
from .tree.operations import (
    BranchTopologyConflict,
    BranchTopologyReport,
    add_tree,
    checkout_tree,
    commit_tree,
    create_global_branch,
    freeze_release_tree,
    propagate_global_branch,
    push_tree,
    restart_tree_force,
    tag_tree,
    validate_branch_topology,
)

__all__ = [
    "__version__",
    "__build__",
    # errors.py
    "ComplexGitSyncError",
    "ConfigValidationError",
    "DataNotReadyError",
    "GitSyncError",
    "MasterConfig",
    "NestedConfigDiscoveryError",
    "TreeNotReadyError",
    "UnsupportedSnapshotFormatError",
    # git_repo.py
    "AccessProtocol",
    "CANONICAL_GIT_PROVIDERS",
    "DiscoveryState",
    "GitProvider",
    "GitRepo",
    "KNOWN_PROVIDER_HOSTS",
    "NodeType",
    "RefKind",
    "RepoAddress",
    "RepoLifecycleState",
    "SyncState",
    "WorkingRepo",
    "validate_git_provider",
    # git_tree.py
    "GitTree",
    "ProjectTreeState",
    "ROOT_REPO_ID",
    "TreeLifecycleState",
    "WorkingGitTree",
    "find_strongly_connected_components",
    "fix_circularities",
    "iter_tree",
    "iter_tree_leaf_first",
    "topological_sort",
    # operations/
    "checkout_tree",
    "add_tree",
    "BranchTopologyConflict",
    "BranchTopologyReport",
    "commit_tree",
    "create_global_branch",
    "freeze_release_tree",
    "propagate_global_branch",
    "push_tree",
    "restart_tree_force",
    "tag_tree",
    "validate_branch_topology",
    # cgs_format.py / config_document.py
    "CgsDocument",
    "ConfigDocument",
    "normalize_cgs",
    "parse_cgs",
    "parse_repo_id",
    "repo_identifier",
    "parse_repository_identifier",
    # integrity.py
    "Finding",
    "VerificationReport",
    # orchestre/
    "ComplexGitSyncClient",
    "GtsDocument",
    "GitRunner",
    "LocalGitRegister",
    "Orchestre",
    "SyncLedger",
]

# The paths SrcLayout moved keep answering for one release (see legacy_paths.py).
from ComplexGitSync import legacy_paths  # noqa: E402

legacy_paths.install()
