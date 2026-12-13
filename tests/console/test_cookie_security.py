"""The console's cookies are Secure unless DEBUG is on (#102).

A browser that reaches /admin/ over plain HTTP must never send a superuser's session in clear
text. DJANGO_SESSION_COOKIE_SECURE and DJANGO_CSRF_COOKIE_SECURE default to `not DEBUG`, and an
explicit value wins either way (config/settings.py). The mapping boots a fresh process; the
cookie tests run against the test settings, where DEBUG is off and neither variable is set.
"""

from __future__ import annotations

import pytest
from django.core.checks import run_checks

from tests.console.conftest import console_login, read_settings

NAMES = ("SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE")


def secure(**env: str) -> dict:
    return read_settings(*NAMES, **env)


def test_both_are_secure_with_debug_off():
    assert secure(DJANGO_DEBUG="false") == dict.fromkeys(NAMES, True)


def test_both_stay_off_with_debug_on():
    # make run and the development compose stack serve the console over http://localhost.
    assert secure(DJANGO_DEBUG="true") == dict.fromkeys(NAMES, False)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(("debug", "value"), [("false", False), ("true", True)])
def test_an_explicit_value_wins_over_debug(name, debug, value):
    # false with DEBUG off is the opt-out for a console served over plain HTTP.
    assert secure(DJANGO_DEBUG=debug, **{f"DJANGO_{name}": str(value).lower()})[name] is value


def test_an_empty_value_keeps_the_default():
    assert secure(DJANGO_DEBUG="false", DJANGO_SESSION_COOKIE_SECURE="") == dict.fromkeys(
        NAMES, True
    )


def test_the_login_page_sets_a_secure_csrf_cookie(console, client):
    response = client.get("/admin/login/")
    assert response.cookies["csrftoken"]["secure"] is True


def test_signing_in_sets_a_secure_session_cookie(console, superuser):
    response = console_login(HTTP_ORIGIN="http://testserver")
    assert response.status_code == 302
    assert response.cookies["sessionid"]["secure"] is True


def test_the_deploy_check_no_longer_flags_the_cookies():
    found = {message.id for message in run_checks(include_deployment_checks=True)}
    assert not found & {"security.W012", "security.W016"}
