"""Entity reads bounded to the caller's tenant, applications and namespace partition."""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.db import OperationalError
from django.db.models import Count, Q, Sum

from octoreview.core.auth import authorized_application_ids, request_include_global
from octoreview.core.db import query_canceled, statement_timeout
from octoreview.core.errors import DomainError, NotFoundError, QueryTimeoutError
from octoreview.core.namespaces import GLOBAL_SCOPE, ScopeContext
from octoreview.entities.models import Entity
from octoreview.entities.ratings import AGGREGATE_FIELDS

# The batch query's id cap (api.entities.MAX_BATCH_IDS) bounds the groups too, so no response,
# a 304 included, builds or hashes more than 100 summaries (docs/spec.md section 5.1).
MAX_AGGREGATE_GROUPS = 100


def partition_filter(scope_context: ScopeContext, *, include_global: bool) -> Q:
    if scope_context.is_global:
        return Q(namespace_type__isnull=True, namespace_id__isnull=True)
    namespaced = Q(
        namespace_type=scope_context.namespace_type, namespace_id=scope_context.namespace_id
    )
    if include_global:
        return namespaced | Q(namespace_type__isnull=True, namespace_id__isnull=True)
    return namespaced


def visible_entities(request, *, for_write: bool = False, include_global: bool | None = None):
    """Entities this request may see. Writes never reach across partitions: a namespaced write
    that names a global entity gets 404 (docs/spec.md section 1).

    `include_global=False` keeps a namespaced read to its own partition whatever the request
    asked for; `None` follows the request (`include_global=true` and a grant that covers it).
    """

    scope_context = getattr(request, "scope_context", GLOBAL_SCOPE)
    if include_global is None:
        include_global = (not for_write) and request_include_global(request)
    queryset = Entity.objects.filter(tenant_id=request.tenant_id).filter(
        partition_filter(scope_context, include_global=include_global)
    )
    applications = authorized_application_ids(request)
    if applications is not None:
        queryset = queryset.filter(application_id__in=applications)
    if getattr(request, "application_id", None):
        queryset = queryset.filter(application_id=request.application_id)
    return queryset


def get_visible_entity(request, entity_id, *, for_write: bool = False) -> Entity:
    entity = visible_entities(request, for_write=for_write).filter(pk=entity_id).first()
    if entity is None:
        raise NotFoundError()
    return entity


def prefer_namespaced(candidates: list[Entity]) -> Entity | None:
    """A namespaced entity wins over a global one with the same key (docs/spec.md 5.1)."""

    namespaced = [entity for entity in candidates if entity.namespace_type is not None]
    if namespaced:
        return namespaced[0]
    return candidates[0] if candidates else None


def lookup_entity(request, *, application_id: str, entity_type: str, external_id: str):
    candidates = list(
        visible_entities(request).filter(
            application_id=application_id, entity_type=entity_type, external_id=external_id
        )
    )
    return prefer_namespaced(candidates)


def batch_lookup(
    request, *, application_id: str, entity_type: str, external_ids: list[str]
) -> dict[str, Entity]:
    """One query for every requested id; duplicates are looked up once."""

    unique_ids = list(dict.fromkeys(external_ids))
    rows = visible_entities(request).filter(
        application_id=application_id, entity_type=entity_type, external_id__in=unique_ids
    )
    grouped: dict[str, list[Entity]] = {}
    for entity in rows:
        grouped.setdefault(entity.external_id, []).append(entity)
    return {
        external_id: prefer_namespaced(candidates) for external_id, candidates in grouped.items()
    }


@dataclass(frozen=True)
class AggregateRow:
    """Summed aggregate columns over a set of entities (one entity type, or all of them)."""

    entity_type: str | None
    entity_count: int
    rated_entity_count: int
    values: dict[str, int]


@dataclass(frozen=True)
class NamespaceAggregate:
    total: AggregateRow
    groups: list[AggregateRow] | None


# `annotate` refuses names that collide with model fields, so the sums carry aliases.
_SUM_ALIASES = {f"sum_{field}": field for field in AGGREGATE_FIELDS}


def _annotations() -> dict:
    # Counting a non-null aggregate column, not `id`, keeps an index-only scan possible on a
    # covering index over the aggregate columns (docs/spec.md section 17).
    return {
        **{alias: Sum(field, default=0) for alias, field in _SUM_ALIASES.items()},
        "entity_count": Count("rating_count"),
        "rated_entity_count": Count("rating_count", filter=Q(rating_count__gt=0)),
    }


def _aggregate_row(entity_type: str | None, raw: dict) -> AggregateRow:
    return AggregateRow(
        entity_type=entity_type,
        entity_count=raw["entity_count"],
        rated_entity_count=raw["rated_entity_count"],
        values={field: raw[alias] for alias, field in _SUM_ALIASES.items()},
    )


def _aggregate_query(queryset, *, grouped: bool) -> list[dict]:
    """The one aggregate query: a single row, or one row per entity type (at most cap + 1)."""

    if not grouped:
        return [queryset.aggregate(**_annotations())]
    # order_by() drops any default ordering, which would join the GROUP BY.
    rows = queryset.order_by().values("entity_type").annotate(**_annotations())
    return list(rows[: MAX_AGGREGATE_GROUPS + 1])


def namespace_aggregate(request, *, entity_type: str | None, grouped: bool) -> NamespaceAggregate:
    """The rating aggregate of the request's namespace (docs/spec.md section 5.1).

    Sums the stored per-entity aggregate columns, so each published review weighs the same and
    inactive entities count. Global entities never join, whatever the request asked for.
    """

    scope_context = getattr(request, "scope_context", GLOBAL_SCOPE)
    if scope_context.is_global or not getattr(request, "application_id", None):
        # BearerTokenPermission refuses both (`requires_namespace`, and a namespaced request
        # must name its application). If that ever regresses, fail loudly instead of widening
        # the scan to a global or application-wide aggregate.
        raise RuntimeError("namespace_aggregate needs a namespaced request naming an application")
    queryset = visible_entities(request, include_global=False)
    if entity_type is not None:
        queryset = queryset.filter(entity_type=entity_type)
    try:
        with statement_timeout(settings.AGGREGATE_TIMEOUT_MS):
            raw_rows = _aggregate_query(queryset, grouped=grouped)
    except OperationalError as exc:
        # Caught outside the transaction the helper opened, which has rolled back by now.
        if query_canceled(exc):
            raise QueryTimeoutError() from exc
        raise
    if not grouped:
        return NamespaceAggregate(total=_aggregate_row(entity_type, raw_rows[0]), groups=None)
    if len(raw_rows) > MAX_AGGREGATE_GROUPS:
        raise DomainError(
            "This namespace has more than 100 entity types; filter with entity_type instead of "
            "group_by.",
            {"fields": {"group_by": ["Too many entity types."]}},
        )
    # Sorted here, by codepoint: PostgreSQL's locale collation and SQLite's binary order
    # disagree on `_`, `.` and `-`, and the order is part of the response (and its ETag).
    groups = sorted(
        (_aggregate_row(raw["entity_type"], raw) for raw in raw_rows),
        key=lambda group: group.entity_type,
    )
    total = AggregateRow(
        entity_type=entity_type,
        entity_count=sum(group.entity_count for group in groups),
        rated_entity_count=sum(group.rated_entity_count for group in groups),
        values={field: sum(group.values[field] for group in groups) for field in AGGREGATE_FIELDS},
    )
    return NamespaceAggregate(total=total, groups=groups)
