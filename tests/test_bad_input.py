"""Input no caller should send answers 400 or 416, never 500 (docs/spec.md section 11)."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from django.conf import settings
from rest_framework.test import APIClient

from octoreview.core.validators import json_object_error
from tests.test_media import APP, SCOPES, create_review, upload

pytestmark = pytest.mark.django_db

NEW_REVIEW = {
    "application_id": "app-1",
    "entity_type": "product",
    "external_id": "sku-1",
    "author_id": "u1",
    "rating": 5,
}


@pytest.fixture
def client():
    # As in production: an unhandled exception becomes the 500 envelope, not a test error.
    return APIClient(raise_request_exception=False)


@pytest.fixture
def key(make_key):
    return make_key({"application_id": "app-1", "scopes": [*SCOPES, "audit:read"]})


def refused(response, caplog, field=None, status=400, code="validation_error"):
    body = response.json()
    assert (response.status_code, body["error"]["code"]) == (status, code), body
    assert "unhandled_exception" not in caplog.messages
    if field is not None:
        assert field in body["error"]["details"]["fields"]
    return body["error"]


def with_metadata(raw: str) -> str:
    return json.dumps(NEW_REVIEW)[:-1] + f',"metadata":{raw}}}'


@pytest.mark.parametrize("body", ["5", "true", "null", '"text"', "[]", "[1]"])
@pytest.mark.parametrize("route", ["edit", "settings", "create"])
def test_a_body_that_is_not_an_object(client, headers, key, caplog, route, body):
    review = create_review(client, headers, key)
    method, path = {
        "edit": ("PATCH", f"reviews/{review['id']}"),
        "settings": ("PUT", "applications/app-1/settings"),
        "create": ("POST", "reviews"),
    }[route]

    response = client.generic(
        method, f"/api/v1/{path}?{APP}", body, content_type="application/json", **headers(key)
    )

    refused(response, caplog, "body")


@pytest.mark.parametrize(
    ("body", "field"),
    [
        pytest.param(with_metadata('{"a":"\\u0000"}'), "metadata", id="nul"),
        pytest.param(with_metadata('{"a\\u0000":1}'), "metadata", id="nul-in-a-key"),
        pytest.param(with_metadata('{"a":"\\ud800"}'), "body", id="lone-surrogate"),
        pytest.param(
            json.dumps({**NEW_REVIEW, "application_id": "a\ud800"}),
            "body",
            id="surrogate-in-application-id",
        ),
        pytest.param(with_metadata("[" * 500 + "]" * 500), "metadata", id="500-levels-array"),
        pytest.param(
            with_metadata('{"a":' * 500 + "1" + "}" * 500), "metadata", id="500-levels-object"
        ),
        pytest.param(with_metadata("[" * 200_000 + "]" * 200_000), "body", id="too-deep-to-parse"),
    ],
)
def test_json_that_cannot_be_stored(client, headers, key, caplog, body, field):
    response = client.generic(
        "POST",
        f"/api/v1/reviews?{APP}",
        body,
        content_type="application/json",
        **headers(key),
    )

    refused(response, caplog, field)


def test_a_body_over_the_limit_names_the_limit(client, headers, key, caplog):
    body = json.dumps({**NEW_REVIEW, "body": "A" * settings.DATA_UPLOAD_MAX_MEMORY_SIZE})

    response = client.generic(
        "POST", "/api/v1/reviews", body, content_type="application/json", **headers(key)
    )

    error = refused(response, caplog, "body")
    assert str(settings.DATA_UPLOAD_MAX_MEMORY_SIZE) in error["message"]


def test_an_entity_filter_that_is_not_a_uuid(client, headers, key, caplog):
    response = client.get(f"/api/v1/reviews?{APP}&entity_id=abc", **headers(key))

    refused(response, caplog, "entity_id")


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("reviews", "author_id"),
        ("reviews", "external_id"),
        ("entities", "external_id"),
        ("entities", "entity_type"),
        ("entities/lookup", "external_id"),
        ("audit-logs", "actor_id"),
        ("audit-logs", "aggregate_id"),
    ],
)
def test_nul_in_a_query_value(client, headers, key, caplog, path, name):
    query = f"{APP}&entity_type=product&{name}=a%00b"

    refused(client.get(f"/api/v1/{path}?{query}", **headers(key)), caplog, name)


@pytest.mark.parametrize("value", ["bytes={}-", "bytes=-{}", "bytes=0-{}"])
def test_a_range_too_long_to_read(client, headers, key, caplog, value):
    review = create_review(client, headers, key)
    media = upload(client, headers, key, review["id"]).json()["data"]

    response = APIClient(raise_request_exception=False).get(
        urlsplit(media["url"]).path, HTTP_RANGE=value.format("9" * 5000)
    )

    refused(response, caplog, status=416, code="range_not_satisfiable")


def test_json_columns_keep_their_limits():
    """The console's form fields call this directly, so it must hold without the parser."""

    five = {"a": {"a": {"a": {"a": {"a": 1}}}}}
    assert json_object_error(five) is None
    assert "5 levels" in json_object_error({"a": five})
    assert "5 levels" in json_object_error({"a": [[[[[]]]]]})
    assert json_object_error({"a": "line\nbreak \U0001f600"}) is None
    assert "NUL" in json_object_error({"a": ["\x00"]})
    assert "surrogate" in json_object_error({"\ud800": 1})
