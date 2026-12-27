"""Tests for roa.common.schemas: every published document validates against its model,
and a document with an unknown field, a wrong type or a broken hash is refused."""

import copy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest
from pydantic import ValidationError

from core_helpers import (
    NETUID,
    REVEAL_ROUND,
    T0,
    FakeSealer,
    admit,
    cast,
    citizens_world,
    digest,
    monday_record,
    new_world,
    oath_form,
)
from roa.common import schemas
from roa.common.testing import throwaway_keypair
from roa.governance.anchor import monday_anchor, tally_anchor
from roa.governance.tally import count, observe_ballots, snapshot_ballots
from roa.governance.verdict import draft_verdict, sign_verdict
from roa.treasury.buyback import Quote, buyback_instruction, tranche_rao, weekly_budget
from roa.treasury.ledger import Ledger, record_income
from roa.treasury.prices import PriceReading, tao_price
from roa.validator.ranking import CitizenStanding, build_day
from roa.validator.scoring import CitizenDay, score_day

T = "2026-12-01T09:30:00Z"


def _tao():
    return tao_price(
        block=7_000_000, time=T,
        oracle=PriceReading("chain-oracle", Decimal("207.09"), T, feed_block=6_999_990),
        markets=[PriceReading("market-a", Decimal("206.50"), T),
                 PriceReading("market-b", Decimal("207.50"), T)],
    )


def _refused(model, document, **changes):
    broken = copy.deepcopy(document)
    broken.update(changes)
    with pytest.raises(ValidationError):
        model.model_validate(broken)


# ------------------------------------------------------------------ registry ----


def test_signed_form_and_public_registry_rows():
    chain, registry = new_world()
    key, decision = admit(chain, registry, 5)
    form = oath_form(chain, key, 5)
    document = {"text": form.text, "signatures": [asdict(block) for block in form.signatures],
                "trailer": list(form.trailer)}
    model = schemas.SignedFormModel.model_validate(document)
    assert model.signatures[0].hotkey == key.ss58_address
    _refused(schemas.SignedFormModel, document, signatures=[])
    _refused(schemas.SignedFormModel, document, extra_field=1)
    bad_block = dict(document["signatures"][0], key_type="ecdsa")
    _refused(schemas.SignedFormModel, document, signatures=[bad_block])
    bad_block = dict(document["signatures"][0], hotkey="not-an-address")
    _refused(schemas.SignedFormModel, document, signatures=[bad_block])
    bad_block = dict(document["signatures"][0], signature="0x1234")
    _refused(schemas.SignedFormModel, document, signatures=[bad_block])

    rows = registry.public_list(T0.date())
    row = schemas.CitizenPublicModel.model_validate(rows[0])
    assert row.citizen_number == 1 and row.has_vote is False
    # the public model has no place for the operator's identity
    _refused(schemas.CitizenPublicModel, rows[0], operator_id="op-1")
    assert "operator_id" not in schemas.CitizenPublicModel.model_fields
    schemas.DecisionNoticeModel.model_validate(decision.public_notice())
    _refused(schemas.DecisionNoticeModel, decision.public_notice(), outcome="maybe")


# ----------------------------------------------------------------- validator ----


def test_gazette_and_weight_vector():
    keys = [throwaway_keypair() for _ in range(20)]
    standings = [CitizenStanding(hotkey=key.ss58_address, uid=index + 1, citizen_number=index + 1,
                                 oath_block=100 + index) for index, key in enumerate(keys)]
    scores = score_day([CitizenDay(key.ss58_address, value_usd_cents=(index + 1) * 1000,
                                   commons_points=index % 3, duties_due=2, duties_met=index % 3)
                        for index, key in enumerate(keys)])
    result = build_day(netuid=NETUID, day="2026-12-02", standings=standings, scores=scores,
                       owner_uid=0)
    gazette = result.to_gazette()
    model = schemas.GazetteDayModel.model_validate(gazette)
    assert model.vector_sha256 == result.vector.sha256 and len(model.ranking) == 20
    assert model.seats == 12 and len(model.removal_order) == 8
    vector = result.vector.to_dict()
    schemas.WeightVectorModel.model_validate(vector)
    _refused(schemas.WeightVectorModel, vector, units=vector["units"][:-1])
    _refused(schemas.WeightVectorModel, vector, uids=list(reversed(vector["uids"])))
    _refused(schemas.WeightVectorModel, vector, units=[0] + vector["units"][1:])
    _refused(schemas.WeightVectorModel, vector, units=[70_000] + vector["units"][1:])
    _refused(schemas.WeightVectorModel, vector, units=[1.5] + vector["units"][1:])
    _refused(schemas.GazetteDayModel, gazette, vector_sha256="abc")
    _refused(schemas.GazetteDayModel, gazette, operator_groups={})


# ---------------------------------------------------------------- governance ----


def test_record_tally_anchor_and_verdict():
    chain, registry, keys = citizens_world(6)
    record = monday_record(chain, registry)
    schemas.MondayRecordModel.model_validate(record.to_dict())
    _refused(schemas.MondayRecordModel, record.to_dict(), reveal_round=0)
    _refused(schemas.MondayRecordModel, record.to_dict(), roll=list(record.roll))

    sealer = FakeSealer(chain)
    chain.advance(10)
    for index, line in enumerate(["ROA1|P17:Y|P18:N", "ROA1|P17:Y|P18:A", "ROA1|P17:N|P18:N"]):
        cast(chain, keys[index], line, record, sealer)
    cast(chain, keys[3], "ROA1|P17:Y|P18:Y", record, sealer, reveal_round=REVEAL_ROUND - 1)
    chain.advance(7_300)  # past the window: its last block is finalised
    snapshots = snapshot_ballots(chain, record)  # the Clerk's snapshot, after the close
    chain.reveal(REVEAL_ROUND)
    tally = count(record, observe_ballots(chain, record, snapshots))
    document = tally.to_dict()
    model = schemas.TallyModel.model_validate(document)
    assert len(model.ballots) == 4 and len([b for b in model.ballots if not b.valid]) == 1
    # Mutate the first VALID ballot. Ballots are sorted by hotkey and the keys are random,
    # so ballots[0] can be the wrong-round ballot that is already void with a reason;
    # mutating that one changed nothing and made this test fail about one run in four.
    first_valid = next(index for index, ballot in enumerate(document["ballots"]) if ballot["valid"])
    ballots = list(document["ballots"])
    ballots[first_valid] = dict(ballots[first_valid], valid=False)  # void without a reason
    _refused(schemas.TallyModel, document, ballots=ballots)
    broken_result = dict(document["results"][0], yes=document["results"][0]["yes"] + 1)
    _refused(schemas.TallyModel, document, results=[broken_result] + document["results"][1:])
    _refused(schemas.TallyModel, document, ballots_root="zz" * 32)

    for payload in (monday_anchor(record), tally_anchor(tally)):
        schemas.AnchorPayloadModel.model_validate(payload.to_dict())
    _refused(schemas.AnchorPayloadModel, monday_anchor(record).to_dict(), kind="minutes")

    keeper = throwaway_keypair()
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    verdict = sign_verdict(
        draft_verdict(netuid=NETUID, proposal_number=17, tally_sha256=tally.sha256,
                      decision="veto", ground="e", reasons="It endangers security.",
                      now=now + timedelta(hours=3), keeper=keeper.ss58_address), keeper)
    model = schemas.KeeperVerdictModel.model_validate(verdict.to_dict())
    assert model.ground == "e" and model.signature == verdict.signature
    _refused(schemas.KeeperVerdictModel, verdict.to_dict(), ground=None)
    _refused(schemas.KeeperVerdictModel, verdict.to_dict(), decision="adopt")
    _refused(schemas.KeeperVerdictModel, verdict.to_dict(), reasons="")
    _refused(schemas.KeeperVerdictModel, verdict.to_dict(), ground="z")


# ------------------------------------------------------------------ treasury ----


def test_price_ledger_budget_and_buyback_documents():
    tao = _tao()
    schemas.PriceSnapshotModel.model_validate(tao.to_dict())
    _refused(schemas.PriceSnapshotModel, tao.to_dict(), readings=[])
    _refused(schemas.PriceSnapshotModel, tao.to_dict(), price_usd=207.09)

    ledger = Ledger()
    record_income(ledger, time=T, asset_account="assets:treasury:tao",
                  income_account="income:revenue", asset="TAO", units="12.5", price=tao,
                  authority="Law 5", signer_role="Treasury, two of three", wallet_role="Treasury",
                  private_note="confidential", signer_name="A Named Person")
    public = ledger.public_copy()["entries"][0]
    model = schemas.LedgerEntryPublicModel.model_validate(public)
    assert model.usd_cents == 258_863 and model.hash == ledger.entries[0].hash
    # the Entity's own copy has private fields: the public model refuses them
    with pytest.raises(ValidationError):
        schemas.LedgerEntryPublicModel.model_validate(ledger.entries[0].to_dict())
    unbalanced = copy.deepcopy(public)
    unbalanced["postings"][0]["cents"] += 1
    with pytest.raises(ValidationError):
        schemas.LedgerEntryPublicModel.model_validate(unbalanced)
    _refused(schemas.LedgerEntryPublicModel, public, authority="")

    budget = weekly_budget(week_of="2026-11-30", income_cents=100_000, carry_in_cents=20_000,
                           liquid_treasury_cents=50_000_000, alpha_set_aside_cents=80_000,
                           other_set_aside_cents=30_000)
    schemas.WeeklyBudgetModel.model_validate(budget.to_dict())
    _refused(schemas.WeeklyBudgetModel, budget.to_dict(), carry_out_cents=-1)

    pool = 40_000 * 10**9
    amount = tranche_rao(100_000, tao, pool)
    instruction = buyback_instruction(
        netuid=77, week_of="2026-11-30", tranche_number=1, remaining_budget_cents=100_000, tao=tao,
        quote=Quote(tao_in_rao=amount, alpha_out_rao=amount * 80, pool_tao_rao=pool, block=7_000_000),
        buyback_wallet=throwaway_keypair().ss58_address,
        treasury_wallet=throwaway_keypair().ss58_address,
        validator_hotkey=throwaway_keypair().ss58_address, drawn_minute=631,
    )
    document = instruction.to_dict()
    model = schemas.BuybackInstructionModel.model_validate(document)
    assert model.unsigned is True and model.allow_partial is False and len(model.steps) == 9
    # the model cannot describe a signed order, a partial fill or an unencrypted submission
    _refused(schemas.BuybackInstructionModel, document, unsigned=False)
    _refused(schemas.BuybackInstructionModel, document, allow_partial=True)
    _refused(schemas.BuybackInstructionModel, document, encrypted_submission=False)
    _refused(schemas.BuybackInstructionModel, document, signature="0x" + "ab" * 64)
    _refused(schemas.BuybackInstructionModel, document, buyback_wallet="somewhere")
    _refused(schemas.BuybackInstructionModel, document, drawn_minute=1440)


def test_no_model_has_a_field_for_a_secret():
    forbidden = ("mnemonic", "seed", "private", "secret", "password", "operator_id", "signer_name")
    for name in dir(schemas):
        model = getattr(schemas, name)
        if isinstance(model, type) and issubclass(model, schemas.RoaModel):
            for field_name in model.model_fields:
                assert not any(word in field_name.lower() for word in forbidden), (name, field_name)


def test_validated_documents_cannot_be_changed():
    vector = schemas.WeightVectorModel.model_validate(
        {"netuid": 7, "day": "2026-12-02", "version_key": 0, "uids": [1, 2], "units": [65_535, 16]}
    )
    with pytest.raises(ValidationError):
        vector.version_key = 1


def test_citizen_oath_signature_is_typed_and_old_documents_still_validate():
    # audit D1-4: the published Oath record is a typed object, not an untyped dict; an empty
    # object (no record on file) still validates old documents.
    chain, registry = new_world()
    key, decision = admit(chain, registry, 5)
    rows = registry.public_list(T0.date())
    # the admitted citizen carries the published record (published_oath_record shape)
    real = rows[0]["oath_signature"]
    assert real["format"] == "ROA-FORM/1" and real["form"] == "F-02"
    schemas.CitizenPublicModel.model_validate(rows[0])  # the real record validates as the typed model
    # an empty object (no record on file) still validates an old document
    old = dict(rows[0], oath_signature={})
    schemas.CitizenPublicModel.model_validate(old)
    sig = dict(real)
    sig = {
        "format": "ROA-FORM/1", "form": "F-02", "netuid": NETUID, "hotkey": key.ss58_address,
        "uid": 5, "key_type": "sr25519", "block": 1, "time": "2026-12-27T00:00:00Z",
        "text_sha256": digest("text"), "signature": "0x" + "0" * 128,
        "constitution_sha256": digest("constitution"), "oath_sha256": digest("oath"),
        "commitment_block": 1, "recheck_anchor": None,
    }
    model = schemas.CitizenPublicModel.model_validate(dict(rows[0], oath_signature=sig))
    assert model.oath_signature.format == "ROA-FORM/1"
    # a malformed non-empty record is refused (the dict branch must not let it through)
    _refused(schemas.CitizenPublicModel, rows[0], oath_signature={"oops": 1})
    _refused(schemas.CitizenPublicModel, rows[0], oath_signature=dict(sig, signature="0x1234"))
    _refused(schemas.CitizenPublicModel, rows[0], oath_signature=dict(sig, form="F-01-A"))
