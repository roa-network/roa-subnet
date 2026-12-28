"""Unit tests for marketing/1 category registration (J4/J6) and roa.economy.marketing1_check."""

from __future__ import annotations

import copy
import unittest

from roa.economy import definitions as DEF
from roa.economy import marketing1_check as MC

H = "a" * 64
BRIEF = (
    "Brief: Draft one X post announcing ROA verifiable deliverables.\n"
    "Facts:\n"
    "- F1: ROA is a Bittensor subnet with verifiable deliverables.\n"
    "- F2: Seeded jobs allow at least 24h apply and 24h delivery.\n"
    "Allowed URLs: https://roa.network\n"
)


def _schema() -> dict:
    return {
        "schema": MC.MARKETING_SCHEMA_ID,
        "task_id": "marketing-1-unit-01",
        "brief_sha256": MC.sha256_hex(BRIEF.encode("utf-8")),
        "required_items": [
            {"id": "post-1", "kind": "x_post", "target": "developers", "min_chars": 40, "max_chars": 280},
        ],
        "min_plan_steps": 1,
        "max_plan_steps": 3,
        "min_rationale_chars": 30,
        "max_rationale_chars": 500,
        "allowed_fact_ids": ["F1", "F2"],
        "allowed_urls": ["https://roa.network"],
        "allowed_numbers": ["24"],
        "forbidden_terms": ["guaranteed alpha"],
    }


def _good() -> dict:
    return {
        "items": [
            {
                "id": "post-1",
                "kind": "x_post",
                "target": "developers",
                "text": "ROA is a Bittensor subnet with verifiable deliverables and 24h seeded apply and delivery windows. https://roa.network",
                "rationale": "Concise developer summary grounded strictly in F1 and F2.",
                "fact_refs": ["F1", "F2"],
            }
        ],
        "plan": [
            {
                "step": 1,
                "item_id": "post-1",
                "channel": "x_draft_for_owner",
                "timing": "post_mainnet_t0",
                "note": "Owner reviews and publishes after mainnet launch.",
            }
        ],
        "rationale": "Artefact-only draft grounded in F1 and F2 for owner review.",
    }


class TestMarketing1Definitions(unittest.TestCase):
    def test_closed_list_and_fail_closed_defaults(self) -> None:
        self.assertIn("marketing/1", DEF.CATEGORIES)
        self.assertNotIn("marketing/1", DEF.TIER1_CATEGORIES)
        self.assertEqual(DEF.DEFAULT_OPEN_CATEGORIES, ())
        self.assertEqual(DEF.category_of("marketing/1"), "marketing/1")
        self.assertEqual(DEF.category_of("marketing.launch/1"), "marketing/1")

        # Fail closed when no signed decision is supplied
        problems = DEF.category_problems("marketing.launch/1", None)
        self.assertEqual(len(problems), 1)
        self.assertIn("marketing/1 is not open", problems[0])

        # Open only when explicitly listed in signed decision
        self.assertEqual(DEF.category_problems("marketing.launch/1", ("marketing/1",)), [])

    def test_category_decision_requires_four_proofs_only(self) -> None:
        checklist = DEF.checklist_for("marketing/1", H)
        self.assertEqual(set(checklist), set(DEF.CHECKLIST_ITEMS))
        self.assertNotIn(DEF.CODE_SANDBOX_ITEM, checklist)

        rec = DEF.category_decision_record(
            netuid=615,
            signer="signer-addr",
            opened=("marketing/1",),
            enforced=(),
            proof_sha256={"marketing/1": checklist},
            decided_utc="2026-12-28T16:36:00Z",
        )
        opened, enforced = DEF.check_category_decision(rec, 615, "signer-addr")
        self.assertEqual(opened, ("marketing/1",))
        self.assertEqual(enforced, ())

        # Missing one checklist item fails closed
        bad_rec = copy.deepcopy(rec)
        bad_rec["checklists"]["marketing/1"].pop("rubric")
        with self.assertRaises(ValueError):
            DEF.check_category_decision(bad_rec, 615, "signer-addr")

        # Extra sandbox_security_review item is rejected for non-code category
        extra_rec = copy.deepcopy(rec)
        extra_rec["checklists"]["marketing/1"][DEF.CODE_SANDBOX_ITEM] = H
        with self.assertRaises(ValueError):
            DEF.check_category_decision(extra_rec, 615, "signer-addr")

    def test_j6_windows(self) -> None:
        self.assertFalse(DEF.desk_window_ok(48 * 3600 - 1))
        self.assertTrue(DEF.desk_window_ok(48 * 3600))


class TestMarketing1Checker(unittest.TestCase):
    def _run(self, delivery: dict) -> dict:
        sb = MC.canonical(_schema())
        return MC.check(sb, MC.sha256_hex(sb), MC.canonical(delivery), BRIEF.encode("utf-8"))

    def test_accepts_good_delivery_deterministically(self) -> None:
        r1 = self._run(_good())
        r2 = self._run(_good())
        self.assertEqual(r1["result"], "accepted")
        self.assertEqual(r1["refused_by"], [])
        self.assertEqual(MC.report_sha256(r1), MC.report_sha256(r2))

    def test_refuses_extra_key(self) -> None:
        d = _good()
        d["extra"] = True
        r = self._run(d)
        self.assertEqual(r["result"], "refused")
        self.assertEqual(r["refused_by"], [MC.R_SCHEMA_TOP_KEYS])

    def test_refuses_invented_url_and_stat(self) -> None:
        d = _good()
        d["items"][0]["text"] = "ROA hit 999% growth with 50,000 miners! Visit https://fake.example/promo"
        r = self._run(d)
        self.assertEqual(r["result"], "refused")
        self.assertEqual(r["refused_by"], [MC.R_FACT_STAT, MC.R_FACT_URL])

    def test_refuses_policy_violations(self) -> None:
        for text, code in (
            ("ROA verifiable deliverables will go viral across X! https://roa.network", MC.R_POLICY_OUTCOME),
            ("ROA verifiable deliverables offer guaranteed returns for builders! https://roa.network", MC.R_POLICY_PRICE),
            ("We will post directly on ROA's official X account at launch. https://roa.network", MC.R_POLICY_ACCOUNT),
            ("ROA launch amplified with bot replies and follow-back scheme. https://roa.network", MC.R_POLICY_PAID_BOTS),
        ):
            d = _good()
            d["items"][0]["text"] = text
            r = self._run(d)
            self.assertEqual(r["result"], "refused", text)
            self.assertIn(code, r["refused_by"], text)

    def test_refuses_pii_without_echoing(self) -> None:
        d = _good()
        d["plan"][0]["note"] = "Send feedback to secret.person@example.com before posting."
        r = self._run(d)
        self.assertEqual(r["result"], "refused")
        self.assertEqual(r["refused_by"], ["SC-PII:email"])
        self.assertNotIn("secret.person@example.com", MC.canonical(r).decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
