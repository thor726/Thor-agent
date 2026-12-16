"""Canonical payload identity after authorization and immutable media capture.

The digest is defined storage-side (``thor_state_keys``) so the canonical store never imports
``gateway/``; this module keeps the gateway-facing name.
"""
from persistence.sqlite.state.keys import admission_fingerprint

__all__ = ['admission_fingerprint']
