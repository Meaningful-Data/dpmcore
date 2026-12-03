"""Tests for reading the glossary at releases older than it (#495).

In DPM 4.4, tables and modules reach back to release 2.0, but no
glossary row starts before 3.4. A release older than the glossary's
first release reads it as of that first release.

Seed model, releases in date order:

    1 "2.0"   2020   older than the glossary
    2 "3.3"   2021   older than the glossary
    3 "3.4"   2022   the glossary's first release (the floor)
    4 "3.5"   2023
    9 "Playground" -- a working release with EBA's 1970 placeholder
      date; it ranks as the latest, so it must not lower the floor.

    Item 10 is coded ``OLD`` from 3 to 4 and ``NEW`` from 4 on.
    Item 11 is coded ``DRAFT`` from the working release on.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import dpmcore.orm  # noqa: F401  — ensure all models are loaded
from dpmcore.dpm_xl.utils.filters import (
    clamp_to_glossary,
    filter_by_release,
    load_glossary_sort_orders,
    release_window_conditions,
)
from dpmcore.orm.base import Base
from dpmcore.orm.glossary import ItemCategory
from dpmcore.orm.infrastructure import Release
from dpmcore.orm.release_sort_order import load_release_sort_orders


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    s = Session(bind=engine)
    s.add_all(
        [
            Release(release_id=1, code="2.0", date=date(2020, 1, 1)),
            Release(release_id=2, code="3.3", date=date(2021, 1, 1)),
            Release(release_id=3, code="3.4", date=date(2022, 1, 1)),
            Release(release_id=4, code="3.5", date=date(2023, 1, 1)),
            Release(
                release_id=9,
                code="Playground",
                date=date(1970, 1, 1),
                type="playground",
            ),
        ]
    )
    s.add_all(
        ItemCategory(
            item_id=item_id,
            code=code,
            signature=f"x:{code}",
            start_release_id=start,
            end_release_id=end,
        )
        for item_id, code, start, end in [
            (10, "OLD", 3, 4),
            (10, "NEW", 4, None),
            (11, "DRAFT", 9, None),
        ]
    )
    s.commit()
    yield s
    s.close()


def _codes(session, release_id, glossary=True):
    query = filter_by_release(
        session.query(ItemCategory.code),
        start_col=ItemCategory.start_release_id,
        end_col=ItemCategory.end_release_id,
        release_id=release_id,
        active_only_fallback=True,
        glossary=glossary,
    )
    return sorted(code for (code,) in query)


class TestGlossaryFloor:
    def test_it_is_the_earliest_start_release(self, session):
        sort_orders, floor = load_glossary_sort_orders(session)

        assert floor == sort_orders[3]

    def test_the_sort_orders_are_the_usual_ones(self, session):
        sort_orders, _ = load_glossary_sort_orders(session)

        assert sort_orders == load_release_sort_orders(session)

    def test_a_working_release_does_not_lower_it(self, session):
        """Playground's 1970 date is a placeholder: it ranks as latest."""
        session.query(ItemCategory).filter(ItemCategory.item_id == 10).delete()
        session.commit()
        sort_orders, floor = load_glossary_sort_orders(session)

        assert floor == sort_orders[9]

    def test_an_unknown_start_release_is_ignored(self, session):
        session.add(
            ItemCategory(item_id=12, code="ORPHAN", start_release_id=77)
        )
        session.commit()
        sort_orders, floor = load_glossary_sort_orders(session)

        assert floor == sort_orders[3]

    def test_an_empty_glossary_has_none(self, session):
        session.query(ItemCategory).delete()
        session.commit()

        assert load_glossary_sort_orders(session)[1] is None


class TestClampToGlossary:
    def test_an_older_release_is_raised_to_the_floor(self):
        assert clamp_to_glossary(10, 30) == 30

    def test_the_floor_and_later_releases_are_kept(self):
        assert clamp_to_glossary(30, 30) == 30
        assert clamp_to_glossary(40, 30) == 40

    def test_an_empty_glossary_clamps_nothing(self):
        assert clamp_to_glossary(10, None) == 10


class TestGlossaryWindow:
    @pytest.mark.parametrize("release_id", [1, 2])
    def test_an_older_release_reads_the_first_one(self, session, release_id):
        assert _codes(session, release_id) == _codes(session, 3) == ["OLD"]

    def test_a_later_release_is_unchanged(self, session):
        assert _codes(session, 4) == _codes(session, 4, glossary=False)
        assert _codes(session, 4) == ["NEW"]

    def test_the_working_release_is_unchanged(self, session):
        assert _codes(session, 9) == _codes(session, 9, glossary=False)
        assert _codes(session, 9) == ["DRAFT", "NEW"]

    def test_no_release_is_unchanged(self, session):
        assert _codes(session, None) == _codes(session, None, glossary=False)

    def test_other_windows_keep_the_requested_release(self, session):
        assert _codes(session, 1, glossary=False) == []

    def test_an_unknown_release_still_raises(self, session):
        with pytest.raises(ValueError, match="has no sort_order"):
            _codes(session, 42)

    def test_every_window_of_a_batch_is_clamped(self, session):
        window = (ItemCategory.start_release_id, ItemCategory.end_release_id)
        conditions = release_window_conditions(
            session, [window, window], 1, glossary=True
        )

        for condition in conditions:
            codes = session.query(ItemCategory.code).filter(condition)
            assert [code for (code,) in codes] == ["OLD"]

    def test_the_floor_costs_no_extra_query(self, session):
        """It is read by the statement that loads the release order."""
        from sqlalchemy import event

        statements: list[str] = []
        engine = session.get_bind()

        def record(conn, cursor, statement, params, context, executemany):
            statements.append(statement)

        window = (ItemCategory.start_release_id, ItemCategory.end_release_id)
        event.listen(engine, "before_cursor_execute", record)
        try:
            release_window_conditions(session, [window], 1, glossary=True)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert len(statements) == 1


class TestDataDictionaryItems:
    """The data dictionary's item lookups read the same way."""

    def test_signatures_at_an_older_release(self, session):
        from dpmcore.services.data_dictionary import DataDictionaryService

        service = DataDictionaryService(session)

        assert service.get_all_item_signatures(release_code="2.0") == ["x:OLD"]

    def test_item_categories_at_an_older_release(self, session):
        from dpmcore.services.data_dictionary import DataDictionaryService

        service = DataDictionaryService(session)

        assert service.get_item_categories(release_code="2.0") == [
            ("OLD", "x:OLD")
        ]
