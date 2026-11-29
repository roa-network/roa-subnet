"""DEFS r18m: the r18l audits (review M1, L1, L2; review H, M, L; review M1; review L2) on an owner ruling (Q5).

Ruling an owner ruling, as recorded: "a LIVE (mainnet) start refuses a network file from outside the repo's own config/networks
folder; every start records the file real path + sha256 and the daily report shows them; the 615 runner passes the
repo's own test-615.json (not a copy); tests keep temp files for non-live starts only".

r18l resolved the real path, then opened it again by name (a symlink put there in between was followed), read and
parsed an outside file before a live start refused it, read without a size cap, let OS errors out with the path, and
put the caller's file name into a refusal as given. r18m: a live start gives the loader the folder, so an outside file is
refused before it is opened; the file is opened with O_NOFOLLOW (through a descriptor of the folder when live), must be
a regular file whose device and inode equal the checked path's, at most 1 MiB is read, OS errors are short
ConfigErrors, and the name in a refusal is printable and capped.

Every name imported at module level exists on r18l, so a run on r18l fails per test, not at import. Loader-level tests
use a test folder; the repo's own folder is never written.

    1   MUST-FAIL on r18l: a live start on an outside file never opens or parses it
    2a  MUST-FAIL on r18l: a symlink swapped in after the real path was checked is refused (no folder)
    2b  MUST-FAIL on r18l: the same with the folder given (r18l: no folder parameter)
    3   MUST-FAIL on r18l: a directory and a bad path are short ConfigErrors without the path
    4   MUST-FAIL on r18l: a file over 1 MiB is refused as too large
    5   MUST-FAIL on r18l: the file name in a refusal is printable and capped
    6   MUST-FAIL on r18l: a config object with no network label is not local testing
    7   COVERAGE (passes on r18l too): the loader's sha256 is of the file's bytes; the repo file still starts live
"""

from __future__ import annotations

import builtins
import hashlib
import os
from types import SimpleNamespace

import pytest

from _eco_util import NETUID, make_world
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import market as M
from roa.economy import networks as NW
from test_defs_r18k import _bare, _named, _write
from test_defs_r18l import NETWORK_FILES, SHIPPED_615, _copy, _live615


def _swap_after_realpath(monkeypatch, target, replacement):
    """realpath() answers as before; right after it answers for target, target is replaced by a symlink to
    replacement (the race review V18L M1 describes, made deterministic)."""
    real_realpath = os.path.realpath
    target_real = real_realpath(target)

    def racing(path, *args, **kwargs):
        answer = real_realpath(path, *args, **kwargs)
        if answer == target_real and not os.path.islink(target_real):
            os.unlink(target_real)
            os.symlink(replacement, target_real)
        return answer

    monkeypatch.setattr(NW.os.path, "realpath", racing)


def test_r18m_1_a_live_start_on_an_outside_file_never_opens_or_parses_it(tmp_path, monkeypatch):
    """MUST-FAIL on r18l (review V18L M, review V18L M1; an owner ruling). r18l opened, read and parsed the outside
    copy, then refused the start. r18m: the loader gets the folder and refuses on the real path before any open."""
    outside = os.path.realpath(_copy(SHIPPED_615, tmp_path / "copy" / "test-615.json"))
    _world, kw = _live615(tmp_path / "a")
    opened, parsed = [], []
    real_open, real_os_open, real_parse = builtins.open, os.open, NW.parse_config

    def spy_open(file, *args, **kwargs):
        opened.append(file)
        return real_open(file, *args, **kwargs)

    def spy_os_open(path, *args, **kwargs):
        opened.append(path)
        return real_os_open(path, *args, **kwargs)

    def spy_parse(raw, *args, **kwargs):
        parsed.append(raw)
        return real_parse(raw, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(os, "open", spy_os_open)
    monkeypatch.setattr(NW, "parse_config", spy_parse)
    with pytest.raises(M.MarketError, match=r"outside\s+the\s+repo's\s+own\s+config/networks\s+folder"):
        M.Marketplace(**dict(kw, network_file=outside))
    monkeypatch.undo()
    assert parsed == []  # r18l: parsed once
    assert not [name for name in opened if isinstance(name, (str, os.PathLike))
                and os.fspath(name) == outside]  # r18l: opened by its real path


def test_r18m_2a_a_symlink_swapped_in_after_the_check_is_refused(tmp_path, monkeypatch):
    """MUST-FAIL on r18l (review V18L M1). r18l: open() followed the new symlink and returned the outside bytes under
    the checked path (DID NOT RAISE). r18m: O_NOFOLLOW refuses it."""
    checked = _copy(SHIPPED_615, tmp_path / "folder" / "test-615.json")
    outside = _copy(SHIPPED_615, tmp_path / "outside" / "test-615.json")
    _swap_after_realpath(monkeypatch, checked, outside)
    with pytest.raises(ConfigError, match=r"changed\s+while\s+it\s+was\s+read"):
        NW.read_network_file(checked)


def test_r18m_2b_with_the_folder_given_the_swap_is_refused_too(tmp_path, monkeypatch):
    """MUST-FAIL on r18l (review V18L H, review V18L M1): r18l has no folder parameter (TypeError). r18m: the folder is
    opened as a descriptor and the file's name is opened relative to it with O_NOFOLLOW."""
    folder = os.path.realpath(tmp_path / "folder")
    checked = _copy(SHIPPED_615, tmp_path / "folder" / "test-615.json")
    outside = _copy(SHIPPED_615, tmp_path / "outside" / "test-615.json")
    config, real, digest = NW.read_network_file(checked, folder=folder)
    assert real == os.path.realpath(checked) and config.netuid == 615
    _swap_after_realpath(monkeypatch, checked, outside)
    with pytest.raises(ConfigError, match=r"changed\s+while\s+it\s+was\s+read"):
        NW.read_network_file(checked, folder=folder)


def test_r18m_3_a_directory_and_a_bad_path_are_short_config_errors(tmp_path):
    """MUST-FAIL on r18l (review V18L L1, review V18L L): r18l let IsADirectoryError / NotADirectoryError out, path in the
    text. r18m: ConfigError, no path."""
    secret_folder = tmp_path / "a-folder-the-error-must-not-name"
    (secret_folder / "dir.json").mkdir(parents=True)
    plain = _copy(SHIPPED_615, secret_folder / "plain.json")
    with pytest.raises(ConfigError, match=r"not\s+a\s+regular\s+file") as refused:
        NW.read_network_file(secret_folder / "dir.json")
    assert "a-folder-the-error-must-not-name" not in str(refused.value)
    with pytest.raises(ConfigError, match=r"cannot\s+be\s+read") as refused:
        NW.read_network_file(os.path.join(plain, "below.json"))
    assert "a-folder-the-error-must-not-name" not in str(refused.value)


def test_r18m_4_a_file_over_one_mib_is_refused_as_too_large(tmp_path):
    """MUST-FAIL on r18l (review V18L L2): r18l read it whole and failed later in parse_config with another text."""
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (1024 * 1024) + b"{}")
    with pytest.raises(ConfigError, match=r"too\s+large"):
        NW.read_network_file(big)


def test_r18m_5_the_file_name_in_a_refusal_is_printable_and_capped(tmp_path):
    """MUST-FAIL on r18l (review V18L L): r18l put the name into the refusal as given (a newline included)."""
    signer = throwaway_keypair().ss58_address
    for name, shown in (("bad\nname.json", "bad?name.json"), ("n" * 200 + ".json", "n" * 80 + "...")):
        with pytest.raises(M.MarketError) as refused:
            _bare(make_world(), netuid=NETUID, network="test", held_lock_signer=signer,
                  network_file=str(tmp_path / name))
        text = str(refused.value)
        assert "\n" not in text and "n" * 81 not in text
        assert f"(ConfigError; file {shown})" in text


def test_r18m_6_a_config_object_with_no_network_label_is_not_local_testing(tmp_path):
    """MUST-FAIL on r18l (review V18L L2): r18l tested the file's label with "in LOCAL_NETWORKS", which holds None.
    Not reachable through parse_config (it requires a label); pinned on the method itself."""
    local = NW.load_config(NETWORK_FILES / "local.json")
    read = _named(make_world(), tmp_path / "r", None, network="local",
                  network_file=_write(tmp_path / "loc", local, held_lock_signer=None,
                                     held_lock_signer_key_type=None))  # FIX-M (an owner ruling one field): no signer = no key type either (the loader refuses a key type alone)
    assert read._local_testing() is True
    object.__setattr__(read, "_network_config", SimpleNamespace(network=None))
    assert read._local_testing() is False  # r18l: True


def test_r18m_7_coverage_the_sha256_is_of_the_bytes_and_the_repo_file_still_starts_live(tmp_path):
    """COVERAGE (passes on r18l too; an owner ruling: "every start records the file real path + sha256")."""
    with open(SHIPPED_615, "rb") as handle:
        want = hashlib.sha256(handle.read()).hexdigest()
    _config, real, digest = NW.read_network_file(SHIPPED_615)
    assert (real, digest) == (os.path.realpath(SHIPPED_615), want)
    _world, kw = _live615(tmp_path)
    live = M.Marketplace(**dict(kw, network_file=str(SHIPPED_615)))
    assert live.network_file_record() == {"real_path": real, "sha256": want, "in_repo_folder": True}
    assert live.funded_problems() == []
