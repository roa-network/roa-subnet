"""DEFS r18o tests (r18n audit review V18N H + M). On r18n every test here FAILS; none errors at collection."""
import importlib.util
import os
from pathlib import Path
import pytest
import roa.economy.market as M
import roa.economy.networks as N

_R18L = Path(__file__).with_name("test_defs_r18l.py")
_spec = importlib.util.spec_from_file_location("r18l_helpers", _R18L)
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)


def test_r18o_symlinked_intermediate_folder_is_refused(tmp_path):
    real = tmp_path / "real"
    (real / "networks").mkdir(parents=True)
    src = Path(M.NETWORKS_DIR) / "local.json"
    f = real / "networks" / "local.json"
    f.write_bytes(src.read_bytes())
    link = tmp_path / "config"
    link.symlink_to(real, target_is_directory=True)
    folder = str(link / "networks")          # 'config' is a symlink; 'networks' itself is not
    with pytest.raises(N.ConfigError) as e:
        fd, _ = N._open_in_folder(str(f), folder)
        os.close(fd)
    assert str(tmp_path) not in str(e.value)


def test_r18o_real_folder_still_opens(tmp_path):
    real = tmp_path / "nets"; real.mkdir()
    src = Path(M.NETWORKS_DIR) / "local.json"
    f = real / "local.json"; f.write_bytes(src.read_bytes())
    fd, st = N._open_in_folder(str(f), os.path.realpath(str(real)))
    os.close(fd)
    assert st.st_size == f.stat().st_size


def test_r18o_walk_helper_exists():
    assert getattr(N, "_walk_folder", None) is not None, "_walk_folder missing (r18n)"


class _Counting(os.PathLike):
    def __init__(self, p):
        self.p, self.n = str(p), 0

    def __fspath__(self):
        self.n += 1
        return self.p


def test_r18o_pathlike_is_converted_once_per_start(tmp_path):
    _world, kw = L._live615(tmp_path / "c")
    cp = _Counting(L.SHIPPED_615)
    started = M.Marketplace(**dict(kw, network_file=cp))
    assert started.funded_problems() == []
    assert cp.n == 1
