"""Fixtures for the operator console (ported from octonomy's tests/admin/conftest.py)."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from django.test import Client, override_settings
from django.utils import timezone

from octoreview.entities.models import Entity
from octoreview.media.models import MediaStatus, ModerationStatus, ReviewMedia, StorageLocation
from octoreview.reviews.models import Review, ReviewStatus
from tests.conftest import reload_urlconf

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# The variables behind the console's settings at import time. boot_settings drops them from the
# ambient environment, so only a test's own values reach the fresh process.
CONSOLE_ENV = (
    "DJANGO_DEBUG",
    "OCTOREVIEW_TRUST_FORWARDED_PROTO",
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    "DJANGO_SESSION_COOKIE_SECURE",
    "DJANGO_CSRF_COOKIE_SECURE",
)


def boot_settings(*names: str, **env: str) -> subprocess.CompletedProcess:
    """Import the test settings in a fresh process and print the named settings as JSON.

    Settings are read once, at import, so `override_settings` cannot test how the environment
    maps onto them. A setting the module leaves unset prints as null; tuples print as lists.
    """

    base = {key: value for key, value in os.environ.items() if key not in CONSOLE_ENV}
    script = (
        "import json, config.settings_pytest as s; "
        f"print(json.dumps({{name: getattr(s, name, None) for name in {list(names)!r}}}))"
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=BASE_DIR,
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def read_settings(*names: str, **env: str) -> dict:
    result = boot_settings(*names, **env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@contextlib.contextmanager
def admin_enabled(enabled: bool):
    """`config/urls.py` mounts /admin/ at import time, so toggling the flag reloads it."""

    try:
        with override_settings(ADMIN_ENABLED=enabled):
            reload_urlconf()
            yield
    finally:
        reload_urlconf()


@pytest.fixture
def console():
    with admin_enabled(True):
        yield


@pytest.fixture
def superuser(django_user_model):
    return django_user_model.objects.create_superuser(
        username="root", email="root@example.com", password="pw-root-123456"
    )


@pytest.fixture
def staff_user(django_user_model):
    """Passes Django's default admin gate, but not the console's superuser-only one."""

    return django_user_model.objects.create_user(
        username="staffer", email="staff@example.com", password="pw-staff-123456", is_staff=True
    )


def console_login(**headers: str):
    """A real login as `superuser`: the login page's CSRF cookie, then the POST, checks enforced."""

    client = Client(enforce_csrf_checks=True)
    client.get("/admin/login/")
    form = {
        "username": "root",
        "password": "pw-root-123456",
        "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        "next": "/admin/",
    }
    # The browser always sends Host and the proxy passes it on. Without it Django builds the host
    # from SERVER_NAME and SERVER_PORT, and a secure request on port 80 becomes testserver:80.
    return client.post("/admin/login/", form, HTTP_HOST="testserver", **headers)


@pytest.fixture
def root_client(client, superuser):
    client.force_login(superuser)
    return client


def make_review(*, created_at=None, external_id="sku-1", author_id="u1", **fields):
    """A review row written directly, for list and queue pages (no lifecycle side effects)."""

    entity, _ = Entity.objects.get_or_create(
        tenant_id=fields.get("tenant_id", "tenant-a"),
        application_id=fields.get("application_id", "app-1"),
        entity_type="product",
        external_id=external_id,
    )
    values = {
        "tenant_id": "tenant-a",
        "application_id": "app-1",
        "rating": 4,
        "title": "Lovely",
        "status": ReviewStatus.PENDING,
        **fields,
    }
    review = Review.objects.create(entity=entity, author_id=author_id, **values)
    if created_at is not None:
        Review.objects.filter(pk=review.pk).update(created_at=created_at)
        review.refresh_from_db()
    return review


def make_media(review, *, created_at=None, **fields):
    """A ready media row written directly, waiting for approval unless `fields` say otherwise."""

    location, _ = StorageLocation.objects.get_or_create(id="test-location", backend="local")
    values = {
        "kind": "image",
        "status": MediaStatus.READY,
        "moderation_status": ModerationStatus.PENDING,
        "content_type": "image/png",
        "size_bytes": 64,
        **fields,
    }
    media = ReviewMedia.objects.create(
        tenant_id=review.tenant_id,
        application_id=review.application_id,
        review=review,
        storage_location=location,
        staging_key=f"staging/{uuid.uuid4()}",
        upload_expires_at=timezone.now(),
        **values,
    )
    if created_at is not None:
        ReviewMedia.objects.filter(pk=media.pk).update(created_at=created_at)
        media.refresh_from_db()
    return media
