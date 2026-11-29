"""The "roa verify" command: rebuild each day from its published evidence file (docs/14, section 6).

What it does, for every published day:

1. reads the evidence file and hashes the bytes on disk;
2. compares that hash with the one the Gazette of the day names, with the manifest
   of the publish folder, and with the public list of anchors (the hash chain whose
   head was written on the chain before the ranking was computed);
3. checks every signature in the file again and runs every program check again
   (roa.validator.daily.rebuild), then computes scores, ranking and weight vector;
4. compares the result with the published Gazette and the published scores;
5. compares the vector with what the chain shows. In the simulation there is no
   chain to ask after "roa up" has ended, so the comparison is made with the record
   the simulated chain left in the data directory, and the line says so. In local
   mode the chain itself must be asked; that is not in this build.
6. checks that each day continues the day before: the hash of yesterday's evidence
   and every citizen's score of yesterday.

It changes nothing. Any difference is reported with its day; main.py then exits 4.
A file that cannot be read is a difference too, never a crash.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from roa.cli.datadir import DataDir
from roa.cli.errors import Missing

CHAIN_RECORD = "chain/sim-chain.json"
GAZETTE_KEYS_ADDED = ("schema", "status", "evidence_sha256", "anchor_address", "anchor_head", "anchor_block")


@dataclass(frozen=True)
class Difference:
    day: str
    what: str


@dataclass
class Report:
    days: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    differences: list[Difference] = field(default_factory=list)


def _usd(cents: int) -> str:
    return f"USD {cents // 100}.{cents % 100:02d}"


def _read(call: Any) -> tuple[Any, Optional[str]]:
    """Read one published file. Returns (document, None) or (None, why it cannot be used)."""
    from roa.api.store import BadPublication, NotPublished

    try:
        document = call()
    except NotPublished:
        return None, "is not published"
    except (BadPublication, ValueError, OSError) as exc:
        return None, f"cannot be read ({exc})"
    if document.manifest_ok is False:
        return document, "does not match the manifest of the publish folder"
    return document, None


def verify(datadir: DataDir, day: Optional[str] = None) -> Report:
    """Rebuild every published day (or one) and compare. Raises Missing when nothing is published."""
    from roa.api.store import PublishStore

    if not datadir.publish.is_dir():
        raise Missing(f"nothing is published in {datadir.path}. Run 'roa up' first.")
    store = PublishStore(datadir.publish)
    published = store.days()
    if not published:
        raise Missing(f"no demo day is published in {datadir.path}. Run 'roa up' first.")
    if day is not None and day not in published:
        raise Missing(f"day {day} is not published. Published: {', '.join(published)}.")
    state = datadir.read_json("state.json")
    mode = state.get("mode") if isinstance(state, dict) else None
    chain_record = datadir.read_json(CHAIN_RECORD) if mode == "sim" else None
    report = Report()
    carried: dict[str, Any] = {"evidence_sha256": None, "q": None}
    for index, current in enumerate(published):
        lines, found = _verify_day(store, current, index, mode, chain_record, carried)
        if day is None or current == day:
            report.days.append(current)
            report.lines += lines
            report.differences += [Difference(current, what) for what in found]
    return report


def _verify_day(store: Any, day: str, index: int, mode: Optional[str], chain_record: Any, carried: dict[str, Any]) -> tuple[list[str], list[str]]:
    from roa.governance.anchor import AnchorLog
    from roa.validator import daily

    lines = [f"day {day}"]
    found: list[str] = []
    previous = dict(carried)
    carried.update({"evidence_sha256": None, "q": None})  # a day that cannot be rebuilt carries nothing forward

    def differs(what: str) -> None:
        found.append(what)
        lines.append(f"  DIFFERENT       {what}")

    def close() -> tuple[list[str], list[str]]:
        lines.append("  result          " + ("SAME: what is published follows from the evidence" if not found else f"DIFFERENT: day {day} does not follow from its evidence file"))
        return lines, found

    gazette, problem = _read(lambda: store.gazette(day))
    if problem:
        differs(f"the Gazette {problem}")
    published = gazette.data if gazette is not None and isinstance(gazette.data, dict) else {}
    if isinstance(published.get("evidence_sha256"), str):
        carried["evidence_sha256"] = published["evidence_sha256"]  # what the next day must name, whatever the file on disk says now
    evidence, problem = _read(lambda: store.evidence(day))
    if problem:
        differs(f"the evidence file {problem}")
    if evidence is None:
        return close()

    # 1 and 2: the hash of the bytes on disk
    file_hash = evidence.sha256
    lines.append(f"  evidence file   SHA-256 {file_hash}")
    try:
        if daily.evidence_sha256(evidence.data) != file_hash:
            differs("the evidence file is not in the canonical form its hash was taken of")
    except (TypeError, ValueError, daily.EvidenceError) as exc:
        differs(f"the evidence file cannot be put in canonical form ({exc})")
    if published and published.get("evidence_sha256") != file_hash:
        differs(f"the Gazette names another evidence hash ({published.get('evidence_sha256')})")

    # the public list of anchors
    anchors, problem = _read(store.anchors)
    if problem:
        differs(f"the list of anchors {problem}")
    entry = None
    if anchors is not None and isinstance(anchors.data, dict):
        try:
            log = AnchorLog.from_dict(anchors.data)
            if not log.verify():
                differs("the list of anchors does not walk from its first value: it was changed")
            payload = daily.day_evidence_anchor(evidence.data)
            entry = next((item for item in log.entries if item.get("payload") == payload.to_dict()), None)
            if entry is None:
                differs("the hash of this evidence file is not in the list of anchors")
            elif published and (entry.get("head") != published.get("anchor_head") or entry.get("block") != published.get("anchor_block")):
                differs("the Gazette names another anchor than the list of anchors")
            elif entry is not None:
                lines.append(f"  anchor          in the list of anchors, written at block {entry.get('block')}")
        except Exception as exc:  # the file is public input: anything may be in it
            differs(f"the list of anchors cannot be used ({exc})")

    # 3: every signature and every program check again, then scores, ranking, vector
    try:
        rebuilt = daily.rebuild(evidence.data)
    except Exception as exc:
        differs(f"the day cannot be rebuilt from the evidence file ({exc})")
        return close()
    result = rebuilt.result
    lines.append(f"  rebuilt         {len(rebuilt.inputs)} citizens, {len(rebuilt.work_hashes)} work records counted, {_usd(sum(rebuilt.day_value_cents.values()))} verified today")
    for note in rebuilt.notes:
        lines.append(f"  note            {note}")

    # 4: compare with what is published
    if published:
        mine = result.to_gazette()
        wrong = sorted(key for key in mine if published.get(key) != mine[key])
        extra = sorted(set(published) - set(mine) - set(GAZETTE_KEYS_ADDED))
        if wrong or extra:
            differs("the published Gazette differs from the rebuild in: " + ", ".join(wrong + extra))
        else:
            lines.append(f"  ranking         same as published: {len(result.seat_holders)} seats, {len(result.outside)} on the rank ladder")
            lines.append(f"  weight vector   same as published: SHA-256 {result.vector.sha256}, {len(result.vector.uids)} entries, the largest is {max(result.vector.units) if result.vector.units else 0}")
    scores, problem = _read(lambda: store.scores(day))
    if problem:
        differs(f"the scores file {problem}")
    elif scores is not None:
        if not isinstance(scores.data, dict) or scores.data.get("scores") != rebuilt.score_rows():
            differs("the published scores differ from the rebuild")
        else:
            lines.append("  scores          same as published")

    # 5: what the chain shows
    if mode == "sim":
        problems = _check_sim_chain(chain_record, index, published, result, entry)
        for what in problems:
            differs(what)
        if not problems:
            lines.append("  chain           SIMULATION, no blockchain: the record the simulated chain left shows the same hash and the same vector")
    else:
        lines.append("  chain           not compared: in this build only the simulation leaves a record to compare with")

    # 6: the day continues the day before
    data = evidence.data
    if index > 0 and previous["evidence_sha256"] is not None:
        if data.get("previous_evidence_sha256") != previous["evidence_sha256"]:
            differs("the evidence file does not name the evidence of the day before")
        expected = previous["q"] or {}
        carried_wrong = [row.get("hotkey") for row in data.get("citizens", []) if row.get("hotkey") in expected and row.get("previous_q") != expected[row.get("hotkey")]]
        if carried_wrong:
            differs(f"{len(carried_wrong)} citizen(s) carry another score from the day before than that day gave them")
        elif data.get("previous_evidence_sha256") == previous["evidence_sha256"]:
            if previous["q"] is None:
                lines.append("  carried over    this day names the published evidence of the day before (that day's scores were not compared: it differs)")
            else:
                lines.append("  carried over    yesterday's evidence hash and every citizen's score of yesterday are the ones this day starts from")
    if not found:
        carried.update({"evidence_sha256": file_hash, "q": {hotkey: score.to_dict()["q"] for hotkey, score in rebuilt.scores.items()}})
    return close()


def _check_sim_chain(record: Any, index: int, published: dict[str, Any], result: Any, entry: Any) -> list[str]:
    """Compare a day with the record of the simulated chain. Returns what differs."""
    if not isinstance(record, dict):
        return ["the record of the simulated chain is missing or cannot be read"]
    problems: list[str] = []
    head = published.get("anchor_head") if published else (entry or {}).get("head")
    block = published.get("anchor_block") if published else (entry or {}).get("block")
    address = published.get("anchor_address") if published else None
    wanted = {"fields": [{"Sha256": f"0x{head}"}]}
    commitments = [call for call in record.get("commitment_calls") or [] if isinstance(call, dict)]
    if not any(call.get("info") == wanted and call.get("block") == block and (address is None or call.get("hotkey") == address) for call in commitments):
        problems.append("the simulated chain's record holds no commitment with this day's anchor at the named block")
    calls = [call for call in record.get("weight_calls") or [] if isinstance(call, dict)]
    if index >= len(calls):
        problems.append("the simulated chain's record holds no weights call for this day")
        return problems
    call = calls[index]
    try:
        same = [int(uid) for uid in call.get("chain_uids")] == list(result.vector.uids) and [int(value) for value in call.get("chain_values")] == list(result.vector.units)
    except (TypeError, ValueError):
        same = False
    if not same:
        problems.append("the weights on the simulated chain are not the vector rebuilt from the evidence")
    validator = (record.get("uids") or {}).get(str(result.owner_uid))
    if call.get("origin") != validator:
        problems.append("the weights were not sent as the validator")
    if call.get("signer_address") == validator:
        problems.append("the weights were signed by the validator hotkey itself, not by the operator's proxy key")
    if isinstance(block, int) and isinstance(call.get("block"), int) and call["block"] <= block:
        problems.append("the weights were sent before the evidence hash was on the chain")
    return problems
