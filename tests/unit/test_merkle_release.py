"""MerkleCore section 5 — the golden vectors of the release root.

The expected digests are computed here by an independent ``hashlib`` re-implementation, never by ``MerkleRoot``,
and the hex literals they gave on the day they were first computed are frozen below. If one changes, every release
root ever written changes.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from ComplexGitSync.merkle import MerkleError, MerkleRoot
from ComplexGitSync.operating_space.operating_space import OperatingSpace

C1, C2, C3, S4 = "1" * 40, "2" * 40, "3" * 40, "4" * 64
ALPHA, BETA = OperatingSpace.id_of("Alpha"), OperatingSpace.id_of("Beta")
EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _sha(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def _json(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _comp(path: str, commit: str) -> bytes:
    return _sha(b"CGS:COMP:v1\x00", _json({"relative_path": path, "commit": commit}))


def _ncomp(path: str, root: str) -> bytes:
    return _sha(b"CGS:NCOMP:v1\x00", _json({"relative_path": path, "release_root": root}))


def _mth(nodes: list[bytes]) -> bytes:
    if not nodes:
        return _sha(b"")
    if len(nodes) == 1:
        return nodes[0]
    k = 1
    while k * 2 < len(nodes):
        k *= 2
    return _sha(b"CGS:CNODE:v1\x00", _mth(nodes[:k]), _mth(nodes[k:]))


def _release(seed: str, nodes: list[bytes]) -> str:
    return _sha(b"CGS:RELEASE:v1\x00", bytes.fromhex(seed), _mth(nodes)).hex()


V3 = [("src/a", C2), (".", C1), ("docs", C3)]
V2_BETA = _release(BETA, [_comp(".", C1)])

# Frozen on 2026-12-05 from the independent implementation above.
GOLDEN = {
    "V1": "adce91ea061eb57fbab549ab65a50bc7d15dbc222fdaad1a41d2c6ed8a9f800b",
    "V2": "6a936f1ff56750255d0d230f6a4f340c58220636ea27a67d60f62f013192a3de",
    "V3": "0fa45fe7fe04097885bf74cb8d3d8a82e02ce98fd47be069a895351c0acd77c6",
    "V3_BETA": "2b4ca2b214d378e577a06ce434fefd748594f446b236ac601b693beb2b052e34",
    "V5": "2e839677ad1369a7eb26a8ada85e6a6adaa978fdad57d8de83fe05d304c5223d",
    "V6": "942d70d123b610b1c09c3471590c79c73da1888e1f0a5fdf4ee441471c05a91b",
}


def test_v1_the_empty_set():
    assert _mth([]).hex() == EMPTY
    assert MerkleRoot.release_root(ALPHA, []) == _release(ALPHA, []) == GOLDEN["V1"]


def test_v2_one_component_is_its_own_components_root():
    assert _mth([_comp(".", C1)]) == _comp(".", C1)
    assert MerkleRoot.component_hash(".", C1) == _comp(".", C1).hex()
    assert MerkleRoot.release_root(ALPHA, [(".", C1)]) == _release(ALPHA, [_comp(".", C1)]) == GOLDEN["V2"]


def test_v3_three_components_out_of_order():
    a, b, c = _comp(".", C1), _comp("docs", C3), _comp("src/a", C2)
    assert sorted(path.encode() for path, _ in V3) == [b".", b"docs", b"src/a"]
    assert _mth([a, b, c]) == _sha(b"CGS:CNODE:v1\x00", _sha(b"CGS:CNODE:v1\x00", a, b), c)
    root = MerkleRoot.release_root(ALPHA, V3)
    assert root == _release(ALPHA, [a, b, c]) == GOLDEN["V3"]
    assert MerkleRoot.release_root(ALPHA, sorted(V3)) == root


def test_v4_the_seed_changes_the_root_and_not_the_components():
    nodes = [_comp(".", C1), _comp("docs", C3), _comp("src/a", C2)]
    assert MerkleRoot.release_root(ALPHA, V3) != MerkleRoot.release_root(BETA, V3)
    assert MerkleRoot.release_root(BETA, V3) == _release(BETA, nodes) == GOLDEN["V3_BETA"]
    assert _mth(nodes) == _mth(list(nodes))


def test_v5_a_nested_component_hashes_under_its_own_tag():
    nested = MerkleRoot.nested_value(V2_BETA)
    assert nested == "release:" + V2_BETA
    nodes = [_comp(".", C1), _ncomp("cawaqs", V2_BETA), _comp("docs", C3)]
    assert MerkleRoot.release_root(ALPHA, [(".", C1), ("cawaqs", nested), ("docs", C3)]) == _release(ALPHA, nodes) == GOLDEN["V5"]
    assert MerkleRoot.component_hash("cawaqs", nested) == _ncomp("cawaqs", V2_BETA).hex()
    assert _ncomp("cawaqs", V2_BETA) != _comp("cawaqs", V2_BETA)  # the bare 64 hex is a valid commit string
    assert _ncomp("cawaqs", V2_BETA) != _comp("cawaqs", C1)
    assert MerkleRoot.component_hash("cawaqs", V2_BETA) == _comp("cawaqs", V2_BETA).hex()


def test_v6_both_commit_lengths_are_accepted_and_differ():
    assert MerkleRoot.component_hash(".", "1" * 40) != MerkleRoot.component_hash(".", "1" * 64)
    assert MerkleRoot.release_root(ALPHA, [(".", C1), ("lib", S4)]) == _release(ALPHA, [_comp(".", C1), _comp("lib", S4)]) == GOLDEN["V6"]


@pytest.mark.parametrize(
    ("components", "message"),
    [
        ([(".", C1), (".", C2)], "duplicate relative_path '.' in one release"),
        ([("a\\b", C1)], "must use forward slashes"),
        ([("", C1)], "no relative_path"),
        ([(".", "A" * 40)], "neither a commit"),
        ([(".", "1" * 39)], "neither a commit"),
        ([(".", "z" * 40)], "neither a commit"),
        ([(".", "release:" + "a" * 63)], "neither a commit"),
        ([(".", "release:" + "A" * 64)], "neither a commit"),
    ],
)
def test_v7_a_set_that_cannot_be_a_release_is_refused_by_name(components, message):
    with pytest.raises(MerkleError, match=message):
        MerkleRoot.release_root(ALPHA, components)


def test_v7_the_exact_texts():
    with pytest.raises(MerkleError) as caught:
        MerkleRoot.release_root(ALPHA, [("x", C1), ("x", C2)])
    assert str(caught.value) == "duplicate relative_path 'x' in one release"
    with pytest.raises(MerkleError) as caught:
        MerkleRoot.component_hash("x", "nope")
    assert str(caught.value) == "'nope' is neither a commit (40 or 64 lowercase hex) nor a release root"
    with pytest.raises(MerkleError) as caught:
        MerkleRoot.release_root("abc", [])
    assert str(caught.value) == "the seed 'abc' is not a 64-hex digest"


@pytest.mark.parametrize("seed", ["", "a" * 63, "A" * 64, "g" * 64])
def test_v7_a_seed_that_is_not_64_lowercase_hex_is_refused(seed):
    with pytest.raises(MerkleError, match="is not a 64-hex digest"):
        MerkleRoot.release_root(seed, [])


def test_nested_value_wants_64_lowercase_hex():
    with pytest.raises(MerkleError):
        MerkleRoot.nested_value("a" * 63)
    with pytest.raises(MerkleError):
        MerkleRoot.nested_value("A" * 64)
    assert MerkleRoot.RELEASE_SCHEMA == 1 and MerkleRoot.NESTED_PREFIX == "release:"
