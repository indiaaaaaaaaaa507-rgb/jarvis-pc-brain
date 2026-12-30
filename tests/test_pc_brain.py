"""Isolated test entrypoint replacing legacy real-desktop smoke test."""

from __future__ import annotations

# All tests now run strictly isolated in tests/test_phase1_security.py and tests/test_phases_2_to_7.py.
# Legacy live-desktop tests are intentionally removed so pytest never touches real apps, clipboard, or cursor.
