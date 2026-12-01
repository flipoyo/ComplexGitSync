"""dvc_remote — the remote DVC would really use, read from its merged configuration.

Ring: 0 (pure — text in, values out; no I/O)
Contract: ``DvcRemote`` is what ``dvc config --list --show-origin`` says after
    every config level is applied, the later one winning, so a
    ``.dvc/config.local`` that silently overrides ``.dvc/config`` is seen. It
    compares that remote with a declared ``DataService`` and names what is wrong
    with it, never printing its URL, which may hold an address.
Imports: data_spec, network_address
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ..git_repo.data_spec import DataService
from ..git_repo.network_address import NetworkAddress


@dataclass(frozen=True, slots=True)
class DvcRemote:
    """The default remote after every config level, and whether any remote exists at all."""

    #: Every remote some level gives a URL.
    names: tuple[str, ...] = ()
    #: ``core.remote``, when it names a remote that has a URL.
    name: str | None = None
    #: The default remote's own options (``url``, ``verify``, ``ask_password``, ...).
    options: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    #: Options that send an ``ssh://`` remote somewhere its URL does not say.
    _OVERRIDES = ("host", "port", "user")

    @classmethod
    def parse(cls, listing: str) -> DvcRemote:
        """Read ``dvc config --list --show-origin``: ``<file>\\t<key>=<value>`` lines, in level order."""
        settings: dict[str, str] = {}
        for line in listing.splitlines():
            key, separator, value = line.rpartition("\t")[2].partition("=")
            if separator:
                settings[key.strip()] = value.strip()
        remotes: dict[str, dict[str, str]] = {}
        for key, value in settings.items():
            if key.startswith("remote."):
                name, _, option = key[len("remote."):].rpartition(".")
                if name:
                    remotes.setdefault(name, {})[option] = value
        names = tuple(sorted(name for name, options in remotes.items() if options.get("url")))
        default = settings.get("core.remote")
        if default not in names:
            return cls(names)
        return cls(names, default, MappingProxyType(remotes[default]))

    @property
    def url(self) -> str:
        """The default remote's URL, empty with no default. Never printed."""
        return self.options.get("url", "")

    @property
    def ssh_alias(self) -> str | None:
        """The host of the default remote when it is ``ssh://<bare alias>``, which ``ssh -G`` can be asked about."""
        scheme, separator, rest = self.url.partition("://")
        host = rest.partition("/")[0]
        return host if separator and scheme == "ssh" and NetworkAddress.ALIAS.fullmatch(host) else None

    def matches(self, service: DataService) -> bool:
        """Whether DVC would reach exactly the declared service: same URL, and nothing redirecting it."""
        return self.url.rstrip("/") == service.url.rstrip("/") and not set(self._OVERRIDES) & set(self.options)

    def warnings(self) -> tuple[str, ...]:
        """What is risky about the default remote; cgitsync reports it and changes nothing."""
        if self.name is None:
            return ()
        found = []
        if self.options.get("verify", "").lower() != "true":
            found.append(f"the DVC remote '{self.name}' has no verify = true: a corrupted download is not detected")
        if self.options.get("ask_password", "").lower() == "true":
            found.append(f"the DVC remote '{self.name}' has ask_password: DVC runs without prompts here, "
                         "so it needs an SSH key that works without one")
        return tuple(found)


__all__ = ["DvcRemote"]
