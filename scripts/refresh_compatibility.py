"""An explicit forward transition for an unchanged on-disk search format.

The digest includes SQLite, scope, chunker, embedding and builder code. Keep
this receipt outside the hashed builder so the accepted versions can be pinned.
A different source edit or SQLite version must take the ordinary full path.
"""

# These three reviewed builds use the same schema, tokenizer, source
# fingerprints and row mapping. Inventory, embedding, lineage and
# validation checks still apply before reuse.
_FROM = "2e1eca51368bc9981853956fea33e616a93217af1417e2943702a528bc55d00c"
_PREFIX = "0a8e8bc34a96581cd38a0e4c68c7a35d8ccf62e4fabe93c8abb863d4fd016285"
_BULK_FTS = "de2a07998921acb6e3ae0f9a4672170f1fc6665ce2b359a3861d79c282e16490"
_TO = "b3a0da3198f5319007c70cdb23de285e15fd483de88aef03f9418d71f67a044d"


def compatible_contract(prior: str, current: str) -> bool:
    return prior == current or (prior in (_FROM, _PREFIX, _BULK_FTS) and current == _TO)
