"""ROA public transparency API: read-only views of what the Republic has published.

Everyone may read: citizens, scores, weights,
ballots (after the count), the US-dollar ledger and the Treasury's daily statement.
Nobody may write through it.

How it stays safe

- It serves files from one folder (the "publish folder") that the validator, the
  Clerk and the Treasury write. It has no key, no database and no connection to the
  chain, so a fault here cannot sign, send or change anything.
- Only GET and HEAD are answered. Every other method gets 405.
- Fields are served from allow-lists. A field that is not on the list is dropped,
  so a private field that reaches the publish folder by mistake (for example the
  operator's identity) is still not served.
- The choices on ballots are hidden until the vote is marked as counted.
- Every answer names the SHA-256 of the file it came from, so a reader can compare
  it with the hash anchored on the chain.

Modules: store.py (safe file reads), views.py (allow-lists and checks), publish.py
(the writer used by the publishing side and by tests), routes.py (what each route
answers, without a web framework), site.py (the six display views the website reads),
public.py (the HTTP service).

The layout of the publish folder is in store.py. Every record in it follows what the
code writes (the registry, the validator, the tally, the Treasury); tests keep each
allow-list equal to the code's own fields. web/API-CONTRACT.md is the contract with
the website.
"""

__all__ = ["store", "views", "publish", "routes", "site", "public"]
