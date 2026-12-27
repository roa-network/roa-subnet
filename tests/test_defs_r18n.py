"""DEFS r18n tests (r18m audits review V18M H/M/L, review V18M M/L). On r18m every test here FAILS (names missing or
old behaviour); none may ERROR at collection (getattr, no top-level import of new names)."""
import os
import pytest
import roa.economy.market as market
import roa.economy.networks as networks


def _live_dir():
    fn = getattr(market, "live_networks_dir", None)
    assert fn is not None, "live_networks_dir missing (r18m)"
    return fn


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "config" / "networks").mkdir(parents=True)
    out = tmp_path / "outside"
    (out / "networks").mkdir(parents=True)
    return repo, out


def test_r18n_shipped_folder_is_accepted():
    fn = _live_dir()
    assert fn() == market.NETWORKS_DIR
    assert os.path.realpath(market.NETWORKS_DIR) == market.NETWORKS_DIR


def test_r18n_networks_symlink_to_outside_is_refused(tmp_path):
    fn = _live_dir()
    repo, out = _repo(tmp_path)
    nets = repo / "config" / "networks"
    nets.rmdir()
    nets.symlink_to(out / "networks", target_is_directory=True)
    with pytest.raises(market.MarketError) as e:
        fn(str(nets))
    assert str(tmp_path) not in str(e.value)


def test_r18n_config_symlink_to_outside_is_refused(tmp_path):
    fn = _live_dir()
    repo, out = _repo(tmp_path)
    cfg = repo / "config"
    (cfg / "networks").rmdir(); cfg.rmdir()
    cfg.symlink_to(out, target_is_directory=True)
    with pytest.raises(market.MarketError):
        fn(str(repo / "config" / "networks"))


def test_r18n_real_folder_in_tmp_repo_is_accepted(tmp_path):
    fn = _live_dir()
    repo, _ = _repo(tmp_path)
    real = os.path.realpath(str(repo / "config" / "networks"))
    assert fn(real) == real


def test_r18n_networks_dir_is_not_symlink_resolved():
    assert getattr(market, "REPO_ROOT", None) is not None, "REPO_ROOT missing (r18m)"
    assert market.NETWORKS_DIR == os.path.join(market.REPO_ROOT, "config", "networks")


def test_r18n_hard_link_in_folder_is_accepted_by_ruling(tmp_path):
    # pins the r18n interpretation (review V18M M / review V18M L): a hard link needs write access to the trusted folder
    assert "HARD LINK" in (networks.read_network_file.__doc__ or ""), "hard-link ruling not recorded (r18m)"
    folder = tmp_path / "nets"; folder.mkdir()
    src = os.path.join(market.NETWORKS_DIR, "local.json")
    if not os.path.exists(src):
        pytest.skip("no shipped local.json")
    outside = tmp_path / "outside.json"
    outside.write_bytes(open(src, "rb").read())
    inside = folder / "local.json"
    os.link(outside, inside)
    cfg, real, sha = networks.read_network_file(str(inside), folder=os.path.realpath(str(folder)))
    assert real == os.path.realpath(str(inside)) and len(sha) == 64


class _BadPath:
    def __fspath__(self):
        raise RuntimeError("/secret/host/path")


def test_r18n_bad_pathlike_is_a_pathfree_config_error():
    with pytest.raises(networks.ConfigError) as e:
        networks.read_network_file(_BadPath())
    assert "/secret" not in str(e.value)


def test_r18n_shown_name_of_bad_pathlike_is_question_mark():
    assert market._shown_file_name(_BadPath()) == "?"
