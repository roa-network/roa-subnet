"""Tests for roa.common.config and roa.common.guard: dry-run by default, mainnet behind three locks."""

import argparse
import ast
import pathlib

import pytest

from roa.common import (
    ConfigError,
    DryRunOnly,
    GuardError,
    KeyPathMissing,
    MainnetNotAcknowledged,
    Mode,
    Settings,
    UnknownChain,
    WriteGuard,
    WritePermit,
    add_cli_arguments,
    load_operator_key,
    require_permit,
    settings_from_args,
)
from roa.common.config import MAINNET_GENESIS_HASH
from roa.common.testing import TEST_KEY_PATH, throwaway_keypair

OTHER_GENESIS = "0x" + "cd" * 32
ROA_SOURCE = pathlib.Path(__file__).resolve().parents[1] / "roa"


def _parse(argv, environ=None):
    parser = argparse.ArgumentParser()
    add_cli_arguments(parser)
    return settings_from_args(parser.parse_args(argv), environ or {})


# ---------------------------------------------------------------- config ----


def test_defaults_are_the_safe_ones():
    settings = Settings()
    assert settings.network == "local"
    assert settings.mode is Mode.DRY_RUN and settings.is_dry_run
    assert settings.key_path is None
    assert settings.i_understand_mainnet is False
    assert settings.network_explicit is False
    assert settings.proxy_type == "Weights"


def test_no_flags_means_dry_run_on_local():
    settings = _parse([])
    assert settings.network == "local" and settings.is_dry_run and settings.key_path is None


def test_environment_cannot_arm_a_write():
    environ = {
        "ROA_NETWORK": "finney",
        "ROA_NETUID": "77",
        "ROA_LIVE": "1",
        "ROA_MODE": "live",
        "ROA_I_UNDERSTAND_MAINNET": "1",
        "ROA_KEY_PATH": "/somewhere/key",
    }
    settings = Settings.from_env(environ)
    assert settings.network == "finney" and settings.netuid == 77
    assert settings.network_explicit is False
    assert settings.is_dry_run
    assert settings.i_understand_mainnet is False
    assert settings.key_path is None


def test_flags_are_read_and_network_flag_counts_as_explicit():
    settings = _parse(
        ["--network", "finney", "--netuid", "5", "--live", "--i-understand-mainnet",
         "--key-path", "/operator/key"]
    )
    assert settings.network == "finney" and settings.network_explicit
    assert settings.mode is Mode.LIVE and settings.i_understand_mainnet
    assert settings.key_path == "/operator/key" and settings.netuid == 5


def test_bad_settings_are_refused():
    with pytest.raises(ConfigError):
        Settings(network="mainnet")
    with pytest.raises(ConfigError):
        Settings(network="finney", endpoint="ws://127.0.0.1:9944")
    with pytest.raises(ConfigError):
        Settings(netuid=70000)
    with pytest.raises(ConfigError):
        Settings(proxy_type="Validate")
    with pytest.raises(ConfigError):
        Settings.from_env({"ROA_NETUID": "seven"})
    with pytest.raises(ConfigError):
        Settings().require_netuid()


def test_settings_are_frozen_and_summary_hides_the_key_path():
    settings = Settings(key_path="/operator/key", mode=Mode.LIVE)
    with pytest.raises(Exception):
        settings.mode = Mode.DRY_RUN  # type: ignore[misc]
    summary = settings.public_summary()
    assert summary["key_path_given"] is True
    assert "/operator/key" not in str(summary)


# ----------------------------------------------------------------- guard ----


def test_dry_run_refuses_every_write():
    guard = WriteGuard(Settings())
    with pytest.raises(DryRunOnly):
        guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)
    report = guard.describe(OTHER_GENESIS)
    assert report["write_allowed"] is False and report["error"] == "DryRunOnly"


def test_live_needs_a_key_path():
    guard = WriteGuard(Settings(mode=Mode.LIVE))
    with pytest.raises(KeyPathMissing):
        guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)


def test_live_needs_a_known_chain():
    guard = WriteGuard(Settings(mode=Mode.LIVE, key_path=TEST_KEY_PATH))
    for unknown in (None, ""):
        with pytest.raises(UnknownChain):
            guard.check_write(action="set_weights", chain_genesis_hash=unknown)


def test_local_chain_live_with_key_is_allowed():
    guard = WriteGuard(Settings(mode=Mode.LIVE, key_path=TEST_KEY_PATH))
    permit = guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)
    assert isinstance(permit, WritePermit)
    assert permit.is_mainnet is False and permit.action == "set_weights"
    assert guard.describe(OTHER_GENESIS)["write_allowed"] is True


def test_mainnet_under_a_local_label_is_refused():
    """The SDK lets an environment variable point "local" at any node. The guard looks at
    the genesis hash, so a mainnet node under the label "local" is still mainnet."""
    guard = WriteGuard(
        Settings(network="local", mode=Mode.LIVE, key_path=TEST_KEY_PATH, i_understand_mainnet=True)
    )
    with pytest.raises(MainnetNotAcknowledged):
        guard.check_write(action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH)
    with pytest.raises(MainnetNotAcknowledged):
        guard.check_write(action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH.upper())


def test_mainnet_needs_all_three_locks():
    base = dict(network="finney", mode=Mode.LIVE, key_path=TEST_KEY_PATH)
    # named finney, but only through the environment: not explicit
    with pytest.raises(MainnetNotAcknowledged):
        WriteGuard(Settings(**base, i_understand_mainnet=True)).check_write(
            action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH
        )
    # explicit, without the acknowledgement
    with pytest.raises(MainnetNotAcknowledged):
        WriteGuard(Settings(**base, network_explicit=True)).check_write(
            action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH
        )
    # explicit and acknowledged, without a key path
    with pytest.raises(KeyPathMissing):
        WriteGuard(
            Settings(network="finney", mode=Mode.LIVE, network_explicit=True,
                     i_understand_mainnet=True)
        ).check_write(action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH)
    # all three: allowed, and marked as mainnet
    permit = WriteGuard(
        Settings(**base, network_explicit=True, i_understand_mainnet=True)
    ).check_write(action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH)
    assert permit.is_mainnet is True and permit.network == "finney"


def test_mainnet_flags_without_live_stay_dry_run():
    settings = _parse(["--network", "finney", "--i-understand-mainnet", "--key-path", "/k"])
    with pytest.raises(DryRunOnly):
        WriteGuard(settings).check_write(
            action="set_weights", chain_genesis_hash=MAINNET_GENESIS_HASH
        )


def test_finney_label_on_another_chain_is_refused():
    guard = WriteGuard(
        Settings(network="finney", network_explicit=True, i_understand_mainnet=True,
                 mode=Mode.LIVE, key_path=TEST_KEY_PATH)
    )
    with pytest.raises(UnknownChain):
        guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)


def test_a_permit_cannot_be_made_by_hand():
    with pytest.raises(GuardError):
        WritePermit(action="set_weights", network="local", is_mainnet=False,
                    genesis_hash=OTHER_GENESIS, key_path="/k", granted_at=0.0)


def test_require_permit_checks_presence_and_action():
    guard = WriteGuard(Settings(mode=Mode.LIVE, key_path=TEST_KEY_PATH))
    permit = guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)
    assert require_permit(permit, "set_weights") is permit
    with pytest.raises(GuardError):
        require_permit(permit, "set_commitment")
    for missing in (None, object(), "permit", True):
        with pytest.raises(DryRunOnly):
            require_permit(missing, "set_weights")


def test_operator_key_is_loaded_only_with_a_permit():
    seen = []
    key = throwaway_keypair()

    def loader(path):
        seen.append(path)
        return key

    with pytest.raises(DryRunOnly):
        load_operator_key(None, action="set_weights", loader=loader)
    assert seen == []
    guard = WriteGuard(Settings(mode=Mode.LIVE, key_path=TEST_KEY_PATH))
    permit = guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)
    assert load_operator_key(permit, action="set_weights", loader=loader) is key
    assert seen == [TEST_KEY_PATH]


# ------------------------------------- the genesis hash, the permit's age and chain (FC-2, FC-3) ----


def test_a_genesis_hash_that_is_not_0x_and_64_hex_digits_is_refused():
    from roa.common.guard import genesis_bytes, is_mainnet_genesis

    guard = WriteGuard(Settings(mode=Mode.LIVE, key_path=TEST_KEY_PATH))
    bare = MAINNET_GENESIS_HASH[2:]  # mainnet's hash without its 0x prefix
    for malformed in (bare, bare.upper(), MAINNET_GENESIS_HASH + "00", "0x" + "ab" * 31, b"\x00" * 32, 42):
        assert genesis_bytes(malformed) is None
        with pytest.raises(UnknownChain):
            guard.check_write(action="set_weights", chain_genesis_hash=malformed)
    assert is_mainnet_genesis(MAINNET_GENESIS_HASH) and is_mainnet_genesis("0X" + bare.upper())
    assert not is_mainnet_genesis(bare) and not is_mainnet_genesis(None)


def test_the_private_chain_proof_refuses_a_malformed_genesis_hash():
    from roa.cli.chains import prove_private
    from roa.cli.errors import SafetyStop

    with pytest.raises(SafetyStop):
        prove_private(MAINNET_GENESIS_HASH[2:])
    assert prove_private(OTHER_GENESIS) == OTHER_GENESIS


def test_a_permit_is_good_for_60_seconds_only():
    from roa.common.guard import PERMIT_MAX_AGE_SECONDS

    guard = WriteGuard(Settings(mode=Mode.LIVE, key_path=TEST_KEY_PATH))
    permit = guard.check_write(action="set_weights", chain_genesis_hash=OTHER_GENESIS)
    assert require_permit(permit, "set_weights", now=permit.granted_monotonic + PERMIT_MAX_AGE_SECONDS) is permit
    with pytest.raises(GuardError, match="permit is"):
        require_permit(permit, "set_weights", now=permit.granted_monotonic + PERMIT_MAX_AGE_SECONDS + 1)


def test_a_permit_holds_only_for_the_chain_the_guard_checked():
    from roa.common.fakechain import FakeChain
    from roa.common.testing import test_permit

    checked, other = FakeChain(netuid=7), FakeChain(netuid=7, genesis=OTHER_GENESIS)
    permit = test_permit(checked, "set_weights")
    assert require_permit(permit, "set_weights", chain_genesis_hash=checked.genesis_hash()) is permit
    with pytest.raises(GuardError, match="another chain"):
        require_permit(permit, "set_weights", chain_genesis_hash=other.genesis_hash())
    with pytest.raises(GuardError, match="another chain"):
        require_permit(permit, "set_weights", chain_genesis_hash=None)  # unreadable at send time
    with pytest.raises(GuardError, match="another chain"):
        other.send_weights(netuid=7, uids=[1], units=[65535], version_key=0, signer=throwaway_keypair(),
                           proxy_for=None, permit=permit)


# ------------------------------------------------------- the key file itself (FC-21) ----


def test_the_key_file_must_be_a_private_regular_file(tmp_path, monkeypatch):
    from roa.common.errors import KeyFileRefused
    from roa.common.guard import check_key_file, load_key_file

    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    key = tmp_path / "hotkey"
    key.write_text("{}", encoding="utf-8")
    key.chmod(0o600)
    check_key_file(str(key))  # private, owned by this user: fine
    key.chmod(0o640)
    with pytest.raises(KeyFileRefused, match="group"):
        check_key_file(str(key))
    key.chmod(0o604)
    with pytest.raises(KeyFileRefused, match="other users"):
        check_key_file(str(key))
    key.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(key)
    with pytest.raises(KeyFileRefused, match="symbolic link"):
        load_key_file(str(link))
    with pytest.raises(KeyFileRefused, match="regular file"):
        check_key_file(str(tmp_path))
    with pytest.raises(KeyFileRefused, match="no key file"):
        check_key_file(str(tmp_path / "missing"))


def test_a_password_protected_key_file_is_refused(tmp_path, monkeypatch):
    from bittensor import keyfiles

    from roa.common.errors import KeyFileRefused
    from roa.common.guard import load_key_file

    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    key = tmp_path / "hotkey"
    key.write_text("{}", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setattr(keyfiles.Keyfile, "is_encrypted", lambda self: True)
    with pytest.raises(KeyFileRefused, match="password"):
        load_key_file(str(key))


def test_a_systemd_credential_file_is_accepted_but_never_one_open_to_others(tmp_path, monkeypatch):
    from roa.common.errors import KeyFileRefused
    from roa.common.guard import check_key_file

    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    key = tmp_path / "roa-hotkey"
    key.write_text("{}", encoding="utf-8")
    key.chmod(0o440)  # systemd's credential folder: owner and access set by systemd
    check_key_file(str(key))
    key.chmod(0o444)
    with pytest.raises(KeyFileRefused, match="other users"):
        check_key_file(str(key))


# ------------------------------------------------ rules for all ROA code ----

_CLIENT_NAMES = ("Subtensor", "subtensor", "SyncClient", "Client")


def _python_files():
    return sorted(path for path in ROA_SOURCE.rglob("*.py") if "__pycache__" not in path.parts)


def _bittensor_names(tree):
    """Names in one module that stand for the bittensor package, and names imported from it."""
    modules, imported = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "bittensor" or alias.name.startswith("bittensor."):
                    modules.add(alias.asname or alias.name.split(".")[0])
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "bittensor":
            for alias in node.names:
                imported[alias.asname or alias.name] = alias.name
    return modules, imported


def _scan(source, filename="<test>"):
    """Return (set_weights helper uses, client calls without a network) in one source text."""
    tree = ast.parse(source, filename=filename)
    modules, imported = _bittensor_names(tree)
    helper_uses, bare_clients = [], []
    for local_name, original in imported.items():
        if original == "set_weights":
            helper_uses.append(f"{filename}: imports set_weights as {local_name}")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        original = None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id in modules:
                original = func.attr
        elif isinstance(func, ast.Name) and func.id in imported:
            original = imported[func.id]
        if original is None:
            continue
        if original == "set_weights":
            helper_uses.append(f"{filename}:{node.lineno} calls the set_weights helper")
        if original in _CLIENT_NAMES:
            named = any(keyword.arg == "network" for keyword in node.keywords)
            if not node.args and not named:
                bare_clients.append(f"{filename}:{node.lineno} {original}() without a network")
    return helper_uses, bare_clients


def test_the_scanner_finds_what_it_should():
    bad = (
        "import bittensor as bt\n"
        "from bittensor import set_weights as sw, Subtensor\n"
        "bt.set_weights(wallet, 1, [0], [1.0])\n"
        "sw(wallet, 1, [0], [1.0])\n"
        "a = bt.Subtensor()\n"
        "b = Subtensor()\n"
        "c = bt.Subtensor(policy=None)\n"
    )
    helper_uses, bare_clients = _scan(bad)
    assert len(helper_uses) == 3  # the import and the two calls
    assert len(bare_clients) == 3
    good = (
        "import bittensor as bt\n"
        "import httpx\n"
        "a = bt.Subtensor('local')\n"
        "b = bt.Subtensor(network='test')\n"
        "c = httpx.Client()\n"
        "d = bt.SetWeights(netuid=1, uids=[0], weights=[1.0])\n"
        "e = scales.set_weights()\n"
    )
    assert _scan(good) == ([], [])


def test_no_module_uses_the_set_weights_helper():
    """The SDK's set_weights helper opens its own connection and defaults to mainnet.
    No ROA module may import it or call it. Weights go through the SetWeights intent."""
    offenders = []
    for path in _python_files():
        helper_uses, _ = _scan(path.read_text(encoding="utf-8"), str(path))
        offenders.extend(helper_uses)
    assert offenders == []


def test_no_module_opens_a_client_without_naming_the_network():
    """bt.Subtensor() with no argument means mainnet. Always pass the target."""
    offenders = []
    for path in _python_files():
        _, bare_clients = _scan(path.read_text(encoding="utf-8"), str(path))
        offenders.extend(bare_clients)
    assert offenders == []
