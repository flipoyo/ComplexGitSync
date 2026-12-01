"""data_spec — what a repository declares about the data it holds.

Ring: 0 (pure — no I/O, no clock, no environment)
Contract: ``DataSpec`` is the normalised form of a repository's
    ``data = { backend = "dvc" }`` declaration, the same in a ``.cgs`` entry
    and a ``.gts`` ``[[repo_state]]``, and ``DataService`` is the data server it
    may name, by an SSH alias and a path. Both validate offline and write back;
    they run nothing.
Imports: network_address

Data is a capability of a repository, not a kind of one (DataArchitecture):
``data`` changes nothing about ``private``, ``writable`` or who may write
where, and the Git commit stays authoritative for revisions.

Only ``"dvc"`` is accepted. ``"git-lfs"`` is reserved and refused as not
implemented, never treated as Git or as DVC. ``paths`` is reserved too, until
DataWorkspace. ``service`` never holds a server's address: SSH resolves the
alias, and a refused value is never repeated in the refusal. The flat spelling ``data_backend``/``data_paths`` on the
repository itself is refused by name, so the old proposal never parses
silently as an unknown key (DataSchema, owner, 2026-11-23).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .network_address import NetworkAddress


@dataclass(frozen=True, slots=True)
class DataService:
    """The data server a repository names: an SSH ``Host`` alias and an absolute path on it."""

    alias: str
    path: str

    #: The two keys, both required, in the order they are written and hashed.
    KEYS = ("alias", "path")
    #: The one accepted spelling, shown by every refusal of the table's shape.
    SPELLING = 'service = { alias = "<alias>", path = "/<path on the server>" }'

    def __post_init__(self) -> None:
        if refused := self.problems({"alias": self.alias, "path": self.path}):
            raise ValueError("; ".join(refused))

    @classmethod
    def problems(cls, declared: Any) -> list[str]:
        """Every reason a ``service`` value is refused, each starting with the key it is about."""
        if not isinstance(declared, Mapping):
            return [f"data.service must be a table, as in {cls.SPELLING}"]
        found = [
            f"data.service.{key} is not a known key (accepted: {', '.join(cls.KEYS)}); only SSH is supported"
            for key in declared
            if key not in cls.KEYS
        ]
        for key, check in (("alias", cls._alias_problem), ("path", cls._path_problem)):
            value = declared.get(key)
            if not isinstance(value, str) or not value:
                found.append(f"data.service.{key} is missing: write {cls.SPELLING}")
            elif reason := check(value):
                found.append(f"data.service.{key} {reason}")
        return found

    @property
    def url(self) -> str:
        """The DVC remote this service stands for: ``ssh://<alias><path>``."""
        return f"ssh://{self.alias}{self.path}"

    def to_dict(self) -> dict[str, str]:
        """The inline table written back to a ``.cgs`` entry or a ``[[repo_state]]``."""
        return {"alias": self.alias, "path": self.path}

    @staticmethod
    def _alias_problem(alias: str) -> str | None:
        elsewhere = "name the server by an alias, and keep its address in your SSH configuration"
        if "://" in alias:
            return "is a URL: only SSH is supported, and the alias is written alone"
        if "@" in alias:
            return "names a user (user@host): put User in your SSH configuration"
        if kind := NetworkAddress.literal_kind(alias):
            return f"is {kind}: {elsewhere}"
        if ":" in alias:
            return f"holds a colon, as a port or a transport would: {elsewhere}"
        if "." in alias:
            return f"holds a dot, as a hostname or a reverse DNS name does: {elsewhere}"
        if NetworkAddress.problem(alias):
            return f"spells out an address, as a reverse DNS name does: {elsewhere}"
        if alias.isdigit():
            return "is only digits: an alias starts a name your SSH configuration declares"
        if not NetworkAddress.ALIAS.fullmatch(alias):
            return "is not an SSH alias: letters, digits, '-' and '_', starting with a letter or a digit"
        return None

    @staticmethod
    def _path_problem(path: str) -> str | None:
        if not path.startswith("/") or path.startswith("//"):
            return "must be an absolute path on the server, starting with one '/'"
        if "@" in path or "://" in path or any(mark in path for mark in "?#") or not path.isprintable():
            return "must be a plain path: no user, URL, '?', '#' or control character"
        if kind := NetworkAddress.problem(path):
            return f"holds {kind}: no address belongs in this table"
        return None


@dataclass(frozen=True, slots=True)
class DataSpec:
    """A repository's data declaration: which tool manages its data bytes."""

    backend: str
    service: DataService | None = None

    #: The key a repository entry declares it under, in ``.cgs`` and ``.gts`` alike.
    KEY = "data"
    #: The backends this build implements.
    ACCEPTED_BACKENDS = ("dvc",)
    #: Backends the type contract names but this build does not implement.
    RESERVED_BACKENDS = ("git-lfs",)
    #: Keys inside ``data`` that are reserved for a later ticket, and which one.
    RESERVED_KEYS = MappingProxyType({
        "paths": "data paths come with DataWorkspace", "data_paths": "data paths come with DataWorkspace",
    })
    #: The keys of a declaration this build accepts.
    KEYS = ("backend", "service")
    #: The ``data`` keys a ``.gts`` repository leaf names, in order; an absent one is left out of the leaf,
    #: so a ``{ backend }`` leaf hashes as it did before ``service``. ``paths`` is defined, and still refused.
    LEAF_KEYS = ("backend", "service", "paths")
    #: The flat spelling of an earlier proposal, refused on the repository entry itself.
    FLAT_KEYS = ("data_backend", "data_paths")

    def __post_init__(self) -> None:
        if refused := self._backend_problems(self.backend):  # a DataSpec is never built around a refused backend
            raise ValueError(refused[0])

    @classmethod
    def problems(cls, entry: Mapping[str, Any]) -> list[str]:
        """Every reason *entry*'s data declaration is refused, empty when it is valid or absent.

        Each reason starts with the key it is about, so the caller only has to
        name the repository in front of it.
        """
        found = [
            f"{key} is not a key: declare data as {cls.KEY} = {{ backend = \"dvc\" }}"
            for key in cls.FLAT_KEYS
            if key in entry
        ]
        if cls.KEY not in entry:
            return found
        declared = entry[cls.KEY]
        expected = f'{cls.KEY} = {{ backend = "dvc" }}'
        if not isinstance(declared, Mapping):
            return [*found, f"{cls.KEY} must be a table, as in {expected}; got {declared!r}"]
        for key in declared:
            if key in cls.RESERVED_KEYS:
                found.append(f"{cls.KEY}.{key} is not implemented yet: {cls.RESERVED_KEYS[key]}")
            elif key not in cls.KEYS:
                found.append(f"{cls.KEY}.{key} is not a known key (accepted: {', '.join(cls.KEYS)})")
        found.extend(cls._backend_problems(declared.get("backend")))
        if "service" in declared:
            found.extend(DataService.problems(declared["service"]))
        return found

    @classmethod
    def _backend_problems(cls, backend: Any) -> list[str]:
        if backend is None:
            return [f"{cls.KEY}.backend is missing: a data repository must name its backend"]
        if backend in cls.RESERVED_BACKENDS:
            return [f"{cls.KEY}.backend = {backend!r} is not implemented (accepted: {', '.join(cls.ACCEPTED_BACKENDS)})"]
        if backend not in cls.ACCEPTED_BACKENDS:
            return [f"{cls.KEY}.backend = {backend!r} is not a known backend (accepted: {', '.join(cls.ACCEPTED_BACKENDS)})"]
        return []

    @classmethod
    def from_entry(cls, entry: Mapping[str, Any]) -> DataSpec | None:
        """The declaration of a repository entry, or ``None`` for a Git-only one.

        Raises ``ValueError`` naming every problem when the declaration is
        refused; a document's ``validate`` reports them first, with the
        repository's name.
        """
        refused = cls.problems(entry)
        if refused:
            raise ValueError("; ".join(refused))
        declared = entry.get(cls.KEY)
        if declared is None:
            return None
        service = declared.get("service")
        return cls(backend=str(declared["backend"]),
                   service=None if service is None else DataService(service["alias"], service["path"]))

    @classmethod
    def leaf(cls, table: Mapping[str, Any]) -> dict[str, Any]:
        """The ``data`` of a ``.gts`` repository leaf: the keys it names, never a copy of the whole table."""
        named = {key: table[key] for key in cls.LEAF_KEYS if key in table}
        if isinstance(service := named.get("service"), Mapping):
            named["service"] = {key: service[key] for key in DataService.KEYS if key in service}
        return named

    def to_dict(self) -> dict[str, Any]:
        """The table written back to a ``.cgs`` entry or a ``[[repo_state]]``."""
        service = {} if self.service is None else {"service": self.service.to_dict()}
        return {"backend": self.backend, **service}


__all__ = ["DataService", "DataSpec"]
