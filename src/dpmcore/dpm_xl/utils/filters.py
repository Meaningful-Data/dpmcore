"""Release and date filtering utilities for DPM queries.

Provides composable SQLAlchemy filter conditions for
release-based versioning and date-range queries.

Release-range comparisons order releases by ``Release.date`` (via
:func:`dpmcore.orm.release_sort_order.resolve_sort_order`) rather than
by the raw ``Release.release_id`` FK, because EBA's post-4.2.1 ID scheme
is no longer monotonic (4.2.1 has ``ReleaseID = 1010000003``). Dates are
unique and follow the version lineage, so ordering by date works for
every ``code`` format — including EBA's four-segment codes and
non-versioned working releases — without parsing the code.

The glossary (``ItemCategory``, ``PropertyCategory``,
``SubCategoryVersion``, ``CompoundItemContext`` and
``SupercategoryComposition``) starts later than the rest of the model:
in DPM 4.4, tables and modules reach back to release 2.0 while no
glossary row starts before 3.4. A release older than the glossary reads
it as of its first release — pass ``glossary=True`` to the window
helpers, or clamp a sort order with :func:`clamp_to_glossary`.
"""

from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import Date, and_, cast, or_

from dpmcore.orm.release_sort_order import (
    compute_sort_order,
    load_release_sort_orders,
    release_ids_for_sort_order,
    sort_order_from,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def filter_by_date(
    query: Any,
    date: Any,
    start_col: Any,
    end_col: Any,
) -> Any:
    """Filter a query by a date range.

    Args:
        query: SQLAlchemy Query or Select object.
        date: Date string (YYYY-MM-DD) or date object.
        start_col: Column representing start date.
        end_col: Column representing end date.

    Returns:
        Filtered query.
    """
    if not date:
        return query

    if isinstance(date, str):
        target_date = datetime.strptime(date, "%Y-%m-%d").date()
    else:
        target_date = date

    is_postgres = False
    if hasattr(query, "session") and query.session:
        bind = query.session.get_bind()
        if bind.dialect.name == "postgresql":
            is_postgres = True

    if is_postgres:
        start_expr = cast(start_col, Date)
        end_expr = cast(end_col, Date)
    else:
        start_expr = start_col
        end_expr = end_col

    return query.filter(
        and_(
            start_expr <= target_date,
            or_(
                end_col.is_(None),
                end_expr > target_date,
            ),
        )
    )


def resolve_release_id(
    session: "Session",
    release_id: Optional[int] = None,
    release_code: Optional[str] = None,
) -> Optional[int]:
    """Normalise ``release_id`` / ``release_code`` to a single ``release_id``.

    Resolves a textual release code to its numeric ``ReleaseID`` via a
    :class:`Release` lookup so downstream filters only have to deal
    with one concept. Pass at most one of the two arguments.

    Args:
        session: SQLAlchemy session used for the code lookup.
        release_id: Already-resolved release ID; returned unchanged.
        release_code: Release code to resolve via ``Release.code``.

    Returns:
        The resolved release ID, or ``None`` when neither input is
        supplied.

    Raises:
        ValueError: If both ``release_id`` and ``release_code`` are
            specified, or if ``release_code`` does not match any
            release.
    """
    if release_id is not None and release_code is not None:
        raise ValueError(
            "Specify a maximum of one of release_id or release_code."
        )
    if release_code is None:
        return release_id

    # Local import keeps utils side of the dependency graph clean.
    from dpmcore.orm.infrastructure import Release

    row = (
        session.query(Release.release_id)
        .filter(Release.code == release_code)
        .first()
    )
    if row is None:
        raise ValueError(f"Release code {release_code!r} not found.")
    return row[0]


def filter_by_release(
    query: Any,
    start_col: Any,
    end_col: Any,
    release_id: Optional[int] = None,
    active_only_fallback: bool = False,
    *,
    glossary: bool = False,
) -> Any:
    """Filter a query by DPM release versioning logic.

    Logic (date-ordered):
        If release_id provided:
            ``sort_order(start) <= sort_order(target)`` AND
            ``(end IS NULL OR sort_order(end) > sort_order(target) OR
            end is itself "always latest")``, where ``sort_order`` is the
            release's ``Release.date``, except a ``"Playground"``/working
            or undated release, which always ranks as the latest
            regardless of its literal date.
        If release_id is None:
            * ``active_only_fallback=True`` → apply
              :func:`filter_active_only` (see its own docstring for the
              perpetual-end exception).
            * Otherwise → return query unmodified, no session required.

    Args:
        query: SQLAlchemy ``Query`` — must be a session-bound ``Query``
            (i.e. produced by ``Session.query(...)``) whenever a session
            is actually needed (``release_id`` given, or
            ``active_only_fallback=True``). Core ``Select`` statements
            are not supported because the helper needs the session to
            load the release mapping.
        start_col: Column for start release ID (FK to ``Release``).
        end_col: Column for end release ID (FK to ``Release``).
        release_id: Release ID to filter for.
        active_only_fallback: When True and ``release_id`` is None,
            apply :func:`filter_active_only` instead of returning the
            query unchanged.
        glossary: The columns window a glossary table. A
            ``release_id`` older than the glossary's first release is
            read as that first release (see :func:`clamp_to_glossary`).

    Returns:
        Filtered query.

    Raises:
        TypeError: If a session is needed (see ``query`` above) and
            ``query`` is not a session-bound SQLAlchemy ``Query`` (e.g. a
            Core ``Select`` was passed).
        ValueError: If ``release_id`` does not correspond to a known
            ``Release`` row.
    """
    if release_id is None and not active_only_fallback:
        return query

    session = getattr(query, "session", None)
    if session is None:
        raise TypeError(
            "filter_by_release(query=...) expects a session-bound "
            "SQLAlchemy Query (Session.query(...)). Got "
            f"{type(query).__name__!r} which has no .session — Core "
            "Select statements are not supported.",
        )

    if release_id is None:
        return filter_active_only(query, end_col)

    return query.filter(
        release_window_condition(
            session,
            start_col=start_col,
            end_col=end_col,
            release_id=release_id,
            glossary=glossary,
        )
    )


def release_window_condition(
    session: "Session",
    start_col: Any,
    end_col: Any,
    release_id: Optional[int] = None,
    *,
    glossary: bool = False,
) -> Any:
    """Return the release-window predicate as a standalone expression.

    Same rule as :func:`filter_by_release`, handed back as a boolean
    expression instead of being applied to a query, so it can go into
    a join's ``ON`` clause — where a ``WHERE`` predicate would silently
    turn an outer join into an inner one.

    Args:
        session: Open SQLAlchemy session (needed to load the release
            dates the ordering is derived from).
        start_col: Column for start release ID (FK to ``Release``).
        end_col: Column for end release ID (FK to ``Release``).
        release_id: Release ID to filter for. ``None`` yields the
            "currently active" predicate :func:`filter_active_only`
            applies.
        glossary: The columns window a glossary table; see
            :func:`filter_by_release`.

    Returns:
        SQLAlchemy boolean expression.

    Raises:
        ValueError: If ``release_id`` does not correspond to a known
            ``Release`` row.
    """
    (condition,) = release_window_conditions(
        session, [(start_col, end_col)], release_id, glossary=glossary
    )
    return condition


def release_window_conditions(
    session: "Session",
    windows: Sequence[Tuple[Any, Any]],
    release_id: Optional[int] = None,
    *,
    glossary: bool = False,
) -> List[Any]:
    """One predicate per ``(start_col, end_col)``, from one release load.

    A statement that windows several tables at once — a domain link and
    the composition of the category it points at, say — would otherwise
    reload the release ordering for each. The ordering is the same for
    all of them, so it is loaded once and every predicate is built from
    it.

    Args:
        session: Open SQLAlchemy session.
        windows: The ``(start_col, end_col)`` pairs to build predicates
            for, in order.
        release_id: Release ID to filter for; ``None`` yields the
            "currently active" predicate for each window.
        glossary: Every window is on a glossary table; see
            :func:`filter_by_release`.

    Returns:
        One SQLAlchemy boolean expression per entry of *windows*.

    Raises:
        ValueError: If ``release_id`` does not correspond to a known
            ``Release`` row.
    """
    floor: Optional[int] = None
    if glossary and release_id is not None:
        sort_orders, floor = load_glossary_sort_orders(session)
    else:
        sort_orders = load_release_sort_orders(session)
    # A row ending at an "always latest" release (undated or
    # non-chronological) is still open even when queried at that release.
    perpetual_ids = release_ids_for_sort_order(
        sort_orders, ge=compute_sort_order(None, None)
    )
    if release_id is None:
        return [
            or_(end_col.is_(None), end_col.in_(perpetual_ids))
            for _start_col, end_col in windows
        ]

    # Order releases by date. compute_sort_order already handles
    # non-chronological types like "Playground"; this only compares the
    # order it produced. An unknown release_id raises.
    target_sort_order = clamp_to_glossary(
        sort_order_from(sort_orders, release_id), floor
    )
    start_ids = release_ids_for_sort_order(sort_orders, le=target_sort_order)
    end_ids = release_ids_for_sort_order(sort_orders, gt=target_sort_order)
    return [
        and_(
            start_col.in_(start_ids),
            or_(
                end_col.is_(None),
                end_col.in_(end_ids),
                end_col.in_(perpetual_ids),
            ),
        )
        for start_col, end_col in windows
    ]


def load_glossary_sort_orders(
    session: "Session",
) -> Tuple[Dict[int, int], Optional[int]]:
    """Release sort orders and the glossary's first release, in one query.

    The first release is the earliest one any ``ItemCategory`` row
    starts at -- 3.4 in DPM 4.4, whose tables reach back to 2.0. A
    working release (undated or ``"playground"``) ranks as the latest,
    so draft rows never lower it. Both come from the same statement as
    :func:`load_release_sort_orders`, so reading a glossary window costs
    no extra round-trip.

    Args:
        session: Open SQLAlchemy session.

    Returns:
        ``(sort_orders, floor)``: the mapping
        :func:`load_release_sort_orders` returns, and the floor's sort
        order -- ``None`` when the glossary is empty.
    """
    # Local imports keep utils side of the dependency graph clean.
    from sqlalchemy import case, select

    from dpmcore.orm.glossary import ItemCategory
    from dpmcore.orm.infrastructure import Release

    starts_glossary = case(
        (
            Release.release_id.in_(select(ItemCategory.start_release_id)),
            True,
        ),
        else_=False,
    )
    rows = session.query(
        Release.release_id, Release.date, Release.type, starts_glossary
    ).all()
    sort_orders = {rid: compute_sort_order(d, t) for rid, d, t, _ in rows}
    floor = min(
        (sort_orders[rid] for rid, _d, _t, starts in rows if starts),
        default=None,
    )
    return sort_orders, floor


def clamp_to_glossary(sort_order: int, floor: Optional[int]) -> int:
    """Raise *sort_order* to the glossary's first release.

    A release older than the glossary reads it as of its first release,
    so the glossary rows in force there still describe the older tables
    that use them. A release at or after the floor is returned as is,
    and so is every release of a database whose glossary is empty.

    Args:
        sort_order: The requested release's sort order.
        floor: The glossary's first release, from
            :func:`load_glossary_sort_orders`.

    Returns:
        ``max(sort_order, floor)``.
    """
    return sort_order if floor is None else max(sort_order, floor)


def filter_active_only(query: Any, end_col: Any) -> Any:
    """Filter for currently active records.

    Args:
        query: SQLAlchemy ``Query`` — must be a session-bound ``Query``
            (i.e. produced by ``Session.query(...)``); see
            :func:`filter_by_release`.
        end_col: Column for end release.

    Returns:
        Filtered query: ``end_col IS NULL``, or ``end_col`` is itself an
        "always latest" release (undated or non-chronological), which
        never actually closes.

    Raises:
        TypeError: If ``query`` is not a session-bound SQLAlchemy
            ``Query``.
    """
    session = getattr(query, "session", None)
    if session is None:
        raise TypeError(
            "filter_active_only(query=...) expects a session-bound "
            "SQLAlchemy Query (Session.query(...))."
        )
    sort_orders = load_release_sort_orders(session)
    perpetual_ids = release_ids_for_sort_order(
        sort_orders, ge=compute_sort_order(None, None)
    )
    return query.filter(or_(end_col.is_(None), end_col.in_(perpetual_ids)))


def filter_live_only(query: Any, start_col: Any, end_col: Any) -> Any:
    """Filter for versions that are open now *and* already published.

    :func:`filter_active_only` answers "still open"; this narrows that to
    "still open **and** not a draft", by also dropping rows introduced
    only by a perpetual release — an undated or non-chronological (e.g.
    ``"Playground"``) release, which is the working state rather than a
    published one. A row starting there exists only in the draft
    dictionary, so a consumer that reports the published model must not
    see it.

    This is the rule the EBA ``drr_datapoints`` view bakes in as
    ``(EndReleaseID IS NULL OR EndReleaseID = 9999) AND StartReleaseID
    != 9999``. ``9999`` is that distribution's perpetual release; dpmcore
    identifies one by :func:`~dpmcore.orm.release_sort_order.compute_sort_order`
    instead of by a literal ID, so the same rule holds on a database
    whose working release is numbered anything else.

    Unlike a release window, this ignores ``release_id`` entirely: it
    always describes the *current* state of the dictionary.

    A ``NULL`` start release is treated as published — it carries no
    perpetual marker, so it cannot be a draft introduced by one. (The
    EBA original's ``!= 9999`` drops it, but a ``NULL`` start in DPM
    means "has always existed", not "unpublished".)

    Args:
        query: SQLAlchemy ``Query`` — must be a session-bound ``Query``
            (i.e. produced by ``Session.query(...)``); see
            :func:`filter_by_release`.
        start_col: Column for start release ID (FK to ``Release``).
        end_col: Column for end release ID (FK to ``Release``).

    Returns:
        Filtered query.

    Raises:
        TypeError: If ``query`` is not a session-bound SQLAlchemy
            ``Query``.
    """
    session = getattr(query, "session", None)
    if session is None:
        raise TypeError(
            "filter_live_only(query=...) expects a session-bound "
            "SQLAlchemy Query (Session.query(...))."
        )
    sort_orders = load_release_sort_orders(session)
    perpetual_ids = release_ids_for_sort_order(
        sort_orders, ge=compute_sort_order(None, None)
    )
    query = query.filter(or_(end_col.is_(None), end_col.in_(perpetual_ids)))
    if not perpetual_ids:
        # No perpetual release in this database: nothing can be a draft,
        # and an empty ``NOT IN ()`` is a tautology SQLAlchemy warns on.
        return query
    return query.filter(
        or_(start_col.is_(None), start_col.notin_(perpetual_ids))
    )


def filter_item_version(
    sort_orders: Dict[int, int],
    ref_sort_order: Optional[int],
    item_start_col: Any,
    item_end_col: Any,
) -> Any:
    """Build a version-range join condition.

    Pattern (date-ordered):

        sort_order(item_start) <= ref_sort_order
        AND (item_end IS NULL OR ref_sort_order < sort_order(item_end))

    Args:
        sort_orders: Pre-loaded mapping from
            :func:`load_release_sort_orders`.
        ref_sort_order: Reference release's pre-resolved sort order.
            ``None`` (an unknown/absent release) collapses to a condition
            that never matches; an undated release is not ``None`` (it
            ranks as the latest).
        item_start_col: Item's start-release ID column.
        item_end_col: Item's end-release ID column.

    Returns:
        SQLAlchemy boolean expression.
    """
    if ref_sort_order is None:
        return and_(item_start_col.is_(None), item_start_col.isnot(None))

    start_ids = release_ids_for_sort_order(sort_orders, le=ref_sort_order)
    end_ids = release_ids_for_sort_order(sort_orders, gt=ref_sort_order)
    # A row ending at an "always latest" release (undated or
    # non-chronological) is still open even when queried at that release.
    perpetual_ids = release_ids_for_sort_order(
        sort_orders, ge=compute_sort_order(None, None)
    )
    return and_(
        item_start_col.in_(start_ids),
        or_(
            item_end_col.is_(None),
            item_end_col.in_(end_ids),
            item_end_col.in_(perpetual_ids),
        ),
    )
