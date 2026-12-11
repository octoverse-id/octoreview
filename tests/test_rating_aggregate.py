"""The namespace rating aggregate, `GET /entities/ratings/aggregate` (docs/spec.md section 5.1)."""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace

import pytest
from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext

from octoreview.core import metrics
from octoreview.core.db import query_canceled, statement_timeout
from octoreview.core.namespaces import GLOBAL_SCOPE, ScopeContext
from octoreview.entities import selectors
from octoreview.entities.models import Entity
from octoreview.entities.ratings import Contribution, apply_delta, summary
from tests.conftest import postgres_only

pytestmark = pytest.mark.django_db

URL = "/api/v1/entities/ratings/aggregate"
STORE = {"X-Namespace-Type": "store", "X-Namespace-ID": "toko-a"}
OTHER_STORE = {"X-Namespace-Type": "store", "X-Namespace-ID": "toko-b"}
ZERO_HISTOGRAM = {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0}
ZERO_PERCENT = {"1": 0.0, "2": 0.0, "3": 0.0, "4": 0.0, "5": 0.0}
NAMESPACE_MESSAGE = "Send X-Namespace-Type and X-Namespace-ID: this endpoint covers one namespace."
INCLUDE_GLOBAL_MESSAGE = "include_global does not apply to this endpoint; drop it from the query."
ENTITY_TYPE_MESSAGE = (
    "Send one entity_type; use group_by=entity_type to split the aggregate by type."
)
GROUP_BY_MESSAGE = "group_by accepts only entity_type; send group_by=entity_type or drop it."


def make_entity(
    entity_type="product",
    *,
    ratings=(),
    verified=0,
    namespace=("store", "toko-a"),
    application_id="app-1",
    tenant_id="tenant-a",
    is_active=True,
):
    """An entity with published-review aggregates; the first `verified` ratings are verified."""

    namespace_type, namespace_id = namespace if namespace else (None, None)
    entity = Entity.objects.create(
        tenant_id=tenant_id,
        application_id=application_id,
        namespace_type=namespace_type,
        namespace_id=namespace_id,
        entity_type=entity_type,
        external_id=uuid.uuid4().hex,
        is_active=is_active,
    )
    for index, rating in enumerate(ratings):
        apply_delta(entity, add=Contribution(rating, verified=index < verified))
    entity.refresh_from_db()
    return entity


@pytest.fixture
def reader(make_key):
    return make_key(
        {"application_id": "app-1", "namespace_wildcard": True, "scopes": ["entities:read"]}
    )


@pytest.fixture
def get(api_client, headers, reader):
    def request(query="", *, token=None, ns=STORE, etag=None, application=True):
        params = "application_id=app-1" if application else ""
        if query:
            params = f"{params}&{query}" if params else query
        extra = dict(ns or {})
        if etag:
            extra["If-None-Match"] = etag
        return api_client.get(f"{URL}?{params}", **headers(token or reader, **extra))

    return request


def error(response):
    return response.json()["error"]


def data(response):
    assert response.status_code == 200, response.content
    return response.json()["data"]


# --- the numbers ---------------------------------------------------------------------------------


def test_the_documented_example(get):
    make_entity("product", ratings=(3,))
    make_entity("product", ratings=(4, 5))
    make_entity("service", ratings=(1,))
    assert data(get("entity_type=product")) == {
        "namespace_type": "store",
        "namespace_id": "toko-a",
        "entity_type": "product",
        "entity_count": 2,
        "rated_entity_count": 2,
        "rating_count": 3,
        "rating_average": 4.0,
        "histogram": {"1": 0, "2": 0, "3": 1, "4": 1, "5": 1},
        "histogram_percent": {"1": 0.0, "2": 0.0, "3": 33.3, "4": 33.3, "5": 33.3},
        "verified_review_count": 0,
        "groups": None,
    }


def test_each_review_weighs_the_same(get):
    make_entity(ratings=(5, 5, 5, 5))
    make_entity(ratings=(1,))
    body = data(get())
    # (5 * 4 + 1) / 5 reviews, not the mean of the entity averages (3.0).
    assert (body["rating_count"], body["rating_average"]) == (5, 4.2)


def test_counts_cover_unrated_inactive_and_verified(get):
    make_entity(ratings=(5, 4), verified=1)
    make_entity()  # registered, never reviewed
    make_entity(ratings=(2,), verified=1, is_active=False)  # delisting cannot hide a rating
    body = data(get())
    assert (body["entity_count"], body["rated_entity_count"]) == (3, 2)
    assert (body["rating_count"], body["verified_review_count"]) == (3, 2)
    assert body["histogram"] == {"1": 0, "2": 1, "3": 0, "4": 1, "5": 1}


def test_one_entity_equals_its_own_summary(get):
    entity = make_entity(ratings=(5, 4, 4, 2, 1), verified=2)
    body = data(get())
    assert {key: body[key] for key in summary(entity)} == summary(entity)


def test_an_empty_namespace_answers_zeros(get):
    body = data(get())
    assert body == {
        "namespace_type": "store",
        "namespace_id": "toko-a",
        "entity_type": None,
        "entity_count": 0,
        "rated_entity_count": 0,
        "rating_count": 0,
        "rating_average": None,
        "histogram": ZERO_HISTOGRAM,
        "histogram_percent": ZERO_PERCENT,
        "verified_review_count": 0,
        "groups": None,
    }
    assert data(get("group_by=entity_type"))["groups"] == []


def test_an_unknown_entity_type_echoes_the_type_with_zeros(get):
    make_entity("product", ratings=(5,))
    body = data(get("entity_type=voucher"))
    assert (body["entity_type"], body["entity_count"], body["rating_count"]) == ("voucher", 0, 0)
    assert data(get("entity_type=voucher&group_by=entity_type"))["groups"] == []


def test_groups_split_by_type_and_sum_to_the_total(get):
    make_entity("product", ratings=(5, 4))
    make_entity("product")
    make_entity("service", ratings=(3,), verified=1)
    body = data(get("group_by=entity_type"))
    groups = body["groups"]
    assert [group["entity_type"] for group in groups] == ["product", "service"]
    assert groups[0]["entity_count"] == 2
    assert groups[0]["rated_entity_count"] == 1
    assert groups[0]["rating_average"] == 4.5
    assert groups[1]["verified_review_count"] == 1
    assert body["entity_type"] is None
    for field in ("entity_count", "rated_entity_count", "rating_count", "verified_review_count"):
        assert body[field] == sum(group[field] for group in groups)
    for star in ZERO_HISTOGRAM:
        assert body["histogram"][star] == sum(group["histogram"][star] for group in groups)
    assert body["rating_average"] == 4.0


def test_a_filtered_grouping_holds_one_group(get):
    make_entity("product", ratings=(5,))
    make_entity("service", ratings=(1,))
    body = data(get("entity_type=service&group_by=entity_type"))
    assert [group["entity_type"] for group in body["groups"]] == ["service"]
    assert body["rating_count"] == 1


def test_groups_follow_codepoint_order(get):
    # PostgreSQL's locale collation and SQLite's binary order disagree on these three.
    for entity_type in ("a_b", "a.b", "product", "a-b"):
        make_entity(entity_type, ratings=(4,))
    groups = data(get("group_by=entity_type"))["groups"]
    assert [group["entity_type"] for group in groups] == ["a-b", "a.b", "a_b", "product"]


def test_at_most_100_groups(get):
    for index in range(100):
        make_entity(f"type-{index:03d}")
    assert len(data(get("group_by=entity_type"))["groups"]) == 100
    make_entity("type-100")
    response = get("group_by=entity_type")
    assert response.status_code == 400
    assert error(response)["message"] == (
        "This namespace has more than 100 entity types; filter with entity_type instead of "
        "group_by."
    )
    assert error(response)["details"] == {"fields": {"group_by": ["Too many entity types."]}}
    # Filtering still answers.
    assert data(get("entity_type=type-100"))["entity_count"] == 1


# --- the scope -----------------------------------------------------------------------------------


def test_other_namespaces_tenants_applications_and_global_rows_never_count(get):
    make_entity(ratings=(5,))
    make_entity(ratings=(1,), namespace=("store", "toko-b"))
    make_entity(ratings=(1,), namespace=("merchant", "toko-a"))
    make_entity(ratings=(1,), namespace=None)
    make_entity(ratings=(1,), application_id="app-2")
    make_entity(ratings=(1,), tenant_id="tenant-b")
    body = data(get())
    assert (body["entity_count"], body["rating_count"], body["rating_average"]) == (1, 1, 5.0)
    other = data(get(ns=OTHER_STORE))
    assert (other["namespace_id"], other["rating_count"]) == ("toko-b", 1)


def test_the_selector_excludes_global_rows_even_when_the_request_asked(monkeypatch):
    make_entity(ratings=(5,))
    make_entity(ratings=(1,), namespace=None)
    scope = ScopeContext(namespace_type="store", namespace_id="toko-a")
    # A request whose include_global flag and grants would add global rows to a plain read; the
    # view refuses include_global, and the selector must not depend on that refusal.
    request = SimpleNamespace(
        tenant_id="tenant-a",
        application_id="app-1",
        scope_context=scope,
        include_global=True,
        authorized_scope_contexts=frozenset({scope, GLOBAL_SCOPE}),
    )
    monkeypatch.setattr(selectors, "authorized_application_ids", lambda request: None)
    assert selectors.visible_entities(request).count() == 2
    result = selectors.namespace_aggregate(request, entity_type=None, grouped=False)
    assert (result.total.entity_count, result.total.values["rating_count"]) == (1, 1)


@pytest.mark.parametrize(
    "scope_context, application_id",
    [(GLOBAL_SCOPE, "app-1"), (ScopeContext("store", "toko-a"), None)],
)
def test_the_selector_refuses_a_global_or_application_less_scope(scope_context, application_id):
    request = SimpleNamespace(
        tenant_id="tenant-a", application_id=application_id, scope_context=scope_context
    )
    with pytest.raises(RuntimeError):
        selectors.namespace_aggregate(request, entity_type=None, grouped=False)


def test_exact_namespace_and_wildcard_keys_both_read(get, make_key):
    make_entity(ratings=(4,))
    exact = make_key(
        {
            "application_id": "app-1",
            "namespace_type": "store",
            "namespace_id": "toko-a",
            "scopes": ["entities:read"],
        }
    )
    assert data(get(token=exact))["rating_count"] == 1
    assert data(get())["rating_count"] == 1
    denied = get(token=exact, ns=OTHER_STORE)
    assert denied.status_code == 403
    assert error(denied)["details"]["reason"] == "namespace_not_granted"
    assert error(denied)["message"] == (
        "This service key is not granted this application or namespace; use a key whose grant "
        "covers it."
    )


def test_authentication_and_scope(get, api_client, headers, make_key):
    anonymous = api_client.get(f"{URL}?application_id=app-1", **headers(None, **STORE))
    assert anonymous.status_code == 401
    writer = make_key(
        {"application_id": "app-1", "namespace_wildcard": True, "scopes": ["entities:write"]}
    )
    missing_scope = get(token=writer)
    assert missing_scope.status_code == 403
    assert error(missing_scope)["details"]["reason"] == "scope_missing"


# --- input errors --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ns, missing",
    [
        ({}, ["X-Namespace-Type", "X-Namespace-ID"]),
        ({"X-Namespace-Type": "store"}, ["X-Namespace-ID"]),
        ({"X-Namespace-ID": "toko-a"}, ["X-Namespace-Type"]),
        ({"X-Namespace-Type": "store", "X-Namespace-ID": "  "}, ["X-Namespace-ID"]),
        ({"X-Namespace-Type": "", "X-Namespace-ID": "toko-a"}, ["X-Namespace-Type"]),
    ],
)
def test_the_namespace_headers_are_required(get, ns, missing):
    response = get(ns=ns)
    assert response.status_code == 400
    assert error(response)["code"] == "validation_error"
    assert error(response)["message"] == NAMESPACE_MESSAGE
    assert error(response)["details"] == {
        "fields": {name: ["Required for this endpoint."] for name in missing}
    }


def test_the_namespace_400_comes_before_every_grant_check(get, make_key):
    exact = make_key(
        {
            "application_id": "app-1",
            "namespace_type": "store",
            "namespace_id": "toko-a",
            "scopes": ["entities:read"],
        }
    )
    no_scope = make_key({"application_id": "app-1", "scopes": ["reviews:read"]})
    other_tenant = make_key({"tenant_id": "tenant-b", "scopes": ["entities:read"]})
    for token in (exact, no_scope, other_tenant):
        response = get(token=token, ns={})
        assert response.status_code == 400
        assert error(response)["message"] == NAMESPACE_MESSAGE


def test_the_other_namespace_rules_still_apply(get):
    response = get(ns={"X-Namespace-Type": "global", "X-Namespace-ID": "toko-a"})
    assert error(response)["code"] == "invalid_namespace"
    response = get(ns={"X-Namespace-Type": "store", "X-Namespace-ID": "x" * 101})
    assert error(response)["code"] == "invalid_namespace"


@pytest.mark.parametrize("value", ["false", "1", "TRUE", "yes", ""])
def test_include_global_is_refused(get, value):
    response = get(f"include_global={value}")
    assert response.status_code == 400
    assert error(response)["message"] == INCLUDE_GLOBAL_MESSAGE
    assert error(response)["details"] == {
        "fields": {"include_global": ["Not accepted on this endpoint."]}
    }


@pytest.mark.parametrize("query", ["entity_type=a&entity_type=b", "entity_type=a,b"])
def test_entity_type_takes_one_type(get, query):
    response = get(query)
    assert response.status_code == 400
    assert error(response)["message"] == ENTITY_TYPE_MESSAGE
    assert error(response)["details"] == {"fields": {"entity_type": ["One type only."]}}


@pytest.mark.parametrize("value", ["", "Product", "-x"])
def test_entity_type_follows_the_entity_type_rule(get, value):
    response = get(f"entity_type={value}")
    assert response.status_code == 400
    assert error(response)["details"] == {
        "fields": {"entity_type": ["Must match ^[a-z0-9][a-z0-9_.-]{0,99}$."]}
    }


@pytest.mark.parametrize(
    "query", ["group_by=", "group_by=namespace_id", "group_by=entity_type&group_by=entity_type"]
)
def test_group_by_accepts_only_entity_type(get, query):
    response = get(query)
    assert response.status_code == 400
    assert error(response)["message"] == GROUP_BY_MESSAGE
    assert error(response)["details"] == {"fields": {"group_by": ["Must be entity_type."]}}


def test_bad_inputs_answer_in_a_fixed_order(get):
    everything = "include_global=true&entity_type=a,b&group_by=x"
    assert error(get(everything, ns={}))["message"] == NAMESPACE_MESSAGE
    assert error(get(everything))["message"] == INCLUDE_GLOBAL_MESSAGE
    # Header values parse after include_global, and before the view's own inputs.
    bad_type = {"X-Namespace-Type": "global", "X-Namespace-ID": "toko-a"}
    assert error(get(everything, ns=bad_type))["message"] == INCLUDE_GLOBAL_MESSAGE
    assert error(get("entity_type=a,b&group_by=x", ns=bad_type))["code"] == "invalid_namespace"
    assert error(get("entity_type=a,b&group_by=x"))["message"] == ENTITY_TYPE_MESSAGE
    assert error(get("entity_type=product&group_by=x"))["message"] == GROUP_BY_MESSAGE


# --- the application 403s ------------------------------------------------------------------------


def test_a_namespaced_read_must_name_its_application(get, make_key):
    tenant_wide = make_key({"namespace_wildcard": True, "scopes": ["entities:read"]})
    response = get(token=tenant_wide, application=False)
    assert response.status_code == 403
    assert error(response)["details"]["reason"] == "application_required_for_namespace"
    assert error(response)["message"] == (
        "Send application_id in the query and resend with the same key: a namespaced request "
        "names one application."
    )
    response = get(application=False)  # every grant of the reader is bound to app-1
    assert error(response)["details"]["reason"] == "application_id_required"
    assert error(response)["message"] == (
        "Send application_id in the query and resend with the same key: this key's grants are "
        "bound to an application."
    )


@pytest.mark.parametrize(
    "path, scope, body",
    [
        (
            "/api/v1/reviews",
            "reviews:write",
            {"entity_type": "product", "external_id": "sku-1", "author_id": "u1", "rating": 5},
        ),
        (
            "/api/v1/entities/ratings/query",
            "entities:read",
            {"entity_type": "product", "external_ids": ["sku-1"]},
        ),
    ],
)
def test_body_carrying_operations_name_the_json_body(
    api_client, headers, make_key, path, scope, body
):
    bound = make_key({"application_id": "app-1", "namespace_wildcard": True, "scopes": [scope]})
    response = api_client.post(path, body, format="json", **headers(bound, **STORE))
    assert response.status_code == 403
    assert error(response)["details"]["reason"] == "application_id_required"
    assert error(response)["message"] == (
        "Send application_id in the JSON body and resend with the same key: this key's grants "
        "are bound to an application."
    )
    tenant_wide = make_key({"namespace_wildcard": True, "scopes": [scope]})
    response = api_client.post(path, body, format="json", **headers(tenant_wide, **STORE))
    assert error(response)["details"]["reason"] == "application_required_for_namespace"
    assert error(response)["message"] == (
        "Send application_id in the JSON body and resend with the same key: a namespaced "
        "request names one application."
    )


# --- caching, cost and metrics -------------------------------------------------------------------


def test_etag_and_304(get):
    make_entity(ratings=(5,))
    first = get()
    assert first["Cache-Control"] == "private, max-age=60"
    assert "X-Namespace-ID" in first["Vary"]
    tag = first["ETag"]
    again = get(etag=tag)
    assert again.status_code == 304
    assert again.content == b""
    assert (again["ETag"], again["Cache-Control"]) == (tag, "private, max-age=60")


def test_the_etag_follows_the_body_and_the_request(get):
    make_entity(ratings=(5,))
    tag = get()["ETag"]
    assert get("entity_type=product")["ETag"] != tag
    assert get("group_by=entity_type")["ETag"] != tag
    assert get(ns=OTHER_STORE)["ETag"] != tag
    make_entity()  # an unrated entity changes entity_count, so the body
    changed = get(etag=tag)
    assert changed.status_code == 200
    assert changed["ETag"] != tag


def _aggregate_queries(captured) -> list[str]:
    return [query["sql"] for query in captured if '"entities"' in query["sql"]]


@pytest.mark.parametrize(
    "query, use_etag", [("", False), ("group_by=entity_type", False), ("", True)]
)
def test_one_aggregate_query_per_request(get, query, use_etag):
    for entity_type in ("product", "service"):
        make_entity(entity_type, ratings=(4,))
    warm = get(query)  # the first request also records the key's last_used_at
    etag = warm["ETag"] if use_etag else None
    with CaptureQueriesContext(connection) as captured:
        response = get(query, etag=etag)
    assert response.status_code == (304 if use_etag else 200)
    assert len(_aggregate_queries(captured.captured_queries)) == 1
    # The key lookup and its grants, the aggregate, and on PostgreSQL the statement timeout:
    # its savepoint, reading and setting the limit, restoring it (the test runs inside a
    # transaction) and releasing the savepoint.
    budget = 3 + (5 if connection.vendor == "postgresql" else 0)
    assert len(captured.captured_queries) <= budget, [q["sql"] for q in captured.captured_queries]


@pytest.fixture
def emitted(caplog):
    caplog.set_level(logging.INFO, logger="octoreview.metrics")

    def read():
        return [
            r.metric_fields
            for r in caplog.records
            if getattr(r, "metric", None) == metrics.RATINGS_AGGREGATE
        ]

    return read


def test_one_metric_per_200_and_304_never_for_a_400(get, emitted):
    make_entity(ratings=(5,))
    tag = get()["ETag"]
    get("group_by=entity_type")
    get(etag=tag)
    get("group_by=nope")
    get(ns={})
    rows = emitted()
    assert len(rows) == 3
    for row in rows:
        assert set(row) == {
            "tenant_id",
            "application_id",
            "entity_count",
            "grouped",
            "not_modified",
            "duration_ms",
        }
        assert (row["tenant_id"], row["application_id"], row["entity_count"]) == (
            "tenant-a",
            "app-1",
            1,
        )
        assert "toko-a" not in repr(row)
    assert [(row["grouped"], row["not_modified"]) for row in rows] == [
        (False, False),
        (True, False),
        (False, True),
    ]


# --- the PostgreSQL statement timeout -----------------------------------------------------------


def _current_timeout() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('statement_timeout')")
        return cursor.fetchone()[0]


@postgres_only
def test_the_statement_timeout_cancels_and_then_lets_go():
    before = _current_timeout()
    with pytest.raises(OperationalError) as caught:
        with statement_timeout(50):
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_sleep(1)")
    assert query_canceled(caught.value)
    assert _current_timeout() == before
    with statement_timeout(5000):
        assert _current_timeout() == "5s"
    assert _current_timeout() == before
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(0.1)")  # no limit left on the connection


@postgres_only
@pytest.mark.django_db(transaction=True)
def test_outside_a_transaction_the_limit_ends_with_its_own():
    # The request path: no atomic block around the helper, so it opens its own and the limit
    # must end at that COMMIT, or it would stay on the (possibly persistent) connection.
    assert not connection.in_atomic_block
    before = _current_timeout()
    with statement_timeout(50):
        assert connection.in_atomic_block
        assert _current_timeout() == "50ms"
    assert _current_timeout() == before
    with pytest.raises(OperationalError) as caught:
        with statement_timeout(50):
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_sleep(1)")
    assert query_canceled(caught.value)
    assert not connection.in_atomic_block
    assert _current_timeout() == before
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(0.1)")  # no limit left on the connection


@postgres_only
def test_a_timed_out_aggregate_answers_503(get, settings, monkeypatch):
    settings.AGGREGATE_TIMEOUT_MS = 50

    def slow(queryset, *, grouped):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(1)")
        return []

    monkeypatch.setattr(selectors, "_aggregate_query", slow)
    response = get()
    assert response.status_code == 503
    assert response["Retry-After"] == "5"
    assert error(response)["code"] == "query_timeout"
    assert error(response)["retryable"] is True
    assert error(response)["message"] == (
        "The aggregate took longer than the server's limit; retry after Retry-After, or narrow "
        "it with entity_type."
    )
    monkeypatch.undo()
    assert data(get())["rating_count"] == 0
