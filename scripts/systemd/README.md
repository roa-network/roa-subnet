# systemd unit templates for a NEW server

These files are templates. This repository installs nothing and starts nothing. They are
for a brand-new machine that runs ROA only, never for a machine that already runs
something else.

Every unit name, user and path below is a proposal. Read each file before use.
deploy/systemd/ holds the deploy set for the ROA server (API behind Caddy, validator).

## What is here

| File | What it runs | Holds a secret? |
|---|---|---|
| roa-public-api.service | The public read-only API on 127.0.0.1:8080 | No. It reads one folder. |
| roa-judges-gateway.service | The spend gateway for the model judges on 127.0.0.1:8791 | Yes: provider keys, in /etc/roa/judges.env |
| roa-miner@.service | One citizen's HTTP service (liveness, task intake) | Yes: that citizen's hotkey, as a systemd credential |
| roa-miner-step@.service and .timer | One round of the citizen's work every five minutes | Yes: the same hotkey, as a systemd credential |
| judges.env.example | The NAMES of the settings for the gateway | No values |
| miner.env.example | The NAMES of the settings for a citizen | No values |

The validator unit is deploy/systemd/roa-validator.service: it runs the minimal
scheduler (`python -m roa.validator --loop`) without --live, so it can only preview.

## What the units do to limit damage

All units share one hardening block: no new privileges, the whole file system
read-only except the unit's own state folder, no access to home folders or devices,
no capabilities, only ordinary system calls, only internet and local sockets.
The block was checked with "systemd-analyze verify" on systemd 259 on 2026-11-12:
no directive was unknown. (The check complains that /opt/roa/venv/bin/python does
not exist; that path is for the new server.)

Secrets are never on a command line:
- provider keys are in /etc/roa/judges.env, owner root, mode 0600;
- a citizen's hotkey is a file, /etc/roa/keys/<name>.hotkey, owner root, mode 0400,
  in a folder only root can read. systemd hands it to that citizen's instances only
  (LoadCredential=roa-hotkey:...), and the process reads it from its own credential
  folder (%d). One miner process can therefore not read another citizen's hotkey,
  although all miners run as the same Unix user;
- the addresses that appear in ExecStart are public addresses.

The key-file reader of ROA (roa.common.guard.load_key_file) refuses a symbolic link, a
file other users can reach, a file owned by another user (outside the credential folder)
and a password-protected file.
[V] LoadCredential= and the %d specifier: systemd.exec(5) "Credentials" and
systemd.unit(5) "Specifiers"; check on the server's systemd version before the first start.

## Steps for the operator (each one is the operator's own action)

1. Create the users: roa-api, roa-judges, roa-miner (system users, no login shell).
2. Put the code in /opt/roa/roa-subnet and the Python environment in /opt/roa/venv
   (pinned versions from pyproject.toml).
3. Create /etc/roa (owner root, mode 0755) and /etc/roa/keys (owner root, mode 0700).
4. Copy judges.env.example to /etc/roa/judges.env, set mode 0600, fill in the values by hand.
   Copy the Judge Schedule to /etc/roa/judge-schedule.json and set prices_confirmed_utc
   for each family only after reading that provider's live price page and terms.
5. For each citizen: copy miner.env.example to /etc/roa/miner-<name>.env and fill it in;
   put the hotkey file in /etc/roa/keys/<name>.hotkey (owner root, mode 0400).
6. Create /var/lib/roa/publish, writable by the publishing process and readable by roa-api.
7. Copy the unit files to /etc/systemd/system, run "systemctl daemon-reload", then
   enable and start the units one at a time, reading the journal after each.
8. Put a web server in front of the public API for TLS and rate limits (docs/RUNBOOK.md).

## Turning sending on (after the dry run has passed, and only then)

roa-miner-step@.service signs work records and keeps them on file. It sends nothing.
To let a citizen claim tasks and send its signed records to the validator, add the
flag in a drop-in file, so the change is visible and easy to undo:

    systemctl edit roa-miner-step@<name>.service

    [Service]
    ExecStart=
    ExecStart=/opt/roa/venv/bin/python -m roa.miner step --hotkey-path %d/roa-hotkey --send

No unit here ever writes to the chain. The one chain write of a miner (publishing
its address) is a command the operator runs by hand: see docs/RUNBOOK.md.
