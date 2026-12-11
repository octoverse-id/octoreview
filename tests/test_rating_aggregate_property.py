"""The namespace aggregate against an oracle built from published `Review` rows.

Reviews are written and moved through the lifecycle services in a seeded random order (publish,
reject, hide, remove, content edits, revision approval, author erasure), across two namespaces
and the global partition, with unequal review counts per entity. The expected numbers come from
the review rows and `Decimal` arithmetic, never from the stored aggregate columns or
`summary_from`, so drift in `apply_delta` or a leaked unpublished review fails the test.
"""

from __future__ import annotations

import random
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal

import pytest

from octoreview.core.audit_context import AuditContext
from octoreview.core.namespaces import GLOBAL_SCOPE, ScopeContext
from octoreview.entities.models import ApplicationSettings, Entity, ModerationMode
from octoreview.entities.services import get_or_create_entity
from octoreview.lifecycle import erasure, services
from octoreview.reviews.models import Review, ReviewRevision, ReviewStatus

pytestmark = pytest.mark.django_db

CTX = AuditContext(actor_id="property-test")
TENANT, APP = "tenant-a", "app-1"
STORES = (ScopeContext("store", "toko-a"), ScopeContext("store", "toko-b"))
TYPES = ("product", "service", "a_b", "a-b")
URL = "/api/v1/entities/ratings/aggregate?application_id=app-1&group_by=entity_type"


def _quantize(value: Decimal, places: str) -> float:
    return float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def expected_summary(reviews: list[Review]) -> dict:
    histogram = Counter(review.rating for review in reviews)
    count = len(reviews)
    total = sum(review.rating for review in reviews)
    return {
        "rating_count": count,
        "rating_average": _quantize(Decimal(total) / Decimal(count), "0.01") if count else None,
        "histogram": {str(star): histogram[star] for star in range(1, 6)},
        "histogram_percent": {
            str(star): (
                _quantize(Decimal(histogram[star]) * 100 / Decimal(count), "0.1") if count else 0.0
            )
            for star in range(1, 6)
        },
        "verified_review_count": sum(review.is_verified_purchase for review in reviews),
    }


def expected(scope: ScopeContext, entity_type: str | None = None) -> dict:
    entities = Entity.objects.filter(
        tenant_id=TENANT,
        application_id=APP,
        namespace_type=scope.namespace_type,
        namespace_id=scope.namespace_id,
    )
    published = Review.objects.filter(
        tenant_id=TENANT,
        application_id=APP,
        status=ReviewStatus.PUBLISHED,
        entity__namespace_type=scope.namespace_type,
        entity__namespace_id=scope.namespace_id,
    )
    if entity_type is not None:
        entities = entities.filter(entity_type=entity_type)
        published = published.filter(entity__entity_type=entity_type)
    published = list(published)
    return {
        "entity_type": entity_type,
        "entity_count": entities.count(),
        "rated_entity_count": len({review.entity_id for review in published}),
        **expected_summary(published),
    }


class Walk:
    """One seeded run of random lifecycle steps."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.entities: list[Entity] = []
        # Review ids in creation order: every pick goes through this list, never a UUID order,
        # so one seed always walks the same path.
        self.review_ids: list = []
        self.authors = [f"user-{n}" for n in range(12)]
        for scope in (*STORES, GLOBAL_SCOPE):
            for index in range(self.random.randint(3, 6)):
                entity, _ = get_or_create_entity(
                    tenant_id=TENANT,
                    application_id=APP,
                    scope_context=scope,
                    entity_type=self.random.choice(TYPES),
                    external_id=f"{scope.namespace_id or 'global'}-{index}",
                    audit_context=CTX,
                )
                self.entities.append(entity)

    def reviews(self, *statuses) -> list[Review]:
        found = {
            review.id: review
            for review in Review.objects.filter(tenant_id=TENANT, status__in=statuses)
        }
        return [found[review_id] for review_id in self.review_ids if review_id in found]

    def step(self) -> None:
        action = self.random.choice(
            ["create"] * 4
            + ["publish", "reject", "hide", "remove", "edit", "approve", "erase", "mode"]
        )
        getattr(self, f"do_{action}")()

    def do_mode(self) -> None:
        # Flip between auto-publish and pre-moderation, so creates land pending or published and
        # content edits of published reviews become revisions or apply at once.
        mode = self.random.choice([ModerationMode.AUTO_PUBLISH, ModerationMode.PRE_MODERATION])
        ApplicationSettings.objects.update_or_create(
            tenant_id=TENANT, application_id=APP, defaults={"moderation_mode": mode}
        )

    def do_create(self) -> None:
        entity = Entity.objects.get(pk=self.random.choice(self.entities).pk)
        author = self.random.choice(self.authors)
        review = services.create_review(
            entity,
            services.NewReview(
                author_id=author,
                rating=self.random.randint(1, 5),
                source_ref=f"order-{self.random.randint(1, 10**9)}",
                is_verified_purchase=self.random.random() < 0.4,
            ),
            CTX,
        )
        self.review_ids.append(review.id)

    def _transition(self, action: str, *statuses) -> None:
        candidates = self.reviews(*statuses)
        if candidates:
            review = self.random.choice(candidates)
            services.transition_review(
                review.id,
                action,
                CTX,
                tenant_id=TENANT,
                expected_version=review.version,
                expected_media_version=review.media_version,
            )

    def do_publish(self) -> None:
        self._transition(
            "publish", ReviewStatus.PENDING, ReviewStatus.HIDDEN, ReviewStatus.REJECTED
        )

    def do_reject(self) -> None:
        self._transition("reject", ReviewStatus.PENDING)

    def do_hide(self) -> None:
        self._transition("hide", ReviewStatus.PUBLISHED)

    def do_remove(self) -> None:
        self._transition("remove", ReviewStatus.PUBLISHED, ReviewStatus.HIDDEN)

    def do_edit(self) -> None:
        candidates = self.reviews(ReviewStatus.PENDING, ReviewStatus.PUBLISHED)
        if candidates:
            review = self.random.choice(candidates)
            values = {
                "rating": self.random.randint(1, 5),
                "is_verified_purchase": self.random.random() < 0.5,
            }
            services.update_review(review.id, values, CTX, tenant_id=TENANT)

    def do_approve(self) -> None:
        # One revision per review at most (OneToOne): its review's creation order is the order.
        position = {review_id: index for index, review_id in enumerate(self.review_ids)}
        revisions = sorted(
            ReviewRevision.objects.select_related("review"),
            key=lambda revision: position[revision.review_id],
        )
        if revisions:
            revision = self.random.choice(revisions)
            review = revision.review
            services.approve_revision(
                review.id,
                revision.id,
                CTX,
                tenant_id=TENANT,
                expected_version=review.version,
                expected_media_version=review.media_version,
            )

    def do_erase(self) -> None:
        erasure.erase_author(
            tenant_id=TENANT,
            application_id=APP,
            author_id=self.random.choice(self.authors),
            audit_context=CTX,
        )


def read(api_client, headers, token, scope: ScopeContext, query: str = "") -> dict:
    ns = {"X-Namespace-Type": scope.namespace_type, "X-Namespace-ID": scope.namespace_id}
    response = api_client.get(URL + query, **headers(token, **ns))
    assert response.status_code == 200, response.content
    return response.json()["data"]


def without_groups(body: dict) -> dict:
    return {
        key: value
        for key, value in body.items()
        if key not in {"namespace_type", "namespace_id", "groups"}
    }


def check(api_client, headers, token) -> None:
    """Every store's total, groups and entity_type filters against the published reviews."""

    for scope in STORES:
        body = read(api_client, headers, token, scope)
        assert without_groups(body) == expected(scope)
        present = sorted(
            set(
                Entity.objects.filter(
                    tenant_id=TENANT,
                    namespace_type=scope.namespace_type,
                    namespace_id=scope.namespace_id,
                ).values_list("entity_type", flat=True)
            )
        )
        assert [group["entity_type"] for group in body["groups"]] == present
        for group in body["groups"]:
            assert group == expected(scope, group["entity_type"])
        for entity_type in TYPES:
            filtered = read(api_client, headers, token, scope, f"&entity_type={entity_type}")
            assert without_groups(filtered) == expected(scope, entity_type)


@pytest.mark.parametrize("seed", range(5))
def test_the_aggregate_matches_published_reviews(api_client, headers, make_key, seed):
    token = make_key(
        {"application_id": APP, "namespace_wildcard": True, "scopes": ["entities:read"]}
    )
    walk = Walk(seed)
    seen: set[str] = set()
    published_checks = 0
    # A check every 20 steps, not only at the end: a walk may end with nothing published
    # (removed, erased, held back by pre-moderation), and the states on the way count too.
    for number in range(1, 121):
        walk.step()
        if number % 20:
            continue
        seen |= set(Review.objects.values_list("status", flat=True))
        published_checks += Review.objects.filter(
            status=ReviewStatus.PUBLISHED, namespace_type="store"
        ).exists()
        check(api_client, headers, token)
    # Not a trivial walk: it reached several statuses, and some check saw store reviews counted.
    assert ReviewStatus.PUBLISHED in seen and len(seen) >= 3, seen
    assert published_checks >= 1
