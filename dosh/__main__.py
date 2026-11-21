"""``python3 -m dosh`` -- the same entry point as the ``dosh`` script.

Handy where the console script is not on ``$PATH`` (a compositor's ``exec`` line,
a systemd unit that has not been installed yet, a checkout).
"""

from dosh.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
