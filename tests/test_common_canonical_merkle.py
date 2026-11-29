"""Tests for roa.common.canonical and roa.common.merkle."""

import hashlib

import pytest

from roa.common import canonical, merkle


def test_canonical_json_sorts_keys_and_has_no_spaces():
    data = {"b": 1, "a": [True, None, "x"], "c": {"z": 0, "y": -5}}
    assert canonical.canonical_json(data) == b'{"a":[true,null,"x"],"b":1,"c":{"y":-5,"z":0}}'


def test_canonical_json_keeps_non_ascii_as_utf8():
    assert canonical.canonical_json({"k": "caf\u00e9"}) == '{"k":"caf\u00e9"}'.encode("utf-8")


@pytest.mark.parametrize("bad", [1.5, {"a": 0.1}, [1, [2.0]], {"a": {"b": float("nan")}}])
def test_canonical_json_refuses_floats(bad):
    with pytest.raises(TypeError):
        canonical.canonical_json(bad)


def test_canonical_json_refuses_other_types_and_keys():
    with pytest.raises(TypeError):
        canonical.canonical_json({1: "a"})
    with pytest.raises(TypeError):
        canonical.canonical_json({"a": b"bytes"})
    with pytest.raises(TypeError):
        canonical.canonical_json({"a": {1, 2}})


def test_sha256_hex_known_value():
    assert (
        canonical.sha256_hex(b"")
        == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    assert canonical.is_sha256_hex(canonical.sha256_hex(b"abc"))
    assert not canonical.is_sha256_hex("E3B0" + "0" * 60)
    assert not canonical.is_sha256_hex("0x" + "0" * 62)
    assert not canonical.is_sha256_hex(None)


def test_hash_canonical_does_not_depend_on_key_order():
    assert canonical.hash_canonical({"a": 1, "b": 2}) == canonical.hash_canonical({"b": 2, "a": 1})
    assert canonical.hash_canonical({"a": 1, "b": 2}) != canonical.hash_canonical({"a": 2, "b": 1})


def test_tagged_hash_separates_tags_and_part_boundaries():
    assert canonical.tagged_hash("t1", b"x") != canonical.tagged_hash("t2", b"x")
    assert canonical.tagged_hash("t", b"ab", b"c") != canonical.tagged_hash("t", b"a", b"bc")
    assert canonical.tagged_hash("t", b"ab") != canonical.tagged_hash("t", b"ab", b"")
    assert len(canonical.tagged_hash("t")) == 32
    with pytest.raises(ValueError):
        canonical.tagged_hash("", b"x")
    with pytest.raises(TypeError):
        canonical.tagged_hash("t", "text")


def test_hex_to_bytes32_and_u64():
    digest = hashlib.sha256(b"x").hexdigest()
    assert canonical.hex_to_bytes32(digest) == canonical.hex_to_bytes32("0x" + digest)
    with pytest.raises(ValueError):
        canonical.hex_to_bytes32("abcd")
    assert canonical.u64_be(1) == b"\x00" * 7 + b"\x01"
    with pytest.raises(ValueError):
        canonical.u64_be(-1)
    with pytest.raises(ValueError):
        canonical.u64_be(2**64)


# ---------------------------------------------------------------- merkle ----


def test_merkle_empty_and_single_leaf():
    assert merkle.merkle_root([]) == hashlib.sha256(b"").digest()
    assert merkle.merkle_root([b"a"]) == hashlib.sha256(b"\x00a").digest()


def test_merkle_two_leaves_by_hand():
    left = hashlib.sha256(b"\x00a").digest()
    right = hashlib.sha256(b"\x00b").digest()
    assert merkle.merkle_root([b"a", b"b"]) == hashlib.sha256(b"\x01" + left + right).digest()


def test_merkle_three_leaves_splits_two_and_one():
    h = [hashlib.sha256(b"\x00" + x).digest() for x in (b"a", b"b", b"c")]
    left = hashlib.sha256(b"\x01" + h[0] + h[1]).digest()
    assert merkle.merkle_root([b"a", b"b", b"c"]) == hashlib.sha256(b"\x01" + left + h[2]).digest()


#: Reference roots for the RFC 6962 tree over these eight leaves (the test data of the
#: Certificate Transparency reference code). Computed here by roa.common.merkle and
#: compared with the published values on 2026-11-12: all eight agree.
_RFC6962_LEAVES = ["", "00", "10", "2021", "3031", "40414243", "5051525354555657",
                   "606162636465666768696a6b6c6d6e6f"]
_RFC6962_ROOTS = [
    "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
    "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
    "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
    "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
    "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
    "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
    "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
    "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
]


@pytest.mark.parametrize("count", list(range(1, 9)))
def test_merkle_matches_rfc6962_reference_roots(count):
    leaves = [bytes.fromhex(text) for text in _RFC6962_LEAVES[:count]]
    assert merkle.merkle_root(leaves).hex() == _RFC6962_ROOTS[count - 1]


def test_merkle_leaf_cannot_pose_as_node():
    """The 0x00 / 0x01 prefixes: a two-leaf tree is not the one-leaf tree of its node bytes."""
    left = merkle.leaf_hash(b"a")
    right = merkle.leaf_hash(b"b")
    assert merkle.merkle_root([b"a", b"b"]) != merkle.merkle_root([left + right])


def test_merkle_order_matters():
    assert merkle.merkle_root([b"a", b"b"]) != merkle.merkle_root([b"b", b"a"])


@pytest.mark.parametrize("size", list(range(1, 41)))
def test_merkle_proofs_verify_for_every_leaf(size):
    leaves = [f"leaf-{i}".encode() for i in range(size)]
    root = merkle.merkle_root(leaves)
    for index, leaf in enumerate(leaves):
        proof = merkle.merkle_proof(leaves, index)
        assert merkle.verify_proof(leaf, index, size, proof, root)
        # the same proof does not prove another leaf, index or size
        assert not merkle.verify_proof(leaf + b"x", index, size, proof, root)
        if size > 1:
            other = (index + 1) % size
            assert not merkle.verify_proof(leaf, other, size, proof, root)


def test_merkle_proof_tampering_and_bounds():
    leaves = [bytes([i]) for i in range(7)]
    root = merkle.merkle_root(leaves)
    proof = merkle.merkle_proof(leaves, 3)
    bad = list(proof)
    bad[0] = bytes(32)
    assert not merkle.verify_proof(leaves[3], 3, 7, bad, root)
    assert not merkle.verify_proof(leaves[3], 3, 7, proof[:-1], root)
    assert not merkle.verify_proof(leaves[3], 3, 7, proof + [bytes(32)], root)
    assert not merkle.verify_proof(leaves[3], 7, 7, proof, root)
    assert not merkle.verify_proof(leaves[3], -1, 7, proof, root)
    assert not merkle.verify_proof(leaves[3], 0, 0, [], root)
    with pytest.raises(IndexError):
        merkle.merkle_proof(leaves, 7)
