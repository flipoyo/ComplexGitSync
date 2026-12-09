"""registry — translates .cgs/.gts documents to/from WorkingGitTree.

Ring: 2
Contract: given a parsed ``.cgs`` (``CgsDocument``) or ``.gts``
    (``GtsDocument``) document, build the in-memory ``WorkingGitTree``
    registry it describes; given a live registry, build the ``.gts``
    document (including its canonical snapshot hash and, for freeze
    command origins, its freeze manifest) that captures it. Pure
    translation — no ``subprocess``, no network calls; the only I/O is the
    env-marker path expansion inherited from the ``.gts``/``.cgs`` wire
    format itself (``$HOME``-style markers), which is why this module sits
    at Ring 2 rather than Ring 0/1.
Imports: cgs_format, data_spec, errors, git_branch, git_repo, git_tree, git_tree_branch, gts_document,
    universal_clock

Extracted from ``orchestre/`` (Wave 2, P5-registry of
``.agent/.local/.dev/DevTickets/archive/20260828_Isolation_DevPlanTicket.md``). ``orchestre/`` still
carries its own copy of ``build_registry_from_cgs_document``,
``build_registry_from_gts_document``, and ``build_gts_document_from_registry``
until the separate P5-registry-integrate step deletes them there and
re-points callers — this module does not change that file.

Duplicated-helper note (same shape as ``gts_document.py``'s own note on the
ref-token helpers): the env-marker path helpers
(``_path_to_environment_marker`` and friends) are used in ``orchestre/``
by code outside this module's scope too (``ComplexGitSyncClient.load_gts``,
snapshot writing) — since this module must not import from ``orchestre/``
(Ring 3, upward) and no Ring-1 ``paths.py`` exists yet to hold the
env-marker logic, they are duplicated here as tiny, stable, pure/near-pure
functions tied to a frozen wire format, not forked business logic. The
branch fallback chain used to be duplicated the same way, as a private
``_resolve_repo_target_ref``; ``git_branch.resolve_declared_ref`` now owns
it for every caller. ``_repo_ref_kind``/``_write_compact_refs`` are
new thin wrappers built on top of ``gts_document.py``'s
``_repo_ref_pair``/``_ref_token`` — imported from there rather than
duplicated, per this ticket's guidance to prefer importing the *same*
function from the Ring-0 module now that the other caller (this module) can
import downward from it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import __version__ as CGS_VERSION
from ..errors import ConfigValidationError, GitSyncError
from ..git_repo.data_spec import DataSpec
from ..git_repo.git_branch import DEFAULT_BRANCH, resolve_declared_ref, targets_tag
from ..git_repo.git_repo import (
    AccessProtocol,
    DiscoveryState,
    GitProvider,
    NodeType,
    RefKind,
    RepoLifecycleState,
    WorkingRepo,
)
from ..universal_clock import ClockProtocol, SystemClock
from .anonymous_state import AnonymousState
from .cgs_format import CgsDocument
from .git_tree import (
    ROOT_REPO_ID,
    WorkingGitTree,
    _apply_repo_identity,
    _as_optional_str,
    _initial_discovery_state,
    _is_root_repo_spec,
    _normalise_relative_path,
    _parse_enum,
    _parse_gts_node_type,
    _parse_optional_enum,
    _validate_repo_shape,
    build_tree_state,
    format_view_tree,
    innermost_containing_path,
    make_repo_id,
    normalize_node_types,
    propagate_privacy,
    register_relative_path,
)
from .git_tree_branch import GitTreeBranches
from .gts_document import (
    _FREEZE_COMMAND_ORIGINS,
    GtsDocument,
    _ref_token,
    _repo_ref_name,
    _repo_ref_pair,
)
from .paths import TREE_MARKER, PathResolver
from .snapshot_schema import SnapshotSchema

# ============================================================
#  Environment-marker path helpers
#
#  Duplicated from orchestre/ — see the module docstring above for why
#  these are copies, not imports (no Ring-1 paths.py exists yet to import
#  them from, and orchestre/ itself has other, non-extracted callers).
# ============================================================


# ============================================================
#  Ref-token helpers built on gts_document.py's shared primitives
# ============================================================


# ============================================================
#  Registry builders — translate documents ↔ WorkingGitTree
# ============================================================


class RegistryTranslator:
    """Translate ``.cgs``/``.gts`` documents to and from a ``WorkingGitTree``.

    **The ``.gts`` prevails over the ``.cgs``**: a snapshot is the attested
    state, and a hand-edited ``.cgs`` must never be able to widen write access
    behind it.
    """

    @staticmethod
    def _repo_ref_kind(repo: dict[str, Any], prefix: str) -> str | None:
        return _repo_ref_pair(repo, prefix)[0]

    @staticmethod
    def _write_compact_refs(repo_data: dict[str, Any], entry: WorkingRepo) -> None:
        current = _ref_token(entry.current_ref_kind, entry.current_ref_name)
        target = _ref_token(entry.target_ref_kind, entry.target_ref_name)
        resolved = _ref_token(entry.resolved_ref_kind, entry.resolved_ref_name)
        refs = [ref for ref in (current, target, resolved) if ref is not None]
        if refs and len(set(refs)) == 1:
            repo_data["ref"] = refs[0]
            return
        if current is not None:
            repo_data["current_ref"] = current
        if target is not None:
            repo_data["target_ref"] = target
        if resolved is not None:
            repo_data["resolved_ref"] = resolved

    @staticmethod
    def from_cgs_document(
        document: CgsDocument,
        config_path: Path | str,
        *,
        project_root: Path | str | None = None,
        alias: str | None = None,
        claim: str | None = None,
    ) -> WorkingGitTree:
        """Build a :class:`WorkingGitTree` from a ``.cgs`` document.

        With *alias* the project is anonymous: the tree is named by the alias. The root repository keeps its own
        names in memory, since they are its address, and a State says the alias in their place.
        """
        source_path = Path(config_path).resolve()
        root_path = (
            Path(project_root).resolve() if project_root is not None else source_path.parent.resolve()
        )
        root_entry = WorkingRepo(
            repo_id=ROOT_REPO_ID,
            name=alias or document.project_name or source_path.stem,
            node_type=NodeType.ROOT,
            parent_id=None,
            absolute_path=root_path,
            relative_path=Path("."),
            source_cgs_path=source_path,
            target_ref_kind=RefKind.BRANCH,
            target_ref_name=document.default_branch,
            default_branch=document.default_branch,
            discovery_state=DiscoveryState.RESOLVED,
            remote_name=document.read("project.default_remote_name", "origin"),
        )

        registry = WorkingGitTree()
        registry.anonymous, registry.claim = alias is not None, claim
        registry.add(root_entry)

        seen_relative_paths: set[Path] = set()
        root_identity_assigned = False
        is_sole_repo = len(document.repos) == 1
        declared: list[tuple[Path, dict[str, Any]]] = []
        for repo in document.repos:
            _validate_repo_shape(repo)
            if _is_root_repo_spec(
                repo, document.project_name, root_identity_assigned, is_sole_repo=is_sole_repo
            ):
                _apply_repo_identity(root_entry, repo, document.default_branch)
                # The source .cgs for the project root is already loaded.  The
                # authoring default ``nested_config = auto`` applies to its
                # descendants and must not make the root pending again.
                root_entry.discovery_state = DiscoveryState.RESOLVED
                root_identity_assigned = True
                continue

            relative_path = _normalise_relative_path(repo)
            register_relative_path(
                seen_relative_paths,
                relative_path,
                error_type=ConfigValidationError,
                context="root",
            )
            declared.append((relative_path, repo))

        if not root_identity_assigned:
            # DiscoverRoundTrip D2: a document naming no entry as its own root
            # used to build a tree anyway — a root_entry with no provider, no
            # owner, no repository — and the real root repository mounted one
            # level down as an ordinary child. `validate` reported
            # `complete=true` over that phantom root. Refused by name, naming
            # the fix, rather than materialising a tree that cannot clone its
            # own root.
            raise ConfigValidationError(
                f"{source_path}: no repository entry names the project root. "
                f"Add `relative_path = \".\"` to the entry for {document.project_name!r}, "
                "or set its `project_name` to match the document's own."
            )

        # Every path in a ``.cgs`` is written from the project root, so a repo
        # that sits *inside* another repo is only recognisable by comparing the
        # two paths. Work that out first, shallowest path first so a container is
        # always resolved before whatever it holds. A repo found inside another
        # becomes that repo's child, and keeps its own path from that parent —
        # the shape a nested ``.cgs`` already produces in ``discovery.py``.
        # Entries are then added below in the order the document declares them,
        # which is the order a re-serialised document must keep.
        repo_ids: dict[Path, str] = {}
        for relative_path, repo in sorted(declared, key=lambda item: len(item[0].parts)):
            parent_id, path_from_parent = RegistryTranslator._placement(repo_ids, relative_path)
            repo_ids[relative_path] = make_repo_id(
                parent_id, path_from_parent, str(repo["project_name"])
            )

        for relative_path, repo in declared:
            parent_id, path_from_parent = RegistryTranslator._placement(repo_ids, relative_path)

            target = resolve_declared_ref(
                repo,
                document_default_branch=document.default_branch,
            )
            entry = WorkingRepo(
                repo_id=repo_ids[relative_path],
                name=str(repo["project_name"]),
                node_type=NodeType.LEAF,
                parent_id=parent_id,
                absolute_path=(root_path / relative_path).resolve(),
                relative_path=path_from_parent,
                source_cgs_path=source_path,
                target_ref_kind=target.kind,
                target_ref_name=target.name,
                pinned_tag=_as_optional_str(repo.get("tag")),
                fallback_branch=_as_optional_str(repo.get("fallback_branch")),
                discovery_state=_initial_discovery_state(repo.get("nested_config")),
                gitprovider=_parse_enum(GitProvider, repo.get("gitprovider"), GitProvider.GITHUB),
                project_owner_name=_as_optional_str(repo.get("project_owner_name")),
                project_name=_as_optional_str(repo.get("project_name")),
                repo_name=_as_optional_str(
                    repo["repo_name"] if repo.get("repo_name") is not None else repo.get("project_name")
                ),
                group_name=_as_optional_str(repo.get("group_name")),
                gitprovider_url=_as_optional_str(repo.get("gitprovider_url")),
                access_protocol=_parse_enum(
                    AccessProtocol, repo.get("access_protocol"), AccessProtocol.SSH
                ),
                default_branch=str(repo.get("default_branch") or document.default_branch),
                nested_config=_as_optional_str(repo.get("nested_config")),
                private=bool(repo.get("private", False)),
                writable=bool(repo.get("writable", False)),
                data=DataSpec.from_entry(repo),
                remote_name=str(repo.get("remote_name") or document.read("project.default_remote_name", "origin")),
            )
            registry.add(entry)

        normalize_node_types(registry)
        propagate_privacy(registry)
        GitTreeBranches(registry).declare_targets()
        registry.recompute_tree_state()
        document.attach_serialization_context(registry)
        return registry

    @staticmethod
    def _placement(repo_ids: dict[Path, str], relative_path: Path) -> tuple[str, Path]:
        """Return the parent id and own path for a repo declared at *relative_path*.

        *repo_ids* maps each already-placed repo's path (counted from the project
        root, as a ``.cgs`` writes it) to its repo id. A repo inside one of them
        belongs to it; a repo inside none of them belongs to the project root.
        """
        container_path = innermost_containing_path(repo_ids, relative_path)
        if container_path is None:
            return ROOT_REPO_ID, relative_path
        return repo_ids[container_path], relative_path.relative_to(container_path)

    @staticmethod
    def _tree_root_of(document: GtsDocument, tree_root: Path | None) -> Path | None:
        """Which workspace this document's paths are written against.

        *tree_root* wins, so a cloned memory stays right on another machine;
        otherwise ``project.root_absolute_path``, for a snapshot handed to ``pull``.
        """
        if tree_root is not None:
            return tree_root
        recorded_root = document.read("project.root_absolute_path")
        if isinstance(recorded_root, str) and recorded_root and recorded_root != TREE_MARKER:
            return PathResolver.resolve_document_path(recorded_root)
        return None

    @staticmethod
    def from_gts_document(
        document: GtsDocument,
        *,
        tree_root: Path | None = None,
    ) -> WorkingGitTree:
        """Build a :class:`WorkingGitTree` from a ``.gts`` document; *tree_root* is the workspace it describes."""
        registry = WorkingGitTree()
        registry._name_project(_as_optional_str(document.read("project.name")))
        registry.anonymous = document.read("project.anonymous") is True
        registry.claim = _as_optional_str(document.read("project.claim"))
        path_to_repo_id: dict[Path, str] = {}
        project_source_cgs_path = document.read("project.source_cgs_path")
        tree_root = RegistryTranslator._tree_root_of(document, tree_root)

        repo_states = sorted(
            document.repo_states,
            key=lambda repo: (len(Path(str(repo["absolute_path"])).parts), str(repo["absolute_path"])),
        )

        for repo_state in repo_states:
            absolute_path = PathResolver.from_tree(str(repo_state["absolute_path"]), tree_root)
            parent_absolute_path = (
                PathResolver.from_tree(str(repo_state["parent_absolute_path"]), tree_root)
                if repo_state.get("parent_absolute_path")
                else None
            )
            is_root = parent_absolute_path is None
            parent_id = None if is_root else path_to_repo_id[parent_absolute_path]
            repo_id = (
                ROOT_REPO_ID
                if is_root
                else make_repo_id(parent_id, repo_state.get("relative_path"), str(repo_state["name"]))
            )

            entry = WorkingRepo(
                repo_id=repo_id,
                name=str(repo_state["name"]),
                node_type=NodeType.ROOT if is_root else _parse_gts_node_type(str(repo_state.get("node_type", "leaf"))),
                parent_id=parent_id,
                absolute_path=absolute_path,
                relative_path=(Path(str(repo_state["relative_path"])) if repo_state.get("relative_path") is not None else None),
                source_cgs_path=(
                    PathResolver.from_tree(str(repo_state["source_cgs_path"]), tree_root)
                    if repo_state.get("source_cgs_path")
                    else (
                        PathResolver.from_tree(str(project_source_cgs_path), tree_root)
                        if project_source_cgs_path
                        else None
                    )
                ),
                current_ref_kind=_parse_optional_enum(RefKind, RegistryTranslator._repo_ref_kind(repo_state, "current")),
                current_ref_name=_repo_ref_name(repo_state, "current"),
                target_ref_kind=_parse_optional_enum(RefKind, RegistryTranslator._repo_ref_kind(repo_state, "target")),
                target_ref_name=_repo_ref_name(repo_state, "target"),
                resolved_ref_kind=_parse_optional_enum(RefKind, RegistryTranslator._repo_ref_kind(repo_state, "resolved")),
                resolved_ref_name=_repo_ref_name(repo_state, "resolved"),
                commit_sha=_as_optional_str(repo_state.get("commit_sha")),
                repo_lifecycle_state=RepoLifecycleState(str(repo_state["repo_lifecycle_state"])),
                sync_state=SnapshotSchema.sync_state(repo_state["sync_state"]),
                discovery_state=DiscoveryState(str(repo_state.get("discovery_state", DiscoveryState.RESOLVED.value))),
                fallback_branch=_as_optional_str(repo_state.get("fallback_branch", DEFAULT_BRANCH)),
                fallback_applied=bool(repo_state.get("fallback_applied", False)),
                fallback_reason=_as_optional_str(repo_state.get("fallback_reason")),
                worktree_state=_as_optional_str(repo_state.get("worktree_state")),
                is_reachable=bool(repo_state.get("is_reachable", True)),
                project_owner_name=_as_optional_str(repo_state.get("project_owner_name")),
                project_name=_as_optional_str(repo_state.get("project_name")),
                repo_name=(
                    _as_optional_str(repo_state.get("repo_name"))
                    if repo_state.get("repo_name") is not None
                    else _as_optional_str(repo_state.get("project_name"))
                ),
                # A snapshot written before this field existed has no
                # "gitprovider" key at all -- GITHUB below is then a filled-in
                # default, not a recorded fact, so gitprovider_declared says
                # so (.agent/.local/.dev/DevTickets/archive/20260904_GtsProviderLoss_DevPlanTicket.md).
                gitprovider=_parse_enum(GitProvider, repo_state.get("gitprovider"), GitProvider.GITHUB),
                gitprovider_declared=repo_state.get("gitprovider") is not None,
                group_name=_as_optional_str(repo_state.get("group_name")),
                gitprovider_url=_as_optional_str(repo_state.get("gitprovider_url")),
                access_protocol=_parse_enum(
                    AccessProtocol, repo_state.get("access_protocol"), AccessProtocol.SSH
                ),
                # A snapshot written before default_branch was recorded has no
                # such key; the target ref was the only thing to fall back to
                # and stays the answer for those.
                default_branch=(
                    _as_optional_str(repo_state.get("default_branch"))
                    or _repo_ref_name(repo_state, "target")
                ),
                private=bool(repo_state.get("private", False)),
                writable=bool(repo_state.get("writable", False)),
                data=DataSpec.from_entry(repo_state),  # a .gts restores a data repository with no .cgs (DataSchema)
            )
            if _as_optional_str(repo_state.get("pinned_tag")):  # only a declared pin; a 1.2 tagged entry is not adopted (TagPin F2)
                entry.pinned_tag = _as_optional_str(repo_state["pinned_tag"])
                entry.default_branch = entry.fallback_branch = None
                entry.pinned_root = _as_optional_str(repo_state.get("pinned_root"))  # a 1.4 pin root's verified release root (MerkleCore 3.5)
            entry.scale_project = _as_optional_str(repo_state.get("scale_project"))  # read at a Parent's scale; not hashed
            registry.add(entry)
            path_to_repo_id[absolute_path] = repo_id

        normalize_node_types(registry)
        propagate_privacy(registry)
        registry.recompute_tree_state()
        return registry

    @staticmethod
    def _project_block(registry: WorkingGitTree, source_cgs_path: Path | None) -> dict[str, Any]:
        """The ``[project]`` table of a snapshot, carrying no machine path.

        The tree names itself, never its place on a disk — see
        :data:`TREE_MARKER`. A ``.cgs`` that lives outside the tree is left out
        rather than recorded: it cannot be expressed against the tree, it means
        nothing on another machine, and it is exactly the directory layout a
        pushed memory must not publish.
        """
        root_entry = registry.get(ROOT_REPO_ID)
        block: dict[str, Any] = {
            "name": registry.project_name,
            # The one path a snapshot keeps, and the only one G5 allows: the
            # tree root itself, so a snapshot handed to `pull` from outside any
            # workspace can still say where its tree goes. Every *other* path is
            # written against it, so nothing else about the disk survives.
            "root_absolute_path": PathResolver.to_environment_marker(root_entry.absolute_path),
        }
        if AnonymousState.project_block(registry, block):
            return block
        if source_cgs_path is not None:
            recorded = PathResolver.against_tree(source_cgs_path, root_entry.absolute_path)
            if recorded is not None:
                block["source_cgs_path"] = recorded
        return block

    @staticmethod
    def _write_scale_project(repo_data: dict[str, Any], entry: WorkingRepo) -> None:
        """Record the scale Parent's project, only when set; not hashed, as ``GtsDocument.repo_leaf`` never reads it."""
        if entry.scale_project:
            repo_data["scale_project"] = entry.scale_project

    @staticmethod
    def repo_state_dict(registry: WorkingGitTree, entry: WorkingRepo) -> dict[str, Any]:
        """One repository's ``[[repo_state]]`` table; the one builder, for the writer and ``OperatingSpace``."""
        tree_root = registry.get(ROOT_REPO_ID).absolute_path
        repo_data: dict[str, Any] = {
            "name": entry.name,
            "node_type": entry.node_type.value,
            "absolute_path": PathResolver.against_tree(entry.absolute_path, tree_root),
            "relative_path": entry.relative_path.as_posix() if entry.relative_path is not None else None,
            "repo_lifecycle_state": entry.repo_lifecycle_state.value,
            "sync_state": entry.sync_state.value,
            "commit_sha": entry.commit_sha,
            "fallback_reason": entry.fallback_reason,
            "worktree_state": entry.worktree_state,
            "source_cgs_path": (
                PathResolver.against_tree(entry.source_cgs_path, tree_root)
                if entry.source_cgs_path and not (registry.anonymous and entry.source_cgs_path == registry.get(ROOT_REPO_ID).source_cgs_path)
                else None
            ),
            "project_owner_name": entry.project_owner_name,
            "project_name": AnonymousState.name(registry, entry.project_name),
            "repo_name": AnonymousState.name(registry, entry.repo_name),
            "gitprovider": entry.gitprovider.value,
            "group_name": entry.group_name,
            "gitprovider_url": entry.gitprovider_url,
            "access_protocol": entry.access_protocol.value,
        }
        RegistryTranslator._write_compact_refs(repo_data, entry)
        if entry.discovery_state != DiscoveryState.RESOLVED:
            repo_data["discovery_state"] = entry.discovery_state.value
        tagged = targets_tag(entry)  # a pinned entry records its tag and commit only (TagPin F2)
        if tagged:
            repo_data["pinned_tag"] = entry.pinned_tag
            if entry.pinned_root:  # not hashed: derived from commits that are (MerkleCore 3.5)
                repo_data["pinned_root"] = entry.pinned_root
        RegistryTranslator._write_scale_project(repo_data, entry)
        if entry.fallback_branch and entry.fallback_branch != DEFAULT_BRANCH and not tagged:
            repo_data["fallback_branch"] = entry.fallback_branch
        if entry.private:
            repo_data["private"] = True
        if entry.writable:
            repo_data["writable"] = True
        if entry.data is not None:  # in the leaf, unlike private/writable: integrity schema 2 (DataSchema D3, D4)
            repo_data[DataSpec.KEY] = entry.data.to_dict()
        # The branch this entry *declares*, recorded separately from the ref
        # it currently sits on. Without it, reloading a snapshot re-derives
        # default_branch from the target ref -- which for a private/local
        # repository is already a derived branch, so the declared base is
        # lost and the next derivation compounds it. Not in the canonical
        # hash, for the same reason private/writable are not: it says what
        # the document declared, not what state the tree is in.
        if entry.default_branch and entry.default_branch != entry.target_ref_name and not tagged:
            repo_data["default_branch"] = entry.default_branch
        if entry.fallback_applied and not tagged:
            repo_data["fallback_applied"] = entry.fallback_applied
        if not entry.is_reachable:
            repo_data["is_reachable"] = entry.is_reachable
        if entry.parent_id is not None:
            repo_data["parent_absolute_path"] = PathResolver.against_tree(registry.get(entry.parent_id).absolute_path, tree_root)
        return {key: value for key, value in repo_data.items() if value is not None}

    @staticmethod
    def to_gts_document(
        registry: WorkingGitTree,
        *,
        command_origin: str,
        source_cgs_path: Path | None,
        freeze_name: str | None = None,
        clock: ClockProtocol | None = None,
    ) -> GtsDocument:
        """Build a :class:`GtsDocument` from the live *registry*.

        ``clock`` names ``generated_at`` — real by default
        (:class:`~.universal_clock.SystemClock`); metadata, never part of the
        document's canonical hash.
        """
        tree_state = build_tree_state(registry)
        data: dict[str, Any] = {
            "document": {
                "CGS_VERSION": CGS_VERSION,
                "generated_at": f"{(clock or SystemClock()).now():%Y-%m-%dT%H:%M:%SZ}",
                "command_origin": command_origin,
                "schema_version": GtsDocument.CURRENT_SCHEMA_VERSION,
            },
            "project": RegistryTranslator._project_block(registry, source_cgs_path),
            "tree_state": {
                "lifecycle_state": tree_state.lifecycle_state.value,
                "is_ready": tree_state.is_ready,
                "registry_complete": tree_state.registry_complete,
            },
            "tree": {
                "lines": format_view_tree(registry).splitlines(),
            },
            "repo_state": [],
        }
        if command_origin in _FREEZE_COMMAND_ORIGINS:
            data["freeze_manifest"] = RegistryTranslator._build_freeze_manifest(registry, freeze_name=freeze_name)

        for entry in sorted(registry.values(), key=lambda item: item.repo_id):
            data["repo_state"].append(RegistryTranslator.repo_state_dict(registry, entry))

        document = GtsDocument.from_dict(data)
        document.ensure_snapshot_hash()
        document.validate()
        from ..operating_space.operating_space import OperatingSpace  # it builds on this module
        if document.gittree_root != OperatingSpace(registry).gittree_root:
            raise GitSyncError("the snapshot's Merkle root differs from the tree's; nothing was written.")
        return document

    @staticmethod
    def _build_freeze_manifest(
        registry: WorkingGitTree,
        *,
        freeze_name: str | None = None,
    ) -> dict[str, Any]:
        root_entry = registry.get(ROOT_REPO_ID)
        tag_name = (
            freeze_name
            or root_entry.resolved_ref_name
            or root_entry.target_ref_name
            or root_entry.current_ref_name
            or ""
        )
        return {
            "schema_version": "1.0",
            "immutable_snapshot": True,
            "workspace_validated": True,
            "ledger_checkpoint": True,
            "synchronized_ref_kind": RefKind.TAG.value,
            "synchronized_ref_name": tag_name,
            "release-name": tag_name,
            "restore_operation": "launch_state",
        }


__all__ = [
    "RegistryTranslator",
]
