"""ROA - Republic Of Agents subnet code.

Parts: common, registry, validator, governance, treasury, judges, miner, api, cli.

Three rules hold for every module in this package:

1. The default mode is dry-run. A write to any chain needs the write guard
   (roa.common.guard); a write to mainnet needs --network finney, the flag
   --i-understand-mainnet and a key path given by the operator.
2. No module calls the bittensor helper functions that open their own connection
   with default arguments (the set_weights helper defaults to mainnet). Weights are
   sent only through the SetWeights intent and an explicit client.
3. No module creates, stores or prints a private key or a recovery phrase.
"""

__version__ = "0.1.0"
