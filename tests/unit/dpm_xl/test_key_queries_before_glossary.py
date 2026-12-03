"""Open keys and key components at releases older than the glossary.

DPM 4.4 has tables and modules back to release 2.0, but no glossary row
before 3.4 (#495). ``ViewOpenKeysQuery`` backs the ``1-5`` check, and
``ViewKeyComponentsQuery`` a table's key components; both must read the
glossary as of its first release, while the module window keeps the
requested one.

Seed model, releases 1 (older than the glossary) and 2 (its first):

    Table C_111.00 (key 5) is in module version 1, open from release 1.
    Its key variable 30 is on property 100, coded ``INC`` from release 2.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import dpmcore.orm  # noqa: F401  — ensure all models are loaded
from dpmcore.dpm_xl.model_queries import (
    ViewKeyComponentsQuery,
    ViewOpenKeysQuery,
)
from dpmcore.orm.base import Base
from dpmcore.orm.glossary import Item, ItemCategory, Property
from dpmcore.orm.infrastructure import DataType, Release
from dpmcore.orm.packaging import ModuleVersion, ModuleVersionComposition
from dpmcore.orm.rendering import TableVersion
from dpmcore.orm.variables import KeyComposition, VariableVersion

OLDER, FIRST = 1, 2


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
            Release(release_id=OLDER, code="3.3", date=date(2023, 1, 1)),
            Release(release_id=FIRST, code="3.4", date=date(2024, 1, 1)),
            DataType(data_type_id=1, code="s", name="String"),
            Item(item_id=100, name="Individual clients", is_property=True),
            Property(property_id=100, data_type_id=1),
            ItemCategory(
                item_id=100,
                code="INC",
                signature="eba:INC",
                start_release_id=FIRST,
                end_release_id=None,
            ),
            VariableVersion(
                variable_vid=30,
                variable_id=30,
                property_id=100,
                start_release_id=OLDER,
            ),
            KeyComposition(key_id=5, variable_vid=30),
            TableVersion(
                table_vid=500,
                table_id=50,
                code="C_111.00",
                key_id=5,
                start_release_id=OLDER,
            ),
            ModuleVersion(module_vid=1, module_id=1, start_release_id=OLDER),
            ModuleVersionComposition(module_vid=1, table_id=50, table_vid=500),
        ]
    )
    s.commit()
    yield s
    s.close()


@pytest.mark.parametrize("release_id", [OLDER, FIRST])
def test_an_open_key_is_found(session, release_id):
    keys = ViewOpenKeysQuery.get_keys(session, ["INC"], release_id)

    assert list(keys["property_code"]) == ["INC"]


@pytest.mark.parametrize("release_id", [OLDER, FIRST])
def test_a_table_keeps_its_key_components(session, release_id):
    keys = ViewKeyComponentsQuery.get_by_table(session, "C_111.00", release_id)

    assert list(keys["property_code"]) == ["INC"]


def test_the_module_window_keeps_the_requested_release(session):
    """Only the glossary is clamped: a module not yet open stays out."""
    session.query(ModuleVersion).update({"start_release_id": FIRST})
    session.commit()

    keys = ViewKeyComponentsQuery.get_by_table(session, "C_111.00", OLDER)

    assert keys.empty
