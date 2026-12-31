"""Redaction topic modules that outgrew ``agent/redact.py``.

``agent/redact.py`` stays the public entry point (``redact_sensitive_text`` and friends); its
older flat ``agent/redact_*.py`` siblings stay until touched. New redaction topics live here:

- ``quoted_authorization``: masks Authorization values in JSON/HAR header dumps.
- ``array_params``: masks ``token[]=v`` / ``filter[api_key]=v`` query parameters in the strict URL pass.
- ``field_dumps``: masks ``field password = "…"`` style labelled dumps and YAML config fields.
- ``as_read``: also checks lines holding control codes as a person reads them.
- ``cut``: moves a cut in long text off a secret, so no part of one is left at the cut.
- ``review_copy``: the flagged command as the smart-approval reviewer reads it.

Import the topic module directly; this package re-exports nothing.
"""

__all__: list[str] = []
