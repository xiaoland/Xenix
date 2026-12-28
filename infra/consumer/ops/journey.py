"""Test inbox adapter for the desktop journey. No user inbox, session or SMS code access."""
import sys
import re

from target import target


def code(challenge, address):
    domain = target["delivery"]["MAILBOX_DOMAIN"]
    if not target["rehearsal"] or not re.fullmatch(r"qa\+[0-9a-f]{20}@" + re.escape(domain), address):
        raise SystemExit("Expected the isolated journey inbox")
    from test_mail import read_mail

    message = read_mail()
    if message["subject"] != address or message["challengeId"] != challenge:
        raise SystemExit("The fixture inbox did not match this challenge")
    return message["code"]


if __name__ == "__main__":
    if sys.argv[1] != "code" or sys.stdout.isatty():
        raise SystemExit("Launch from the opt-in desktop journey")
    sys.stdout.write(code(*sys.argv[2:]))
