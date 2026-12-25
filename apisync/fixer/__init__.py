"""Deterministic, read-only fixes for supported API changes."""

from apisync.fixer.multi import fix_records_repo
from apisync.fixer.stripe_s2 import Change, FileFix, fix_repo

__all__ = ["Change", "FileFix", "fix_records_repo", "fix_repo"]
