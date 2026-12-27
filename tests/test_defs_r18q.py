"""DEFS r18q tests (r18p audit review V18P H). On r18p every test here FAILS; none errors at collection."""
import importlib.util
import os
from pathlib import Path
import pytest
import roa.economy.market as M
import roa.economy.networks as N

_R18L = Path(__file__).with_name("test_defs_r18l.py")
_spec = importlib.util.spec_from_file_location("r18l_helpers_q", _R18L)
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)


def _copy_local(folder):
    src = Path(M.NETWORKS_DIR) / "local.json"
    f = Path(folder) / "local.json"
    f.write_bytes(src.read_bytes())
    return str(f)


def test_r18q_loader_refuses_a_folder_that_is_not_the_approved_one(tmp_path):
    real = tmp_path / "nets"; real.mkdir()
    f = _copy_local(real)
    folder = os.path.realpath(str(real))
    st = os.stat(folder)
    with pytest.raises(N.ConfigError, match="changed while it was read"):
        N.read_network_file(f, folder=folder, folder_identity=(st.st_dev, st.st_ino + 1))


def test_r18q_loader_takes_the_approved_folder(tmp_path):
    real = tmp_path / "nets"; real.mkdir()
    f = _copy_local(real)
    folder = os.path.realpath(str(real))
    st = os.stat(folder)
    _cfg, got, sha = N.read_network_file(f, folder=folder, folder_identity=(st.st_dev, st.st_ino))
    assert got == os.path.realpath(f) and len(sha) == 64


def test_r18q_a_live_start_hands_the_loader_the_folder_identity(tmp_path, monkeypatch):
    assert getattr(M, "NETWORKS_DIR_ID", None) is not None, "NETWORKS_DIR_ID missing (r18p)"
    seen = {}
    orig = N.read_network_file
    def spy(*a, **k):
        seen.update(k)
        return orig(*a, **k)
    monkeypatch.setattr(N, "read_network_file", spy)
    _world, kw = L._live615(tmp_path / "q")
    M.Marketplace(**dict(kw, network_file=str(L.SHIPPED_615)))
    assert seen.get("folder_identity") == M.NETWORKS_DIR_ID


def test_r18q_a_live_start_refuses_a_folder_replaced_since_the_program_started(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "NETWORKS_DIR_ID", (0, 0), raising=False)
    _world, kw = L._live615(tmp_path / "r")
    with pytest.raises(M.MarketError, match="replaced since this program started"):
        M.Marketplace(**dict(kw, network_file=str(L.SHIPPED_615)))
