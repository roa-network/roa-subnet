"""The start-call gate on chain reads (roa.economy.launch_read). Fake substrate only, no network.
Fixture tests/fixtures/p316/start-reads-615.json (recorded testnet 615 values, live SDK shapes)."""
import copy
import io
import json
import re
from pathlib import Path

import pytest

from roa.economy import launch_read as LR

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "p316"
BASE = str(FIX / "emission-reads-base.py")
REC = json.loads((FIX / "start-reads-615.json").read_text())
TREE = HERE.parent
CONFIG = str(TREE / "config" / "networks" / "test-615.json")
HK = REC["values"]["SubnetOwnerHotkey[615]"]
TODAY = "2026-11-22"
LOADER = None  # set below (Cfg); with the SDK the real loader runs in test_real_loader_reads_test_615_config
GATES = {
    "G1.19": {"result": "PASS", "evidence_sha256": "a" * 64},
    "G1.22": {"result": "PASS", "evidence_sha256": "b" * 64},
    "tax-finding": {"sha256": "c" * 64},
    "acceptance": {"sha256": "d" * 64, "yearly_amount_alpha": 1000, "yearly_amount_usd_micro": 5000000,
                   "usd_value_on": "2026-11-20"},
}


class Cfg:  # the fields launch_read uses of NetworkConfig (config/networks/test-615.json)
    def __init__(self, path):
        raw = json.loads(Path(path).read_text())
        for k in ("network", "endpoint", "netuid", "burn_uid", "validator_hotkey"):
            setattr(self, k, raw[k])


LOADER = Cfg


def test_real_loader_reads_test_615_config():
    try:
        from roa.economy import networks as NW
    except ImportError:
        pytest.skip("roa.economy.networks needs the real SDK")
    c = NW.load_config(CONFIG)
    assert (c.network, c.netuid, c.burn_uid, c.endpoint) == ("test", 615, 0, None)


class ScaleObj:  # the SDK's ScaleObj: decoded python value under .value (probe-shapes.out.json)
    def __init__(self, value):
        self.value = value


class Key:
    def __init__(self, h):
        self.h = h

    def to_hex(self):
        return self.h


class FakeSubstrate:
    def __init__(self, values, rec=REC, missing_meta=(), wrap=True):
        self.values, self.rec, self.missing_meta, self.wrap = values, rec, set(missing_meta), wrap
        self.calls, self.closed = [], False

    def _k(self, name, params):
        return "%s[%s]" % (name, ",".join(str(p) for p in params))

    def rpc_request(self, method, params):
        r = self.rec
        res = {"chain_getHeader": {"number": hex(r["block"])},
               "chain_getBlockHash": r["genesis"] if params == [0] else r["block_hash"],
               "state_getRuntimeVersion": {"specVersion": r["spec_version"], "transactionVersion": 1}}.get(method)
        if method == "state_getStorage":
            res = "0x01" if params[0][2:] in self.values and self.values[params[0][2:]] not in ([], None) else None
        return {"result": res}

    def get_metadata_storage_function(self, module, name, block_hash=None):
        assert block_hash == self.rec["block_hash"]
        return None if name in self.missing_meta else object()

    def query(self, module, name, params, block_hash=None):
        assert module == "SubtensorModule" and block_hash == self.rec["block_hash"]
        k = self._k(name, params)
        self.calls.append(k)
        if k not in self.values:  # OptionQuery absent -> SDK gives None
            return None
        v = self.values[k]
        return ScaleObj(v) if self.wrap else v

    def create_storage_key(self, module, name, params):
        return Key("0x" + self._k(name, params))

    def close(self):
        self.closed = True


def run(values, gates=GATES, args=(), tmp=None, **kw):
    gp = tmp / "gates.json"
    gp.write_text(json.dumps(gates))
    sub = FakeSubstrate(values, **kw)
    out = io.StringIO()
    code = LR.main(["--config", CONFIG, "--gates", str(gp), "--base", BASE, *args],
                   substrate_factory=lambda url: sub, out=out, today=TODAY, config_loader=LOADER)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    return code, lines, sub


def gate_line(lines):
    return next(x for x in lines if x["line"] == "GATE")


def test_recorded_615_before_start_passes_and_prints_owner_call(tmp_path):
    code, lines, sub = run(REC["values"], tmp=tmp_path)
    g = gate_line(lines)
    assert code == LR.EXIT_OK and g["ok"] and g["problems"] == [] and g["signed"] is False
    assert g["owner_command"].startswith("btcli tx start-call --netuid 615 --dry-run")
    r = lines[0]
    assert r["line"] == "READS" and r["owner_uid"] == 0 and r["seat_uid"] == 0 and r["stored_row"] == {"0": 65535}
    assert r["start_call_delay_met"] is True and r["start_call_ready_at"] == 8437435
    assert r["settings"] == {"netuid": 615, "burn_uid": 0, "validator_hotkey": None}
    assert sub.closed


def test_sdk_plain_values_without_scaleobj_also_read(tmp_path):
    code, lines, _ = run(REC["values"], tmp=tmp_path, wrap=False)
    assert code == LR.EXIT_OK


def test_615_after_start_is_shut(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["SubnetState[615]"] = "Started"
    v["FirstEmissionBlockNumber[615]"] = 8437436
    code, lines, _ = run(v, tmp=tmp_path)
    g = gate_line(lines)
    assert code == LR.EXIT_SHUT and g["owner_command"] is None
    assert any("not 'Registered'" in p for p in g["problems"])
    assert any("FirstEmissionBlockNumber is already set" in p for p in g["problems"])


def test_start_call_delay_not_met(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["StartCallDelay[]"] = 7200
    code, lines, _ = run(v, tmp=tmp_path)
    g = gate_line(lines)
    assert code == LR.EXIT_SHUT
    assert any("StartCallDelay not met: block 8438264 < NetworkRegisteredAt 8437435 + StartCallDelay 7200" in p for p in g["problems"])


def test_delay_exact_boundary_is_met(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["StartCallDelay[]"] = 8438264 - 8437435
    assert run(v, tmp=tmp_path)[0] == LR.EXIT_OK
    v["StartCallDelay[]"] += 1
    assert run(v, tmp=tmp_path)[0] == LR.EXIT_SHUT


def test_empty_row_and_recycle_shut_via_start_call_gate(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["Weights[615,0]"] = []
    v["RecycleOrBurn[615]"] = "Recycle"
    g = gate_line(run(v, tmp=tmp_path)[1])
    assert any("no row of the Seat" in p for p in g["problems"])
    assert any("RecycleOrBurn reads 'Recycle'" in p for p in g["problems"])


def test_owner_without_uid_is_shut(tmp_path):
    v = copy.deepcopy(REC["values"])
    del v["Uids[615,%s]" % HK]
    v["ValidatorPermit[615]"] = [True, True]
    g = gate_line(run(v, tmp=tmp_path)[1])
    assert any("holds no UID" in p for p in g["problems"])


def test_missing_n21_in_gate_file_is_shut(tmp_path):
    gates = {k: v for k, v in GATES.items() if k != "acceptance"}
    g = gate_line(run(REC["values"], gates=gates, tmp=tmp_path)[1])
    assert any(p.startswith("N21") for p in g["problems"])


@pytest.mark.parametrize("item", sorted(LR.ITEMS))
def test_item_missing_from_live_metadata_stops(tmp_path, item):
    code, lines, sub = run(REC["values"], tmp=tmp_path, missing_meta=[item])
    assert code == LR.EXIT_STOP and lines[-1]["line"] == "STOP" and item in lines[-1]["error"]
    assert sub.calls == []  # metadata is checked before any read


def test_not_added_network_stops(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["NetworksAdded[615]"] = False
    code, lines, _ = run(v, tmp=tmp_path)
    assert code == LR.EXIT_STOP and "not an added network" in lines[-1]["error"]


def test_keys_uids_disagree_stops(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["Keys[615,0]"] = "5Dyrxg9V" + "z" * 40
    code, lines, _ = run(v, tmp=tmp_path)
    assert code == LR.EXIT_STOP and "disagree" in lines[-1]["error"]


@pytest.mark.parametrize("bad", [[[0, 65535, 1]], [[0, -1]], [[0, 70000]], [[0, 1], [0, 2]], "x", [[True, 1]]])
def test_unexpected_row_shapes_stop(tmp_path, bad):
    v = copy.deepcopy(REC["values"])
    v["Weights[615,0]"] = bad
    assert run(v, tmp=tmp_path)[0] == LR.EXIT_STOP


@pytest.mark.parametrize("item,bad", [("SubnetOwnerHotkey[615]", 12), ("SubnetOwnerHotkey[615]", "0xabc"),
                                      ("RecycleOrBurn[615]", "Maybe"), ("RecycleOrBurn[615]", 0),
                                      ("StartCallDelay[]", "7"), ("NetworkRegisteredAt[615]", None)])
def test_unexpected_scalar_shapes_stop(tmp_path, item, bad):
    v = copy.deepcopy(REC["values"])
    v[item] = bad
    if bad is None:
        del v[item]
    assert run(v, tmp=tmp_path)[0] == LR.EXIT_STOP


def test_enum_dict_shape_and_pair_dict_shape_accepted(tmp_path):
    v = copy.deepcopy(REC["values"])
    v["RecycleOrBurn[615]"] = {"Burn": None}
    v["Weights[615,0]"] = [(0, 65535)]
    assert run(v, tmp=tmp_path)[0] == LR.EXIT_OK


def test_base_sha_mismatch_refused(tmp_path):
    bad = tmp_path / "base.py"
    bad.write_text(Path(BASE).read_text() + "\n")
    gp = tmp_path / "g.json"
    gp.write_text(json.dumps(GATES))
    out = io.StringIO()
    code = LR.main(["--config", CONFIG, "--gates", str(gp), "--base", str(bad)],
                   substrate_factory=lambda u: FakeSubstrate(REC["values"]), out=out, today=TODAY, config_loader=LOADER)
    assert code == LR.EXIT_REFUSED and "sha256" in out.getvalue()


def test_test_config_refuses_non_test_endpoint(tmp_path):
    code, lines, _ = run(REC["values"], tmp=tmp_path, args=("--url", "wss://entrypoint-finney.opentensor.ai:443"))
    assert code == LR.EXIT_REFUSED


def test_endpoint_default_is_public_testnet(tmp_path):
    seen = []
    gp = tmp_path / "g.json"
    gp.write_text(json.dumps(GATES))
    LR.main(["--config", CONFIG, "--gates", str(gp), "--base", BASE],
            substrate_factory=lambda u: seen.append(u) or FakeSubstrate(REC["values"]), out=io.StringIO(), today=TODAY,
            config_loader=LOADER)
    assert seen == ["wss://test.finney.opentensor.ai:443"]


def test_no_signing_or_key_surface_in_source():
    src = (TREE / "roa" / "economy" / "launch_read.py").read_text()
    for word in ("Keypair", "wallet", "sign(", "submit_extrinsic", "compose_call", "create_signed", "mnemonic",
                 "load_key_file", "bittensor"):
        assert word not in src, word
    assert not re.search(r"\bscale_decode|ScaleBytes|decode_scale|from_bytes", src)


# ---------------------------------------------------------------- FIX 1
def _cfg(tmp, network="test", vh=None):
    raw = json.loads(Path(CONFIG).read_text())
    raw.update(network=network, validator_hotkey=vh, endpoint=None)
    p = tmp / ("cfg-%s.json" % network)
    p.write_text(json.dumps(raw))
    return str(p)


def run_cfg(cfg, values, tmp, args=(), rec=REC, factory=None, sub_cls=None):
    gp = tmp / "gates.json"
    gp.write_text(json.dumps(GATES))
    sub = (sub_cls or FakeSubstrate)(values, rec=rec)
    out = io.StringIO()
    code = LR.main(["--config", cfg, "--gates", str(gp), "--base", BASE, *args],
                   substrate_factory=factory or (lambda url: sub), out=out, today=TODAY, config_loader=LOADER)
    return code, [json.loads(x) for x in out.getvalue().splitlines()]


def test_fixture_genesis_is_the_pinned_testnet():
    assert REC["genesis"] == LR.TEST_GENESIS


def test_test_genesis_mismatch_stops(tmp_path):
    rec = dict(REC, genesis="0x" + "33" * 32)
    code, lines = run_cfg(CONFIG, REC["values"], tmp_path, rec=rec)
    assert code == LR.EXIT_STOP and "not the testnet" in lines[0]["error"]


def test_finney_genesis_mismatch_stops(tmp_path):
    code, lines = run_cfg(_cfg(tmp_path, "finney", HK), REC["values"], tmp_path)  # testnet genesis on finney
    assert code == LR.EXIT_STOP and "is not finney" in lines[0]["error"]


def test_finney_config_with_a_test_url_stops(tmp_path):
    code, lines = run_cfg(_cfg(tmp_path, "finney", HK), REC["values"], tmp_path,
                          args=("--url", "wss://test.finney.opentensor.ai:443"))
    assert code == LR.EXIT_STOP and "is not finney" in lines[0]["error"]


def test_finney_without_validator_hotkey_is_refused_before_any_read(tmp_path):
    seen = []
    code, lines = run_cfg(_cfg(tmp_path, "finney", None), REC["values"], tmp_path,
                          factory=lambda url: seen.append(url))
    assert code == LR.EXIT_REFUSED and seen == []
    assert lines[0]["problems"] == ["validator_hotkey not set: owner hotkey not checked"]


def test_finney_state_problems_flag_a_missing_validator_hotkey():
    class C:
        network, validator_hotkey = "finney", None
    reads = {"SubnetState": "Registered", "FirstEmissionBlockNumber": None, "start_call_delay_met": True,
             "owner_uid": 0, "SubnetOwnerHotkey": HK, "pin": {"block": 1}}
    assert LR.VH_NOT_SET in LR.state_problems(reads, C())


def test_test_without_validator_hotkey_notes_not_checked(tmp_path):
    code, lines, _ = run(REC["values"], tmp=tmp_path)
    assert code == LR.EXIT_OK and lines[0]["validator_hotkey_check"] == "NOT CHECKED"
    assert gate_line(lines)["problems"] == []


def test_test_with_matching_validator_hotkey_is_checked(tmp_path):
    code, lines = run_cfg(_cfg(tmp_path, "test", HK), REC["values"], tmp_path)
    assert code == LR.EXIT_OK and lines[0]["validator_hotkey_check"] == "checked"


def test_validator_hotkey_mismatch_is_shut(tmp_path):
    code, lines = run_cfg(_cfg(tmp_path, "test", "5" + "X" * 47), REC["values"], tmp_path)
    g = gate_line(lines)
    assert code == LR.EXIT_SHUT and any("is not the chain's SubnetOwnerHotkey" in p for p in g["problems"])


class _NoRawRow(FakeSubstrate):
    def rpc_request(self, method, params):
        if method == "state_getStorage":
            return {"result": None}
        return super().rpc_request(method, params)


def test_row_decoded_but_not_present_in_raw_storage_stops(tmp_path):
    code, lines = run_cfg(CONFIG, REC["values"], tmp_path, sub_cls=_NoRawRow)
    assert code == LR.EXIT_STOP and "reads disagree" in lines[0]["error"]
    assert not any(x["line"] == "GATE" for x in lines)


def test_endpoint_down_stops(tmp_path):
    def down(url):
        raise ConnectionError("endpoint unreachable")
    code, lines = run_cfg(CONFIG, REC["values"], tmp_path, factory=down)
    assert code == LR.EXIT_STOP and lines == [{"line": "STOP", "error": "ConnectionError: endpoint unreachable"}]
