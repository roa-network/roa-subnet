# Register a miner by proof of work (no TAO needed)

Status: v3.1 code with the signed v4 rules (see the rule source below). [A] = to be confirmed on the chain on the day.

> **Rule source.** The rules in force are the signed v4 finals published on roa.network
> (document set v4 final, approved by the Owner, 2026-12-16). Where this page and the
> signed v4 text differ, the signed text governs: document 00 CN-MI15 gives the role
> bonds (Demand Creator USD 50, Supplier USD 100).

On this subnet you can register a miner hotkey **without TAO**: your computer does a
proof of work instead of burning TAO. Both routes - proof of work and burned TAO - lead
to the same thing: a UID. From then on the subnet applies **the same rules** to every
UID; nothing in the scoring, the pay, the draws, the limits or the penalties knows or
asks how a UID was registered.

## 1. What it costs

- No TAO, no registration fee: a direct, zero-tip proof-of-work registration pays no
  burn, no collateral and no fee (network documents, "Registration without TAO").
- Computer time. The chain sets a difficulty; on average a solution takes about
  "difficulty" attempts. The difficulty rises after each proof-of-work registration
  and decays back over time, and the subnet keeps a minimum. The preflight below shows
  today's number and a rough time estimate for your machine.
- The work is bound to the subnet, a recent block, your hotkey and your coldkey, and the
  chain accepts it for 5 blocks. It cannot be bought, reused or sold.

## 2. One command

```
scripts/start.sh register-pow --network test --hotkey <your hotkey address> \
    --wallet <wallet name> --wallet-hotkey <hotkey name>
```

This is a dry run. It reads the chain (read-only) and prints:

- whether proof-of-work registration is on for the subnet
  (`network_pow_registration_allowed`);
- the current, minimum and maximum difficulty, and the difficulty that applies;
- whether your hotkey is already registered;
- the exact btcli command it would run.

Add `--live` to run it. btcli then mines and asks you to unlock your own wallet on your
own machine. On mainnet a live run also needs `--i-understand-mainnet`.

```
scripts/start.sh register-pow --network finney --hotkey <address> --wallet <name> \
    --wallet-hotkey <name> --live --i-understand-mainnet
```

Options: `--workers 1-32` (CPU workers, default 4), `--timeout 1-3600` seconds,
`--hashes-per-second N` (for the estimate only), `--no-preflight` (skip the read; btcli
checks on submit).

**CPU only.** This tool always runs `--pow-backend cpu`, refuses `--backend auto|gpu` and
`--device`, hides every graphics device from btcli and runs it at the lowest CPU
priority (nice 19). btcli's own default (`auto`) would take a graphics card if one is
found. Proof of work is free of TAO, not free of compute: a graphics card solves it
faster than a CPU. If you want to use one, run btcli yourself; this tool will not.

The command it runs is the network's own:

```
btcli subnets register --netuid <N> --pow --pow-workers 4 --pow-backend cpu \
    --pow-timeout 300 --wallet <name> --wallet-hotkey <name> --network test
```

This program never creates a key, never reads a key, never signs and never moves a coin.

### With the Python SDK instead

The SDK can mine the same proof from public addresses only and hand you an unsigned
registration to execute with your coldkey (installed SDK 11.3.2,
`client.mine_pow_registration(netuid, hotkey_ss58, coldkey_ss58, workers=4,
max_seconds=300, backend="cpu")`; its own note: "Execute it promptly with the named
coldkey and zero tip. Mining does not sign or submit a transaction."). Read the SDK's
help for how your wallet submits it.

## 3. After you are registered

Registration alone earns nothing. These rules apply to every UID, however registered
(the anti-flood rules AF1-AF9 of the incentive mechanism, docs/INCENTIVE-V3.md):

1. **Until validation starts, the whole miner row is burned.** The subnet sets one
   weight: on its burn UID. You can register, set up and practise on seeded tasks, but
   no miner is paid by emission before the published validation start day.
2. **Pay follows judged work.** After the start day, your share comes from accepted,
   judged jobs - as a supplier or as a demand creator.
3. **The floor share needs a bond and recent work.** The small equal floor of the miner
   row goes only to members with a full posted bond and an accepted job in the last 7
   days.
4. **Newcomers start small.** Until you have 3 accepted jobs and 14 days of membership,
   you hold at most 1 award at a time and no job above USD 25.
5. **No TAO? Earn your bond.** Without a full Supplier bond you take seeded tasks only
   (paid by the subnet's seed budget, never by a buyer). Half of each seeded payout is
   kept toward your bond until it is full - USD 100 for a Supplier bond and USD 50 for
   a Demand Creator bond (CN-MI15); then you can bid on paid jobs.
6. **Limits:** 20 bids and 10 job postings a day per member.
7. **Seeded draws:** one place per coldkey cluster among a task's drawn suppliers, and
   you need a passed known-answer qualification task from the last 30 days.

If registrations flood, the owner answers with one published change to the chain's
own levers (the minimum difficulty, the bump, the per-block limit) - never with a rule
aimed at one route or one UID. A UID that earns nothing is the first one the chain
prunes when the subnet is full.

## 4. Sources (read 2026-11-13)

- Network documents: guides/null-consensus ("Registration without TAO": the hparams
  switch, `btcli subnets register --pow`, independent burn and PoW demand, 5-block
  proof window, no bypass of pruning, immunity, ownership or per-block limits).
- Network documents: concepts/emission-weights (why the burn before validation is done
  through the weight row: the miner slot may not go below 0.33).
- Installed SDK 11.3.2: pow_registration.py, intents/registration.py (PowRegister),
  cli subnets register (--pow options), hyperparams.py (network_pow_registration_allowed,
  min_difficulty, max_difficulty, burn_increase_mult, burn_half_life).
