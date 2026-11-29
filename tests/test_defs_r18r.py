"""DEFS r18r tests (r18q audits review M + review M; review L coverage). On r18q test A FAILS; B-D are regression coverage
of the r18o/r18q fixes asked for by the auditors (they may pass on r18q)."""
import importlib.util
import os
import shutil
from pathlib import Path
import pytest
import roa.economy.market as M
import roa.economy.networks as N

_R18L = Path(__file__).with_name("test_defs_r18l.py")
_spec = importlib.util.spec_from_file_location("r18l_helpers_r", _R18L)
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)


def test_r18r_a_missing_load_time_identity_refuses_and_the_loader_is_not_called(tmp_path, monkeypatch):
    called = []
    orig = N.read_network_file
    monkeypatch.setattr(N, "read_network_file", lambda *a, **k: called.append(1) or orig(*a, **k))
    monkeypatch.setattr(M, "NETWORKS_DIR_ID", None, raising=False)
    _world, kw = L._live615(tmp_path / "a")
    with pytest.raises(M.MarketError, match="replaced since this program started") as e:
        M.Marketplace(**dict(kw, network_file=str(L.SHIPPED_615)))
    assert called == [] and str(tmp_path) not in str(e.value)


def test_r18r_b_a_real_directory_swapped_in_at_the_walk_is_refused(tmp_path, monkeypatch):
    nets = tmp_path / "repo" / "config" / "networks"; nets.mkdir(parents=True)
    target = nets / "test-615.json"
    shutil.copyfile(L.SHIPPED_615, target)
    folder = os.path.realpath(str(nets))
    monkeypatch.setattr(M, "NETWORKS_DIR", folder)
    monkeypatch.setattr(M, "_NETWORKS_DIR_AT_LOAD", folder, raising=False)
    monkeypatch.setattr(M, "NETWORKS_DIR_ID", M._dir_identity(folder), raising=False)
    real_walk = N._walk_folder
    def swapping_walk(f, flags):
        os.rename(folder, folder + ".aside")
        os.mkdir(folder)
        Path(folder, "test-615.json").write_bytes(Path(folder + ".aside", "test-615.json").read_bytes() + b" ")
        return real_walk(f, flags)
    monkeypatch.setattr(N, "_walk_folder", swapping_walk)
    _world, kw = L._live615(tmp_path / "b")
    with pytest.raises(M.MarketError) as e:
        M.Marketplace(**dict(kw, network_file=str(Path(folder, "test-615.json"))))
    assert str(tmp_path) not in str(e.value)


class _OsErrPath(os.PathLike):
    def __init__(self, secret):
        self.secret = secret
    def __fspath__(self):
        raise OSError(self.secret)


def test_r18r_c_a_failing_pathlike_gives_a_pathfree_refusal(tmp_path):
    secret = str(tmp_path / "secret" / "host" / "path")
    _world, kw = L._live615(tmp_path / "c")
    with pytest.raises(M.MarketError) as e:
        M.Marketplace(**dict(kw, network_file=_OsErrPath(secret)))
    assert secret not in str(e.value) and secret not in repr(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


def _fds():
    return len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None


def test_r18r_d_no_descriptor_leak_on_refusal_or_success(tmp_path):
    if _fds() is None:
        pytest.skip("no /proc/self/fd")
    real = tmp_path / "nets"; real.mkdir()
    f = real / "local.json"; f.write_bytes((Path(M.NETWORKS_DIR) / "local.json").read_bytes())
    folder = os.path.realpath(str(real)); st = os.stat(folder)
    before = _fds()
    for _ in range(5):
        with pytest.raises(N.ConfigError):
            N.read_network_file(str(f), folder=folder, folder_identity=(st.st_dev, st.st_ino + 1))
        link = tmp_path / "lnk"
        if not link.exists():
            link.symlink_to(tmp_path, target_is_directory=True)
        with pytest.raises(N.ConfigError):
            N.read_network_file(str(f), folder=str(link / "nets"), folder_identity=(st.st_dev, st.st_ino))
        N.read_network_file(str(f), folder=folder, folder_identity=(st.st_dev, st.st_ino))
    assert _fds() == before
