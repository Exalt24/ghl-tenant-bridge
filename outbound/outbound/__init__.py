"""Cold email operations toolkit: list hygiene, vendor verification clients, an Instantly client, DNS and warmup checks,
a weekly report and reply triage into HighLevel.

Every vendor call here was written from the vendor's own API pages (saved under `contracts/`) and is tested against a
stand-in server written from those pages. Nothing in this package has run against a live Instantly, MillionVerifier,
NeverBounce, ZeroBounce or HighLevel account.
"""

__version__ = "0.1.0"
