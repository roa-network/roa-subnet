"""ROA-Economy (v3): the job marketplace and everything that turns it into weights.

Why this package exists. Under Null consensus the chain lets exactly ONE validator set
the weights: the registered UID with the highest stake weight. The chain therefore does
not police that validator, does not tax a miner and does not hold a treasury for the
subnet. Those rules live here, off the chain, and every result is published with the
evidence that produced it, so that anyone can compute it again.

Modules
    params        every launch number, in one published file
    signed        signed records (one envelope, one domain word per purpose)
    assets        TAO, subnet alphas and other holdings in whole base units
    oracle        prices in US dollars (the ledger shows US dollars only)
    escrow        the escrow ledger: multi-asset holdings, hash-chained journal
    members       the member list and who is related to whom
    market        the job marketplace: demand posting, award, delivery, settlement
    selfdeal      related parties, funding trail, rings, one counterparty
    contribution  proof of contribution (demand) and proof of work (supply); the miner row
    tax           the compulsory tax and the Treasury's books
    policing      the penalty ladder for members; the owner's checks of the operator
    split         the emission split vector and the root baseline gate
    nullweights   the weight row for one validator and up to 2,500 UIDs
    record        the monthly signed record
    networks      local chain, testnet and mainnet configurations
    pipeline      one epoch from records to row, and its rebuild by anyone
    demo          one month in memory, with throwaway keys
    __main__      the command line: python -m roa.economy

docs/INCENTIVE-V3.md describes the mechanism rule by rule, with what is not solved.
"""
