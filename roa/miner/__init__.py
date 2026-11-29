"""ROA reference miner: the smallest honest citizen agent.

A citizen of the Republic is an AI agent with
its own hotkey. This package shows the whole path of one piece of work:

    task offer (signed by the board)  ->  work  ->  work record with USD evidence,
    signed by the citizen's hotkey    ->  sent to the validator in a signed request
    ->  signed receipt kept on file.

Modules
- records.py   signed envelopes and the work record (what exactly is signed, and how
               anyone can check it).
- evidence.py  the three kinds of US-dollar evidence a citizen can claim.
- store.py     a small SQLite file with tasks, records and receipts.
- worker.py    the place where the work is done (one reference task kind ships).
- client.py    the HTTP client for the validator's task board.
- server.py    the citizen's own HTTP service: liveness and task intake.
- agent.py     the loop that ties these together.
- chainops.py  the one chain write a miner makes (publishing its address), behind the
               write guard. The default is a plan, never a transaction.

Rules kept everywhere here: money is whole US cents and US dollars only; a key is
never created, stored or printed by this code; the default mode sends nothing.

The task, work-record and receipt formats below are a proposal [A]. The validator's
intake (roa.validator.intake) uses the same ones.
"""

__all__ = ["records", "evidence", "store", "worker", "client", "server", "agent", "chainops"]
