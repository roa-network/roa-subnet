"""The secret scan and the deploy files.

Every secret-shaped fixture is built at test time, in tmp_path, from pieces, so this file
itself passes the scan. No test opens a network connection: the Cloudflare and Caddy
scripts run against stand-in curl/jq programs in a temporary bin folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCAN = ROOT / "scripts" / "secret_scan.sh"
EXAMPLE = ROOT / "scripts" / "secret_patterns.example"
DEPLOY = ROOT / "deploy"
CF = DEPLOY / "cloudflare"
ORIGIN = DEPLOY / "origin"
UNITS = DEPLOY / "systemd"

# Known findings in files outside the deploy set. Each entry must be fixed by its owner;
# the repo-wide test fails on anything else.
KNOWN_OTHER_SEAT = {
    # a literal PEM header in a unit test. Fix: split the literal ("-----BEGIN " + "PRIVATE KEY-----").
    ("tests/test_judges_prompts.py", "pem-block (private key or certificate)"),
}


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ROA_", "CLOUDFLARE_", "CF_", "FAKE_"))}
    env.update(extra)
    return env


def scan(*paths: Path | str, args: tuple[str, ...] = ("--no-denylist",), **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCAN), *args, *map(str, paths)], env=clean_env(**env), capture_output=True, text=True, timeout=120)


def findings(result: subprocess.CompletedProcess) -> list[tuple[str, str, str]]:
    out = []
    for line in result.stdout.splitlines():
        m = re.match(r"^(.*):(\d+): (.*)$", line)
        if m:
            out.append(m.groups())
    return out


# -- fixtures, built from pieces --------------------------------------------------

WORDS = ["abandon", "ability", "able", "about", "above", "absent", "absorb", "abstract", "absurd", "abuse", "access", "accident"]


def phrase(n: int = 12) -> str:
    return " ".join((WORDS * 2)[:n])


def pem(kind: str) -> str:
    dashes = "-" * 5
    return f"{dashes}BEGIN {kind}{dashes}\n" + "b3Blbn" * 10 + f"\n{dashes}END {kind}{dashes}\n"


TOKEN_CASES = [
    ("sk", "sk-" + "ant-" + "a1B2c3D4" * 4, "api token (sk- key)"),
    ("github", "gh" + "p_" + "A1b2C3" * 6, "api token (GitHub)"),
    ("aws", "AK" + "IA" + "ABCDEFGH12345678", "api token (AWS access key id)"),
    ("slack", "xo" + "xb-" + "1234567890-abcdef", "api token (Slack)"),
    ("google", "AI" + "za" + "A1" * 17 + "b", "api token (Google)"),
    ("gitlab", "gl" + "pat-" + "a1" * 10, "api token (GitLab)"),
    ("stripe", "sk" + "_live_" + "a1B2" * 4, "api token (Stripe)"),
    ("hf", "h" + "f_" + "a1B2c3" * 5, "api token (Hugging Face)"),
    ("telegram", "1234567" + "89:" + "AA" + "b1" * 16 + "c", "bot token (Telegram)"),
]


def secret_cases() -> list[tuple[str, str, str, str]]:
    """(file name, content, rule, a piece of the secret that must never be printed)."""
    ph = phrase(12)
    cases = [
        ("key.txt", pem("OPENSSH PRIVATE KEY"), "pem-block", "b3Blbn"),
        ("cert.txt", pem("CERTIFICATE"), "pem-block", "b3Blbn"),
        ("rsa.txt", pem("RSA PRIVATE KEY"), "pem-block", "b3Blbn"),
        ("seed.txt", ph + "\n", "recovery phrase (12 to 24 words on a line)", ph),
        ("seed24.txt", "  '" + phrase(24) + "'\n", "recovery phrase (12 to 24 words on a line)", phrase(24)),
        ("conf.py", "mne" + 'monic = "' + ph + '"\n', "recovery phrase (assignment)", ph),
        ("wallet.json", '{"secret' + 'Phrase": "' + ph + '", "ss58Address": "x"}\n', "wallet key-file field", ph),
        ("hex.py", "private" + "_key = 0x" + "ab" * 32 + "\n", "hex private key or seed", "ab" * 32),
        ("hdr.sh", "curl -H 'Author" + "ization: Bearer " + "a1B2c3d4" * 4 + "' x\n", "authorization header with a value", "a1B2c3d4" * 4),
        ("url.txt", "remote = https://" + "user:" + "s3cretPass" + "@git.example.org/r.git\n", "credentials in a URL", "s3cretPass"),
        ("assign.py", "api" + "_key = '" + "Zq7" * 9 + "'\n", "secret assignment with a value", "Zq7" * 9),
        ("assign.json", '{"to' + 'ken": "' + "Mx4" * 8 + '"}\n', "secret assignment with a value", "Mx4" * 8),
    ]
    for name, value, rule in TOKEN_CASES:
        cases.append((f"{name}.txt", f"value: {value}\n", rule, value))
    return cases


# -- the scan: what it refuses -----------------------------------------------------


@pytest.mark.parametrize("name, content, rule, secret", secret_cases(), ids=[c[0] for c in secret_cases()])
def test_each_kind_of_secret_is_refused_and_never_printed(tmp_path, name, content, rule, secret):
    target = tmp_path / name
    target.write_text(content, encoding="utf-8")
    result = scan(target)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert any(rule in f[2] for f in findings(result)), result.stdout
    assert secret not in result.stdout and secret not in result.stderr
    assert "Nothing from the matched lines was printed" in result.stderr


@pytest.mark.parametrize("rel", [".env", ".env.production", "judges.env", "server.pem", "tls.key", "id_ed25519", "citizen01.hotkey",
                                 "coldkey", "bundle.p12", "w/default/hotkeys/h1", ".bittensor/wallets/x.txt", ".netrc"])
def test_key_wallet_and_env_file_names_are_refused_even_when_empty(tmp_path, rel):
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("nothing here\n", encoding="utf-8")
    result = scan(tmp_path)
    assert result.returncode == 1 and findings(result), result.stdout
    assert all(f[1] == "0" for f in findings(result))


@pytest.mark.parametrize("rel", [".env.example", "judges.env.example", "id_ed25519.pub", "coldkeypub.txt", "miner.env.sample"])
def test_public_and_example_file_names_pass(tmp_path, rel):
    (tmp_path / rel).write_text("ROA_NETUID=\n", encoding="utf-8")
    result = scan(tmp_path)
    assert result.returncode == 0, result.stdout


def test_names_placeholders_hashes_and_prose_pass(tmp_path):
    lines = [
        "ROA_JUDGE_ANTHROPIC_API_KEY=",
        'API_KEY_ENV = "ROA_JUDGE_ANTHROPIC_API_KEY"',
        "tok" + 'en = "your-token-goes-here-1234567"',
        "pass" + 'word = "${ROA_DB_PASSWORD_FROM_ENV_1}"',
        "genesis = 0x" + "2f" * 32,
        "a hash " + "ab" * 32,
        " ".join(WORDS[:11]),  # eleven words are not a phrase
        "The service needs read access to the publish folder and nothing else.",
        "task-posted-value-evidence-records-and-receipts",  # sk- inside a word
        "https://api.roa.network/v1/weights",
    ]
    (tmp_path / "ok.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = scan(tmp_path)
    assert result.returncode == 0, result.stdout
    assert result.stdout.startswith("secret_scan: clean")


def test_the_allow_marker_silences_test_tokens_only(tmp_path):
    token = TOKEN_CASES[0][1]
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text(f'FAKE = "{token}"  # roa-scan: allow\n', encoding="utf-8")
    assert scan(tmp_path).returncode == 0
    (tmp_path / "app.py").write_text(f'FAKE = "{token}"  # roa-scan: allow\n', encoding="utf-8")
    outside = scan(tmp_path)  # FC-20: outside tests/ the marker is ignored
    assert outside.returncode == 1 and [f[0].endswith("app.py") for f in findings(outside)] == [True]
    (tmp_path / "app.py").unlink()
    (tmp_path / "k.txt").write_text(pem("PRIVATE KEY").replace("\n", "  # roa-scan: allow\n", 1), encoding="utf-8")
    (tmp_path / "s.txt").write_text(phrase(12) + "  # roa-scan: allow\n", encoding="utf-8")
    result = scan(tmp_path)
    assert result.returncode == 1
    rules = {f[2] for f in findings(result)}
    assert any("pem-block" in r for r in rules)


@pytest.mark.parametrize("name, rule", [("cf-token", "token file name"), ("deploy.token", "token file name"),
                                        ("scan-denylist.txt", "deny list file name"), ("state.sqlite", "database file name"),
                                        ("spend.db", "database file name")])
def test_token_deny_list_and_database_file_names_are_refused(tmp_path, name, rule):
    """FC-19: the same names .gitignore keeps out."""
    (tmp_path / name).write_text("", encoding="utf-8")
    result = scan(tmp_path)
    assert result.returncode == 1 and [f[2] for f in findings(result)][0].startswith(rule)


def test_a_bare_token_alone_on_a_line_is_refused(tmp_path):
    token = "Ab3" + "x9Z" * 12 + "q"  # 40 characters, mixed case and digits
    assert len(token) == 40
    (tmp_path / "pasted.txt").write_text(token + "\n", encoding="utf-8")
    result = scan(tmp_path)
    assert result.returncode == 1 and findings(result)[0][2] == "bare token alone on a line"
    assert token not in result.stdout + result.stderr
    (tmp_path / "pasted.txt").write_text("0123456789abcdef" * 2 + "01234567\n", encoding="utf-8")  # a lower-case hash
    assert scan(tmp_path).returncode == 0


def test_a_push_scan_needs_the_deny_list(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    refused = scan(tmp_path, args=("--push", "--no-denylist"))
    assert refused.returncode == 2 and "push scan needs the deny list" in refused.stderr
    assert scan(tmp_path, args=("--push",)).returncode == 2  # no deny list given


def test_bad_options_and_paths_are_setup_errors_and_are_not_echoed(tmp_path):
    secretish = TOKEN_CASES[1][1]
    result = scan(args=("--" + secretish,))
    assert result.returncode == 2 and secretish not in result.stderr + result.stdout
    assert scan(tmp_path / "missing").returncode == 2
    assert subprocess.run(["bash", str(SCAN), "--help"], capture_output=True, text=True).returncode == 0


# -- the scan: the deny list ---------------------------------------------------------


def test_the_deny_list_is_required_unless_turned_off_on_purpose(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    result = scan(tmp_path, args=())
    assert result.returncode == 2 and "ROA_SCAN_DENYLIST is not set" in result.stderr
    assert scan(tmp_path, args=("--no-denylist",)).returncode == 0
    assert scan(tmp_path, args=(), ROA_SCAN_DENYLIST="relative/deny").returncode == 2


def test_a_deny_list_inside_the_repo_or_a_scanned_path_is_refused(tmp_path):
    inside_repo = ROOT / ".pytest_cache" / "deploy-test-denylist"
    inside_repo.parent.mkdir(exist_ok=True)
    inside_repo.write_text("build-host-0[1-9]\n", encoding="utf-8")
    try:
        result = scan(tmp_path, args=(), ROA_SCAN_DENYLIST=str(inside_repo))
        assert result.returncode == 2 and "inside the repository" in result.stderr
    finally:
        inside_repo.unlink()
    (tmp_path / "deny").write_text("build-host-0[1-9]\n", encoding="utf-8")
    result = scan(tmp_path, args=(), ROA_SCAN_DENYLIST=str(tmp_path / "deny"))
    assert result.returncode == 2 and "inside a scanned path" in result.stderr


@pytest.mark.parametrize("content, message", [("# only a comment\n\n", "no patterns"), ("(\n", "cannot read")])
def test_an_empty_or_broken_deny_list_is_refused(tmp_path, content, message):
    (tmp_path / "out").mkdir()
    (tmp_path / "repo").mkdir()
    (tmp_path / "out" / "deny").write_text(content, encoding="utf-8")
    result = scan(tmp_path / "repo", args=(), ROA_SCAN_DENYLIST=str(tmp_path / "out" / "deny"))
    assert result.returncode == 2 and message in result.stderr


def test_deny_list_hits_name_file_and_line_but_never_the_name_itself(tmp_path):
    out, repo = tmp_path / "out", tmp_path / "repo"
    out.mkdir()
    repo.mkdir()
    pattern = "build-host-0[1-9]"
    (out / "deny").write_text("# hosts\n" + pattern + "\n", encoding="utf-8")
    host = "build-host-" + "03"
    (repo / "notes.md").write_text("line one\nssh " + host + " uptime\n", encoding="utf-8")
    named = repo / ("build-host-" + "04.txt")
    named.write_text("clean\n", encoding="utf-8")
    result = scan(repo, args=(), ROA_SCAN_DENYLIST=str(out / "deny"))
    assert result.returncode == 1
    found = findings(result)
    assert (str(repo / "notes.md"), "2", "deny list (pattern not printed)") in found
    assert (str(named), "0", "deny list (file name; pattern not printed)") in found
    assert host not in result.stdout and pattern not in result.stdout + result.stderr


def test_the_example_deny_list_is_generic_and_does_not_match_its_own_text(tmp_path):
    text = EXAMPLE.read_text(encoding="utf-8")
    patterns = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert len(patterns) >= 4
    for p in patterns:  # every example is a documentation range or an example name
        assert any(word in p for word in ("example", "192", "198", "3fff:", "build-host", "tailnet")), p
    copy = tmp_path / "deny"
    shutil.copy(EXAMPLE, copy)
    result = scan(ROOT / "scripts", ROOT / "deploy", ROOT / "docs" / "DEPLOY.md", args=(), ROA_SCAN_DENYLIST=str(copy))
    assert result.returncode == 0, result.stdout


# -- the scan on the repository ------------------------------------------------------


def test_this_seats_files_are_clean():
    mine = [ROOT / "deploy", ROOT / "scripts", ROOT / "docs" / "DEPLOY.md", ROOT / ".gitignore", Path(__file__)]
    result = scan(*mine)
    assert result.returncode == 0, result.stdout


def test_the_whole_repository_has_no_finding_beyond_the_known_ones():
    result = scan(ROOT)
    assert result.returncode in (0, 1), result.stderr
    got = {(str(Path(f[0]).relative_to(ROOT)), f[2]) for f in findings(result)}
    assert got <= KNOWN_OTHER_SEAT, sorted(got - KNOWN_OTHER_SEAT)


def test_gitignore_keeps_secrets_and_state_out():
    lines = set((ROOT / ".gitignore").read_text(encoding="utf-8").splitlines())
    for entry in (".env", ".env.*", "!.env.example", "*.env", "!*.env.example", "*.pem", "*.key", "*.hotkey", "hotkeys/",
                  ".bittensor/", "id_ed25519", "scan-denylist*", "*cf-token*", "*.sqlite", "__pycache__/", ".wrangler/"):
        assert entry in lines, entry


# -- Cloudflare -------------------------------------------------------------------------


def fake_bin(tmp_path: Path, curl_exit: int = 7) -> Path:
    """curl and jq stand-ins: curl records argv, stdin and environment, then fails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$@" > "$FAKE_OUT/argv"\n'
        'cat > "$FAKE_OUT/stdin"\n'
        'env > "$FAKE_OUT/env"\n'
        f"exit {curl_exit}\n", encoding="utf-8")
    (bin_dir / "jq").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    for p in bin_dir.iterdir():
        p.chmod(0o755)
    return bin_dir


def cf(script: str, tmp_path: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    out = tmp_path / "fake-out"
    out.mkdir(exist_ok=True)
    bin_dir = tmp_path / "bin" if (tmp_path / "bin").is_dir() else fake_bin(tmp_path)
    full = clean_env(PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_OUT=str(out), **env)
    return subprocess.run(["bash", str(CF / script), *args], env=full, capture_output=True, text=True, timeout=60)


def plan(result: subprocess.CompletedProcess) -> list[dict]:
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("script", ["cf_common.sh", "dns-plan.sh", "roa-life-redirect.sh"])
def test_cloudflare_scripts_parse(script):
    path = CF / script
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0
    if script != "cf_common.sh":
        assert "set -euo pipefail" in path.read_text(encoding="utf-8")


def test_dns_plan_dry_run_covers_every_host_and_calls_nothing(tmp_path):
    result = cf("dns-plan.sh", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "DRY RUN" in result.stderr and not (tmp_path / "fake-out" / "argv").exists()
    steps = plan(result)
    records = {(s["body"]["type"], s["body"]["name"]): s["body"] for s in steps if s["path"].endswith("/dns_records")}
    assert set(records) == {("CNAME", "roa.network"), ("CNAME", "www.roa.network"), ("CNAME", "app.roa.network"),
                            ("CNAME", "docs.roa.network"), ("A", "api.roa.network")}
    assert all(r["proxied"] is True for r in records.values())
    assert records[("CNAME", "roa.network")]["content"] == "roa-network.pages.dev"
    assert all("{zone:roa.network}" in s["path"] or "{account}" in s["path"] for s in steps)
    settings = {s["path"].rsplit("/", 1)[1]: s["body"]["value"] for s in steps if "/settings/" in s["path"]}
    assert settings == {"ssl": "strict", "always_use_https": "on", "min_tls_version": "1.2"}
    (rule,) = next(s for s in steps if "http_request_dynamic_redirect" in s["path"])["body"]["rules"]
    assert rule["ref"] == "roa_www_to_apex" and "www.roa.network" in rule["expression"]
    assert rule["action_parameters"]["from_value"]["status_code"] == 301
    assert rule["action_parameters"]["from_value"]["preserve_query_string"] is True
    domains = {(s["path"].split("/")[5], s["body"]["name"]) for s in steps if s["path"].endswith("/domains")}
    # one site build serves all three names until the app and the docs have builds of their own
    assert domains == {("roa-network", "roa.network"), ("roa-network", "app.roa.network"), ("roa-network", "docs.roa.network")}
    assert records[("CNAME", "app.roa.network")]["content"] == "roa-network.pages.dev"
    # the project is checked first, and each Pages domain comes before its CNAME
    assert steps[0] == {"step": 1, "method": "GET", "path": "/accounts/{account}/pages/projects/roa-network"}
    order = [(s["method"], s["path"], (s.get("body") or {}).get("name")) for s in steps]
    for host in ("roa.network", "app.roa.network", "docs.roa.network"):
        domain = next(i for i, (m, p, n) in enumerate(order) if p.endswith("/domains") and n == host)
        record = next(i for i, (m, p, n) in enumerate(order) if p.endswith("/dns_records") and n == host)
        assert domain < record, host


FAKE_API = r"""#!/bin/bash
# A stand-in for curl that answers like the Cloudflare API and logs every call.
out=""; method=GET; url=""; body=""
while (($#)); do
  case $1 in
    --output) out=$2; shift ;;
    --request) method=$2; shift ;;
    --data-binary) body=$2; shift ;;
    --config|--max-time|--proto|--header|--write-out) shift ;;
    --*) ;;
    *) url=$1 ;;
  esac
  shift
done
cat > /dev/null
base=https://api.cloudflare.com/client/v4
printf '%s %s %s\n' "$method" "${url#$base}" "$body" >> "$FAKE_OUT/calls"
ok() { printf '%s' "$1" > "$out"; printf 200; }
case "$method ${url#$base}" in
  "GET /zones?per_page=50") ok '{"success":true,"result":[{"id":"'"$ZONE_ID"'","name":"roa.network","account":{"id":"'"$ACCOUNT_ID"'"}}],"result_info":{"total_count":1}}' ;;
  "GET /accounts?per_page=50")
    if [[ -n ${OTHER_ACCOUNT:-} ]]; then ok '{"success":true,"result":[{"id":"'"$ACCOUNT_ID"'"},{"id":"'"$OTHER_ACCOUNT"'"}]}'
    else ok '{"success":true,"result":[{"id":"'"$ACCOUNT_ID"'"}]}'; fi ;;
  "GET /accounts/"*"/pages/projects/"*"/domains") ok '{"success":true,"result":[]}' ;;
  "GET /accounts/"*"/pages/projects/"*)
    if [[ $PAGES == missing ]]; then printf '{"success":false,"errors":[{"code":8000007,"message":"not found"}]}' > "$out"; printf 404
    else ok '{"success":true,"result":{}}'; fi ;;
  "GET /zones/"*"/dns_records"*) ok '{"success":true,"result":[]}' ;;
  "GET /zones/"*"/settings/"*) ok '{"success":true,"result":{"value":"off"}}' ;;
  "GET /zones/"*"/rulesets/phases/"*) printf '{"success":false}' > "$out"; printf 404 ;;
  *) ok '{"success":true,"result":{}}' ;;
esac
"""
ZONE_ID = "f" * 32


def fake_api(tmp_path: Path, pages: str, *args: str, **extra: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "curl").write_text(FAKE_API, encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    result = cf("dns-plan.sh", tmp_path, "--apply", *args, ROA_ORIGIN_IPV4="8.8.4.4", ROA_CF_ACCOUNT_ID=ACCOUNT,
                ROA_CF_TOKEN_FILE=str(token_file(tmp_path)), ZONE_ID=ZONE_ID, ACCOUNT_ID=ACCOUNT, PAGES=pages, **extra)
    calls = (tmp_path / "fake-out" / "calls").read_text(encoding="utf-8").splitlines()
    return result, calls


def test_the_readme_commands_parse():
    """FC-12: a stray backtick in a copy-paste block runs a command substitution."""
    text = (CF / "README.md").read_text(encoding="utf-8")
    block = "\n".join(line[4:] for line in text.splitlines() if line.startswith("    ") and "<" not in line)
    assert "`" not in block
    assert subprocess.run(["bash", "-n"], input=block, capture_output=True, text=True).returncode == 0
    assert "install -d -m 700 ~/.config/roa" in block


def test_apply_with_a_missing_pages_project_writes_nothing(tmp_path):
    """FC-11: no CNAME may point at a Pages project that does not exist (it would dangle)."""
    result, calls = fake_api(tmp_path, "missing")
    assert result.returncode == 2 and "does not exist yet" in result.stderr, result.stderr
    assert [call for call in calls if call.split()[0] in ("POST", "PUT", "PATCH")] == []
    assert token_value() not in result.stdout + result.stderr


def test_apply_attaches_each_pages_domain_before_its_cname(tmp_path):
    result, calls = fake_api(tmp_path, "present")
    assert result.returncode == 0, result.stderr
    writes = [call for call in calls if call.split()[0] in ("POST", "PUT", "PATCH")]
    first_write = calls.index(writes[0])
    assert all(call.startswith("GET ") for call in calls[:first_write])
    assert any("/pages/projects/roa-network " in call or call.endswith("/pages/projects/roa-network ") for call in calls[:first_write])
    for host in ("roa.network", "app.roa.network", "docs.roa.network"):
        domain = next(i for i, call in enumerate(writes) if "/domains" in call and f'"name":"{host}"' in call)
        record = next(i for i, call in enumerate(writes) if "/dns_records" in call and f'"name":"{host}"' in call)
        assert domain < record, host


def test_apply_refuses_a_token_that_sees_another_account(tmp_path):
    """FC-15: a token of another account (or of two) never passes, even with no zone in it."""
    result, calls = fake_api(tmp_path, "present", OTHER_ACCOUNT="0" * 32)
    assert result.returncode == 2 and "exactly one account" in result.stderr, result.stderr
    assert [call for call in calls if not call.startswith("GET ")] == []


def test_apply_refuses_to_run_under_shell_tracing(tmp_path):
    """FC-13: bash -x would print the token."""
    out = tmp_path / "fake-out"
    out.mkdir(exist_ok=True)
    bin_dir = fake_bin(tmp_path)
    env = clean_env(PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_OUT=str(out), ROA_CF_ACCOUNT_ID=ACCOUNT,
                    ROA_CF_TOKEN_FILE=str(token_file(tmp_path)))
    result = subprocess.run(["bash", "-x", str(CF / "roa-life-redirect.sh"), "--apply"], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 2 and "shell tracing is on" in result.stderr
    assert token_value() not in result.stdout + result.stderr
    assert not (out / "argv").exists()


def test_dns_plan_takes_settings_from_the_environment_and_checks_them(tmp_path):
    result = cf("dns-plan.sh", tmp_path, ROA_ORIGIN_IPV4="198.51.100.7", ROA_ORIGIN_IPV6="2001:db8::7", ROA_PAGES_APP="roa-network")
    assert result.returncode == 0, result.stderr
    bodies = [s["body"] for s in plan(result) if s["path"].endswith("/dns_records")]
    aaaa = next(b for b in bodies if b["type"] == "AAAA")
    assert aaaa["name"] == "api.roa.network" and aaaa["content"] == "2001:db8::7"
    assert any(b["content"] == "198.51.100.7" for b in bodies)
    assert any(b["name"] == "app.roa.network" and b["content"] == "roa-network.pages.dev" for b in bodies)
    for bad in ({"ROA_ORIGIN_IPV4": "999.1.1.1"}, {"ROA_ORIGIN_IPV4": "1.2.3.4; rm"}, {"ROA_PAGES_SITE": "Bad_Name"}, {"ROA_ORIGIN_IPV6": "zz::1"}):
        assert cf("dns-plan.sh", tmp_path, **bad).returncode == 2, bad


def test_roa_life_dry_run_redirects_both_names_to_roa_network_with_301(tmp_path):
    result = cf("roa-life-redirect.sh", tmp_path)
    assert result.returncode == 0 and not (tmp_path / "fake-out" / "argv").exists()
    steps = plan(result)
    records = {(s["body"]["type"], s["body"]["name"], s["body"]["content"]) for s in steps if s["path"].endswith("/dns_records")}
    assert records == {("A", "roa.life", "192.0.2.1"), ("AAAA", "roa.life", "100::"), ("A", "www.roa.life", "192.0.2.1"), ("AAAA", "www.roa.life", "100::")}
    (rule,) = next(s for s in steps if "http_request_dynamic_redirect" in s["path"])["body"]["rules"]
    assert rule["ref"] == "roa_life_to_network" and '"roa.life"' in rule["expression"] and '"www.roa.life"' in rule["expression"]
    target = rule["action_parameters"]["from_value"]
    assert target["status_code"] == 301 and target["preserve_query_string"] is True
    assert target["target_url"]["expression"] == 'concat("https://roa.network", http.request.uri.path)'


ACCOUNT = "0123456789abcdef0123456789abcdef"


def token_value() -> str:
    return "Tk" + "a1B2" * 10


def token_file(tmp_path: Path, mode: int = 0o600, content: str | None = None) -> Path:
    f = tmp_path / "secrets" / "cf-token"
    f.parent.mkdir(exist_ok=True)
    if f.exists():
        f.chmod(0o600)
    f.write_text((token_value() if content is None else content) + "\n", encoding="utf-8")
    f.chmod(mode)
    return f


@pytest.mark.parametrize("case", ["no-account", "no-file", "relative", "mode-644", "symlink", "not-a-token", "in-repo"])
def test_apply_refuses_before_any_call_when_account_or_token_file_is_wrong(tmp_path, case):
    env = {"ROA_CF_ACCOUNT_ID": ACCOUNT}
    cleanup = None
    if case == "no-account":
        env = {"ROA_CF_TOKEN_FILE": str(token_file(tmp_path))}
        expect = "ROA_CF_ACCOUNT_ID"
    elif case == "no-file":
        expect = "ROA_CF_TOKEN_FILE is not set"
    elif case == "relative":
        env["ROA_CF_TOKEN_FILE"] = "secrets/cf-token"
        expect = "absolute path"
    elif case == "mode-644":
        env["ROA_CF_TOKEN_FILE"] = str(token_file(tmp_path, 0o644))
        expect = "mode 644"
    elif case == "symlink":
        link = tmp_path / "link"
        link.symlink_to(token_file(tmp_path))
        env["ROA_CF_TOKEN_FILE"] = str(link)
        expect = "symlink"
    elif case == "not-a-token":
        env["ROA_CF_TOKEN_FILE"] = str(token_file(tmp_path, content="hello world, not a token"))
        expect = "not a Cloudflare API token"
    else:
        inside = ROOT / ".pytest_cache" / "deploy-test-cf-token"
        inside.parent.mkdir(exist_ok=True)
        inside.write_text(token_value() + "\n", encoding="utf-8")
        inside.chmod(0o600)
        cleanup = inside
        env["ROA_CF_TOKEN_FILE"] = str(inside)
        expect = "inside the repository"
    try:
        result = cf("roa-life-redirect.sh", tmp_path, "--apply", **env)
    finally:
        if cleanup:
            cleanup.unlink()
    assert result.returncode == 2 and expect in result.stderr, result.stderr
    assert not (tmp_path / "fake-out" / "argv").exists()  # curl never ran
    assert token_value() not in result.stdout + result.stderr and "hello world" not in result.stderr


def test_the_token_reaches_curl_on_stdin_only(tmp_path):
    result = cf("roa-life-redirect.sh", tmp_path, "--apply", ROA_CF_ACCOUNT_ID=ACCOUNT, ROA_CF_TOKEN_FILE=str(token_file(tmp_path)))
    assert result.returncode == 2 and "did not complete" in result.stderr, result.stderr  # the stand-in curl fails on purpose
    out = tmp_path / "fake-out"
    argv = (out / "argv").read_text(encoding="utf-8").splitlines()
    assert token_value() not in "\n".join(argv)
    assert "--config" in argv and argv[argv.index("--config") + 1] == "-"
    assert argv[-1] == "https://api.cloudflare.com/client/v4/zones?per_page=50" and "--proto" in argv
    assert (out / "stdin").read_text(encoding="utf-8") == f'header = "Authorization: Bearer {token_value()}"\n'
    assert token_value() not in (out / "env").read_text(encoding="utf-8")  # never exported
    assert token_value() not in result.stdout + result.stderr


def test_unknown_arguments_are_refused_without_echo(tmp_path):
    result = cf("dns-plan.sh", tmp_path, token_value())
    assert result.returncode == 2 and token_value() not in result.stderr + result.stdout
    assert "never an argument" in result.stderr


@pytest.mark.parametrize("origin", ["203.0.113.10", "10.0.0.5", "100.101.1.2", "192.168.1.9", "127.0.0.1"])
def test_apply_refuses_documentation_private_and_tailnet_origins(tmp_path, origin):
    result = cf("dns-plan.sh", tmp_path, "--apply", ROA_ORIGIN_IPV4=origin, ROA_CF_ACCOUNT_ID=ACCOUNT, ROA_CF_TOKEN_FILE=str(token_file(tmp_path)))
    assert result.returncode == 2 and "public address" in result.stderr
    assert not (tmp_path / "fake-out" / "argv").exists()


def test_cloudflare_code_never_puts_the_token_in_an_argument_or_deletes():
    source = "\n".join(p.read_text(encoding="utf-8") for p in CF.glob("*.sh"))
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert "curl --config -" in code and code.count("| curl ") == 1
    assert not re.search(r"(-H|--header)\s+[\"']?Authorization", code)
    assert "DELETE" not in code and "export CF_TOKEN" not in code and "set -x" not in code
    for banned in ("btcli", ".bittensor", "finney", "ssh ", "sudo "):
        assert banned not in code


# -- origin (Caddy) ---------------------------------------------------------------------

V4 = ["173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
      "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
      "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22"]
V6 = ["2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32"]


def ips_bin(tmp_path: Path, v4: list[str], v6: list[str]) -> Path:
    bin_dir = tmp_path / "ipbin"
    bin_dir.mkdir(exist_ok=True)
    (tmp_path / "v4.txt").write_text("\n".join(v4) + "\n", encoding="utf-8")
    (tmp_path / "v6.txt").write_text("\n".join(v6) + "\n", encoding="utf-8")
    (bin_dir / "curl").write_text(
        "#!/bin/bash\n"
        'url="${@: -1}"\n'
        'case "$url" in\n'
        f'  https://www.cloudflare.com/ips-v4) cat "{tmp_path}/v4.txt" ;;\n'
        f'  https://www.cloudflare.com/ips-v6) cat "{tmp_path}/v6.txt" ;;\n'
        "  *) exit 22 ;;\n"
        "esac\n", encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    return bin_dir


def update_ips(tmp_path: Path, v4: list[str], v6: list[str], *args: str, **env: str) -> subprocess.CompletedProcess:
    bin_dir = ips_bin(tmp_path, v4, v6)
    full = clean_env(PATH=f"{bin_dir}:{os.environ['PATH']}", **env)
    return subprocess.run(["bash", str(ORIGIN / "update-cf-ips.sh"), *args], env=full, capture_output=True, text=True, timeout=60)


def test_update_cf_ips_prints_both_include_files(tmp_path):
    result = update_ips(tmp_path, V4, V6, "--print")
    assert result.returncode == 0, result.stderr
    ranges = " ".join(V4 + V6)
    assert f"@cloudflare remote_ip {ranges}" in result.stdout
    assert f"trusted_proxies static {ranges}" in result.stdout


def test_update_cf_ips_writes_atomically_and_keeps_the_previous_files(tmp_path):
    out = tmp_path / "caddy-cf"
    first = update_ips(tmp_path, V4, V6, ROA_CADDY_CF_DIR=str(out))
    assert first.returncode == 0, first.stderr
    for name in ("remote.caddy", "trusted.caddy"):
        assert (out / name).stat().st_mode & 0o777 == 0o644
    second = update_ips(tmp_path, V4[:-1], V6, ROA_CADDY_CF_DIR=str(out))
    assert second.returncode == 0, second.stderr
    assert "131.0.72.0/22" in (out / "remote.caddy.prev").read_text() and "131.0.72.0/22" not in (out / "remote.caddy").read_text()
    assert not list(out.glob(".*"))  # no temporary file left behind


@pytest.mark.parametrize("v4, v6, message", [
    (V4[:3], V6, "only 3 ranges"),
    (V4, V6[:2], "only 2 ranges"),
    (V4 + ["0.0.0.0/0"], V6, "wider than /8"),
    (V4 + ["not a range"], V6, "not a range"),
    (V4, V6 + ["::/0"], "IPv6 list"),
])
def test_update_cf_ips_refuses_a_list_that_looks_wrong_and_writes_nothing(tmp_path, v4, v6, message):
    out = tmp_path / "caddy-cf"
    result = update_ips(tmp_path, v4, v6, ROA_CADDY_CF_DIR=str(out))
    assert result.returncode == 2 and message in result.stderr and "nothing was written" in result.stderr
    assert not out.exists()


def test_update_cf_ips_parses_and_takes_no_shortcut():
    path = ORIGIN / "update-cf-ips.sh"
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0
    text = path.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text and "https://www.cloudflare.com/ips-v4" in text and "caddy validate" in text
    assert "--insecure" not in text and " -k " not in text
    assert subprocess.run(["bash", str(path), "--bogus"], capture_output=True).returncode == 2


def test_caddyfile_lets_only_cloudflare_reach_the_loopback_api():
    text = (ORIGIN / "Caddyfile").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "auto_https off" in code and "client_ip_headers CF-Connecting-IP" in code
    assert "import /etc/caddy/cloudflare/trusted.caddy" in code and "import /etc/caddy/cloudflare/remote.caddy" in code
    assert "handle @cloudflare {" in code and "reverse_proxy 127.0.0.1:8080" in code
    sites = re.findall(r"^(\S+) \{$", code, re.M)
    assert sites == ["(roa_origin)", "https://api.roa.network", "https://"]
    assert code.count("abort") == 2  # one fallback per site
    assert "http://" not in code and "0.0.0.0" not in code and not re.search(r":80\b", code)
    assert 'respond @write "this service is read-only" 405' in code


# -- systemd (deploy set) ----------------------------------------------------------------

HARDENING = (
    "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes", "CapabilityBoundingSet=",
    "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "SystemCallFilter=@system-service", "UMask=0077", "RestrictSUIDSGID=yes",
)
DEPLOY_UNITS = ["roa-api.service", "roa-judges.service", "roa-miner@.service", "roa-validator.service"]


def test_deploy_units_are_the_four_roles():
    assert sorted(p.name for p in UNITS.iterdir()) == DEPLOY_UNITS


@pytest.mark.parametrize("unit", DEPLOY_UNITS)
def test_deploy_units_are_hardened_and_never_live_by_themselves(unit):
    text = (UNITS / unit).read_text(encoding="utf-8")
    for line in HARDENING:
        assert re.search(rf"^{re.escape(line)}$", text, re.M), (unit, line)
    user = re.search(r"^User=(\S+)$", text, re.M).group(1)
    assert user.startswith("roa-") and user != "root"
    commands = [line for line in text.splitlines() if line.startswith("ExecStart=")]
    assert len(commands) == 1 and commands[0].startswith("ExecStart=/opt/roa/venv/bin/python -m roa.")
    for banned in ("--live", "--i-understand-mainnet", "--send", "--key-path", "finney", "0.0.0.0", "API_KEY", "sudo"):
        assert banned not in commands[0], (unit, banned)
    if "--host" in commands[0]:
        assert "--host 127.0.0.1" in commands[0]
    assert "TEMPLATE" in text


def test_api_unit_is_loopback_only_and_judges_keys_stay_in_a_root_file():
    api = (UNITS / "roa-api.service").read_text(encoding="utf-8")
    assert "IPAddressDeny=any" in api and "IPAddressAllow=localhost" in api and "--port 8080" in api
    judges = (UNITS / "roa-judges.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/roa/judges.env" in judges
    command = next(line for line in judges.splitlines() if line.startswith("ExecStart="))
    assert re.findall(r"\$\{(\w+)\}", command) == ["ROA_GATEWAY_HOTKEY", "ROA_VALIDATOR_HOTKEY"]


# -- the deploy guide ---------------------------------------------------------------------


def test_deploy_guide_names_the_guards():
    text = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    for needle in ("ROA_CF_TOKEN_FILE", "ROA_SCAN_DENYLIST", "dry run", "dedicated", "roa.life", "update-cf-ips.sh", "secret_scan.sh"):
        assert needle in text, needle
