"""Who may see an unpublished review (docs/spec.md sections 2 and 5.2).

`reviews:moderate` is judged per review, by that review's own application and namespace: a
grant for one store never opens the global rows a read adds with `include_global=true`.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from rest_framework.test import APIClient

from octoreview.service_auth.models import ServiceClientGrant
from tests.test_media import APP, SCOPES, create_review, upload

pytestmark = pytest.mark.django_db

URL = "/api/v1/reviews"
STORE = {"x_namespace_type": "store", "x_namespace_id": "s1"}
IN_STORE = {"namespace_type": "store", "namespace_id": "s1"}
WITH_GLOBAL = f"?{APP}&include_global=true"
AUTHOR = "&author_id=u1&include_unpublished=true"


@pytest.fixture
def admin(make_key):
    return make_key({"namespace_wildcard": True, "scopes": SCOPES}, name="admin")


@pytest.fixture
def store_moderator(make_key):
    """Moderates one store, and only reads the global rows."""

    return make_key(
        {"application_id": "app-1", **IN_STORE, "scopes": ["reviews:read", "reviews:moderate"]},
        {"application_id": "app-1", "scopes": ["reviews:read"]},
        name="store-moderator",
    )


@pytest.fixture
def reader(make_key):
    return make_key({"application_id": "app-1", "scopes": ["reviews:read"]}, name="reader")


def in_store(api_client, headers, token, **body):
    payload = {
        "application_id": "app-1",
        "entity_type": "product",
        "external_id": "sku-store",
        "author_id": "store-author",
        "rating": 4,
        **body,
    }
    response = api_client.post(URL, payload, format="json", **headers(token, **STORE))
    assert response.status_code == 201, response.json()
    return response.json()["data"]


def act(api_client, headers, token, review_id, action, **extra):
    response = api_client.post(
        f"{URL}/{review_id}/{action}?{APP}", {}, format="json", **headers(token, **extra)
    )
    assert response.status_code == 200, response.json()


@pytest.fixture
def hidden(api_client, headers, admin):
    """One hidden review with a photo in the global scope, and one in the store."""

    everywhere = create_review(api_client, headers, admin, title="global")
    assert upload(api_client, headers, admin, everywhere["id"]).status_code == 200
    act(api_client, headers, admin, everywhere["id"], "hide")
    store = in_store(api_client, headers, admin, title="store")
    act(api_client, headers, admin, store["id"], "hide", **STORE)
    return {"global": everywhere["id"], "store": store["id"]}


def titles(response):
    body = response.json()
    assert response.status_code == 200, body
    found = [review["title"] for review in body["data"]]
    assert body["pagination"]["count"] == len(found)  # the count must not betray a dropped row
    return sorted(found)


@pytest.mark.parametrize(
    "query", ["&status=hidden", "&media_moderation_status=none", "&has_pending_revision=false"]
)
def test_a_store_moderator_never_lists_unpublished_global_reviews(
    api_client, headers, store_moderator, hidden, query
):
    response = api_client.get(URL + WITH_GLOBAL + query, **headers(store_moderator, **STORE))

    assert "global" not in titles(response)


def test_a_store_moderator_still_moderates_the_store(api_client, headers, store_moderator, hidden):
    response = api_client.get(
        URL + WITH_GLOBAL + "&status=hidden", **headers(store_moderator, **STORE)
    )

    assert titles(response) == ["store"]


def test_a_store_moderator_gets_no_link_to_unpublished_global_media(
    api_client, headers, store_moderator, hidden
):
    path = f"{URL}/{hidden['global']}"
    extra = headers(store_moderator, **STORE)

    detail = api_client.get(path + WITH_GLOBAL, **extra).json()["data"]
    media = api_client.get(f"{path}/media{WITH_GLOBAL}", **extra).json()["data"]

    assert [item["url"] for item in detail["media"]] == [None]
    assert [item["url"] for item in media] == [None]


def test_published_global_reviews_still_join_a_namespaced_read(
    api_client, headers, admin, store_moderator
):
    review = create_review(api_client, headers, admin, title="global")
    assert upload(api_client, headers, admin, review["id"]).status_code == 200
    in_store(api_client, headers, admin, title="store")

    response = api_client.get(URL + WITH_GLOBAL, **headers(store_moderator, **STORE))

    assert titles(response) == ["global", "store"]
    [shared] = [r for r in response.json()["data"] if r["title"] == "global"]
    link = urlsplit(shared["media"][0]["url"]).path
    assert APIClient().get(link).status_code == 200


def test_a_wildcard_moderator_sees_both_partitions(api_client, headers, admin, hidden):
    response = api_client.get(URL + WITH_GLOBAL + "&status=hidden", **headers(admin, **STORE))

    assert titles(response) == ["global", "store"]


def test_removing_a_moderate_grant_retires_the_cached_body(api_client, headers, make_key, hidden):
    """A tenant-wide reader that moderates one application, reading without `application_id`:
    the ETag must carry the per-review answer, or a 304 would keep the private link alive."""

    token = make_key(
        {"scopes": ["reviews:read"]},
        {"application_id": "app-1", "scopes": ["reviews:moderate"]},
        name="mixed",
    )
    path = f"{URL}/{hidden['global']}"
    first = api_client.get(path, **headers(token))
    assert first.json()["data"]["media"][0]["url"]
    again = headers(token, if_none_match=first["ETag"])
    assert api_client.get(path, **again).status_code == 304

    ServiceClientGrant.objects.filter(service_client__name="mixed", application_id="app-1").delete()

    response = api_client.get(path, **again)
    assert response.status_code == 200
    assert response.json()["data"]["media"][0]["url"] is None


@pytest.fixture
def removed(api_client, headers, admin):
    review = create_review(api_client, headers, admin, title="removed")
    response = api_client.delete(f"{URL}/{review['id']}?{APP}", **headers(admin))
    assert response.status_code == 200, response.json()
    return review["id"]


def test_the_author_path_never_lists_removed_reviews(api_client, headers, reader, removed):
    assert titles(api_client.get(f"{URL}?{APP}{AUTHOR}", **headers(reader))) == []

    response = api_client.get(f"{URL}?{APP}{AUTHOR}&status=removed", **headers(reader))

    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_scope"] == "reviews:moderate"


def test_a_moderator_lists_an_authors_removed_reviews(api_client, headers, admin, removed):
    response = api_client.get(f"{URL}?{APP}{AUTHOR}&status=removed", **headers(admin))

    assert titles(response) == ["removed"]


def test_the_author_path_still_takes_the_other_statuses(api_client, headers, reader, hidden):
    response = api_client.get(f"{URL}?{APP}{AUTHOR}&status=hidden", **headers(reader))

    assert titles(response) == ["global"]
