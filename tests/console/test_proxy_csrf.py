"""The console behind a proxy that terminates TLS (#100).

The browser signs in over HTTPS while gunicorn receives HTTP. Without help Django sees an http
request, CsrfViewMiddleware compares the browser's https Origin with http://<host>, and a valid
login answers 403. OCTOREVIEW_TRUST_FORWARDED_PROTO and DJANGO_CSRF_TRUSTED_ORIGINS are the two
ways out (config/settings.py). Settings are read once at import, so the env-to-setting mapping
boots a fresh process; the login tests then apply the resulting values with `settings`.
"""

from __future__ import annotations

import pytest

from tests.console.conftest import boot_settings, console_login, read_settings

# What OCTOREVIEW_TRUST_FORWARDED_PROTO=true sets; test_the_flag_trusts_the_forwarded_scheme
# holds settings.py to it.
FORWARDED = ("HTTP_X_FORWARDED_PROTO", "https")
HTTPS_ORIGIN = "https://testserver"
NAMES = ("SECURE_PROXY_SSL_HEADER", "CSRF_TRUSTED_ORIGINS")


def read(**env: str) -> list:
    values = read_settings(*NAMES, **env)
    return [values[name] for name in NAMES]


def test_both_are_off_by_default():
    assert read() == [None, []]


def test_the_flag_trusts_the_forwarded_scheme():
    header, _ = read(OCTOREVIEW_TRUST_FORWARDED_PROTO="true")
    assert tuple(header) == FORWARDED


def test_trusted_origins_are_a_comma_separated_list():
    _, origins = read(
        DJANGO_CSRF_TRUSTED_ORIGINS=" https://admin.example.com , https://*.ops.example.com:8443,"
    )
    assert origins == ["https://admin.example.com", "https://*.ops.example.com:8443"]


@pytest.mark.parametrize(
    "origin",
    [
        "admin.example.com",  # no scheme
        "https://admin.example.com/",  # a trailing slash never matches the Origin header
        "https://admin.example.com/admin",
        "ftp://admin.example.com",
        "https://",
    ],
)
def test_an_origin_that_could_never_match_fails_boot(origin):
    result = boot_settings(*NAMES, DJANGO_CSRF_TRUSTED_ORIGINS=f"https://ok.example.com,{origin}")
    assert result.returncode != 0
    assert "DJANGO_CSRF_TRUSTED_ORIGINS takes comma-separated origins" in result.stderr
    assert repr(origin) in result.stderr


def assert_signed_in(response):
    assert response.status_code == 302, response.content[:300]
    assert response["Location"] == "/admin/"


def assert_csrf_refused(response):
    assert response.status_code == 403
    assert b"CSRF verification failed" in response.content


def test_a_plain_http_origin_passes_the_check(console, superuser):
    # The CSRF check only. The test client sends Secure cookies over HTTP too; a browser would
    # drop them with DEBUG off unless the console is on localhost (test_cookie_security.py).
    assert_signed_in(console_login(HTTP_ORIGIN="http://testserver"))


def test_an_https_login_through_the_proxy_is_refused_by_default(console, superuser):
    # The reported failure: "Origin checking failed - https://<host> does not match any
    # trusted origins."
    assert_csrf_refused(console_login(HTTP_ORIGIN=HTTPS_ORIGIN, HTTP_X_FORWARDED_PROTO="https"))


def test_trusting_the_forwarded_scheme_admits_it(console, superuser, settings):
    settings.SECURE_PROXY_SSL_HEADER = FORWARDED
    assert_signed_in(console_login(HTTP_ORIGIN=HTTPS_ORIGIN, HTTP_X_FORWARDED_PROTO="https"))


def test_the_flag_needs_the_proxy_to_send_the_header(console, superuser, settings):
    settings.SECURE_PROXY_SSL_HEADER = FORWARDED
    assert_csrf_refused(console_login(HTTP_ORIGIN=HTTPS_ORIGIN))


def test_a_trusted_origin_admits_it_without_the_header(console, superuser, settings):
    settings.CSRF_TRUSTED_ORIGINS = [HTTPS_ORIGIN]
    assert_signed_in(console_login(HTTP_ORIGIN=HTTPS_ORIGIN))
