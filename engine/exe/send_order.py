"""The single place an order leaves the system (Execution Desk §6.2B.7).

Implemented in Phase 8. It refuses to run when FYERS_APP_PROFILE is DEV (TELEGRAM_SPEC §0.1)
and when LIVE_TRADING_ENABLED is false. Together with engine/plumbing, this is the only module
allowed to import the broker SDK (enforced by tools/spec_lint.py).
"""
