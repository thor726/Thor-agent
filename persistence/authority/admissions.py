"""Admission identity, shared by the authority and worker contracts.

Thor adaptation (sync 3a-4): only the identity type lands here now, because
the worker execution contract names it; the admissions repository itself is
the authority slice of 3a-4 and expands this module then.
"""

from __future__ import annotations

from typing import NewType

__all__ = ["AdmissionId"]

#: Caller-minted identity of one admission (``session_admissions.admission_id``).
AdmissionId = NewType("AdmissionId", str)
