"""Glossary lookups at releases older than the glossary (#495).

In DPM 4.4, tables, headers, variables and modules reach back to release
2.0, but no glossary row starts before 3.4. A release older than the
glossary reads it as of its first release, so release 3.3.1 gives the
same answers as 3.4.

Needs a fixture DB with release 3.3.1 (DPM 4.4); skips otherwise.
"""

from __future__ import annotations

import pytest

from dpmcore.orm.infrastructure import Release
from dpmcore.server.params import StructureParams
from dpmcore.services.hierarchy import HierarchyService
from dpmcore.services.semantic import SemanticService
from dpmcore.services.structure import StructureService

_OLDER, _FIRST = "3.3.1", "3.4"


@pytest.fixture
def session(fixture_session):
    if (
        fixture_session.query(Release).filter(Release.code == _OLDER).first()
        is None
    ):
        pytest.skip(f"Fixture DB has no release with code {_OLDER!r}")
    return fixture_session


def test_items_are_found(session):
    result = SemanticService(session).validate(
        "{tC_07.00.a, r0020, c0200, s0010} = [eba_GA:x1]",
        release_code=_OLDER,
    )

    assert result.error_message is None


def test_a_header_keeps_its_property(session):
    service = HierarchyService(session)

    older = service.get_table_modelling("C_111.00", release_code=_OLDER)
    first = service.get_table_modelling("C_111.00", release_code=_FIRST)

    assert older[1362] == first[1362]
    assert older[1362][0]["main_property_code"] == "eba:INC"


def test_a_modules_enumerations_keep_their_items(session):
    def item_count(release_code):
        modules, _ = StructureService(session).query_modules(
            params=StructureParams(
                owners=["*"],
                ids=["COREP_OF"],
                release=None,
                release_code=release_code,
            ),
            references="children",
        )
        return sum(
            len(variable["enumeration"]["items"])
            for table in modules[0]["tables"]
            for variable in table["factVariables"]
            if variable.get("enumeration")
        )

    assert item_count(_OLDER) == item_count(_FIRST) > 0
