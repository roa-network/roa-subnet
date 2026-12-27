"""DEFS r18p tests (r18o audit review V18O M + L). On r18o the flag test FAILS; the others are controls."""
import os
from pathlib import Path
import pytest
import roa.economy.market as M
import roa.economy.networks as N


def test_r18p_parents_are_opened_path_only_and_folder_full(tmp_path, monkeypatch):
    o_path = getattr(os, "O_PATH", 0)
    if not o_path:
        pytest.skip("no O_PATH on this system")
    real = tmp_path / "a" / "nets"; real.mkdir(parents=True)
    folder = os.path.realpath(str(real))
    seen = []
    orig = os.open
    def spy(path, flags, *a, **k):
        seen.append((path, flags))
        return orig(path, flags, *a, **k)
    monkeypatch.setattr(os, "open", spy)
    fd = N._walk_folder(folder, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW | os.O_DIRECTORY)
    monkeypatch.setattr(os, "open", orig)
    os.close(fd)
    assert len(seen) == len([p for p in folder.split(os.sep) if p]) + 1
    assert all(f & o_path for _p, f in seen[:-1]), "parents must be O_PATH"
    assert not (seen[-1][1] & o_path), "the folder itself is opened with full flags"


def test_r18p_intermediate_symlink_still_refused(tmp_path):
    real = tmp_path / "real"; (real / "networks").mkdir(parents=True)
    link = tmp_path / "cfg"; link.symlink_to(real, target_is_directory=True)
    with pytest.raises(N.ConfigError):
        fd = N._walk_folder(str(link / "networks"), os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        os.close(fd)


def test_r18p_walked_folder_can_open_a_file(tmp_path):
    real = tmp_path / "nets"; real.mkdir()
    src = Path(M.NETWORKS_DIR) / "local.json"
    f = real / "local.json"; f.write_bytes(src.read_bytes())
    fd, st = N._open_in_folder(str(f), os.path.realpath(str(real)))
    os.close(fd)
    assert st.st_size == f.stat().st_size


def test_r18p_docstring_describes_the_walk():
    assert "_walk_folder" in (N._open_in_folder.__doc__ or "")
