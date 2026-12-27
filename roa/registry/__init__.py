"""The Citizen Registry: forms, the Oath, the list of citizens, and how citizenship ends."""

from .forms import FormError, SignatureBlock, SignedForm, parse_document, sign_text, verify_block
from .oath import SlotLink, oath_commitment_info, oath_hash, oath_text, verify_oath
from .revocation import GazetteStanding, Revocation, detect_removed, expel, leave, legal_bar
from .store import (
    Application,
    Citizen,
    Decision,
    DocumentSet,
    Registry,
    RegistryError,
    RollImpossible,
)

__all__ = [
    "Application",
    "Citizen",
    "Decision",
    "DocumentSet",
    "FormError",
    "GazetteStanding",
    "Registry",
    "RegistryError",
    "Revocation",
    "RollImpossible",
    "SignatureBlock",
    "SignedForm",
    "SlotLink",
    "detect_removed",
    "expel",
    "leave",
    "legal_bar",
    "oath_commitment_info",
    "oath_hash",
    "oath_text",
    "parse_document",
    "sign_text",
    "verify_block",
    "verify_oath",
]
