# Deploying ROA: domains, Cloudflare, origin, services

Status: TEMPLATES and dry-run scripts. Nothing here has been run against Cloudflare, a chain
or a server. Every step that touches an account, a key, a domain, a firewall or a payment is
the owner's own step, done by hand. Written 2026-11-12; revised 2026-11-12.

Decisions this guide follows: roa.network is the primary domain for the site, the
app/dashboard, the api and the docs; roa.life forwards to it with a 301; both zones sit in a
SEPARATE, DEDICATED Cloudflare account with its own token scoped to those two zones, never an
account used for anything else; the origin is a NEW server that runs ROA only, never a
machine that already runs something else.

## 1. What is where

| Path | What it is |
|---|---|
| `deploy/cloudflare/` | `dns-plan.sh` (roa.network), `roa-life-redirect.sh` (roa.life to roa.network), `cf_common.sh`; dry run by default |
| `deploy/origin/` | `Caddyfile` (only Cloudflare may connect), `update-cf-ips.sh` (writes the Cloudflare ranges for Caddy) |
| `deploy/systemd/` | units for the four roles: `roa-validator`, `roa-api`, `roa-judges`, `roa-miner@` |
| `deploy/pages/` | Cloudflare Pages notes for the static site (the ROA web folder) |
| `scripts/secret_scan.sh` | the gate that every commit and every upload passes |
| `scripts/secret_patterns.example` | the format of the deny list (generic examples only) |
| `.gitignore` | keeps keys, wallets, env files, tokens and local state out of git |

`scripts/systemd/` holds unit templates with the same hardening, plus the miner's step timer.
`deploy/systemd/` is the set for the live server: it adds the validator, limits the API to
loopback (`IPAddressDeny=any`, `IPAddressAllow=localhost`), and points every unit at this guide.

## 2. The secret scan (before every commit and every upload)

    install -d -m 700 ~/.config/roa && install -m 600 scripts/secret_patterns.example ~/.config/roa/scan-denylist
    # then edit the copy: owner, host and IP names, one pattern per line
    export ROA_SCAN_DENYLIST=$HOME/.config/roa/scan-denylist
    scripts/secret_scan.sh                 # the whole repo
    scripts/secret_scan.sh --push          # before anything leaves the build machine
    scripts/secret_scan.sh <folder>        # e.g. the Pages staging copy

It refuses PEM blocks (private keys and certificates), 12 to 24 word recovery phrases and
phrase assignments, wallet key-file fields (secretPhrase, secretSeed, privateKey), labelled
64-hex private keys, the token shapes of the common providers (sk-, GitHub, AWS, Slack,
Google, GitLab, Stripe, Hugging Face, Telegram), a bare 40-character token alone on a line,
authorization headers with a value, credentials inside URLs, secret assignments with a
real-looking value, and the file names `.env`, `*.env`, `*.pem`, `*.key`, `*.p12`, `*.hotkey`,
`id_ed25519`, `coldkey`, `hotkeys/`, `.bittensor/`, `*.token`, `*cf-token*`, `scan-denylist*`,
`*.sqlite`, `*.db` and similar.

The deny list is read from `ROA_SCAN_DENYLIST`, an absolute path OUTSIDE the repository.
The scan refuses a list inside the repo or inside a scanned path, so the repo never carries
the names it protects. Without the variable the scan stops (exit 2) unless `--no-denylist`
is given on purpose; `--push` refuses `--no-denylist`, so nothing is pushed without it.
Output: file, line, rule; never the matched text, never the pattern. Exit 0 clean, 1
findings, 2 setup error. A fake token in a unit test under `tests/` may carry
`roa-scan: allow` on its line; that marker is ignored elsewhere and never silences PEM blocks,
phrases, key-file fields, bare tokens, file names or the deny list.

Known finding today: `tests/test_judges_prompts.py` holds a literal PEM header in a test.
Its owner splits the literal; until then the repo-wide test lists it.

[A] Existing tools such as gitleaks or detect-secrets cover more token shapes. This script is
the small, dependency-free gate; running gitleaks as well is welcome.

## 3. Cloudflare (dedicated account)

The owner, in the dashboard of a NEW Cloudflare account made for ROA only:
1. Add the zones roa.network and roa.life; set the nameservers at the registrar.
   Registrar privacy, registry lock, 2FA and auto-renew are the owner's steps too.
2. Make an account API token limited to those two zones: Zone DNS Edit, Zone Settings Edit,
   Single Redirects (Dynamic URL Redirects) Edit, account Cloudflare Pages Edit, and read
   access to its own account (the script checks the token sees exactly one account).
3. Store it in a file outside the repo, mode 600, on the new ROA server or the owner's own
   machine, never on a machine that runs anything else, never in git, never in a model's context:

       install -d -m 700 ~/.config/roa && install -m 600 /dev/null ~/.config/roa/cf-token   # then paste the token with an editor
       export ROA_CF_TOKEN_FILE=$HOME/.config/roa/cf-token
       export ROA_CF_ACCOUNT_ID=<the account id>

Then:

    deploy/cloudflare/dns-plan.sh                     # dry run: prints the planned calls
    deploy/cloudflare/roa-life-redirect.sh            # dry run
    ROA_ORIGIN_IPV4=<origin> deploy/cloudflare/dns-plan.sh --apply
    deploy/cloudflare/roa-life-redirect.sh --apply

Guards (each has a test): dry run by default and with no token needed; the token file must be
absolute, a regular file, mode 600/400, owned by the caller and outside the repo; the token
reaches curl on standard input only (`curl --config -`), never argv, never the environment;
a run under shell tracing (`bash -x`) is refused; `--apply` stops unless every zone the token
can see is roa.network or roa.life inside `ROA_CF_ACCOUNT_ID` and the token sees that one
account only; every Pages project must exist before the first write, and each Pages custom
domain is attached before its CNAME (no dangling CNAME); documentation, private, CGNAT and
tailnet origin addresses are refused; nothing existing is deleted or overwritten. Details:
`deploy/cloudflare/README.md`.

| Host | Points to |
|---|---|
| roa.network | Pages project `roa-network` (the site), proxied |
| www.roa.network | 301 to https://roa.network |
| app.roa.network, docs.roa.network | the same Pages project until they have builds of their own (deploy/pages/README.md) |
| api.roa.network | the new origin, proxied; Caddy then roa-api on 127.0.0.1:8080 |
| roa.life, www.roa.life | 301 to https://roa.network, path and query kept |

## 4. The origin (the NEW ROA server)

1. Install Caddy 2 from its official repository; copy `deploy/origin/Caddyfile` to
   `/etc/caddy/Caddyfile`.
2. Make a Cloudflare Origin CA certificate for api.roa.network in the dedicated account;
   place `/etc/caddy/origin/roa-origin.crt` (0644) and `roa-origin.key` (0640, root:caddy).
3. Run `deploy/origin/update-cf-ips.sh` once (writes `/etc/caddy/cloudflare/*.caddy`), then
   `caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile`, then start Caddy.
4. Weekly: `update-cf-ips.sh --reload` from a timer. It refuses short or odd lists, keeps
   `*.prev`, validates before reloading and puts the old files back if validation fails.
5. Before go-live: Authenticated Origin Pulls with a zone-level custom certificate (the
   Caddyfile header says how). Cloudflare's address ranges alone admit every Cloudflare customer.
6. Host firewall: allow 443 only from the same Cloudflare ranges. Firewall and SSH changes
   are the owner's own steps, typed by hand on the server.

CORS is set by the API only (`Access-Control-Allow-Origin: *` on public GETs); Caddy adds none.

Test the origin from outside with `curl --noproxy "*"` against the origin address: a direct
request must be dropped. A reply carrying `cf-ray` or `server: cloudflare` came from
Cloudflare, not from the origin.

## 5. The services

1. Users `roa-validator`, `roa-api`, `roa-judges`, `roa-miner` (system users, no shell).
2. Code in `/opt/roa/roa-subnet`, environment in `/opt/roa/venv` with the pins of
   `pyproject.toml`.
3. `/etc/roa/judges.env` (root, 0600) from `scripts/systemd/judges.env.example`;
   `/etc/roa/validator.env` (no secret); `/etc/roa/miner-<name>.env`; hotkey files in
   `/etc/roa/keys/` (root, 0400, folder 0700), placed by the owner. The miner units read
   their own key through `LoadCredential=` only.
4. Copy `deploy/systemd/*` to `/etc/systemd/system`, `systemctl daemon-reload`, start one
   unit at a time and read its journal before the next.
5. The validator starts WITHOUT `--live`: it runs the minimal scheduler
   (`python -m roa.validator --loop`) as a preview and cannot sign or send. Turning sending on
   is the owner's step after the dry run, in a drop-in written by hand on the server. Check the
   arguments with `python -m roa.validator --help` first.

## 6. The site (Cloudflare Pages)

See `deploy/pages/README.md`: publish set, `_headers`, upload without Git integration,
custom domains through `dns-plan.sh --apply`. In `config.js` the API base is
`https://api.roa.network/v1/site`.

## 7. Checks after go-live

| Check | Pass |
|---|---|
| `curl -sI https://roa.network` | 200, `server: cloudflare` |
| `curl -sI "https://www.roa.network/a?b=1"` | 301 to `https://roa.network/a?b=1` |
| `curl -sI "https://roa.life/a?b=1"` | 301 to `https://roa.network/a?b=1` |
| `curl -s https://api.roa.network/health` | `{"status": "ok"}` |
| `curl -s -X POST https://api.roa.network/v1/citizens` | 405 |
| `curl -sI https://api.roa.network/v1/site/citizens -H "Origin: https://docs.roa.network"` | one `access-control-allow-origin: *` |
| `curl --noproxy "*" -sk --resolve api.roa.network:443:<origin> https://api.roa.network/health` from a non-Cloudflare address | no answer (connection closed) |

## 8. Open points

- [A] Route match between the site (`/citizens ... /treasury`) and roa.api (`/v1/site/...`).
- [A] `http.host in {...}` and the 192.0.2.1 / 100:: placeholders: confirm on the first dry
  run in the dashboard.
- [A] Caddy `import` inside the global `servers` block: confirm with `caddy validate` on the
  server (not run here: no Caddy on the build host).
- The secret scan and all tests ran on the build host only; no Cloudflare call was made.
