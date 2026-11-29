"""The Introduction package stays outside the scorer and has no money code path."""

import ast
from pathlib import Path

ROA = Path(__file__).resolve().parents[1] / "roa"
PKG = ROA / "introduction"
# The only roa modules the package may import (lazily for keys).
ALLOWED_ROA_IMPORTS = {"roa.common.canonical", "roa.common.errors", "roa.common.keys"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module)
            if node.module == "roa":  # from roa import introduction
                out.update(f"roa.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level > 1:
            out.add("<parent-relative import>")  # from ..economy import x: never allowed here
    return out


def test_no_other_roa_module_imports_introduction():
    offenders = []
    for path in ROA.rglob("*.py"):
        if PKG in path.parents:
            continue
        for name in _imports(path):
            if name == "roa.introduction" or name.startswith("roa.introduction."):
                offenders.append(str(path))
        if "roa.introduction" in path.read_text(encoding="utf-8"):  # also catches importlib strings
            offenders.append(str(path))
    assert offenders == []


def test_package_imports_nothing_from_the_scoring_path():
    used = set()
    for path in PKG.glob("*.py"):
        used |= {n for n in _imports(path) if n.startswith(("roa", "<"))}
    assert used <= ALLOWED_ROA_IMPORTS, used


def test_no_money_identifiers_in_package():
    # whole identifier parts (split on _), so e.g. "previous" does not match "iou"
    banned = {"accrue", "accrual", "accruals", "accrued", "payout", "payouts", "iou", "debt", "ledger",
              "queue", "payable", "spend", "pay", "paid", "units", "reward", "rewards", "fee", "fees",
              "transfer", "stake", "alpha", "tao", "owe", "owed", "claim", "claims", "balance", "payment"}
    allowed = {"transfer"}  # IntroductionRegister.transfer exists only to refuse (not-transferable)
    found = []
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                names.append(node.name)
            elif isinstance(node, ast.Name):
                names.append(node.id)
            elif isinstance(node, ast.Attribute):
                names.append(node.attr)
            elif isinstance(node, ast.arg):
                names.append(node.arg)
            if isinstance(node, ast.Dict):
                names.extend(k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str))
            for name in names:
                if name in allowed:
                    continue
                if banned & set(name.lower().split("_")):
                    found.append((path.name, name))
    assert found == []


def test_package_files_are_exactly_the_no_money_set():
    assert sorted(p.name for p in PKG.glob("*.py")) == [
        "__init__.py", "chain.py", "chain_finalized.py", "clerk.py", "envelope.py", "errors.py", "params.py", "records.py", "register.py",
        "report.py", "signer_file.py", "texts.py"]
