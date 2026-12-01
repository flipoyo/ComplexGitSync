"""DvcBackend S1 and S3: the service table, what counts as an address, and what the memory records.

Offline: no Git, no DVC, no network. Every address here is made up; the refused ones lie outside the
documentation ranges on purpose, since those are allowed.
"""

from __future__ import annotations

import pytest

from ComplexGitSync.errors import ConfigValidationError
from ComplexGitSync.git_repo.data_spec import DataService, DataSpec
from ComplexGitSync.git_repo.network_address import NetworkAddress
from ComplexGitSync.merkle import MerkleRoot
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.gts_document import GtsDocument
from ComplexGitSync.tree.memory.ledger_store import ArgvScrubber
from ComplexGitSync.tree.memory.states import MemoryStates
from ComplexGitSync.tree.registry import RegistryTranslator

SERVICE = {"alias": "store-1", "path": "/srv/dvc/forcing"}


def _document(service, *, where: str = ".") -> dict:
    data = {"backend": "dvc", **({"service": service} if service is not None else {})}
    root = {"repository": "gitlab:owner/twin", "relative_path": "."}
    child = {"repository": "gitlab:owner/results", "relative_path": "results"}
    (root if where == "." else child)["data"] = data
    return {"project": "twin", "repos": [root, child]}


def _snapshot(tmp_path, service, *, where: str = ".") -> GtsDocument:
    path = tmp_path / "twin.cgs"
    CgsDocument.from_dict(_document(service, where=where)).to_toml(path)
    registry = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(path), path)
    for entry in registry.values():
        entry.commit_sha = "a" * 40
    document = RegistryTranslator.to_gts_document(registry, command_origin="clone", source_cgs_path=path)
    document.ensure_snapshot_hash()
    return document


@pytest.mark.parametrize("where", [".", "results"])
def test_a_service_goes_from_cgs_to_gts_and_back_unchanged_on_the_root_and_on_a_child(tmp_path, where):
    document = _snapshot(tmp_path, SERVICE, where=where)
    written = tmp_path / "state.gts"
    document.to_toml(written)
    restored = RegistryTranslator.from_gts_document(GtsDocument.from_toml(written), tree_root=tmp_path)

    held = [repo.data for repo in restored.values() if repo.data is not None]
    assert held == [DataSpec("dvc", DataService("store-1", "/srv/dvc/forcing"))]
    exported = tmp_path / "exported.cgs"
    restored.to_cgs().to_toml(exported)
    assert [repo["data"] for repo in CgsDocument.from_toml(exported).repos if "data" in repo] == [
        {"backend": "dvc", "service": SERVICE}]
    assert document.integrity_schema == MerkleRoot.DATA_SCHEMA


@pytest.mark.parametrize(("alias", "reason"), [
    ("10.20.30.40", "is an IPv4 address"),
    ("fd12:3456:1::2", "is an IPv6 address"),
    ("me@store-1", "names a user"),
    ("ns0000000.ip-10-20-30.example", "holds a dot, as a hostname or a reverse DNS name does"),
])
def test_each_address_as_an_alias_is_refused_offline_with_its_own_reason_and_not_repeated(alias, reason):
    with pytest.raises(ConfigValidationError) as caught:
        CgsDocument.from_dict(_document({"alias": alias, "path": "/srv"}))

    assert f"data.service.alias {reason}" in str(caught.value)
    assert alias not in str(caught.value)


@pytest.mark.parametrize(("service", "reason"), [
    ("store-1", "data.service must be a table"),
    ({"alias": "store-1"}, "data.service.path is missing"),
    ({"path": "/srv"}, "data.service.alias is missing"),
    ({**SERVICE, "user": "me"}, "data.service.user is not a known key"),
    ({**SERVICE, "alias": "s3://bucket"}, "only SSH is supported"),
    ({**SERVICE, "alias": "store:22"}, "holds a colon"),
    ({**SERVICE, "alias": "12345"}, "is only digits"),
    ({**SERVICE, "alias": "ip-10-20-30"}, "spells out an address"),
    ({**SERVICE, "alias": "-oProxyCommand=x"}, "is not an SSH alias"),
    ({**SERVICE, "path": "srv/dvc"}, "must be an absolute path"),
    ({**SERVICE, "path": "//host/srv"}, "must be an absolute path"),
    ({**SERVICE, "path": "/srv/me@host"}, "must be a plain path"),
    ({**SERVICE, "path": "/srv/10.20.30.40/dvc"}, "holds an IPv4 address"),
])
def test_what_else_a_service_refuses(service, reason):
    with pytest.raises(ConfigValidationError) as caught:
        CgsDocument.from_dict(_document(service))
    assert reason in str(caught.value)


def test_a_backend_only_state_keeps_its_leaf_and_name(tmp_path):
    document = _snapshot(tmp_path, None)
    leaf = next(leaf for leaf in document._repo_leaves() if "data" in leaf)

    assert leaf["data"] == {"backend": "dvc"}  # exactly what 8.16.3 hashed
    assert DataSpec.leaf({"backend": "dvc"}) == {"backend": "dvc"}


def test_the_leaf_names_its_data_keys(tmp_path):
    assert DataSpec.leaf({"service": {**SERVICE, "extra": 1}, "backend": "dvc", "other": 2}) == {
        "backend": "dvc", "service": SERVICE}


def test_the_alias_and_the_path_change_a_states_name(tmp_path):
    names = {
        _snapshot(tmp_path, service).snapshot_hash
        for service in (None, SERVICE, {**SERVICE, "alias": "store-2"}, {**SERVICE, "path": "/srv/other"})
    }
    assert len(names) == 4
    assert _snapshot(tmp_path, SERVICE).snapshot_hash == _snapshot(tmp_path, dict(SERVICE)).snapshot_hash


# --- what counts as an address ------------------------------------------------------------


@pytest.mark.parametrize("text", [
    'host = "10.20.30.40"', "connect to 10.0.0.1.", "ssh://root@10.1.2.3:22/x", "[fd12:3456::1]:22",
    "addr 127.0.0.1", "::ffff:10.20.30.40", "host_10.1.2.3", "10.1.2.3_backup", "host:fd12:3456:1::2",
    "server_fd12:3456:1::2", "ns0000000.ip-10-20-30.example", "https://ns1.ip-10-20-30.example/x",
])
def test_an_address_is_found_and_redacted(text):
    assert NetworkAddress.problem(text)
    assert not NetworkAddress.problem(NetworkAddress.redact(text))


@pytest.mark.parametrize("text", [
    "HostName 192.0.2.10", "198.51.100.7 and 203.0.113.9", "2001:db8::1", "python = \"3.11.*\"",
    "version v1.2.3.4", "release 1.2.3.4.5", "at 12:34:56", "conda-forge::numpy", "std::string",
    "sha256:0123456789abcdef", "2026-11-30T12:34:56+00:00", "https://dvc.org/doc",
    "aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99", "url = ssh://store-1/srv", "999.999.999.999",
])
def test_ordinary_text_and_documentation_ranges_are_not_addresses(text):
    assert NetworkAddress.problem(text) is None and NetworkAddress.redact(text) == text


@pytest.mark.parametrize(("line", "refused"), [
    ("    url = ssh://store-1/srv/dvc", False),
    ("url = /srv/dvc", False),
    ("url = https://dvc.example.com/x", False),
    ("    url = ssh://data.example.com/srv", True),
    ("    url = ssh://me@store-1/srv", True),
    ("url=ssh://store-1:2222/srv", True),
    ("url = ssh:///srv", True),
])
def test_an_ssh_remote_in_a_dvc_config_names_a_bare_alias(line, refused):
    assert bool(NetworkAddress.ssh_remote_problem(line)) is refused


# --- the memory, the last line of defence -------------------------------------------------


def test_a_state_holding_an_address_is_never_written_and_the_refusal_does_not_repeat_it(tmp_path):
    states = MemoryStates(tmp_path)

    with pytest.raises(ConfigValidationError, match=r"line 2 of this State \(gitprovider_url\)") as caught:
        states.write("a" * 64, lambda path: path.write_text('a = 1\ngitprovider_url = "http://10.20.30.40"\n'))

    assert "10.20.30.40" not in str(caught.value)
    assert not list(tmp_path.rglob("*.gts")) and not list(tmp_path.rglob("*.tmp"))


def test_the_ledger_records_no_address():
    assert ArgvScrubber.scrub(["configure", "--url", "http://10.20.30.40/x", "mail 10.0.0.1"]) == [
        "configure", "--url", "http://***/x", "mail ***"]
