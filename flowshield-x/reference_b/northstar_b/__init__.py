"""Northstar reference B: an independent pure-Python implementation of the FlowShield X-MFE contract.

Written from the specification only. The analytical tables are built with direct dictionary and set
accumulation over the effective state, the publication rules are applied to those tables as plain data,
and all internal state is an event journal in JSON files. Nothing here imports reference A, the oracle,
the verifier or a SQL engine.
"""

__version__ = "0.1.0"
