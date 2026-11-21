"""Tests for dosh.  ``python3 -m unittest discover -s tests`` from the repo root.

These run with no session bus, no display and no compositor; the one test that
needs a bus (tests/test_daemon.py) starts its own with ``dbus-run-session`` and
skips itself if that is not available.
"""
