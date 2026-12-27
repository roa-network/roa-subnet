"""The demonstration itself: steps 2 to 6 and 8 of docs/14, section 5.

main.py does step 0 (check the machine), step 1 (the plan and the one question),
step 7 (serve the Gazette) and step 9 (stay up). Everything here runs only after the
user has said yes.

What is real and what is not, in the simulation (mode "sim"):

- REAL: the Republic's own code. The demo citizens sign the Oath forms; the board
  signs task offers; each citizen's reference miner signs its work; the intake signs
  receipts; the evidence file is frozen and hashed; scores, ranking, seats, ladder
  and the weight vector come from the same functions the validator uses; the vector
  passes the checks of the Incentive Mechanism (08, 8.3); the weights go through the
  write guard and the plan-then-send path.
- NOT REAL: the chain. It is roa.common.fakechain.FakeChain in this program's
  memory. Balances, registration cost, the subnet's start, most of its settings and
  the timelock are not modelled. Every screen says SIMULATION. NO BLOCKCHAIN.

Local mode (a private chain in Docker) is not in this build: see roa/cli/chains.py
and roa/cli/checks.py (LOCAL_MODE_READY).

Demo time. A demo day is one tempo of the chain (360 blocks). Day 1 carries the UTC
date of the run and each further day the next date, because the published record is
filed by date. The times inside the signed records are the demo's own clock.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

from roa.cli.datadir import DataDir
from roa.cli.errors import Missing, SafetyStop

RUN_FILE = "run.json"
STATE_FILE = "state.json"
CHAIN_RECORD = "chain/sim-chain.json"

MODE_NAMES = {"local": "private chain in Docker", "sim": "SIMULATION (no blockchain)"}
BANNERS = {
    "local": "DEMO. Private chain on this machine. No real value. You run every citizen here.",
    "sim": "SIMULATION. NO BLOCKCHAIN. No real value. You run every citizen here.",
}
NETWORK_NAMES = {"local": "local", "sim": "simulation"}

OPERATOR_PSEUDONYM = "founder-run (demo)"
OPERATOR_ID = "demo-user"  # one operator: the person who runs this command
ANCHOR_AT = 300  # block of the tempo at which the evidence hash is written  [A]
SEND_AT = 310  # block of the tempo at which the weights are sent; 50 blocks before the epoch  [A]


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def usd(cents: int) -> str:
    return f"USD {cents // 100}.{cents % 100:02d}"


def short(address: str) -> str:
    return address if len(address) <= 14 else f"{address[:6]}...{address[-6:]}"


# -- what is running, what the last run left -------------------------------------------


def running(datadir: DataDir) -> Optional[dict[str, Any]]:
    """The record of the demo that runs from this data directory now, or None.

    A record alone proves nothing (its process may be gone). The Gazette named in
    the record must answer on 127.0.0.1 and show the record's own instance name.
    """
    record = datadir.read_json(RUN_FILE)
    if not isinstance(record, dict):
        return None
    port, instance = record.get("port"), record.get("instance")
    if isinstance(port, bool) or not isinstance(port, int) or not isinstance(instance, str) or not instance:
        return None
    from roa.cli import gazette

    return record if gazette.probe(port, instance) else None


def clear_earlier_run(datadir: DataDir) -> None:
    """Remove the files of an earlier demo from the data directory. Logs are kept."""
    import shutil

    for folder in (datadir.publish, datadir.chain):
        if folder.is_symlink():
            raise SafetyStop(f"{folder} is a symbolic link; the program does not follow links", "S11")
        if folder.is_dir():
            shutil.rmtree(folder)
    for name in (STATE_FILE, RUN_FILE, "addresses.json", "plan.txt"):
        datadir.remove(name)
    datadir.create()


def stop_chain(datadir: DataDir, say: Callable[[str], None]) -> bool:
    """Stop the private chain of a local-mode demo. True when one was running."""
    state = datadir.read_json(STATE_FILE)
    if not isinstance(state, dict) or state.get("mode") != "local":
        return False  # the simulated chain lived in the memory of "roa up" and ended with it
    import shutil

    from roa.cli import chains, image

    if shutil.which("docker") is None:
        return False
    if chains.LocalChain().stop():
        say(f"Stopped the private chain (container {image.CONTAINER_NAME}).")
        return True
    return False


def status_lines(datadir: DataDir, live: Optional[dict[str, Any]]) -> list[str]:
    """What "roa status" shows: mode, block, demo day, addresses. Reads; changes nothing."""
    state = datadir.read_json(STATE_FILE)
    lines = [f"ROA demo at {datadir.path}"]
    if live is not None:
        lines.append(f"  running    yes: the Gazette answers at {live.get('url')} (process {live.get('pid')})")
    else:
        lines.append("  running    no")
    if not isinstance(state, dict):
        lines.append("  state      no run has finished here yet")
        return lines
    mode = str(state.get("mode"))
    lines.append(f"  mode       {MODE_NAMES.get(mode, mode)}")
    lines.append(f"  banner     {state.get('banner')}")
    lines.append(f"  chain      block-0 hash {state.get('genesis_hash')}; not the public network")
    note = " (the simulated chain ended when 'roa up' returned or stopped; this is its last block)" if mode == "sim" else ""
    lines.append(f"  block      {state.get('block')}{note}")
    days = state.get("days") or []
    lines.append(f"  subnet     {state.get('netuid')}; {state.get('citizens')} demo citizens")
    lines.append(f"  demo day   {len(days)} run" + (f"; the last is {days[-1]}" if days else ""))
    roles = (datadir.read_json("addresses.json") or {}).get("roles", {})
    for role in ("owner", "validator", "operator", "citizens", "clerk"):
        entry = roles.get(role)
        if isinstance(entry, dict):
            lines.append(f"  {role:<10} {entry.get('address')}")
    lines.append("  citizens   their public addresses are in addresses.json; no key is in any file")
    return lines


# -- two rules that tests call directly -------------------------------------------------


def check_proxies(found: list[tuple[str, str]], operator_address: str) -> None:
    """Step 4.6: the validator hotkey has exactly one proxy, of the weights-only type."""
    from roa.common.config import WEIGHTS_PROXY_TYPE

    if list(found) != [(operator_address, WEIGHTS_PROXY_TYPE)]:
        raise SafetyStop(
            f"the proxy list of the validator hotkey must hold exactly one entry, of type {WEIGHTS_PROXY_TYPE}, "
            f"for the operator. It holds {len(found)}: {sorted(kind for _who, kind in found)}. The command stops."
        )


def register_citizen(driver: Any, *, payer_address: str, hotkey_address: str) -> int:
    """Step 5.1: register one demo citizen. Returns its UID.

    Refuses, before anything is sent, when the payer is the owner's account: the chain
    burns the miner rewards of keys that belong to the owner's wallet [docs/14, V10].
    """
    if driver.owner is None:
        raise Missing("no subnet has been founded yet")
    if payer_address == driver.owner:
        raise SafetyStop(
            "a citizen must never be registered from the owner's account: the chain burns miner rewards "
            "paid to keys of the owner's wallet. Nothing was sent."
        )
    if hotkey_address in driver.coldkey_of:
        raise SafetyStop("this hotkey is already registered on the demo subnet. Nothing was sent.")
    return driver.register_hotkey(payer_address=payer_address, hotkey_address=hotkey_address)


def make_driver(mode: str, *, real_blocks: bool = False) -> Any:
    """The chain for a mode. Tests replace this to stand in for a hostile node."""
    from roa.cli import chains, checks

    if mode == "sim":
        return chains.SimDriver()
    raise Missing(checks.LOCAL_NOT_READY + ". Use --mode sim.")


class Demo:
    """One run of the demonstration. Made only after the user has said yes."""

    def __init__(
        self,
        *,
        mode: str,
        citizens: int,
        days: int,
        port: int,
        datadir: DataDir,
        say: Callable[[str], None],
        clock: Callable[[], datetime],
        reason: str = "",
        real_blocks: bool = False,
        driver: Any = None,
    ) -> None:
        self.mode = mode
        self.reason = reason
        self.citizens = citizens
        self.days = days
        self.port = port
        self.datadir = datadir
        self._say = say
        self.clock = clock
        self.real_blocks = real_blocks
        self.driver = driver
        self.started = clock()
        self.first_day: date = self.started.astimezone(timezone.utc).date()
        self.accounts: Any = None
        self.registry: Any = None
        self.documents: Any = None
        self.netuid: Optional[int] = None
        self.genesis: Optional[str] = None
        self.day_dates: list[str] = []
        self.last_gazette: Optional[dict[str, Any]] = None
        self.read_back: dict[str, bool] = {}
        self._moment = self.started
        self._chain_started = False

    # -- small tools ----------------------------------------------------------------

    def say(self, text: str = "") -> None:
        self._say(text)
        if text:
            self.datadir.append_log("demo.log", text)

    def _set_time(self, day: date, hour: int, minute: int = 0) -> None:
        self._moment = datetime(day.year, day.month, day.day, hour, minute, 0, tzinfo=timezone.utc)

    def _pass_time(self, seconds: int) -> None:
        self._moment += timedelta(seconds=seconds)

    def _now(self) -> datetime:
        """The demo's own clock (see the module text)."""
        return self._moment

    def _genesis_now(self) -> Optional[str]:
        try:
            return self.driver.genesis_hash()
        except Exception:  # an unreadable block 0 is the same as none (rule S2)
            return None

    def _settings(self, key_name: str) -> Any:
        from roa.common.config import Mode, Settings

        return Settings(
            network="local",
            network_explicit=True,
            endpoint=self.driver.endpoint,
            netuid=self.netuid,
            mode=Mode.LIVE,
            key_path=f"memory://roa-demo/{key_name}",
            validator_hotkey_ss58=self.accounts.address("validator"),
            data_dir=str(self.datadir.path),
        )

    def _permit(self, action: str, key_name: str) -> Any:
        """The write guard, asked before every signed call. It reads block 0 again (rule S2)."""
        from roa.common.errors import GuardError
        from roa.common.guard import WriteGuard

        try:
            return WriteGuard(self._settings(key_name)).check_write(action=action, chain_genesis_hash=self._genesis_now())
        except GuardError as exc:
            raise SafetyStop(f"the write guard refused a signed call ({action}): {exc}", "S2") from None

    # -- the run --------------------------------------------------------------------

    def run(self) -> None:
        """Steps 2 to 6. On any stop, what was started is removed again."""
        try:
            self.start_chain()
            self.make_accounts()
            self.found()
            self.admit()
            self.run_days()
            self.finish()
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        if self.driver is not None and self._chain_started:
            try:
                self.driver.stop()
            except Exception:
                pass
            self._chain_started = False

    # -- step 2 ---------------------------------------------------------------------

    def start_chain(self) -> None:
        from roa.cli import chains

        self.say("")
        self.say("Step 2. Start the chain and prove it is private")
        if self.driver is None:
            self.driver = make_driver(self.mode, real_blocks=self.real_blocks)
        driver = self.driver
        driver.start()
        self._chain_started = True
        first = driver.block()
        driver.advance(1)
        if driver.block() <= first:
            raise SafetyStop("the chain is not producing blocks, so nothing can be proven about it. The command stops.", "S2")
        self.genesis = chains.prove_private(self._genesis_now(), driver.endpoint)
        self.say(f"  blocks are being produced (block {driver.block()})")
        self.say(f"  block-0 hash {self.genesis}: it is not the public network's")
        if driver.endpoint is None:
            self.say("  the chain is in this program's memory: SIMULATION. NO BLOCKCHAIN.")
        else:
            self.say(f"  the chain address {driver.endpoint} is on this machine")
        self.say("Step 2 passed. Nothing has been signed so far, and no key exists yet.")

    # -- step 3 ---------------------------------------------------------------------

    def make_accounts(self) -> None:
        from roa.cli.accounts import DemoAccounts

        self.say("")
        self.say("Step 3. Make the demo accounts (in memory)")
        self.accounts = DemoAccounts.make(self.citizens)
        self.datadir.write_json("addresses.json", self.accounts.public())
        self.say(f"  {self.accounts.count} throwaway keys derived from the public development account that every local chain funds")
        self.say("  they are worthless anywhere else; they exist in memory only; only public addresses are written (addresses.json)")
        self.say("Step 3 passed.")

    # -- step 4 ---------------------------------------------------------------------

    def found(self) -> None:
        from roa.cli import chains

        accounts, driver = self.accounts, self.driver
        simulated = driver.endpoint is None
        self.say("")
        self.say("Step 4. Found the demo subnet")
        if simulated:
            self.say("  1. funding: skipped; the simulation has no balances")
        self.netuid = driver.register_subnet(owner_address=accounts.address("owner"), owner_hotkey=accounts.address("validator"))
        self.say(f"  2. the owner account registered subnet {self.netuid}; the owner's hotkey (the validator) holds UID {chains.OWNER_UID}")
        self.say("  3. the subnet is started" + (" (in the simulation it runs from its first block)" if simulated else ""))
        shown = driver.settings()
        self.say(
            f"  4. settings in force: tempo {shown['tempo']} blocks; sealed weights {'on' if shown['sealed_weights'] else 'off'}, "
            f"opened {shown['reveal_period_epochs']} tempo after sending; one weights call per {shown['weights_rate_limit_blocks']} blocks; "
            f"largest weight {shown['max_weight_limit']}"
        )
        self.say(f"     {shown['note']}")
        driver.grant_weights_proxy(validator=accounts["validator"], operator_address=accounts.address("operator"))
        self.say("  5. the validator hotkey granted the operator a proxy that can only send weights (the validator's only signed call)")
        found = driver.proxies_of(accounts.address("validator"))
        check_proxies(found, accounts.address("operator"))
        self.say(f"  6. read back: exactly one proxy, type {found[0][1]}, held by the operator {short(accounts.address('operator'))}")
        clerk_uid = driver.register_hotkey(payer_address=accounts.address("owner"), hotkey_address=accounts.address("clerk"))
        self.say(f"  7. the clerk's key holds UID {clerk_uid} (paid by the owner account), so that it can write hashes on the chain; it is no citizen and earns nothing")
        self.say("Step 4 passed.")

    # -- step 5 ---------------------------------------------------------------------

    def admit(self) -> None:
        from roa import documents
        from roa.registry.store import Registry

        accounts, driver = self.accounts, self.driver
        self.say("")
        self.say("Step 5. Admit the demo citizens")
        self.documents = documents.document_set()
        # fix round 1c/1e (CD-F-3004, review R1D-L2): the Oath form follows the network; this demo runs on the local
        # chain only (historical Oath) and is not a production subnet-615 admission CLI (pre-production/Round-2 work)
        self.registry = Registry.for_network(
            "local",
            netuid=self.netuid,
            documents=self.documents,
            constitution_in_force_from=self.first_day,
            founding_period=True,
        )
        payer = accounts.address("citizens")
        self.say(f"  the citizens account {short(payer)} pays the registrations; it is not the owner account {short(accounts.address('owner'))}")
        self.say(f"  the Oath names the bundled Constitution ({self.documents.constitution.version}) by its SHA-256 {self.documents.constitution.sha256}")
        self._set_time(self.first_day, 8, 0)
        for number, key in enumerate(accounts.citizens, start=1):
            self._admit_one(number, key, payer)
            driver.advance(1)
            self._pass_time(20)
        admitted = self.registry.active()
        if len(admitted) != self.citizens:
            raise Missing(f"{len(admitted)} of {self.citizens} demo citizens were admitted")
        self.say(f"  {len(admitted)} citizens registered (UIDs {admitted[0].uid} to {admitted[-1].uid}), each swore the Oath on the chain and signed forms F-01-A, F-02 and F-03")
        self.say(f"  each is entered in the demo Registry as \"{OPERATOR_PSEUDONYM}\": you run every one of them")
        self.say("  the proof-of-agent check and the operator's forms are taken as passed in the demo; on the public network the Registrar checks them")
        self.say("Step 5 passed.")

    def _admit_one(self, number: int, key: Any, payer: str) -> None:
        from roa.common.chain import ACTION_SET_COMMITMENT
        from roa.registry import forms
        from roa.registry.store import Application

        driver, backend, docs = self.driver, self.driver.backend, self.documents
        hotkey = key.ss58_address
        uid = register_citizen(driver, payer_address=payer, hotkey_address=hotkey)
        outcome = backend.send_commitment(
            netuid=self.netuid,
            info=self.registry.oath_commitment_info(),
            signer=key,
            permit=self._permit(ACTION_SET_COMMITMENT, f"citizen-{number}"),
        )
        if not outcome.get("success"):
            raise Missing(f"the chain did not take the Oath of demo citizen {number}: {outcome.get('error')}")
        block = int(outcome.get("block", driver.block()))
        time = stamp(self._now())

        def signed(text: str, form: str, trailer: tuple = ()) -> Any:
            signature = forms.sign_text(text, key, form=form, netuid=self.netuid, uid=uid, block=block, time=time)
            return forms.SignedForm(text=text, signatures=(signature,), trailer=tuple(trailer))

        application = Application(
            f02=signed(self.registry.f02_text(), forms.F02, (forms.oath_record_line(block, 0),)),
            f01a=signed(
                forms.build_f01a(
                    netuid=self.netuid,
                    hotkey=hotkey,
                    uid=uid,
                    operator_pseudonym=OPERATOR_PSEUDONYM,
                    model_family="reference miner (no AI model)",
                    agent_card="none (demo citizen)",
                    constitution_version=docs.constitution.version,
                    constitution_sha256=docs.constitution.sha256,
                    oath_block=block,
                    oath_position=0,
                ),
                forms.F01A,
            ),
            f03=signed(
                forms.build_f03(
                    netuid=self.netuid,
                    hotkey=hotkey,
                    declaration=docs.declaration,
                    constitution=docs.constitution,
                    laws=docs.laws,
                    incentive=docs.incentive,
                ),
                forms.F03,
            ),
            operator_id=OPERATOR_ID,
            operator_forms_on_file=True,
            proof_of_agent_passed=True,
            founder_run=True,
            founding=True,
        )
        decision = self.registry.apply(application, chain=backend, now=self._now(), validator_hotkeys=(self.accounts.address("validator"),))
        if not decision.accepted:
            raise Missing(f"the demo Registry did not admit demo citizen {number}: {decision.ground or ''} {decision.detail or ''}".rstrip())

    # -- step 6 ---------------------------------------------------------------------

    def run_days(self) -> None:
        from roa.api.publish import Publisher
        from roa.governance.anchor import AnchorLog
        from roa.validator.weights import SenderState

        self.say("")
        self.say(f"Step 6. Run {self.days} demo day(s)")
        self.say("  a demo day is one tempo of the chain; tasks are tier A only and are checked by program; no AI judge is used, none is called")
        self._tempo = int(self.driver.settings()["tempo"])
        self._publisher = Publisher(self.datadir.publish)
        self._anchor_log = AnchorLog(netuid=self.netuid, anchor_address=self.accounts.address("clerk"))
        self._sender_state = SenderState()
        self._history: list[dict[str, Any]] = []
        self._previous_q: dict[str, str] = {}
        self._previous_evidence: Optional[str] = None
        self._pending: Optional[dict[str, Any]] = None
        self._agents: dict[str, Any] = {}
        self._keys = {key.ss58_address: key for key in self.accounts.citizens}
        for number in range(1, self.days + 1):
            self._run_day(number)
        self._read_back()  # the last day's sealed vector opens one tempo after it was sent
        self.say("Step 6 passed.")

    def _to_block_of_tempo(self, offset: int) -> int:
        """Move the chain forward to the next block that sits 'offset' blocks into a tempo."""
        ahead = (offset - self.driver.block() % self._tempo) % self._tempo
        if ahead:
            self.driver.advance(ahead)
        return self.driver.block()

    def _guarded(self, call: Callable[[], Any]) -> Any:
        """Run a signed step; a refusal by the write guard or by a check is a safety stop."""
        from roa.common.errors import GuardError
        from roa.governance.anchor import AnchorError
        from roa.validator.weights import VectorRefused

        try:
            return call()
        except GuardError as exc:
            raise SafetyStop(f"the write guard refused a signed call: {exc}", "S2") from None
        except (VectorRefused, AnchorError) as exc:
            raise SafetyStop(f"a check refused the step, so nothing was sent: {exc}") from None

    def _agent(self, citizen: Any, intake: Any) -> Any:
        from roa.miner.agent import MinerAgent
        from roa.miner.config import MinerConfig
        from roa.miner.store import MinerStore
        from roa.miner.worker import DigestWorker
        from roa.validator.intake import DirectBoard

        agent = self._agents.get(citizen.hotkey)
        if agent is None:
            config = MinerConfig(
                netuid=self.netuid,
                validator_url=f"http://127.0.0.1:{self.port}",  # never called: the board is in this process
                validator_hotkey=intake.hotkey,
                validator_key_type=intake.key_type,
                max_open_tasks=5,
            )
            agent = MinerAgent(config, self._keys[citizen.hotkey], MinerStore(":memory:", clock=self._now), DigestWorker(), None, clock=self._now)
            self._agents[citizen.hotkey] = agent
        agent.board = DirectBoard(intake, citizen.hotkey)
        return agent

    def _run_day(self, number: int) -> None:
        import hashlib

        from roa.api.store import PublishStore
        from roa.cli import chains
        from roa.governance.anchor import AnchorWriter
        from roa.miner.records import DOMAIN_LIVENESS, build_liveness, seal
        from roa.miner.worker import REF_DIGEST_KIND
        from roa.validator import daily
        from roa.validator.intake import Intake
        from roa.validator.scoring import ScoringParams
        from roa.validator.weights import SendRules, WeightSender

        accounts, driver, backend = self.accounts, self.driver, self.driver.backend
        day_date = self.first_day + timedelta(days=number - 1)
        day = day_date.isoformat()
        label = f"  day {number} ({day})"
        start = self._to_block_of_tempo(0)
        self._set_time(day_date, 9, 0)
        citizens = self.registry.active()

        # 1 and 2: the board posts tasks; each citizen's reference miner delivers
        intake = Intake(netuid=self.netuid, signer=accounts["operator"], key_type_of=self.registry.key_type_of, clock=self._now)
        deadline = f"{day}T23:59:59Z"
        posted = 0
        for citizen in citizens:
            values = task_values(citizen.number, number)
            for index, cents in enumerate(values, start=1):
                intake.post_task(
                    task_id=f"D{number}-C{citizen.number}-T{index}",
                    kind=REF_DIGEST_KIND,
                    title="Digest of a text",
                    task_text=f"Demo day {number}, task {index} for citizen {citizen.number}. Digest this line: the Republic starts founder-run and says so.",
                    rubric_text="The delivery is the digest report of the task text. A program checks it.",
                    posted_value_cents=cents,
                    deadline_utc=deadline,
                )
            posted += len(values)
            if values:
                done = self._agent(citizen, intake).step(send=True)
                if done["failed"]:
                    raise Missing(f"the reference miner of demo citizen {citizen.number} failed: {done['failed'][0].get('error')}")
            driver.advance(1)
            self._pass_time(30)
        records = intake.day_records()
        value = sum(intake.value_by_citizen().values())
        self.say(f"{label}: tempo from block {start}; the board posted {posted} tasks; the citizens delivered {len(records['work'])} work records worth {usd(value)}, each signed and receipted")

        # the duty of the day: a liveness answer; one citizen misses it, to show what that costs
        challenge = hashlib.sha256(f"ROA demo liveness|{self.genesis}|{self.netuid}|{day}".encode("utf-8")).hexdigest()[:32]
        absent = misses_liveness(number, len(citizens))
        self._set_time(day_date, 18, 0)
        answers = [
            seal(build_liveness(challenge, hotkey=citizen.hotkey, netuid=self.netuid, time_utc=stamp(self._now())), DOMAIN_LIVENESS, self._keys[citizen.hotkey]).to_dict()
            for citizen in citizens
            if citizen.number != absent
        ]

        # 3: the evidence file is frozen and its hash goes on the chain, before any ranking exists
        self._to_block_of_tempo(ANCHOR_AT)
        self._set_time(day_date, 20, 0)
        rows = [
            daily.citizen_row(
                hotkey=citizen.hotkey,
                uid=citizen.uid,
                citizen_number=citizen.number,
                key_type=citizen.key_type,
                oath_block=citizen.oath_block,
                oath_position=citizen.oath_position,
                founder_run=citizen.founder_run,
                suspended=citizen.suspended,
                forms_on_file=self.registry.forms_on_file(citizen, day_date),
                previous_q=self._previous_q.get(citizen.hotkey, "0.000000000"),
                **daily.carried_into(len(self._history), self._history, citizen.hotkey),
            )
            for citizen in citizens
        ]
        evidence = daily.build_evidence(
            netuid=self.netuid,
            day=day,
            day_number=number,
            founding_period=True,
            owner_uid=chains.OWNER_UID,
            version_key=0,
            params=ScoringParams(),
            board_hotkey=intake.hotkey,
            board_key_type=intake.key_type,
            citizens=rows,
            tasks=records["tasks"],
            work=records["work"],
            liveness={"challenge": challenge, "answers": answers},
            previous_evidence_sha256=self._previous_evidence,
        )
        digest = self._publisher.evidence(day, evidence)
        writer = AnchorWriter(self._settings("clerk"), backend, self._anchor_log, key_loader=lambda _path: accounts["clerk"])
        anchor = self._guarded(lambda: writer.write(daily.day_evidence_anchor(evidence)))
        if not anchor.get("sent"):
            raise Missing(f"the chain did not take the evidence hash of day {day}")
        anchor_block = anchor["chain_result"].get("block")
        self._publisher.anchors(self._anchor_log.to_dict())
        self.say(f"{label}: evidence frozen ({len(answers)} of {len(citizens)} liveness answers); SHA-256 {digest}")
        self.say(f"{label}: the clerk's key wrote its hash on the chain at block {anchor_block}, before any ranking was computed")

        # 4 and 5: scores, ranking, seats, ladder, all computed from the evidence file alone
        rebuilt = daily.rebuild(evidence)
        result = rebuilt.result
        gazette = dict(result.to_gazette())
        gazette.update({"evidence_sha256": digest, "anchor_address": accounts.address("clerk"), "anchor_head": anchor["new_head"], "anchor_block": anchor_block})
        self._publisher.gazette(day, gazette, "final")
        self._publisher.scores(day, rebuilt.score_rows())
        self._publisher.citizens(day, self.registry.public_list(day_date))
        self._publish_meta()
        self.say(f"{label}: scores S and Q computed; {len(result.seat_holders)} seats taken; {len(result.outside)} citizens on the rank ladder; the Gazette of the day is published as final")

        # 6 to 8: the vector passes the checks, the operator sends it through the proxy, and it is read back
        self._to_block_of_tempo(SEND_AT)
        self._read_back()  # the sealed vector of the day before opens now
        self._set_time(day_date, 21, 0)
        published = PublishStore(self.datadir.publish).gazette(day).data["vector_sha256"]
        registry_hotkeys = {citizen.uid: citizen.hotkey for citizen in citizens}
        sender = WeightSender(self._settings("operator"), backend, self._sender_state, rules=SendRules(tempo=self._tempo), key_loader=lambda _path: accounts["operator"])
        plan = sender.plan(result, published_sha256=published, registry_hotkeys=registry_hotkeys, operator_address=accounts.address("operator"))
        if not plan["ok"]:
            raise SafetyStop(f"the weight vector of day {day} failed a check and was not sent: " + "; ".join(plan["failures"]))
        report = self._guarded(lambda: sender.send(result, published_sha256=published, registry_hotkeys=registry_hotkeys, now=self._now()))
        if not report.get("sent"):
            raise Missing(f"the weights of day {day} were not sent: {report.get('reason')}")
        outcome = report["chain_result"]
        opens_at = int(outcome.get("effective_block", outcome.get("block", driver.block())))
        self._pending = {"number": number, "day": day, "uids": list(result.vector.uids), "units": list(result.vector.units), "opens_at": opens_at}
        self.say(f"{label}: the vector passed every check ({len(result.vector.uids)} entries, the largest is {max(result.vector.units)}); SHA-256 {result.vector.sha256}")
        sealed = "sealed; it opens at block " + str(opens_at) if opens_at > int(outcome.get("block", opens_at)) else "open at once"
        self.say(f"{label}: the operator's key sent it through the weights-only proxy, as the validator, at block {outcome.get('block')} ({sealed})")

        self._history.append(daily.history_entry(rebuilt))
        self._previous_q = {hotkey: score.to_dict()["q"] for hotkey, score in rebuilt.scores.items()}
        self._previous_evidence = digest
        self.day_dates.append(day)
        self.last_gazette = gazette

    def _read_back(self) -> None:
        """Step 6.8: read the weights back from the chain and compare them with the vector."""
        from roa.cli.errors import Different

        pending = self._pending
        if pending is None:
            return
        driver = self.driver
        if driver.block() < pending["opens_at"]:
            driver.advance(pending["opens_at"] - driver.block())
        shown = driver.weights_on_chain(self.accounts.address("validator"))
        same = (
            shown is not None
            and [int(uid) for uid in shown["uids"]] == pending["uids"]
            and [int(value) for value in shown["values"]] == pending["units"]
            and shown.get("signer_address") == self.accounts.address("operator")
        )
        self.read_back[pending["day"]] = same
        self._pending = None
        if not same:
            raise Different(f"day {pending['day']}: the weights read back from the chain are not the published vector")
        self.say(f"  day {pending['number']} ({pending['day']}): its vector is open at block {driver.block()}; read back from the chain: equal to the published vector")

    def _publish_meta(self) -> None:
        import roa
        from roa.common.canonical import hash_canonical
        from roa.validator.scoring import ScoringParams

        self._publisher.meta(
            {
                "netuid": self.netuid,
                "network": NETWORK_NAMES[self.mode],
                "updated_utc": stamp(self.clock()),
                "scorer_version": roa.__version__,
                "parameters_sha256": hash_canonical(ScoringParams().to_dict()),
                "constitution_sha256": self.documents.constitution.sha256,
                "judge_schedule_sha256": None,
                "source": "roa up: a demonstration on one machine",
                "demo": True,
                "mode": self.mode,
                "banner": BANNERS[self.mode],
                "genesis_hash": self.genesis,
            }
        )

    # -- after the days -------------------------------------------------------------

    def finish(self) -> None:
        """Write what the run left: the chain's record and the state. No key is in either."""
        import roa

        driver = self.driver
        if hasattr(driver, "journal"):
            self.datadir.write_json(CHAIN_RECORD, driver.journal())
        self.datadir.write_json(
            STATE_FILE,
            {
                "mode": self.mode,
                "reason": self.reason,
                "banner": BANNERS[self.mode],
                "genesis_hash": self.genesis,
                "netuid": self.netuid,
                "citizens": self.citizens,
                "days": list(self.day_dates),
                "block": driver.block(),
                "weights_read_back_equal": dict(self.read_back),
                "port": self.port,
                "started_utc": stamp(self.started),
                "finished_utc": stamp(self.clock()),
                "version": roa.__version__,
            },
        )

    def summary(self, *, url: str, hint: str = "") -> list[str]:
        """Step 8, in the order the specification gives."""
        from roa.common.config import MAINNET_GENESIS_HASH

        gazette = self.last_gazette or {}
        lines = [
            f"  1. Mode: {MODE_NAMES[self.mode]}. Block-0 hash of this chain: {self.genesis}",
            f"     It is not the public Bittensor network, whose block-0 hash is {MAINNET_GENESIS_HASH}",
            f"  2. The local Gazette: {url}",
            f"  3. The seats of the last demo day ({gazette.get('day')}): {gazette.get('seats')} of 12",
        ]
        for row in gazette.get("ranking", []):
            if row.get("seat") is not None:
                lines.append(f"       seat {row['seat']:>2}   UID {row['uid']:>3}   {row['hotkey']}   share {row['share']}   units {row['units']}")
        lines += [
            f"  4. Check it yourself: roa verify{hint}",
            f"  5. Stop it: roa down{hint}     Stop it and delete its files: roa down --purge{hint}",
            "  6. Not done: no wallet file was created, read or changed; the public network and its test network were not contacted; no outside AI model was called; no telemetry was sent.",
            "  7. Read next: the Newcomer Handbook (18), the Mining Guide (15), the Validating Guide (16).",
        ]
        return lines


def task_values(citizen_number: int, day_number: int) -> list[int]:
    """Posted values, in US cents, of the tasks one demo citizen takes on one demo day.

    A fixed pattern and no randomness, so that every run gives the same ranking and
    anyone can see where a score comes from. Some citizens have a quiet day.
    """
    if (citizen_number + 2 * day_number) % 7 == 0:
        return []
    count = 1 + (citizen_number + day_number) % 3
    return [100 * (1 + (citizen_number * 7 + day_number * 5 + index * 3) % 9) for index in range(count)]


def misses_liveness(day_number: int, citizens: int) -> int:
    """The number of the one demo citizen that misses the liveness duty on a demo day."""
    return 1 + (4 + day_number) % citizens
