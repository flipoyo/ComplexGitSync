"""network_address — what counts as a server address in clear, and how to hide one.

Ring: 0 (pure — text in, answers out; no I/O)
Contract: ``NetworkAddress`` is the one place that knows what a server address
    looks like: an IPv4 or IPv6 literal, or a hostname under a provider's
    reverse-DNS pattern (``ip-<n>-<n>-<n>``), which spells the address out. It
    finds them, redacts them, and says whether the host of an ``ssh://`` DVC
    remote is a bare alias. No answer ever repeats what it found.
Imports: none

The documentation ranges (TEST-NET-1 to 3 and ``2001:db8::/32``) are allowed,
so docs and tests can show an example (DataServerAddress SD3). Used by the
``commit``/``push`` guard, by the memory writers, and by ``DataService``.
"""

from __future__ import annotations

import ipaddress
import re


class NetworkAddress:
    """Finds, redacts and names server addresses in text."""

    #: An SSH ``Host`` token: what a ``service.alias`` and an ``ssh://`` remote's host may be.
    ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
    #: Ranges reserved for documentation, which name no machine.
    DOCUMENTATION = tuple(
        ipaddress.ip_network(block)
        for block in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
    )

    #: A dotted quad that is not part of a longer word or dotted number (a version such as ``v1.2.3.4``).
    #: An underscore does not make it a word: ``host_<address>`` still names the machine.
    _IPV4 = re.compile(r"(?<![A-Za-z0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![A-Za-z0-9]|\.\d)")
    #: A run of hex groups and colons that is not part of a longer word (``conda-forge::numpy``).
    _IPV6 = re.compile(
        r"(?<![A-Za-z0-9.])(?:[0-9A-Fa-f]{0,4}:){2,7}(?:(?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]{0,4})(?![A-Za-z0-9:])"
    )
    #: The word a colon joins to what follows it (``host:`` in ``host:<address>``).
    _BEFORE_COLON = re.compile(r"([A-Za-z0-9]*):$")
    #: A whole hostname holding a provider's reverse-DNS label.
    _REVERSE_DNS = re.compile(
        r"(?<![A-Za-z0-9.-])(?:[A-Za-z0-9-]+\.)*?(?:[A-Za-z0-9]+-)*?"
        r"ip-\d{1,3}-\d{1,3}-\d{1,3}(?!\d)[A-Za-z0-9.-]*",
        re.IGNORECASE,
    )
    #: An ``ssh://`` URL set in a DVC config, capturing everything before the path.
    _SSH_URL = re.compile(r"""^\s*url\s*=\s*['"]?ssh://(?P<netloc>[^/'"\s?#]*)""", re.IGNORECASE)

    #: What a redacted address is written as.
    REDACTED = "***"

    @classmethod
    def literal_kind(cls, text: str) -> str | None:
        """``"an IPv4 address"`` or ``"an IPv6 address"`` when *text* as a whole is one, else ``None``."""
        try:
            parsed = ipaddress.ip_address(text.strip().strip("[]").partition("%")[0])
        except ValueError:
            return None
        return f"an IPv{parsed.version} address"

    @classmethod
    def spans(cls, text: str) -> list[tuple[int, int, str]]:
        """``(start, end, kind)`` of every address in *text*, in order, documentation ranges left out."""
        found: list[tuple[int, int, str]] = []
        for pattern in (cls._IPV4, cls._IPV6):
            for match in pattern.finditer(text):
                if cls._names_a_machine(match.group()) and not cls._continues_a_hex_run(text, match.start()):
                    found.append((match.start(), match.end(), cls.literal_kind(match.group()) or ""))
        for match in cls._REVERSE_DNS.finditer(text):
            found.append((match.start(), match.end(), "a provider reverse-DNS name"))
        return sorted(found)

    @classmethod
    def problem(cls, text: str) -> str | None:
        """What kind of address *text* holds, the first one, or ``None``; never the address itself."""
        found = cls.spans(text)
        return found[0][2] if found else None

    @classmethod
    def redact(cls, text: str) -> str:
        """*text* with every address replaced by ``***``."""
        pieces: list[str] = []
        done = 0
        for start, end, _ in cls.spans(text):
            if start >= done:
                pieces += [text[done:start], cls.REDACTED]
            done = max(done, end)
        return "".join([*pieces, text[done:]])

    @classmethod
    def ssh_remote_problem(cls, line: str) -> str | None:
        """Why a DVC config *line* names an ``ssh://`` host that is not a bare alias, or ``None``."""
        match = cls._SSH_URL.match(line)
        if match is None:
            return None
        netloc = match.group("netloc")
        if "@" in netloc:
            return "an ssh:// remote that names a user"
        if ":" in netloc:
            return "an ssh:// remote that names a port or an IPv6 address"
        if "." in netloc:
            return "an ssh:// remote whose host is a name with a dot, not a bare alias"
        return None if cls.ALIAS.fullmatch(netloc) else "an ssh:// remote with no bare alias as its host"

    @classmethod
    def _continues_a_hex_run(cls, text: str, start: int) -> bool:
        """True when *start* is the middle of a longer run of hex groups (a key fingerprint), not an address.

        After a colon, only a word that could not be a hex group (``host:``) lets an address begin.
        """
        joined = cls._BEFORE_COLON.search(text, max(0, start - 64), start)
        return joined is not None and all(letter in "0123456789abcdefABCDEF" for letter in joined.group(1))

    @classmethod
    def _names_a_machine(cls, literal: str) -> bool:
        try:
            address = ipaddress.ip_address(literal)
        except ValueError:
            return False
        if literal == "::":  # also ordinary syntax, and no machine's address
            return False
        return not any(address in block for block in cls.DOCUMENTATION)


__all__ = ["NetworkAddress"]
