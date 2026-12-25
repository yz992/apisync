"""Python matching for Stripe record S2."""

from apisync.matcher.repo import scan_repo
from apisync.matcher.stripe_s2 import Match, match_python

__all__ = ["Match", "match_python", "scan_repo"]
