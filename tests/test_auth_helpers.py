"""Offline checks of the auth helpers (no browser, no network).

    .venv/bin/python tests/test_auth_helpers.py
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from workday.auth import VERIFY_ALERT_RE, generate_password  # noqa: E402


def test_generated_passwords_meet_strict_policies():
    for _ in range(2000):
        p = generate_password()
        assert len(p) >= 14, "Red Hat's tenant demands 14+"
        assert re.search(r"[a-z]", p) and re.search(r"[A-Z]", p) and re.search(r"\d", p) and re.search(r"[^A-Za-z0-9]", p)
        assert not re.search(r"(.)\1\1", p), "no three identical characters in a row"
    assert len({generate_password() for _ in range(50)}) == 50


def test_verify_notice_is_not_mistaken_for_an_error():
    assert VERIFY_ALERT_RE.search("An email has been sent to you. Please verify your account.")
    assert VERIFY_ALERT_RE.search("Verify your account before you sign in or request a verification email.")
    for real_error in ("You need to reset your password due to an administrator request.", "The field Email is required",
                       "Incorrect email or password", "Password must include: - A minimum of 14 characters"):
        assert not VERIFY_ALERT_RE.search(real_error), real_error


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    print(f"{len(tests)} auth helper tests passed")
