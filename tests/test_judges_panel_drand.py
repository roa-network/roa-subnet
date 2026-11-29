"""The draw (three judges, three families, repeatable) and the drand round sources."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import httpx
import pytest
from bittensor import timelock

from _ops_util import APPROVED, pulse
from roa.judges import panel
from roa.judges.drand import (
    QUICKNET_CHAIN_HASH,
    ChainRoundSource,
    DrandError,
    DrandPulse,
    HttpRoundSource,
    StaticRoundSource,
    parse_relays,
    round_for_snapshot,
    round_time,
    seed_from_pulse,
)

SEED = seed_from_pulse(pulse(1000))


def test_draw_gives_three_different_families_and_can_be_repeated():
    first = panel.draw_panel("task-17/work-3", SEED, APPROVED)
    again = panel.draw_panel("task-17/work-3", SEED, tuple(reversed(APPROVED)))
    assert first == again  # the order of the pool does not matter
    families = [seat.family_id for seat in first.seats]
    assert len(families) == 3 and len(set(families)) == 3 and set(families) <= set(APPROVED)
    assert [seat.rank_key for seat in first.seats] == sorted(seat.rank_key for seat in first.seats)
    assert all(seat.tier in ("S", "A") for seat in first.seats)
    assert first.to_dict()["method"] == "rank-by-hash/1"


def test_draw_can_be_recomputed_by_hand_from_the_published_rule():
    def field(data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + data

    item = "item-42"
    keys = sorted(
        (hashlib.sha256(field(b"ROA-JUDGE-DRAW-v1") + field(SEED) + field(item.encode()) + field(f.encode())).digest(), f)
        for f in APPROVED
    )
    draw = panel.draw_panel(item, SEED, APPROVED)
    assert [seat.family_id for seat in draw.seats] == [f for _, f in keys[:3]]


def test_draw_changes_with_the_item_and_with_the_seed():
    draws = {tuple(s.family_id for s in panel.draw_panel(f"item-{i}", SEED, APPROVED).seats) for i in range(60)}
    assert len(draws) > 10
    other_seed = seed_from_pulse(pulse(1001))
    changed = sum(
        panel.draw_panel(f"item-{i}", SEED, APPROVED).seats != panel.draw_panel(f"item-{i}", other_seed, APPROVED).seats
        for i in range(60)
    )
    assert changed > 40


def test_every_family_is_drawn_about_equally_often_and_tiers_split_in_half():
    counts = {f: 0 for f in APPROVED}
    tier_s = 0
    n = 3000
    for i in range(n):
        for seat in panel.draw_panel(f"item-{i}", SEED, APPROVED).seats:
            counts[seat.family_id] += 1
            tier_s += seat.tier == "S"
    for family, count in counts.items():
        # three seats shared by every family in the pool, each as often as the others
        assert abs(count / n - 3 / len(APPROVED)) < 0.04, (family, count)
    assert abs(tier_s / (3 * n) - 0.5) < 0.03


def test_tier_share_edges():
    assert all(panel.draw_tier(f"i{i}", SEED, "claude", 0) == "A" for i in range(50))
    assert all(panel.draw_tier(f"i{i}", SEED, "claude", 10_000) == "S" for i in range(50))
    with pytest.raises(panel.PanelError):
        panel.draw_tier("i", SEED, "claude", 10_001)


def test_fewer_than_three_families_cannot_be_drawn():
    with pytest.raises(panel.PanelError, match="needs 3 different families"):
        panel.draw_panel("item", SEED, ["claude", "zai"])
    with pytest.raises(panel.PanelError, match="twice"):
        panel.draw_panel("item", SEED, ["claude", "zai", "zai", "kimi"])
    draw = panel.draw_panel("item", SEED, APPROVED, exclude=["claude", "not-in-pool"])
    assert draw.excluded == ("claude",) and "claude" not in [s.family_id for s in draw.seats]
    with pytest.raises(panel.PanelError):
        panel.draw_panel("item", SEED, ["claude", "zai", "kimi"], exclude=["kimi"])


def test_bad_inputs_are_refused():
    with pytest.raises(panel.PanelError):
        panel.draw_panel("", SEED, APPROVED)
    with pytest.raises(panel.PanelError):
        panel.draw_panel("x" * 201, SEED, APPROVED)
    with pytest.raises(panel.PanelError):
        panel.draw_panel("item", b"short", APPROVED)


def test_fields_are_length_prefixed_so_inputs_cannot_collide():
    assert panel._digest(panel.DOMAIN_DRAW, SEED, "ab", "c") != panel._digest(panel.DOMAIN_DRAW, SEED, "a", "bc")


def test_sampled_half_is_about_half_and_repeatable():
    picks = [panel.sampled_half(f"item-{i}", SEED) for i in range(4000)]
    assert abs(sum(picks) / 4000 - 0.5) < 0.03
    assert picks == [panel.sampled_half(f"item-{i}", SEED) for i in range(4000)]


def test_median_of_three_marks():
    assert panel.median_bp([9000, 2000, 7000]) == 7000
    assert panel.median_bp([5000, 5000, 0]) == 5000
    assert panel.median_bp([1000, 2001]) == 1500  # v13 (an owner ruling): two Entrant marks: the mean, rounded down
    for bad in ([1], [1, 2, 3, 4], [1, 2, 10_001], [1, 2, True], [1, 2, 0.5]):
        with pytest.raises(panel.PanelError):
            panel.median_bp(bad)


def test_seed_depends_on_round_and_signature():
    a = pulse(7)
    assert seed_from_pulse(a) == seed_from_pulse(DrandPulse(round=7, signature=a.signature))
    assert seed_from_pulse(a) != seed_from_pulse(DrandPulse(round=8, signature=a.signature))
    assert seed_from_pulse(a) != seed_from_pulse(pulse(8))
    assert len(seed_from_pulse(a)) == 32
    with pytest.raises(DrandError):
        DrandPulse(round=0, signature=a.signature)
    with pytest.raises(DrandError):
        DrandPulse(round=1, signature=b"short")


def test_snapshot_round_lies_after_the_snapshot_and_matches_the_sdk():
    snapshot = datetime(2026, 11, 13, 0, 10, 0, tzinfo=timezone.utc)
    chosen = round_for_snapshot(snapshot, delay_seconds=60)
    assert chosen == timelock.round_at(snapshot.timestamp() + 60)
    assert round_time(chosen) >= snapshot and (round_time(chosen) - snapshot).total_seconds() <= 63
    assert round_time(chosen - 1).timestamp() < snapshot.timestamp() + 60
    with pytest.raises(ValueError):
        round_for_snapshot(datetime(2026, 11, 13, 0, 10, 0))  # no time zone
    with pytest.raises(ValueError):
        round_for_snapshot(snapshot, delay_seconds=1)


def _relay_transport(answers: dict[str, object]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/{QUICKNET_CHAIN_HASH}/public/1234"
        answer = answers[request.url.host]
        if isinstance(answer, int):
            return httpx.Response(answer)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json=answer)

    return httpx.MockTransport(handle)


def test_http_source_needs_relays_to_agree():
    good = {"round": 1234, "signature": "ab" * 48, "randomness": "00" * 32}
    relays = ("https://r1.test", "https://r2.test", "https://r3.test")
    client = httpx.Client(transport=_relay_transport({"r1.test": good, "r2.test": good, "r3.test": 500}))
    assert HttpRoundSource(relays, client=client).pulse(1234) == DrandPulse(round=1234, signature=bytes.fromhex("ab" * 48))

    forged = dict(good, signature="cd" * 48)
    client = httpx.Client(transport=_relay_transport({"r1.test": good, "r2.test": good, "r3.test": forged}))
    with pytest.raises(DrandError, match="disagree"):
        HttpRoundSource(relays, client=client).pulse(1234)

    client = httpx.Client(transport=_relay_transport({"r1.test": good, "r2.test": 503, "r3.test": httpx.ConnectError("down")}))
    with pytest.raises(DrandError, match="fewer than 2 relays"):
        HttpRoundSource(relays, client=client).pulse(1234)

    wrong_round = dict(good, round=1235)
    client = httpx.Client(transport=_relay_transport({"r1.test": good, "r2.test": wrong_round, "r3.test": wrong_round}))
    with pytest.raises(DrandError):
        HttpRoundSource(relays, client=client).pulse(1234)


def test_http_source_refuses_plain_http_and_too_few_relays():
    with pytest.raises(DrandError, match="https"):
        HttpRoundSource(("http://r1.test", "https://r2.test"))
    with pytest.raises(DrandError, match="min_agree"):
        HttpRoundSource(("https://r1.test",), min_agree=2)
    assert parse_relays(None) == parse_relays("  ") and len(parse_relays(None)) == 4
    assert parse_relays("https://a.test, https://b.test") == ("https://a.test", "https://b.test")


def test_static_and_chain_sources():
    static = StaticRoundSource({5: "0x" + "11" * 48})
    assert static.pulse(5).signature == bytes.fromhex("11" * 48)
    with pytest.raises(DrandError):
        static.pulse(6)
    chain = ChainRoundSource(lambda r: {"round": r, "signature": "0x" + "22" * 48} if r == 9 else None)
    assert chain.pulse(9).signature == bytes.fromhex("22" * 48)
    with pytest.raises(DrandError, match="not stored"):
        chain.pulse(10)
    with pytest.raises(DrandError, match="no signature"):
        ChainRoundSource(lambda r: {"round": r}).pulse(1)
