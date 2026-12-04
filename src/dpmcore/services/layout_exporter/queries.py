"""Batch query functions for the table layout exporter.

All functions take a SQLAlchemy session as first argument and return
raw ORM objects or lightweight tuples. Processing logic lives in
processing.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy.orm import Session

from dpmcore.orm.query_utils import chunked_in
from dpmcore.orm.release_sort_order import (
    compute_sort_order,
    load_release_sort_orders,
)
from dpmcore.services.layout_exporter.models import (
    DimensionMember,
    Enumeration,
    EnumValue,
    ReleaseWindow,
)

# Sort-order bounds for an open-ended release window. ``_LATEST`` is the
# sentinel an undated (working) release carries, so a window ending at
# one is as open as a window with no end at all.
_EARLIEST = -1
_LATEST = compute_sort_order(None, None)

if TYPE_CHECKING:
    pass


def load_module_table_versions(
    session: Session,
    module_code: str,
    release_code: Optional[str] = None,
) -> list[Any]:
    """Load all TableVersions for a given module version code.

    The tables are the composition of the single module version the
    export reads, resolved by :func:`load_module_version`. Where more
    than one version of the code is open at the release — a draft
    started in a working release alongside the adopted one — the union
    of their compositions would mix tables that were never reportable
    together and would render a table composed by both of them twice.

    The ``release_code`` filter is a *range* query (any module version
    whose validity window covers the resolved release), consistent
    with the rest of the codebase. When ``release_code`` is omitted,
    only currently-active module versions (``end_release_id IS NULL``)
    are considered.

    Args:
        session: SQLAlchemy session.
        module_code: Module version code (e.g. ``"FINREP9"``).
        release_code: Optional release code (e.g. ``"4.2"``). Resolved
            via :class:`Release.code`; raises ``ValueError`` if the
            code does not match any release.

    Returns:
        TableVersion ORM objects ordered by module composition order.
    """
    from dpmcore.orm.packaging import ModuleVersionComposition
    from dpmcore.orm.rendering import TableVersion

    module_version = load_module_version(session, module_code, release_code)
    if module_version is None:
        return []

    q = (
        session.query(TableVersion)
        .join(
            ModuleVersionComposition,
            ModuleVersionComposition.table_vid == TableVersion.table_vid,
        )
        .filter(
            ModuleVersionComposition.module_vid == module_version.module_vid,
        )
        .order_by(ModuleVersionComposition.order)
    )
    return q.all()


def load_module_version(
    session: Session,
    module_code: str,
    release_code: Optional[str] = None,
) -> Optional[Any]:
    """Load the ModuleVersion the export reads: tables and window.

    Should more than one version of the code be open at the release —
    a draft started in a working release alongside the adopted one —
    the latest-starting one wins, so the export shows the module as it
    is being edited. This is the opposite of
    ``ModelQueries._resolve_current_table_vids``, which keeps the
    adopted version on purpose: a DPM-XL scope must not resolve
    against content that was never released, while this exporter is
    aimed at the dictionary under construction (it fills in the cells
    whose variables have not been generated yet). Ties break on
    ``module_vid`` so the choice stays deterministic.

    Args:
        session: SQLAlchemy session.
        module_code: Module version code (e.g. ``"FINREP9"``).
        release_code: Optional release code.
    """
    from dpmcore.dpm_xl.utils.filters import (
        filter_by_release,
        resolve_release_id,
    )
    from dpmcore.orm.packaging import ModuleVersion

    release_id = resolve_release_id(session, release_code=release_code)

    q = session.query(ModuleVersion).filter(ModuleVersion.code == module_code)
    q = filter_by_release(
        q,
        start_col=ModuleVersion.start_release_id,
        end_col=ModuleVersion.end_release_id,
        release_id=release_id,
        active_only_fallback=True,
    )

    versions = q.all()
    if len(versions) <= 1:
        return versions[0] if versions else None
    sort_orders = load_release_sort_orders(session)
    return max(
        versions,
        key=lambda mv: (
            sort_orders.get(mv.start_release_id, _EARLIEST),
            mv.module_vid,
        ),
    )


def load_table_version(
    session: Session,
    table_code: str,
    release_code: Optional[str] = None,
) -> Optional[Any]:
    """Load a single TableVersion by code.

    The ``release_code`` filter is a *range* query: any TableVersion
    whose validity window covers the resolved release matches. When
    omitted, only currently-active table versions are considered.

    Args:
        session: SQLAlchemy session.
        table_code: Table code (e.g. ``"F_01.01"``).
        release_code: Optional release code; raises ``ValueError`` if
            the code does not match any release.
    """
    from dpmcore.dpm_xl.utils.filters import (
        filter_by_release,
        resolve_release_id,
    )
    from dpmcore.orm.rendering import TableVersion

    release_id = resolve_release_id(session, release_code=release_code)

    q = session.query(TableVersion).filter(TableVersion.code == table_code)
    q = filter_by_release(
        q,
        start_col=TableVersion.start_release_id,
        end_col=TableVersion.end_release_id,
        release_id=release_id,
        active_only_fallback=True,
    )

    return q.first()


def load_child_table_versions(
    session: Session,
    abstract_table_id: int,
    release_code: Optional[str] = None,
) -> list[Any]:
    """Load the TableVersions an abstract table groups.

    An abstract table has no headers or cells of its own: its layout
    is that of its children, the tables whose ``abstract_table_id``
    points at it. The same code can belong to more than one table over
    time, so the children are filtered by release exactly like
    :func:`load_table_version`.

    Args:
        session: SQLAlchemy session.
        abstract_table_id: ``Table.table_id`` of the abstract table.
        release_code: Optional release code; when omitted, only
            currently-active table versions are considered.

    Returns:
        TableVersion ORM objects ordered by code.
    """
    from dpmcore.dpm_xl.utils.filters import (
        filter_by_release,
        resolve_release_id,
    )
    from dpmcore.orm.rendering import TableVersion

    release_id = resolve_release_id(session, release_code=release_code)

    q = session.query(TableVersion).filter(
        TableVersion.abstract_table_id == abstract_table_id,
    )
    q = filter_by_release(
        q,
        start_col=TableVersion.start_release_id,
        end_col=TableVersion.end_release_id,
        release_id=release_id,
        active_only_fallback=True,
    )
    return q.order_by(TableVersion.code, TableVersion.table_vid).all()


def load_headers(
    session: Session,
    table_vid: int,
) -> list[tuple[Any, ...]]:
    """Load all headers for a table version.

    Returns list of (TableVersionHeader, Header, HeaderVersion) tuples
    in a single query with JOINs.
    """
    from dpmcore.orm.rendering import (
        Header,
        HeaderVersion,
        TableVersionHeader,
    )

    rows = (
        session.query(TableVersionHeader, Header, HeaderVersion)
        .join(Header, Header.header_id == TableVersionHeader.header_id)
        .join(
            HeaderVersion,
            HeaderVersion.header_vid == TableVersionHeader.header_vid,
        )
        .filter(TableVersionHeader.table_vid == table_vid)
        .all()
    )
    return [tuple(r) for r in rows]


def load_cells(
    session: Session,
    table_vid: int,
) -> list[tuple[Any, ...]]:
    """Load all cells for a table version.

    Returns list of (TableVersionCell, Cell) tuples.
    """
    from dpmcore.orm.rendering import Cell, TableVersionCell

    rows = (
        session.query(TableVersionCell, Cell)
        .join(Cell, Cell.cell_id == TableVersionCell.cell_id)
        .filter(TableVersionCell.table_vid == table_vid)
        .all()
    )
    return [tuple(r) for r in rows]


# ------------------------------------------------------------------ #
# Release-windowed code lookups
# ------------------------------------------------------------------ #


def _pick_in_window(
    rows: list[tuple[Any, int, Optional[int], Any]],
    sort_orders: dict[int, int],
    window: ReleaseWindow,
    floor: Optional[int] = None,
) -> dict[Any, Any]:
    """Choose one version of each versioned row for a release window.

    ``rows`` are ``(key, start_release_id, end_release_id, payload)``
    tuples — ItemCategory and PropertyCategory rows, which carry a code
    that can change from one release to the next.

    Of the versions whose start release falls inside the window, the
    latest one wins: a member recoded halfway through a module
    version's life is reported under its new code. When no version
    starts inside the window, the one in force when the window opened
    is used. Versions that had already ended by then, and versions that
    only start after the window closes, are ignored.

    A window that closes by *floor* -- the glossary's first release,
    see :func:`~dpmcore.dpm_xl.utils.filters.load_glossary_sort_orders`
    -- predates
    every row, so it is read as of the floor instead: DPM 4.4 has module
    versions back to release 2.0, but no glossary row before 3.4.

    Releases are ordered by date, not by ID (see
    :mod:`dpmcore.orm.release_sort_order`); ties on the "latest"
    sentinel break by release ID so the choice stays deterministic.

    Returns {key: payload}.
    """
    window_start = (
        sort_orders.get(window.start_release_id, _EARLIEST)
        if window.start_release_id is not None
        else _EARLIEST
    )
    # Release windows are half-open: a version ending at release R is
    # already gone at R. ``None`` is an open end — no upper bound at all,
    # so a version starting at an undated working release still counts.
    window_end = (
        sort_orders.get(window.end_release_id)
        if window.end_release_id is not None
        else None
    )
    # A window ending at an undated (working) release is as open as one
    # with no end at all: rows introduced *in* that release carry the
    # same "latest" sentinel as its start, so an upper bound here would
    # exclude them from the very release the window reaches. This is the
    # same exception ``filter_by_release`` makes via its perpetual IDs.
    if window_end == _LATEST:
        window_end = None
    # Read a window that is over by the floor at the floor itself. Sort
    # orders are distinct date ordinals, so ``floor + 1`` admits the
    # rows starting at the floor and no later one.
    if floor is not None and window_end is not None and window_end <= floor:
        window_start, window_end = floor, floor + 1

    best: dict[Any, tuple[int, int]] = {}
    chosen: dict[Any, Any] = {}
    for key, start_id, end_id, payload in rows:
        start = sort_orders.get(start_id)
        if start is None:
            continue
        if window_end is not None and start >= window_end:
            continue
        if (
            end_id is not None
            and sort_orders.get(end_id, _LATEST) <= window_start
        ):
            continue
        rank = (start, start_id)
        if key in best and best[key] >= rank:
            continue
        best[key] = rank
        chosen[key] = payload
    return chosen


def _pick_glossary_rows(
    session: Session,
    rows: list[tuple[Any, int, Optional[int], Any]],
    window: ReleaseWindow,
) -> dict[Any, Any]:
    """:func:`_pick_in_window` for glossary rows, floored at the glossary."""
    from dpmcore.dpm_xl.utils.filters import load_glossary_sort_orders

    sort_orders, floor = load_glossary_sort_orders(session)
    return _pick_in_window(rows, sort_orders, window, floor)


def _load_dimension_codes(
    session: Session,
    property_ids: set[int],
    window: ReleaseWindow,
) -> dict[int, str]:
    """Load DimensionCode for properties.

    DimensionCode = ItemCategory.Code where Item IS the Property
    and Category.Code = '_PR', read at *window*.

    Returns {property_id: dimension_code}.
    """
    if not property_ids:
        return {}

    from dpmcore.orm.glossary import Category, ItemCategory

    base = (
        session.query(
            ItemCategory.item_id,
            ItemCategory.start_release_id,
            ItemCategory.end_release_id,
            ItemCategory.code,
        )
        .join(Category, Category.category_id == ItemCategory.category_id)
        .filter(Category.code == "_PR")
    )
    rows = chunked_in(base, ItemCategory.item_id, property_ids)
    picked = _pick_glossary_rows(
        session, [(r[0], r[1], r[2], r[3]) for r in rows], window
    )
    return {item_id: code for item_id, code in picked.items() if code}


def _load_member_codes(
    session: Session,
    item_ids: set[int],
    domain_category_ids: set[int],
    window: ReleaseWindow,
) -> dict[tuple[int, int], str]:
    """Load MemberCode for member items, per domain, read at *window*.

    MemberCode = ItemCategory.Code where CategoryID matches the domain
    the dimension is typed on — or, when that domain is a
    *super-category*, one of the categories composing it, which is
    where ``ItemCategory`` actually files the member (#359).

    Keyed by ``(item_id, domain_category_id)`` rather than by item
    alone: the export spans many domains at once, and the same item can
    be filed in two of them, so a per-item key silently hands one
    domain's code to another domain's member.

    Returns {(item_id, domain_category_id): member_code}.
    """
    if not item_ids or not domain_category_ids:
        return {}

    from dpmcore.orm.supercategories import (
        domain_search_order,
        load_supercategory_members,
    )

    members_by_domain = load_supercategory_members(
        session, domain_category_ids, release_id=None
    )
    # Which domains a filing category can answer for: itself, plus every
    # super-category that composes it.
    domains_by_filing: dict[int, set[int]] = {
        domain: {domain} for domain in domain_category_ids
    }
    for domain, members in members_by_domain.items():
        for member in members:
            domains_by_filing.setdefault(member, set()).add(domain)

    filed_by_item = _load_filed_codes(
        session,
        item_ids,
        set(domains_by_filing),
        window,
    )

    codes: dict[tuple[int, int], str] = {}
    for item_id, filed in filed_by_item.items():
        candidates = {
            domain
            for category_id in filed
            for domain in domains_by_filing.get(category_id, ())
        }
        for domain in candidates:
            for category_id in domain_search_order(domain, members_by_domain):
                # A filing without a code names nothing, so the search
                # goes on to the categories composing the domain.
                entry = filed.get(category_id)
                if entry is not None and entry[0]:
                    codes[(item_id, domain)] = entry[0]
                    break
    return codes


def _load_filed_codes(
    session: Session,
    item_ids: set[int],
    filing_category_ids: set[int],
    window: ReleaseWindow,
) -> dict[int, dict[int, tuple[str, str]]]:
    """Read each item's code and signature in every category it is filed in.

    One version of each ``(item, category)`` pair survives — the one in
    force at *window* — so an item recoded during the exported version's
    life is reported under the code it carries there.

    A filing with no code of its own is kept: the row still says the
    item belongs to that category, and it usually carries a signature
    naming it (EBA files NAMIBIA under ``GA`` with a null code and the
    signature ``eba_GA:NA``). Callers that need a code skip those.

    Returns {item_id: {category_id: (code, signature)}}.
    """
    from dpmcore.orm.glossary import ItemCategory

    # Match the filing category in Python rather than via a second
    # ``IN (...)`` so the chunked statement binds only the item-id batch
    # and never approaches SQL Server's 2,100-parameter cap, however
    # many domains the export spans. ``category_id`` is already
    # selected, so this is the same predicate moved off SQL.
    base = session.query(
        ItemCategory.item_id,
        ItemCategory.category_id,
        ItemCategory.start_release_id,
        ItemCategory.end_release_id,
        ItemCategory.code,
        ItemCategory.signature,
    )
    rows = [
        r
        for r in chunked_in(base, ItemCategory.item_id, item_ids)
        if r[1] in filing_category_ids
    ]
    picked = _pick_glossary_rows(
        session,
        [((r[0], r[1]), r[2], r[3], (r[4], r[5] or "")) for r in rows],
        window,
    )
    filed: dict[int, dict[int, tuple[str, str]]] = {}
    for (item_id, category_id), (code, signature) in picked.items():
        filed.setdefault(item_id, {})[category_id] = (code or "", signature)
    return filed


def _load_property_categories(
    session: Session,
    property_ids: set[int],
    window: ReleaseWindow,
) -> dict[int, tuple[int, str]]:
    """Load the domain each property belongs to, read at *window*.

    Returns {property_id: (category_id, category_code)}.
    """
    if not property_ids:
        return {}

    from dpmcore.orm.glossary import Category, PropertyCategory

    base = session.query(
        PropertyCategory.property_id,
        PropertyCategory.start_release_id,
        PropertyCategory.end_release_id,
        PropertyCategory.category_id,
        Category.code,
    ).outerjoin(
        Category,
        Category.category_id == PropertyCategory.category_id,
    )
    rows = chunked_in(base, PropertyCategory.property_id, property_ids)
    return _pick_glossary_rows(
        session, [(r[0], r[1], r[2], (r[3], r[4] or "")) for r in rows], window
    )


# ------------------------------------------------------------------ #
# Categorisation loading
# ------------------------------------------------------------------ #


def load_categorisations(
    session: Session,
    context_ids: set[int],
    window: ReleaseWindow,
) -> dict[int, list[DimensionMember]]:
    """Batch-load dimensional categorisations for a set of context IDs.

    Codes are read at *window* — the release window of the version
    being exported.

    Returns {context_id: [DimensionMember, ...]}.
    """
    if not context_ids:
        return {}

    from sqlalchemy.orm import aliased

    from dpmcore.orm.glossary import (
        ContextComposition,
        Item,
        Property,
    )
    from dpmcore.orm.infrastructure import DataType

    DimItem = aliased(Item, name="dim_item")
    MemberItem = aliased(Item, name="member_item")

    base = (
        session.query(
            ContextComposition.context_id,
            ContextComposition.property_id,
            DimItem.name,  # dimension label
            ContextComposition.item_id,  # member item id
            MemberItem.name,  # member label
            DataType.code,  # data type code
        )
        .join(DimItem, DimItem.item_id == ContextComposition.property_id)
        .outerjoin(
            MemberItem,
            MemberItem.item_id == ContextComposition.item_id,
        )
        .outerjoin(
            Property,
            Property.property_id == ContextComposition.property_id,
        )
        .outerjoin(DataType, DataType.data_type_id == Property.data_type_id)
    )
    rows = chunked_in(base, ContextComposition.context_id, context_ids)

    # Collect IDs for code lookups
    prop_ids: set[int] = set()
    member_item_ids: set[int] = set()
    for row in rows:
        prop_ids.add(row[1])
        if row[3]:
            member_item_ids.add(row[3])

    domains = _load_property_categories(session, prop_ids, window)
    # ``PropertyCategory.category_id`` is nullable, and so is
    # ``ItemCategory.category_id``: letting ``None`` into the domain
    # set would make ``_load_member_codes`` match uncategorised rows
    # and file their codes under a domain no lookup below can name.
    domain_cat_ids = {cat_id for cat_id, _code in domains.values() if cat_id}
    dim_codes = _load_dimension_codes(session, prop_ids, window)
    member_codes = _load_member_codes(
        session,
        member_item_ids,
        domain_cat_ids,
        window,
    )

    result: dict[int, list[DimensionMember]] = {}
    for row in rows:
        ctx_id = row[0]
        cat_id, domain_code = domains.get(row[1], (0, ""))
        dm = DimensionMember(
            property_id=row[1],
            dimension_label=row[2] or "",
            dimension_code=dim_codes.get(row[1], ""),
            domain_code=domain_code,
            member_label=row[4] or "",
            member_code=(
                member_codes.get((row[3], cat_id), "")
                if row[3] and cat_id
                else ""
            ),
            data_type_code=row[5] or "",
        )
        result.setdefault(ctx_id, []).append(dm)

    return result


def load_property_as_categorisation(
    session: Session,
    property_ids: set[int],
    window: ReleaseWindow,
) -> dict[int, DimensionMember]:
    """Load categorisation info for headers that use property_id directly.

    Some headers (typically columns) reference a property_id instead of
    a context_id. The property IS the member (e.g., 'Carrying amount').
    Codes are read at *window*.
    """
    if not property_ids:
        return {}

    from dpmcore.orm.glossary import Item, Property
    from dpmcore.orm.infrastructure import DataType

    base = (
        session.query(
            Item.item_id,
            Item.name,  # member label (e.g., "Carrying amount")
            DataType.code,  # data type code
        )
        .join(Property, Property.property_id == Item.item_id)
        .outerjoin(DataType, DataType.data_type_id == Property.data_type_id)
    )
    rows = chunked_in(base, Item.item_id, property_ids)

    domains = _load_property_categories(session, property_ids, window)
    # Load member codes: for "Main Property", the property itself
    # IS the member, so its code in category '_PR' is the
    # member_code (e.g., qCCB)
    dim_codes = _load_dimension_codes(session, property_ids, window)

    result: dict[int, DimensionMember] = {}
    for row in rows:
        _cat_id, domain_code = domains.get(row[0], (0, ""))
        result[row[0]] = DimensionMember(
            property_id=row[0],
            dimension_label="Main Property",
            dimension_code="ATY",
            domain_code=domain_code,
            member_label=row[1] or "",
            member_code=dim_codes.get(row[0], ""),
            data_type_code=row[2] or "",
        )

    return result


def load_dp_categorisations(
    session: Session,
    variable_vids: set[int],
    window: ReleaseWindow,
) -> dict[int, list[DimensionMember]]:
    """Load dimensional categorisations for data point variables.

    Codes are read at *window*.

    Returns {variable_vid: [DimensionMember, ...]}.
    """
    if not variable_vids:
        return {}

    from sqlalchemy.orm import aliased

    from dpmcore.orm.glossary import (
        ContextComposition,
        Item,
        Property,
    )
    from dpmcore.orm.infrastructure import DataType
    from dpmcore.orm.variables import VariableVersion

    DimItem = aliased(Item, name="dim_item")
    MemberItem = aliased(Item, name="member_item")

    base = (
        session.query(
            VariableVersion.variable_vid,
            ContextComposition.property_id,
            DimItem.name,  # dimension label
            ContextComposition.item_id,  # member item id
            MemberItem.name,  # member label
            DataType.code,  # data type code
        )
        .join(
            ContextComposition,
            ContextComposition.context_id == VariableVersion.context_id,
        )
        .join(DimItem, DimItem.item_id == ContextComposition.property_id)
        .outerjoin(
            MemberItem,
            MemberItem.item_id == ContextComposition.item_id,
        )
        .outerjoin(
            Property,
            Property.property_id == ContextComposition.property_id,
        )
        .outerjoin(DataType, DataType.data_type_id == Property.data_type_id)
    )
    rows = chunked_in(base, VariableVersion.variable_vid, variable_vids)

    # Collect IDs for code lookups
    prop_ids: set[int] = set()
    member_item_ids: set[int] = set()
    for row in rows:
        prop_ids.add(row[1])
        if row[3]:
            member_item_ids.add(row[3])

    domains = _load_property_categories(session, prop_ids, window)
    # ``PropertyCategory.category_id`` is nullable, and so is
    # ``ItemCategory.category_id``: letting ``None`` into the domain
    # set would make ``_load_member_codes`` match uncategorised rows
    # and file their codes under a domain no lookup below can name.
    domain_cat_ids = {cat_id for cat_id, _code in domains.values() if cat_id}
    dim_codes = _load_dimension_codes(session, prop_ids, window)
    member_codes = _load_member_codes(
        session,
        member_item_ids,
        domain_cat_ids,
        window,
    )

    result: dict[int, list[DimensionMember]] = {}
    for row in rows:
        vvid = row[0]
        cat_id, domain_code = domains.get(row[1], (0, ""))
        dm = DimensionMember(
            property_id=row[1],
            dimension_label=row[2] or "",
            dimension_code=dim_codes.get(row[1], ""),
            domain_code=domain_code,
            member_label=row[3] or "" if not row[4] else row[4],
            member_code=(
                member_codes.get((row[3], cat_id), "")
                if row[3] and cat_id
                else ""
            ),
            data_type_code=row[5] or "",
        )
        result.setdefault(vvid, []).append(dm)

    return result


def load_subcategory_info(
    session: Session,
    subcategory_vids: set[int],
) -> dict[int, tuple[str, str, str]]:
    """Load SubCategory info for headers with a SubCategoryVID.

    Returns {subcategory_vid: (subcat_code, subcat_description, cat_code)}.
    """
    if not subcategory_vids:
        return {}

    from dpmcore.orm.glossary import Category, SubCategory, SubCategoryVersion

    base = (
        session.query(
            SubCategoryVersion.subcategory_vid,
            SubCategory.code,
            SubCategory.description,
            Category.code,
            SubCategory.name,
        )
        .join(
            SubCategory,
            SubCategory.subcategory_id == SubCategoryVersion.subcategory_id,
        )
        .join(Category, Category.category_id == SubCategory.category_id)
    )
    rows = chunked_in(
        base, SubCategoryVersion.subcategory_vid, subcategory_vids
    )
    # Prefer description over name (some subcategories only have one populated)
    return {r[0]: (r[1] or "", r[2] or r[4] or "", r[3] or "") for r in rows}


def load_key_variable_property_ids(
    session: Session,
    variable_vids: set[int],
) -> dict[int, int]:
    """Load property_id for each key variable VID.

    Returns {variable_vid: property_id}.
    """
    if not variable_vids:
        return {}

    from dpmcore.orm.variables import VariableVersion

    base = session.query(
        VariableVersion.variable_vid, VariableVersion.property_id
    )
    rows = chunked_in(base, VariableVersion.variable_vid, variable_vids)
    return {r[0]: r[1] for r in rows if r[1]}


def load_property_info(
    session: Session,
    property_ids: set[int],
) -> dict[int, tuple[str, str]]:
    """Load data type code and name for a set of properties.

    The variable-free counterpart of :func:`load_variable_info`: a cell
    whose variable has not been generated yet still knows its property
    through the header bounding it.

    Returns {property_id: (data_type_code, property_name)}.
    """
    if not property_ids:
        return {}

    from dpmcore.orm.glossary import Item, Property
    from dpmcore.orm.infrastructure import DataType

    base = (
        session.query(
            Property.property_id,
            DataType.code,
            Item.name,
        )
        .outerjoin(DataType, DataType.data_type_id == Property.data_type_id)
        .outerjoin(Item, Item.item_id == Property.property_id)
    )
    rows = chunked_in(base, Property.property_id, property_ids)
    return {r[0]: (r[1] or "", r[2] or "") for r in rows}


def load_variable_info(
    session: Session,
    variable_vids: set[int],
) -> dict[int, tuple[int, str, str]]:
    """Load VariableID, data type code, and property name.

    Returns {variable_vid: (variable_id, data_type_code, property_name)}.
    property_name is used for enumeration ('e') type cells to show [domain].
    """
    if not variable_vids:
        return {}

    from dpmcore.orm.glossary import Item, Property
    from dpmcore.orm.infrastructure import DataType
    from dpmcore.orm.variables import VariableVersion

    base = (
        session.query(
            VariableVersion.variable_vid,
            VariableVersion.variable_id,
            DataType.code,
            Item.name,
        )
        .outerjoin(
            Property,
            Property.property_id == VariableVersion.property_id,
        )
        .outerjoin(DataType, DataType.data_type_id == Property.data_type_id)
        .outerjoin(Item, Item.item_id == VariableVersion.property_id)
    )
    rows = chunked_in(base, VariableVersion.variable_vid, variable_vids)
    return {r[0]: (r[1], r[2] or "", r[3] or "") for r in rows}


def load_enumerations(
    session: Session,
    subcategory_vids: set[int],
    window: ReleaseWindow,
) -> dict[int, Enumeration]:
    """Load the allowed values of a set of SubCategoryVersions.

    A SubCategoryVersion is the hierarchy that restricts which members
    of a domain may be reported: for an enumerated variable it *is* the
    list of possible values. Items are returned in hierarchy order,
    each with the depth of its position in the parent/child tree.

    A member's code and signature are versioned: the same item is
    ``eba_CU:x7`` up to release 4.2 and ``eba_CU:qx2015`` from 4.2 on.
    They are therefore read at *window* and not from the
    currently-active row. Items with no ``ItemCategory`` row in the
    parent category there are dropped: they carry no code in it.

    Args:
        session: SQLAlchemy session.
        subcategory_vids: Hierarchies to load.
        window: Release window of the version being exported.

    Returns {subcategory_vid: Enumeration}.
    """
    if not subcategory_vids:
        return {}

    from dpmcore.orm.glossary import (
        Category,
        Item,
        SubCategory,
        SubCategoryItem,
        SubCategoryVersion,
    )
    from dpmcore.orm.supercategories import load_supercategory_members

    info_base = (
        session.query(
            SubCategoryVersion.subcategory_vid,
            SubCategory.code,
            SubCategory.name,
            Category.category_id,
            Category.code,
        )
        .join(
            SubCategory,
            SubCategory.subcategory_id == SubCategoryVersion.subcategory_id,
        )
        .join(Category, Category.category_id == SubCategory.category_id)
    )
    info_rows = chunked_in(
        info_base,
        SubCategoryVersion.subcategory_vid,
        subcategory_vids,
    )
    if not info_rows:
        return {}

    # SubCategoryItem rows in hierarchy order. The ORDER BY survives
    # chunking because each subcategory_vid falls entirely within one
    # chunk (the chunk column is subcategory_vid).
    item_base = (
        session.query(
            SubCategoryItem.subcategory_vid,
            SubCategoryItem.item_id,
            SubCategoryItem.parent_item_id,
            Item.name,
        )
        .join(Item, Item.item_id == SubCategoryItem.item_id)
        .order_by(SubCategoryItem.subcategory_vid, SubCategoryItem.order)
    )
    item_rows = chunked_in(
        item_base,
        SubCategoryItem.subcategory_vid,
        subcategory_vids,
    )

    # Item codes are per (item, filing category), and the category a
    # hierarchy hangs from is not always the one filing its items: a
    # super-category draws them from the categories composing it, so
    # those are searched too, the domain's own first (#359).
    category_ids = {row[3] for row in info_rows if row[3]}
    item_ids = {row[1] for row in item_rows}
    members_by_domain = load_supercategory_members(
        session,
        category_ids,
        release_id=None,
    )
    filing_category_ids = set(category_ids).union(*members_by_domain.values())
    filed_by_item = _load_filed_codes(
        session,
        item_ids,
        filing_category_ids,
        window,
    )
    # A member filed in a composing category names itself with that
    # category's code, not the super-category's, so the codes of the
    # categories reached through a composition are needed as well. None
    # is loaded when no hierarchy hangs from a super-category.
    category_codes = {row[3]: row[4] or "" for row in info_rows if row[3]}
    category_codes.update(
        _load_category_codes(session, filing_category_ids - category_ids),
    )

    result: dict[int, Enumeration] = {
        row[0]: Enumeration(
            subcategory_vid=row[0],
            code=row[1] or "",
            name=row[2] or "",
            category_code=row[4] or "",
        )
        for row in info_rows
    }
    cat_by_svid: dict[int, int] = {row[0]: row[3] for row in info_rows}

    # Depth comes from the parent chain; parents always precede their
    # children in hierarchy order, so a single pass suffices.
    depths: dict[tuple[int, int], int] = {}
    for svid, item_id, parent_item_id, name in item_rows:
        depth = (
            depths.get((svid, parent_item_id), -1) + 1 if parent_item_id else 0
        )
        depths[(svid, item_id)] = depth
        enum = result.get(svid)
        filed = _filed_in_domain(
            filed_by_item.get(item_id, {}),
            cat_by_svid.get(svid, 0),
            members_by_domain,
        )
        if enum is None or filed is None:
            continue
        category_id, (code, signature) = filed
        enum.values.append(
            EnumValue(
                code=code,
                label=name or "",
                depth=depth,
                signature=signature,
                category_code=category_codes.get(category_id, ""),
            ),
        )

    return result


def _filed_in_domain(
    filed: dict[int, tuple[str, str]],
    category_id: int,
    members_by_domain: dict[int, set[int]],
) -> Optional[tuple[int, tuple[str, str]]]:
    """The filing of an item that names it for *category_id*.

    The domain's own category is searched first, then the categories
    composing it, so an item filed in both keeps the domain's own code.

    Returns ``(filing_category_id, (code, signature))``, or ``None``
    when the item is filed in no category the domain reaches: it is
    then none of the domain's values.
    """
    from dpmcore.orm.supercategories import domain_search_order

    for filing_category_id in domain_search_order(
        category_id,
        members_by_domain,
    ):
        entry = filed.get(filing_category_id)
        if entry is not None:
            return filing_category_id, entry
    return None


def _load_category_codes(
    session: Session,
    category_ids: set[int],
) -> dict[int, str]:
    """Read ``{category_id: code}`` for a set of categories."""
    if not category_ids:
        return {}

    from dpmcore.orm.glossary import Category

    base = session.query(Category.category_id, Category.code)
    rows = chunked_in(base, Category.category_id, category_ids)
    return {row[0]: row[1] or "" for row in rows}
