"""Judge-fix 2026-11-14: BittensorNullBackend._query must use the public SDK read."""
from roa.economy.nullweights import BittensorNullBackend


class _FakeClient:
    def __init__(self):
        self.calls = []

    def query(self, item, params=None, *, block=None):
        self.calls.append((item, params))
        return {"ValidatorPermit": [True, False], "MechanismCountCurrent": 1,
                "MaxAllowedUids": 2500, "SubnetEpochConsensus": 0}[item[1]]

    @property
    def substrate(self):  # the old private path must never be used again
        raise AssertionError("substrate attribute used")


def test_query_uses_public_tuple_read():
    client = _FakeClient()
    backend = BittensorNullBackend.__new__(BittensorNullBackend)
    backend._client = client
    assert backend._query("MaxAllowedUids", [615]) == 2500
    assert client.calls == [(("SubtensorModule", "MaxAllowedUids"), [615])]


def test_sdk_sync_client_has_query():
    import inspect
    import bittensor as bt
    assert "item" in inspect.signature(bt.Subtensor.query).parameters
    assert not hasattr(bt.Subtensor, "substrate")
