"""Copied deliveries across hotkeys are counted once (row B11, an owner ruling item 3)."""

from __future__ import annotations

import pytest

from roa.common.canonical import sha256_hex
from roa.economy import copies as CP

WORK = (
    "The function reads the ledger once, sorts the entries by block and day, and "
    "returns the totals per member with the rounding carry kept for the next epoch so "
    "that nothing is lost and every share adds up to the whole row."
)


def item(rid, hotkey, cluster, utc, text=WORK, digest=None, **kw):
    return CP.DeliveryItem(rid, "job-" + rid, hotkey, cluster, utc, digest or sha256_hex(text.encode()), text, **kw)


def test_the_same_bytes_from_another_hotkey_earn_nothing_and_are_reported():
    report = CP.find_copies([item("r2", "hk-b", "c2", "2026-12-01T10:05:00Z"), item("r1", "hk-a", "c1", "2026-12-01T10:00:00Z")])
    assert report.credited == ["r1"] and report.credit_factor("r2") == 0
    finding = report.zeroed["r2"]
    assert finding.original_record_id == "r1" and finding.reason == CP.REASON_SAME_BYTES and finding.offence
    assert [(i.kind, i.hotkey, i.same_cluster) for i in report.incidents] == [(CP.INCIDENT_COPIED, "hk-b", False)]


def test_spacing_case_and_punctuation_do_not_hide_a_copy():
    disguised = WORK.upper().replace(",", " ;").replace(" ", "   ")
    report = CP.find_copies([item("r1", "hk-a", "c1", "2026-12-01T10:00:00Z"), item("r2", "hk-b", "c2", "2026-12-01T11:00:00Z", disguised)])
    assert report.zeroed["r2"].reason == CP.REASON_SAME_TEXT


def test_a_near_copy_is_found_and_a_different_work_is_not():
    near = WORK.replace("sorts", "orders")
    other = "A different answer about weather data, cloud cover, rain gauges and the error bars of every station in the network for each hour of the day."
    report = CP.find_copies([
        item("r1", "hk-a", "c1", "2026-12-01T10:00:00Z"),
        item("r2", "hk-b", "c2", "2026-12-01T11:00:00Z", near),
        item("r3", "hk-c", "c3", "2026-12-01T12:00:00Z", other),
    ], near_bp=7000)
    assert report.zeroed["r2"].reason == CP.REASON_NEAR_TEXT and "r3" in report.credited


def test_the_same_cluster_on_two_hotkeys_is_an_offence_and_the_same_hotkey_is_only_counted_once():
    report = CP.find_copies([
        item("r1", "hk-a", "c1", "2026-12-01T10:00:00Z"),
        item("r2", "hk-a2", "c1", "2026-12-01T10:01:00Z"),
        item("r3", "hk-a", "c1", "2026-12-01T10:02:00Z"),
    ])
    assert report.credited == ["r1"]
    assert report.zeroed["r2"].offence and report.incidents[0].same_cluster
    assert not report.zeroed["r3"].offence and len(report.incidents) == 1


def test_fixed_answers_and_short_texts_are_not_copies():
    short = "42"
    report = CP.find_copies([
        item("r1", "hk-a", "c1", "2026-12-01T10:00:00Z", deterministic=True),
        item("r2", "hk-b", "c2", "2026-12-01T10:01:00Z", deterministic=True),
        item("r3", "hk-a", "c1", "2026-12-01T10:00:00Z", short, digest="ab" * 32),
        item("r4", "hk-b", "c2", "2026-12-01T10:01:00Z", short, digest="cd" * 32),
    ])
    assert sorted(report.credited) == ["r1", "r2", "r3", "r4"] and not report.incidents


def test_the_earliest_delivery_is_the_original_whatever_the_order_given():
    a, b = item("r9", "hk-a", "c1", "2026-12-01T09:00:00Z"), item("r1", "hk-b", "c2", "2026-12-01T09:30:00Z")
    assert CP.find_copies([a, b]).credited == CP.find_copies([b, a]).credited == ["r9"]
    tie_a, tie_b = item("r1", "hk-a", "c1", "2026-12-01T09:00:00Z"), item("r2", "hk-b", "c2", "2026-12-01T09:00:00Z")
    assert CP.find_copies([tie_b, tie_a]).credited == ["r1"]
    assert CP.zeroed_job_ids(CP.find_copies([a, b]), [a, b]) == {"job-r1"}


def test_bad_input_is_refused():
    with pytest.raises(CP.CopyError):
        CP.find_copies([item("r1", "a", "c", "t"), item("r1", "b", "c", "t")])
    with pytest.raises(CP.CopyError):
        item("r1", "a", "c", "t", digest="xyz")
    with pytest.raises(CP.CopyError):
        CP.find_copies([], near_bp=100)
