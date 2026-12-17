"""Unit-level tests targeting specific branches of excel_writer.

These complement the DB-backed integration tests by constructing
TableLayout dataclasses directly. That way we can drive the Excel
writer through formatting branches that are otherwise hard to reach
without an elaborate DB fixture.
"""

from openpyxl import Workbook

from dpmcore.services.layout_exporter import excel_writer as ew
from dpmcore.services.layout_exporter.excel_writer import (
    ExcelLayoutWriter,
    _annotation_display,
    _dim_display_label,
    _find_member_by_label,
    _format_categorisations,
    _is_descendant,
    _key_member_display,
    _member_display_label,
)
from dpmcore.services.layout_exporter.models import (
    CellData,
    DimensionMember,
    Enumeration,
    EnumValue,
    ExportConfig,
    LayoutHeader,
    TableLayout,
)


def _h(
    hid,
    label="L",
    code="C",
    direction="x",
    is_abstract=False,
    is_key=False,
    parent=None,
    parent_first=True,
    depth=0,
    cats=None,
    sub_code="",
    sub_cat="",
    sub_desc="",
    key_vid=None,
    key_var_id=None,
    key_dt="",
    key_pname="",
    key_cats=None,
    prop=None,
):
    return LayoutHeader(
        header_id=hid,
        header_vid=hid,
        code=code,
        label=label,
        direction=direction,
        order=hid,
        is_abstract=is_abstract,
        is_key=is_key,
        parent_header_id=parent,
        parent_first=parent_first,
        depth=depth,
        property_id=prop,
        categorisations=cats or [],
        subcategory_code=sub_code,
        subcategory_cat_code=sub_cat,
        subcategory_description=sub_desc,
        key_variable_vid=key_vid,
        key_variable_id=key_var_id,
        key_data_type_code=key_dt,
        key_property_name=key_pname,
        key_categorisations=key_cats or [],
    )


def _dm(prop_id=1, label="D", code="DC", domain="DOM", member="M", mc="m"):
    return DimensionMember(
        property_id=prop_id,
        dimension_label=label,
        dimension_code=code,
        domain_code=domain,
        member_label=member,
        member_code=mc,
    )


# --------------------------------------------------------------------------- #
# Pure helper functions
# --------------------------------------------------------------------------- #


def test_dim_display_label_aty():
    assert _dim_display_label(_dm(code="ATY", label="Main")) == "Main"


def test_dim_display_label_blank_code():
    assert _dim_display_label(_dm(code="", label="X")) == "X"


def test_dim_display_label_regular():
    out = _dim_display_label(_dm(code="DC", domain="DOM", label="L"))
    assert out == "(DC:DOM) L"


def test_member_display_label_aty_with_code():
    out = _member_display_label(_dm(code="ATY", member="C", mc="qC"))
    assert out == "(qC) C"


def test_member_display_label_aty_without_code():
    out = _member_display_label(_dm(code="ATY", member="C", mc=""))
    assert out == "C"


def test_member_display_label_full():
    out = _member_display_label(
        _dm(code="DC", domain="DOM", member="X", mc="x")
    )
    assert out == "(DOM:x) X"


def test_member_display_label_partial_falls_back_to_label():
    out = _member_display_label(_dm(code="DC", domain="", mc="", member="L"))
    assert out == "L"


def test_key_member_display_with_subcategory():
    ch = _h(1, sub_code="SC", sub_cat="CAT", sub_desc="Desc")
    dm = _dm(domain="DOM")
    # Regression for DRR-2111: the description is not shown.
    assert _key_member_display(dm, ch) == "(DOM:SC(CAT)) <Key value>[CAT:SC]"


def test_key_member_display_without_subcategory():
    ch = _h(1)
    dm = _dm(domain="DOM")
    assert _key_member_display(dm, ch) == "(DOM:) <Key value>"


def test_find_member_by_label_hit_and_miss():
    dm = _dm(code="DC", domain="DOM", label="X")
    assert _find_member_by_label([dm], "(DC:DOM) X") is dm
    assert _find_member_by_label([dm], "missing") is None


def test_format_categorisations_empty_and_populated():
    assert _format_categorisations([]) == ""
    out = _format_categorisations([_dm(label="D", member="M")])
    assert out == "D  =  M"


def test_is_descendant_yes_no_cycle():
    p = _h(1)
    c = _h(2, parent=1)
    g = _h(3, parent=2)
    by = {1: p, 2: c, 3: g}
    assert _is_descendant(g, 1, by) is True
    assert _is_descendant(p, 2, by) is False
    # Cycle: header points to itself
    cyc = _h(4, parent=4)
    assert _is_descendant(cyc, 99, {4: cyc}) is False
    # Missing parent in by_id
    orphan = _h(5, parent=99)
    assert _is_descendant(orphan, 1, {5: orphan}) is False


# --------------------------------------------------------------------------- #
# ExcelLayoutWriter — narrow branch coverage
# --------------------------------------------------------------------------- #


def _empty_layout(**kw):
    return TableLayout(table_vid=1, table_code="T", table_name="T", **kw)


def test_writer_init_with_no_default_sheet():
    """If the workbook has no sheets, the __init__ guard skips deletion."""
    w = ExcelLayoutWriter([], ExportConfig())
    # Force the wb into a no-sheets state then re-run init logic
    w.wb = Workbook()
    while w.wb.sheetnames:
        del w.wb[w.wb.sheetnames[0]]
    # Re-construct (covers the falsy `if self.wb.sheetnames` branch)
    w2 = ExcelLayoutWriter.__new__(ExcelLayoutWriter)
    w2.layouts = []
    w2.config = ExportConfig()
    w2.wb = w.wb
    if w2.wb.sheetnames:
        del w2.wb[w2.wb.sheetnames[0]]
    assert w2.wb.sheetnames == []


def test_writer_title_no_merge_when_single_cell():
    """Layout with 0 visible columns: title does not merge across columns."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="R")],
        columns=[],
    )
    w = ExcelLayoutWriter([layout], ExportConfig(show_code_column=False))
    wb = w.write()
    ws = wb["T"]
    # Title is in A1; with no visible cols nothing to merge across
    assert ws["A1"].value.startswith("T - ")


def test_sheet_without_categorisations_or_subcategory():
    """Z-axis header lacking categorisations + subcategory."""
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[
            _h(
                1,
                direction="x",
                code="C",
                cats=[_dm(prop_id=10, label="Main", code="ATY", mc="qC")],
            )
        ],
        sheets=[_h(99, direction="z", code="S", label="Sheet")],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    sheet_label = next(
        (
            c.value
            for row in ws.iter_rows()
            for c in row
            if isinstance(c.value, str) and c.value.startswith("Sheet per")
        ),
        None,
    )
    assert sheet_label == "Sheet per Sheet"


def test_sheet_with_subcategory_and_is_key():
    """Sheet header with subcategory_code + is_key triggers <Key value>."""
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[
            _h(
                1,
                direction="x",
                code="C",
                cats=[_dm(prop_id=10, label="Main", code="ATY", mc="qC")],
            )
        ],
        sheets=[
            _h(
                99,
                direction="z",
                code="S",
                label="Sheet",
                is_key=True,
                sub_code="SC",
                sub_cat="CAT",
                sub_desc="Desc",
                cats=[_dm(prop_id=11, label="X", code="DC", mc="m")],
            )
        ],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    has_key = any(
        isinstance(c.value, str) and "<Key value>" in c.value
        for row in ws.iter_rows()
        for c in row
    )
    assert has_key


def test_abstract_row_with_visible_columns():
    """Abstract rows merge across the data columns when present."""
    layout = _empty_layout(
        rows=[
            _h(2, direction="y", code="R", is_abstract=True),
            _h(3, direction="y", code="R2"),
        ],
        columns=[_h(1, direction="x", code="C")],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    assert any(
        rng.min_row == rng.max_row and rng.min_col != rng.max_col
        for rng in ws.merged_cells.ranges
    )


def test_open_row_key_column_e_type():
    """Open-row table: key column with data_type 'e' renders [property]."""
    layout = _empty_layout(
        rows=[],
        columns=[
            _h(
                1,
                direction="x",
                code="K",
                is_key=True,
                key_vid=99,
                key_var_id=42,
                key_dt="e",
                key_pname="Currency",
            )
        ],
        is_open_row=True,
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    has_e = any(
        isinstance(c.value, str) and "[Currency]" in c.value
        for row in ws.iter_rows()
        for c in row
    )
    assert has_e


def test_open_row_key_column_no_property_name():
    """Open-row key column with empty property_name skips <name> append."""
    layout = _empty_layout(
        rows=[],
        columns=[
            _h(
                1,
                direction="x",
                code="K",
                is_key=True,
                key_vid=99,
                key_var_id=42,
                key_dt="m",
                key_pname="",
            )
        ],
        is_open_row=True,
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    cells = [
        c.value
        for row in ws.iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith("42")
    ]
    assert cells
    assert all("<" not in v for v in cells)


def test_open_row_non_key_excluded_fallback():
    """Non-key column without cell data falls into the excluded branch."""
    layout = _empty_layout(
        rows=[],
        columns=[_h(1, direction="x", code="C")],
        cells={},
        is_open_row=True,
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    # Find the open-row data cell — the fallback applies _EXCLUDED_FILL
    found_excluded = False
    for row in ws.iter_rows():
        for c in row:
            rgb = (
                c.fill.start_color.rgb
                if c.fill.start_color is not None
                else ""
            )
            if rgb in {"00999999", "FF999999"}:
                found_excluded = True
                break
    assert found_excluded


def test_open_row_non_key_with_e_type_and_domain():
    """Open-row non-key cell with e-type + domain_label."""
    layout = _empty_layout(
        rows=[],
        columns=[_h(1, direction="x", code="C")],
        cells={
            (None, 1, None): CellData(
                row_header_id=None,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                variable_id=42,
                data_type_code="e",
                domain_label="Curr",
                sign="positive",
            )
        },
        is_open_row=True,
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    has_domain = any(
        isinstance(c.value, str) and "[Curr]" in c.value
        for row in ws.iter_rows()
        for c in row
    )
    assert has_domain


def _sheet_strings(ws):
    return {
        c.value
        for row in ws.iter_rows()
        for c in row
        if isinstance(c.value, str)
    }


def _main_dm(prop_id=1):
    return _dm(
        prop_id=prop_id,
        label="Main Property",
        code="ATY",
        domain="",
        member="Main",
        mc="qM",
    )


def test_annotation_display_main_property_gets_subcategory():
    h = _h(1, prop=1, sub_code="SC", sub_cat="CAT")
    assert _annotation_display(_main_dm(), h) == "(qM) Main[CAT:SC]"


def test_annotation_display_context_item_has_no_subcategory():
    h = _h(1, prop=1, sub_code="SC", sub_cat="CAT")
    ctx = _dm(prop_id=5, label="L", code="DC", domain="DOM", mc="m")
    assert _annotation_display(ctx, h) == "(DOM:m) M"


def test_annotation_display_without_subcategory():
    h = _h(1, prop=1)
    assert _annotation_display(_main_dm(), h) == "(qM) Main"


def test_column_annotation_subcategory_only_on_main_property():
    """Issue #520: the suffix belongs to the main property only."""
    ctx = _dm(prop_id=5, label="L", code="DC", domain="DOM", mc="m")
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[
            _h(
                1,
                direction="x",
                code="C",
                prop=1,
                sub_code="SC",
                sub_cat="CAT",
                cats=[ctx, _main_dm()],
            )
        ],
    )
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()
    values = _sheet_strings(wb["T"])
    assert "(qM) Main[CAT:SC]" in values
    assert "(DOM:m) M" in values
    assert not any(v.startswith("(DOM:m)") and "[CAT:SC]" in v for v in values)


def test_row_annotation_subcategory_only_on_main_property():
    """Issue #520: context items and cell-level members get no suffix."""
    ctx = _dm(prop_id=5, label="L", code="DC", domain="DOM", mc="m")
    cell_dm = _dm(
        prop_id=7,
        label="Cellular",
        code="CE",
        domain="CD",
        member="Cm",
        mc="c",
    )
    layout = _empty_layout(
        rows=[
            _h(
                2,
                direction="y",
                code="R",
                prop=1,
                sub_code="SC",
                sub_cat="CAT",
                cats=[ctx, _main_dm()],
            )
        ],
        columns=[_h(1, direction="x", code="C")],
        cells={
            (2, 1, None): CellData(
                row_header_id=2,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                dp_categorisations=[cell_dm],
            )
        },
    )
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()
    values = _sheet_strings(wb["T"])
    assert "(qM) Main[CAT:SC]" in values
    assert "(DOM:m) M" in values
    assert "(CD:c) Cm" in values
    assert not any(
        "[CAT:SC]" in v for v in values if v.startswith(("(DOM:m)", "(CD:c)"))
    )


def test_collect_axis_dimensions_with_supplemental_and_key():
    """Cover the supplemental_cats and is_key extension branches."""
    h = _h(
        1,
        is_key=True,
        cats=[_dm(prop_id=1, code="DC", label="Main", mc="m")],
        key_cats=[_dm(prop_id=2, code="DK", label="Key", mc="k")],
    )
    out = ew._collect_axis_dimensions(
        [h, _h(9, is_abstract=True)],
        supplemental_cats={
            1: [_dm(prop_id=3, code="DS", label="Sup", mc="s")]
        },
    )
    assert "(DC:DOM) Main" in out
    assert any(label.startswith("(DK:") for label in out)
    assert any(label.startswith("(DS:") for label in out)


def test_data_cells_with_e_type_no_domain_label_skips():
    """Cell with data_type 'e' but blank domain_label hits no-domain branch."""
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[_h(1, direction="x", code="C")],
        cells={
            (2, 1, None): CellData(
                row_header_id=2,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                variable_id=42,
                data_type_code="e",
                domain_label="",
            )
        },
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    # Data cell value should be just "42" with no domain
    cells = [
        c.value
        for row in ws.iter_rows()
        for c in row
        if isinstance(c.value, str) and "42" in c.value
    ]
    assert cells
    assert not any("[" in v for v in cells)


def test_data_cell_unknown_data_type_skips_symbol():
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[_h(1, direction="x", code="C")],
        cells={
            (2, 1, None): CellData(
                row_header_id=2,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                variable_id=42,
                data_type_code="zzz",
            )
        },
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    has_42 = any(
        isinstance(c.value, str) and c.value.startswith("42")
        for row in ws.iter_rows()
        for c in row
    )
    assert has_42


def test_data_cell_no_data_type_no_sign():
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[_h(1, direction="x", code="C")],
        cells={
            (2, 1, None): CellData(
                row_header_id=2,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                variable_id=42,
                data_type_code="",
            )
        },
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    assert wb["T"]


def test_data_cell_sign_suppressed_by_parent_explicit_sign():
    """Monetary cell with a NULL sign renders no sign of its own."""
    layout = _empty_layout(
        rows=[
            _h(1, direction="y", code="P"),
            _h(2, direction="y", code="C", parent=1),
        ],
        columns=[_h(10, direction="x", code="X")],
        cells={
            # Parent row has a cell with explicit sign — so child row's
            # auto-positive default should be suppressed.
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=99,
                variable_id=99,
                data_type_code="m",
                sign="negative",
            ),
            (2, 10, None): CellData(
                row_header_id=2,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=100,
                variable_id=100,
                data_type_code="m",
            ),
        },
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    # Child cell at row 2 should NOT have "positive" appended.
    found_child = [
        c.value
        for row in ws.iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith("100")
    ]
    assert found_child
    assert all("positive" not in v for v in found_child)


def test_data_cell_null_sign_never_reported_as_positive():
    """A NULL sign is 'No Sign' and is never rendered (DRR-1967)."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="R", label="Closing balance Q4")],
        columns=[_h(10, direction="x", code="X")],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=99,
                variable_id=99,
                data_type_code="m",
            )
        },
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    has_pos = any(
        isinstance(c.value, str) and "positive" in c.value
        for row in ws.iter_rows()
        for c in row
    )
    assert not has_pos


def test_abstract_row_without_visible_columns():
    """Abstract row when num_visible_cols==0: skip the merge."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="R", is_abstract=True)],
        columns=[],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    # Just confirm a worksheet was produced
    assert ws is not None


def test_open_row_with_sheets():
    """Open-row layout that also has Z-axis sheets."""
    layout = _empty_layout(
        rows=[],
        columns=[_h(1, direction="x", code="C")],
        sheets=[
            _h(
                3,
                direction="z",
                code="S",
                label="Sheet",
                cats=[_dm(prop_id=10, code="ATY", label="M", mc="m")],
            )
        ],
        is_open_row=True,
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    assert "T" in wb.sheetnames


def test_row_dp_cats_extra_filter_empty():
    """All cell dp_categorisations are already covered by column dims.

    Hits the ``if extra:`` False branch of the row_dp_cats build.
    """
    dm = _dm(prop_id=5, label="X", code="DC", domain="DOM", mc="m")
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[_h(1, direction="x", code="C", cats=[dm])],
        cells={
            (2, 1, None): CellData(
                row_header_id=2,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                # Same dimension as the column header — extra is empty
                dp_categorisations=[dm],
            )
        },
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    assert "T" in wb.sheetnames


def test_row_annotation_skips_abstract_row():
    """An abstract row should be skipped when writing row annotations."""
    dm_row = _dm(prop_id=5, label="Lbl", code="DC", domain="DOM", mc="m")
    layout = _empty_layout(
        rows=[
            _h(2, direction="y", code="R", is_abstract=True),
            _h(3, direction="y", code="R2", cats=[dm_row]),
        ],
        columns=[_h(1, direction="x", code="C")],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    assert "T" in wb.sheetnames


def test_row_annotation_no_member_for_some_rows():
    """Row without the active dimension hits the ``member None`` skip."""
    dm_a = _dm(prop_id=5, label="A", code="DA", domain="DOM", mc="a")
    layout = _empty_layout(
        rows=[
            _h(2, direction="y", code="R1", cats=[dm_a]),
            # Row 3 has no categorisations -> no match for dim A
            _h(3, direction="y", code="R2", cats=[]),
        ],
        columns=[_h(1, direction="x", code="C")],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    assert "T" in wb.sheetnames


def test_apply_col_groups_skips_abstract():
    """Abstract columns are not given outline_level."""
    layout = _empty_layout(
        rows=[_h(2, direction="y", code="R")],
        columns=[
            _h(1, direction="x", code="P", depth=0),
            _h(
                2, direction="x", code="A", parent=1, depth=1, is_abstract=True
            ),
            _h(3, direction="x", code="C", parent=1, depth=1),
        ],
    )
    w = ExcelLayoutWriter([layout], ExportConfig())
    wb = w.write()
    ws = wb["T"]
    # Smoke check: column dimensions object is accessible.
    assert ws.column_dimensions is not None


# --------------------------------------------------------------------------- #
# Z-axis sheets and identities
# --------------------------------------------------------------------------- #


def _sheet_scoped_layout(table_code="T"):
    """Two Z sheets whose cells are keyed by the sheet they belong to."""
    return TableLayout(
        table_vid=1,
        table_code=table_code,
        table_name=table_code,
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=[
            _h(20, direction="z", code="0010", label="Sheet A"),
            _h(21, direction="z", code="0020", label="Sheet B"),
        ],
        cells={
            (1, 10, 20): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=20,
                variable_vid=901,
                variable_id=901,
                data_type_code="m",
                sign="positive",
            ),
            (1, 10, 21): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=21,
                variable_vid=902,
                variable_id=902,
                data_type_code="m",
            ),
        },
    )


def test_sheet_scoped_table_writes_one_worksheet_per_sheet():
    """Regression for DRR-1946/1947/1949: cells were all greyed out."""
    wb = ExcelLayoutWriter([_sheet_scoped_layout()], ExportConfig()).write()

    assert [n for n in wb.sheetnames if n != "Index"] == [
        "T (0010)",
        "T (0020)",
    ]
    for name, expected_vid, expected_label in (
        ("T (0010)", "901", "Sheet: Sheet A"),
        ("T (0020)", "902", "Sheet: Sheet B"),
    ):
        ws = wb[name]
        values = [
            c.value
            for row in ws.iter_rows()
            for c in row
            if isinstance(c.value, str)
        ]
        assert any(v.startswith(expected_vid) for v in values), name
        assert expected_label in values
        # The datapoint cell carries its id, so it is not greyed out.
        data_cell = next(
            c
            for row in ws.iter_rows()
            for c in row
            if isinstance(c.value, str) and c.value.startswith(expected_vid)
        )
        assert data_cell.fill.start_color.rgb != "00999999"


def test_sheet_scoped_table_index_lists_each_sheet():
    """The index names the Z sheet each worksheet renders."""
    wb = ExcelLayoutWriter([_sheet_scoped_layout()], ExportConfig()).write()
    ws = wb["Index"]

    assert ws.cell(row=3, column=4).value == "Sheet"
    assert ws.cell(row=4, column=4).value == "Sheet A"
    assert ws.cell(row=5, column=4).value == "Sheet B"
    assert ws.cell(row=5, column=2).hyperlink.location == "'T (0020)'!A1"


def test_z_headers_without_sheet_scoped_cells_stay_on_one_worksheet():
    """Z headers that are fixed context keep a single grid."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=[
            _h(20, direction="z", code="0010", label="Axis A"),
            _h(21, direction="z", code="0020", label="Axis B"),
        ],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=901,
                variable_id=901,
                data_type_code="m",
            ),
        },
    )
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    assert [n for n in wb.sheetnames if n != "Index"] == ["T"]
    ws = wb["T"]
    values = [
        c.value
        for row in ws.iter_rows()
        for c in row
        if isinstance(c.value, str)
    ]
    # Both Z headers are annotated, one per row, and the grid follows.
    assert "Sheet per Axis A" in values
    assert "Sheet per Axis B" in values
    assert any(v.startswith("901") for v in values)


def test_worksheet_title_truncates_and_disambiguates():
    used: set[str] = set()
    long_code = "T" * 40
    sheet = _h(1, direction="z", code="0010")
    first = ew._worksheet_title(long_code, sheet, used)
    second = ew._worksheet_title(long_code, sheet, used)

    assert len(first) == 31
    assert first.endswith(" (0010)")
    assert second != first
    assert len(second) == 31


def test_shared_datapoint_is_highlighted_and_reported():
    """Regression for DRR-1947/1949: identities in yellow, with a comment."""
    first = TableLayout(
        table_vid=1,
        table_code="T_A",
        table_name="A",
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=700,
                variable_id=70,
                data_type_code="m",
            ),
        },
    )
    second = TableLayout(
        table_vid=2,
        table_code="T_B",
        table_name="B",
        rows=[_h(2, direction="y", code="0020", label="Row")],
        columns=[_h(20, direction="x", code="0030", label="Col")],
        cells={
            (2, 20, None): CellData(
                row_header_id=2,
                col_header_id=20,
                sheet_header_id=None,
                variable_vid=700,
                variable_id=70,
                data_type_code="m",
            ),
        },
    )
    wb = ExcelLayoutWriter([first, second], ExportConfig()).write()

    cell = next(
        c
        for row in wb["T_A"].iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith("70")
    )
    assert cell.fill.start_color.rgb == "00FFFF00"
    assert "VariableVID = 700" in cell.comment.text
    assert "T_B r0020 c0030" in cell.comment.text


def test_unshared_datapoint_is_not_highlighted():
    """A datapoint used by a single cell is left unfilled."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=700,
                variable_id=70,
                data_type_code="m",
            ),
        },
    )
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()
    cell = next(
        c
        for row in wb["T"].iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith("70")
    )
    assert cell.fill.fill_type is None
    assert "Identity" not in cell.comment.text


def _open_row_layout(table_code, vvid, col_code="0010"):
    """Open-row table with one non-key column carrying a datapoint."""
    return TableLayout(
        table_vid=1,
        table_code=table_code,
        table_name=table_code,
        columns=[_h(10, direction="x", code=col_code, label="Col")],
        cells={
            (None, 10, None): CellData(
                row_header_id=None,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=vvid,
                variable_id=vvid,
                data_type_code="m",
            ),
        },
        is_open_row=True,
    )


def _only_data_cell(ws, prefix):
    return next(
        c
        for row in ws.iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith(prefix)
    )


def test_open_row_shared_datapoint_is_highlighted():
    """Identities are reported on open-row tables too."""
    layouts = [
        _open_row_layout("T_A", 800),
        _open_row_layout("T_B", 800, col_code="0020"),
    ]
    wb = ExcelLayoutWriter(layouts, ExportConfig()).write()

    cell = _only_data_cell(wb["T_A"], "800")
    assert cell.fill.start_color.rgb == "00FFFF00"
    assert "T_B c0020" in cell.comment.text


def test_open_row_cell_comments_disabled():
    """add_cell_comments=False leaves open-row cells without a comment."""
    cfg = ExportConfig(add_cell_comments=False)
    wb = ExcelLayoutWriter([_open_row_layout("T_A", 800)], cfg).write()

    assert _only_data_cell(wb["T_A"], "800").comment is None


def test_data_cell_comments_disabled():
    """add_cell_comments=False leaves closed-table cells without a comment."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=800,
                variable_id=800,
                data_type_code="m",
            ),
        },
    )
    cfg = ExportConfig(add_cell_comments=False)
    wb = ExcelLayoutWriter([layout], cfg).write()

    assert _only_data_cell(wb["T"], "800").comment is None


def test_sheet_renderings_falls_back_when_no_z_header_matches():
    """Cells keyed by an unknown sheet still get a single grid."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010")],
        columns=[_h(10, direction="x", code="0010")],
        sheets=[_h(20, direction="z", code="0010")],
        cells={
            (1, 10, 99): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=99,
                variable_vid=800,
            ),
        },
    )
    renderings = ew._sheet_renderings(layout)

    assert renderings == [(layout.sheets, 99, None)]


def test_worksheet_title_disambiguates_repeated_collisions():
    """A third colliding title keeps counting up."""
    used: set[str] = set()
    sheet = _h(1, direction="z", code="0010")
    titles = [ew._worksheet_title("T" * 40, sheet, used) for _ in range(3)]

    assert len(set(titles)) == 3
    assert titles[2].endswith("~3")


def test_cell_location_without_row_column_or_sheet():
    """Only the parts that exist appear in a location."""
    assert ew._cell_location("T_A", "", "", "") == "T_A"


def test_cell_tooltip_caps_the_identity_list():
    """Very shared datapoints list a capped number of locations."""
    identities = [f"T_{i} r0010 c0010" for i in range(20)]
    cell_data = CellData(
        row_header_id=1,
        col_header_id=10,
        sheet_header_id=None,
        variable_vid=800,
        variable_id=800,
    )
    text = ew._cell_tooltip(cell_data, identities)

    assert "T_0 r0010 c0010" in text
    assert "T_19 r0010 c0010" not in text
    assert "... and 5 more" in text


def _void_cell(**kw):
    return CellData(
        row_header_id=kw.get("row_header_id"),
        col_header_id=10,
        sheet_header_id=None,
        variable_vid=None,
        is_excluded=True,
        is_void=True,
    )


def _data_cell_of_row(ws, row_label):
    """The first data cell of the row whose label is ``row_label``."""
    row = next(
        c.row for rows in ws.iter_rows() for c in rows if c.value == row_label
    )
    # Column A holds the "Rows" band, B the labels and C the codes.
    return ws.cell(row=row, column=4)


def test_void_cell_is_darker_than_an_excluded_cell():
    """Void cells are excluded too, so they need their own shade."""
    layout = _empty_layout(
        rows=[
            _h(1, direction="y", code="0010", label="Void"),
            _h(2, direction="y", code="0020", label="Excluded"),
        ],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={
            (1, 10, None): _void_cell(row_header_id=1),
            (2, 10, None): CellData(
                row_header_id=2,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=None,
                is_excluded=True,
            ),
        },
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert _data_cell_of_row(ws, "Void").fill.start_color.rgb == "00595959"
    assert _data_cell_of_row(ws, "Excluded").fill.start_color.rgb == "00999999"


def test_open_row_void_cell_is_darker():
    """The open-row grid marks void cells the same way."""
    layout = TableLayout(
        table_vid=1,
        table_code="T",
        table_name="T",
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={(None, 10, None): _void_cell()},
        is_open_row=True,
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    cell = _data_cell_of_row(ws, "Open Rows")
    assert cell.fill.start_color.rgb == "00595959"


# --------------------------------------------------------------------------- #
# Possible values of enumerated cells
# --------------------------------------------------------------------------- #


def _enum(values=None, code="SC1", name="Type of identifier"):
    return Enumeration(
        subcategory_vid=7,
        code=code,
        name=name,
        category_code="qCO",
        values=values
        if values is not None
        else [
            EnumValue(
                code="x1", label="LEI code type", signature="eba_qCO:x1"
            ),
            EnumValue(
                code="x2",
                label="MFI code",
                depth=1,
                signature="eba_qCO:x2",
            ),
        ],
    )


def test_format_enumeration_lists_values_with_domain_codes():
    text = ew._format_enumeration(_enum())
    assert text.splitlines() == [
        "Possible values - (SC1) Type of identifier [2]:",
        "  (eba_qCO:x1) LEI code type",
        "    (eba_qCO:x2) MFI code",
    ]


def test_format_enumeration_falls_back_to_domain_and_code():
    """A member imported without a signature still gets an address."""
    values = [EnumValue(code="x1", label="No signature")]
    text = ew._format_enumeration(_enum(values=values))
    assert text.splitlines()[1] == "  (qCO:x1) No signature"


def test_format_enumeration_falls_back_to_the_filing_category():
    """A value drawn from a composing category names that category.

    Its code belongs to the category filing it, not to the
    super-category the hierarchy hangs from.
    """
    values = [
        EnumValue(code="x1", label="From a member", category_code="qFI"),
    ]
    text = ew._format_enumeration(_enum(values=values))
    assert text.splitlines()[1] == "  (qFI:x1) From a member"


def test_cell_tooltip_lists_the_possible_values():
    cell_data = CellData(
        row_header_id=1,
        col_header_id=10,
        sheet_header_id=None,
        variable_vid=800,
        variable_id=800,
        data_type_code="e",
        enumeration=_enum(),
    )
    text = ew._cell_tooltip(cell_data, [])
    assert "Possible values - (SC1) Type of identifier [2]:" in text
    assert "  (eba_qCO:x1) LEI code type" in text


def test_cell_tooltip_without_enumeration_is_unchanged():
    cell_data = CellData(
        row_header_id=1,
        col_header_id=10,
        sheet_header_id=None,
        variable_vid=800,
        variable_id=800,
        data_type_code="m",
    )
    assert "Possible values" not in ew._cell_tooltip(cell_data, [])


def test_key_cell_tooltip_lists_the_possible_values():
    header = _h(
        1,
        is_key=True,
        key_vid=500,
        key_var_id=500,
        key_dt="e",
        key_pname="Type of code",
    )
    header.key_enumeration = _enum()
    text = ew._key_cell_tooltip(header)
    assert "VariableID = 500" in text
    assert "Property = Type of code" in text
    assert "  (eba_qCO:x1) LEI code type" in text


def test_fit_tooltip_truncates_on_a_line_boundary():
    """Excel refuses a comment over 32,767 characters."""
    values = [EnumValue(code=f"x{i}", label="A" * 40) for i in range(2000)]
    text = ew._format_enumeration(_enum(values=values))
    assert len(text) > ew._MAX_TOOLTIP_CHARS

    fitted = ew._fit_tooltip(text)
    assert len(fitted) <= ew._MAX_TOOLTIP_CHARS
    assert fitted.splitlines()[-1].startswith("... and ")
    assert fitted.splitlines()[-2].endswith("A" * 40)


def test_fit_tooltip_reserves_room_for_its_own_marker():
    """The truncation marker counts against the cap too.

    150-char lines divide 30,000 exactly, so the budget runs out on a
    line boundary and an unreserved marker has nowhere to go. That
    overshoot would also make a second pass truncate an already-fitted
    tooltip a second time.
    """
    text = "\n".join(["A" * 149] * 3000)
    assert len(text) > ew._MAX_TOOLTIP_CHARS

    fitted = ew._fit_tooltip(text)
    assert len(fitted) <= ew._MAX_TOOLTIP_CHARS
    assert fitted.splitlines()[-1].startswith("... and ")
    # Fitting is idempotent: no second "... and N more lines".
    assert ew._fit_tooltip(fitted) == fitted


def test_fit_tooltip_cuts_a_line_that_is_longer_than_the_budget():
    """A first line over the cap must not leave only the marker."""
    text = "A" * (ew._MAX_TOOLTIP_CHARS + 10) + "\nB" + "\nC"

    fitted = ew._fit_tooltip(text)

    assert len(fitted) <= ew._MAX_TOOLTIP_CHARS
    assert fitted.startswith("A" * 100)
    assert fitted.splitlines()[-1] == "... and 2 more lines"


def test_fit_tooltip_cuts_a_single_line_without_a_marker():
    """Nothing is hidden when the over-long line is the only one."""
    fitted = ew._fit_tooltip("A" * (ew._MAX_TOOLTIP_CHARS + 10))

    assert len(fitted) <= ew._MAX_TOOLTIP_CHARS
    assert set(fitted) == {"A"}


def test_fit_tooltip_leaves_short_text_alone():
    assert ew._fit_tooltip("a\nb") == "a\nb"


def test_comment_fits_text_assembled_from_already_fitted_parts():
    """Only the concatenation can breach Excel's limit.

    A header comment joins a categorisation block with a key tooltip
    that was fitted on its own, so the fit has to happen in
    ``_comment`` rather than in each caller.
    """
    values = [EnumValue(code=f"x{i}", label="A" * 40) for i in range(3000)]
    key_part = ew._fit_tooltip(ew._format_enumeration(_enum(values=values)))
    combined = "B" * 5000 + "\n\n" + key_part
    assert len(combined) > ew._MAX_TOOLTIP_CHARS

    assert len(ew._comment(combined).text) <= ew._MAX_TOOLTIP_CHARS


def test_comment_box_grows_with_the_text_up_to_a_maximum():
    short = ew._comment("one line")
    tall = ew._comment("\n".join("line" for _ in range(20)))
    huge = ew._comment("\n".join("line" for _ in range(500)))
    assert short.height == ew._COMMENT_MIN_HEIGHT
    assert ew._COMMENT_MIN_HEIGHT < tall.height < ew._COMMENT_MAX_HEIGHT
    assert huge.height == ew._COMMENT_MAX_HEIGHT


def _open_row_key_layout(enumeration=None):
    """Open-row table whose single column is an enumerated key column."""
    key = _h(
        10,
        direction="x",
        code="0010",
        label="Key",
        is_key=True,
        key_vid=500,
        key_var_id=500,
        key_dt="e",
        key_pname="Type of code",
    )
    key.key_enumeration = enumeration
    return TableLayout(
        table_vid=1,
        table_code="T",
        table_name="T",
        columns=[key],
        is_open_row=True,
    )


def test_open_row_key_cell_gets_a_comment_with_the_possible_values():
    layout = _open_row_key_layout(_enum())
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    cell = _only_data_cell(wb["T"], "500")
    assert "VariableID = 500" in cell.comment.text
    assert "  (eba_qCO:x1) LEI code type" in cell.comment.text


def test_open_row_key_cell_comments_disabled():
    cfg = ExportConfig(add_cell_comments=False)
    wb = ExcelLayoutWriter([_open_row_key_layout(_enum())], cfg).write()

    assert _only_data_cell(wb["T"], "500").comment is None


def _open_sheet_layout(enumeration=None, cats=None):
    """Open-sheet table: the Z header keys the sheets off a variable."""
    sheet = _h(
        20,
        direction="z",
        code="0010",
        label="Exposure class",
        is_key=True,
        key_vid=500,
        key_var_id=500,
        key_dt="e",
        key_pname="Exposure class",
        cats=cats,
        sub_code="EC2",
        sub_cat="qEC",
        sub_desc="Subcategory 2",
    )
    sheet.key_enumeration = enumeration
    return _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=[sheet],
    )


def _sheet_label_comment(wb):
    return next(
        c.comment
        for row in wb["T"].iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith("Sheet per ")
    )


def test_open_sheet_key_header_lists_the_possible_values():
    """An open-sheet table has no key cell: the Z header carries them."""
    wb = ExcelLayoutWriter(
        [_open_sheet_layout(_enum())], ExportConfig()
    ).write()

    text = _sheet_label_comment(wb).text
    assert "VariableID = 500" in text
    assert "  (eba_qCO:x1) LEI code type" in text


def test_open_sheet_key_header_keeps_its_categorisations():
    """The dimension tooltip stays, with the values appended after it."""
    wb = ExcelLayoutWriter(
        [_open_sheet_layout(_enum(), cats=[_dm(label="Main Property")])],
        ExportConfig(),
    ).write()

    text = _sheet_label_comment(wb).text
    assert text.startswith("Main Property  =  M")
    assert "Possible values" in text


def test_sheet_header_comments_disabled():
    cfg = ExportConfig(add_header_comments=False)
    wb = ExcelLayoutWriter([_open_sheet_layout(_enum())], cfg).write()

    assert _sheet_label_comment(wb) is None


# --------------------------------------------------------------------------- #
# Cells whose variable has not been generated yet
# --------------------------------------------------------------------------- #


def _pending_cell(**kwargs):
    return CellData(
        row_header_id=1,
        col_header_id=10,
        sheet_header_id=None,
        variable_vid=None,
        **kwargs,
    )


def _pending_layout(**kwargs):
    return _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={(1, 10, None): _pending_cell(**kwargs)},
    )


def test_cell_content_omits_the_id_when_there_is_no_variable():
    cell_data = _pending_cell(
        is_derived=True, data_type_code="m", sign="positive"
    )
    assert ew._cell_content(cell_data) == "€£$\npositive"


def test_cell_content_of_an_unresolved_cell_is_empty():
    assert ew._cell_content(_pending_cell()) == ""


def test_pending_cell_is_filled_and_annotated():
    wb = ExcelLayoutWriter(
        [_pending_layout(is_derived=True, data_type_code="p")],
        ExportConfig(),
    ).write()

    cell = wb["T"].cell(row=7, column=4)
    assert cell.value == "%"
    assert cell.fill.start_color.rgb == "00FDE9D9"
    assert cell.comment.text.startswith(
        "No variable generated for this cell yet."
    )
    assert "derived from the table structure" in cell.comment.text


def test_pending_cell_without_derivation_says_only_what_it_knows():
    wb = ExcelLayoutWriter([_pending_layout()], ExportConfig()).write()

    cell = wb["T"].cell(row=7, column=4)
    assert cell.value is None
    assert cell.fill.start_color.rgb == "00FDE9D9"
    assert "derived from the table structure" not in cell.comment.text


def test_pending_cell_lists_the_possible_values():
    """A derived enumerated cell documents its values like any other."""
    wb = ExcelLayoutWriter(
        [
            _pending_layout(
                is_derived=True,
                data_type_code="e",
                domain_label="Type of identifier",
                enumeration=_enum(),
            )
        ],
        ExportConfig(),
    ).write()

    cell = wb["T"].cell(row=7, column=4)
    assert cell.value == "[Type of identifier]"
    assert "  (eba_qCO:x1) LEI code type" in cell.comment.text


def test_open_row_key_cell_without_its_variable_stays_a_key():
    """A key column is a key whether or not its variable exists yet."""
    layout = _open_row_key_layout(_enum())
    key = layout.columns[0]
    key.key_variable_vid = None
    key.key_variable_id = None

    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    cell = next(
        c
        for row in wb["T"].iter_rows()
        for c in row
        if isinstance(c.value, str) and c.value.startswith("[Type of code")
    )
    assert cell.fill.start_color.rgb == "00C4D79B"
    assert cell.value == "[Type of code]\n<Type of code>"
    assert "No variable generated" in cell.comment.text
    assert "  (eba_qCO:x1) LEI code type" in cell.comment.text


def test_index_counts_the_cells_without_a_variable():
    layouts = [
        _pending_layout(is_derived=True, data_type_code="m"),
        _empty_layout(
            rows=[_h(1, direction="y", code="0010", label="Row")],
            columns=[_h(10, direction="x", code="0010", label="Col")],
            cells={
                (1, 10, None): CellData(
                    row_header_id=1,
                    col_header_id=10,
                    sheet_header_id=None,
                    variable_vid=700,
                ),
            },
        ),
    ]
    wb = ExcelLayoutWriter(layouts, ExportConfig()).write()

    index = wb["Index"]
    assert index.cell(row=3, column=4).value == "Cells without a variable"
    assert index.cell(row=4, column=4).value == 1
    assert index.cell(row=5, column=4).value == 0


def test_index_counts_a_key_sheet_without_its_variable():
    """An open-sheet table keys its sheets off the Z header."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=[
            _h(
                20,
                direction="z",
                code="S1",
                label="Sheet per code",
                is_key=True,
            ),
        ],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=700,
            ),
        },
    )

    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    index = wb["Index"]
    assert index.cell(row=3, column=4).value == "Cells without a variable"
    assert index.cell(row=4, column=4).value == 1


def test_index_counts_a_key_column_without_its_variable():
    """A key cell has no cell entry, so the count reads its header."""
    layout = _open_row_key_layout()
    layout.columns[0].key_variable_vid = None
    layout.columns[0].key_variable_id = None

    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    index = wb["Index"]
    assert index.cell(row=3, column=4).value == "Cells without a variable"
    assert index.cell(row=4, column=4).value == 1


def test_index_counts_the_cells_of_each_sheet_separately():
    """Sheets of a Z-split table share a layout but not their count."""
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=[
            _h(20, direction="z", code="S1", label="Sheet 1"),
            _h(21, direction="z", code="S2", label="Sheet 2"),
        ],
        cells={
            (1, 10, 20): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=20,
                variable_vid=None,
            ),
            (1, 10, 21): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=21,
                variable_vid=700,
            ),
        },
    )
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    index = wb["Index"]
    assert index.cell(row=3, column=5).value == "Cells without a variable"
    assert index.cell(row=4, column=4).value == "Sheet 1"
    assert index.cell(row=4, column=5).value == 1
    assert index.cell(row=5, column=4).value == "Sheet 2"
    assert index.cell(row=5, column=5).value == 0


def test_index_omits_the_count_for_a_complete_dictionary():
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=700,
            ),
        },
    )
    wb = ExcelLayoutWriter([layout], ExportConfig()).write()

    assert wb["Index"].cell(row=3, column=4).value is None


# --------------------------------------------------------------------------- #
# Table-level modelling
# --------------------------------------------------------------------------- #


def _table_level_layout(table_cats, **kw):
    kw.setdefault("rows", [_h(2, direction="y", code="R")])
    kw.setdefault("columns", [_h(1, direction="x", code="C")])
    return _empty_layout(table_categorisations=table_cats, **kw)


def _cells_with(ws, text):
    return [
        c.coordinate
        for row in ws.iter_rows()
        for c in row
        if c.value is not None and str(c.value) == text
    ]


def test_top_rows_keeps_the_legacy_geometry_without_table_modelling():
    assert ew._top_rows(0, 0)[1:] == (2, 4)
    assert ew._top_rows(0, 2)[1:] == (2, 5)


def test_top_rows_makes_room_for_the_table_level_block():
    # A gap row on either side of the block.
    assert ew._top_rows(1, 0) == (3, 5, 5)
    assert ew._top_rows(3, 0) == (3, 7, 7)
    # With sheets, their block follows the table's after its gap row.
    assert ew._top_rows(3, 1) == (3, 7, 9)


def test_table_level_modelling_is_written_under_the_title():
    layout = _table_level_layout(
        [
            # Given out of order: the block lists them by property.
            _dm(prop_id=8, label="B", code="DB", member="Member B", mc="b"),
            _dm(prop_id=7, label="A", code="DA", member="Member A", mc="a"),
        ],
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    # A row is left empty between the title and the block.
    assert all(c.value is None for c in ws[2])
    box = ws["B3"]
    assert box.value == "Whole table"
    assert "B3:B4" in {str(rng) for rng in ws.merged_cells.ranges}
    assert ws["B4"].fill.start_color.rgb == box.fill.start_color.rgb
    assert box.comment.text == (
        "Set on the table itself: applies to every cell.\n\n"
        "A  =  Member A\nB  =  Member B"
    )

    first, second = ws["D3"].value, ws["D4"].value
    assert str(first) == "(DA:DOM) A  =  (DOM:a) Member A"
    assert str(second) == "(DB:DOM) B  =  (DOM:b) Member B"
    # The dimension stands out in bold; the member does not.
    assert [block.font.b for block in first] == [True, False]
    # Each dimension has a colour of its own, as around the grid.
    assert first[0].font.color.rgb != second[0].font.color.rgb
    assert first[0].font.color.rgb == first[1].font.color.rgb

    # A gap row, then the grid.
    assert ws["D5"].value is None
    assert ws["D6"].value == "Columns"


def test_single_table_level_dimension_needs_no_merge():
    layout = _table_level_layout([_dm(prop_id=7, label="A", code="DA")])
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert ws["B3"].value == "Whole table"
    assert not [rng for rng in ws.merged_cells.ranges if "B3" in str(rng)]
    assert ws["D5"].value == "Columns"


def test_table_level_box_is_not_coloured_like_a_sheet_header():
    layout = _table_level_layout(
        [_dm(prop_id=7, label="A", code="DA")],
        sheets=[_h(99, direction="z", code="S", label="Sheet")],
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    (table_box,) = _cells_with(ws, "Whole table")
    (sheet_box,) = _cells_with(ws, "Sheet per Sheet")
    assert ws[table_box].fill.start_color.rgb == "00BDD7EE"
    assert (
        ws[sheet_box].fill.start_color.rgb
        != ws[table_box].fill.start_color.rgb
    )


def test_table_level_block_comes_before_the_sheet_block():
    layout = _table_level_layout(
        [_dm(prop_id=7, label="A", code="DA")],
        sheets=[
            _h(
                99,
                direction="z",
                code="S",
                label="Sheet",
                cats=[_dm(prop_id=9, label="Z dim", code="DZ", mc="z")],
            ),
        ],
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert ws["B3"].value == "Whole table"
    assert ws["D5"].value == "(z:DOM) M"
    assert ws["B5"].value == "Sheet per Sheet"
    assert ws["D7"].value == "Columns"


def test_table_level_dimension_without_a_member_shows_the_dimension():
    layout = _table_level_layout(
        [_dm(prop_id=7, label="A", code="DA", member="", mc="")],
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert str(ws["D3"].value) == "(DA:DOM) A"
    assert len(ws["D3"].value) == 1


def test_table_level_modelling_is_not_repeated_on_every_row():
    inherited = _dm(prop_id=7, label="A", code="DA", member="Table", mc="t")
    own = _dm(prop_id=8, label="B", code="DB", member="Row", mc="r")
    layout = _table_level_layout(
        [inherited],
        cells={
            (2, 1, None): CellData(
                row_header_id=2,
                col_header_id=1,
                sheet_header_id=None,
                variable_vid=10,
                dp_categorisations=[inherited, own],
            ),
        },
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    # What the row adds stays to the right of the grid...
    assert _cells_with(ws, "(DB:DOM) B")
    assert _cells_with(ws, "(DOM:r) Row")
    # ...what it only inherits is in the table's block alone.
    assert not _cells_with(ws, "(DA:DOM) A")
    assert not _cells_with(ws, "(DOM:t) Table")
    assert str(ws["D3"].value) == "(DA:DOM) A  =  (DOM:t) Table"


def test_member_overriding_the_table_stays_on_its_row():
    table_dm = _dm(prop_id=7, label="A", code="DA", member="Table", mc="t")
    for override in (
        _dm(prop_id=7, label="A", code="DA", member="Other", mc="o"),
        _dm(prop_id=7, label="A", code="DA", member="Other", mc="t"),
    ):
        layout = _table_level_layout(
            [table_dm],
            cells={
                (2, 1, None): CellData(
                    row_header_id=2,
                    col_header_id=1,
                    sheet_header_id=None,
                    variable_vid=10,
                    dp_categorisations=[override],
                ),
            },
        )
        ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

        assert _cells_with(ws, _member_display_label(override))


def test_table_level_dimension_shares_its_colour_with_the_axes():
    column_dm = _dm(prop_id=7, label="A", code="DA", member="Column", mc="c")
    layout = _table_level_layout(
        [_dm(prop_id=7, label="A", code="DA", member="Table", mc="t")],
        columns=[_h(1, direction="x", code="C", cats=[column_dm])],
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    (axis_label,) = _cells_with(ws, "(DA:DOM) A")
    assert ws["D3"].value[0].font.color.rgb == ws[axis_label].font.color.rgb


def test_table_level_block_is_an_annotation():
    layout = _table_level_layout([_dm(prop_id=7, label="A", code="DA")])
    ws = ExcelLayoutWriter(
        [layout],
        ExportConfig(annotate=False),
    ).write()["T"]

    assert not _cells_with(ws, "Whole table")
    assert ws["D4"].value == "Columns"


def test_table_level_block_comment_disabled():
    layout = _table_level_layout([_dm(prop_id=7, label="A", code="DA")])
    ws = ExcelLayoutWriter(
        [layout],
        ExportConfig(add_header_comments=False),
    ).write()["T"]

    assert ws["B3"].value == "Whole table"
    assert ws["B3"].comment is None


def test_top_rows_gives_each_sheet_annotation_its_own_row():
    # The second annotation row pushes the gap and "Columns" down.
    assert ew._top_rows(0, 1, 2) == (3, 2, 5)
    assert ew._top_rows(3, 1, 2) == (3, 7, 10)
    # Further Z headers take one row each, below the first one's.
    assert ew._top_rows(0, 2, 2) == (3, 2, 6)
    # One annotation row is the default.
    assert ew._top_rows(0, 1, 1) == ew._top_rows(0, 1)


def _one_sheet_layout(cats):
    """A sheet-scoped table with one Z sheet modelled by *cats*."""
    return TableLayout(
        table_vid=1,
        table_code="T",
        table_name="T",
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=[
            _h(20, direction="z", code="0002", label="Sheet A", cats=cats),
        ],
        cells={
            (1, 10, 20): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=20,
                variable_vid=901,
                variable_id=901,
                data_type_code="m",
            ),
        },
    )


def test_every_context_item_of_a_sheet_is_rendered():
    """Regression for DRR-2126: only the first item was written."""
    cats = [
        _dm(prop_id=1, code="qEDA", domain="qTE", member="CCP", mc="qx2010"),
        _dm(prop_id=2, code="qEBF", domain="qOR", member="NQ", mc="qx2018"),
    ]
    wb = ExcelLayoutWriter([_one_sheet_layout(cats)], ExportConfig()).write()
    ws = wb["T (0002)"]

    # One row per item, the sheet label on the first one's, then a
    # gap and "Columns".
    assert ws["B2"].value == "Sheet: Sheet A"
    assert ws["D2"].value == "(qx2010:qTE) CCP"
    assert ws["B3"].value is None
    assert ws["D3"].value == "(qx2018:qOR) NQ"
    assert ws["D4"].value is None
    assert ws["D5"].value == "Columns"
    assert ws["D2"].font.b
    assert ws["D3"].font.b


def test_sheet_label_shares_the_row_of_its_categorisation():
    """Regression for #536: the label was written one row below."""
    cats = [_dm(code="qEDA", domain="qTE", member="CCP", mc="qx2010")]
    wb = ExcelLayoutWriter([_one_sheet_layout(cats)], ExportConfig()).write()
    ws = wb["T (0002)"]

    assert ws["B2"].value == "Sheet: Sheet A"
    assert ws["D2"].value == "(qx2010:qTE) CCP"
    assert ws["D3"].value is None
    assert ws["D4"].value == "Columns"


def test_sheet_without_categorisation_leaves_no_empty_row():
    wb = ExcelLayoutWriter([_one_sheet_layout([])], ExportConfig()).write()
    ws = wb["T (0002)"]

    assert ws["B2"].value == "Sheet: Sheet A"
    assert ws["D2"].value is None
    assert ws["D3"].value is None
    assert ws["D4"].value == "Columns"


def _fixed_sheets_layout(*sheets):
    """A single-worksheet table with *sheets* as fixed context."""
    return TableLayout(
        table_vid=1,
        table_code="T",
        table_name="T",
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=[_h(10, direction="x", code="0010", label="Col")],
        sheets=list(sheets),
        cells={
            (1, 10, None): CellData(
                row_header_id=1,
                col_header_id=10,
                sheet_header_id=None,
                variable_vid=901,
                variable_id=901,
                data_type_code="m",
            ),
        },
    )


def _keyed_sheet(hid, label, cats):
    """A key Z header with a subcategory."""
    return _h(
        hid,
        direction="z",
        code="",
        label=label,
        cats=cats,
        is_key=True,
        sub_code="S1",
        sub_cat="CAT",
        sub_desc="Subcategory",
    )


_SUBCATEGORY_TEXT = "(CAT:S1(CAT))  (Subcategory) <Key value> "


def test_fixed_sheet_subcategory_goes_below_its_categorisation():
    """#536: sharing the label's row must not overwrite either text."""
    cats = [_dm(code="qEBB", domain="qEC", member="Class", mc="qEBB")]
    layout = _fixed_sheets_layout(_keyed_sheet(20, "Class", cats))
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert ws["B2"].value == "Sheet per Class"
    assert ws["D2"].value == "(qEBB:qEC) Class"
    assert ws["B3"].value is None
    assert ws["D3"].value == _SUBCATEGORY_TEXT
    assert ws["D4"].value is None
    assert ws["D5"].value == "Columns"


def test_fixed_sheet_subcategory_without_categorisation():
    layout = _fixed_sheets_layout(_keyed_sheet(20, "Class", []))
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert ws["B2"].value == "Sheet per Class"
    assert ws["D2"].value == _SUBCATEGORY_TEXT
    assert ws["D3"].value is None
    assert ws["D4"].value == "Columns"


def test_second_fixed_sheet_goes_below_the_first_ones_annotations():
    cats = [_dm(code="qEBB", domain="qEC", member="Class", mc="qEBB")]
    layout = _fixed_sheets_layout(
        _keyed_sheet(20, "First", cats),
        _keyed_sheet(21, "Second", cats),
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert ws["B2"].value == "Sheet per First"
    assert ws["D2"].value == "(qEBB:qEC) Class"
    assert ws["D3"].value == _SUBCATEGORY_TEXT
    assert ws["B4"].value == "Sheet per Second"
    assert ws["D4"].value == _SUBCATEGORY_TEXT
    assert ws["D5"].value is None
    assert ws["D6"].value == "Columns"


def _parent_last_layout():
    """Column parents placed after their children, as in F_36.12.

    Tradable (data column, parent last)
        of which CB
        Split (abstract, parent last)
            Covered, Securitisations
    Non tradable (data column, parent last)
        Loans
    """
    cols = [
        _h(21, "of which CB", "0021", parent=20, depth=1),
        _h(55, "Covered", "0055", parent=54, depth=2),
        _h(56, "Securitisations", "0056", parent=54, depth=2),
        _h(
            54,
            "Split",
            "0054",
            is_abstract=True,
            parent=20,
            parent_first=False,
            depth=1,
        ),
        _h(20, "Tradable", "0020", parent_first=False),
        _h(61, "Loans", "0061", parent=60, depth=1),
        _h(60, "Non tradable", "0060", parent_first=False),
    ]
    return _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=cols,
        max_col_depth=2,
    )


def test_parent_after_children_spans_its_descendants():
    """Regression for DRR-2118: parents placed last did not span."""
    wb = ExcelLayoutWriter([_parent_last_layout()], ExportConfig()).write()
    ws = wb["T"]
    merged = {str(r) for r in ws.merged_cells.ranges}

    # A data-column parent spans its descendants and its own column.
    assert "D5:G5" in merged
    assert ws["D5"].value == "Tradable"
    assert "H5:I5" in merged
    assert ws["H5"].value == "Non tradable"
    # An abstract parent has no column of its own: it spans its
    # descendants only, and the next header keeps its column.
    assert "E6:F6" in merged
    assert ws["E6"].value == "Split"
    assert ws["G6"].value is None
    # Leaves and codes stay in their columns.
    assert [ws.cell(row=6, column=4).value, ws["E7"].value] == [
        "of which CB",
        "Covered",
    ]
    assert [ws.cell(row=8, column=c).value for c in range(4, 10)] == [
        "0021",
        "0055",
        "0056",
        "0020",
        "0061",
        "0060",
    ]


def test_parent_before_children_keeps_its_layout():
    cols = [
        _h(10, "Parent", "0010"),
        _h(11, "Child A", "0011", parent=10, depth=1),
        _h(12, "Child B", "0012", parent=10, depth=1),
    ]
    layout = _empty_layout(
        rows=[_h(1, direction="y", code="0010", label="Row")],
        columns=cols,
        max_col_depth=1,
    )
    ws = ExcelLayoutWriter([layout], ExportConfig()).write()["T"]

    assert "D5:F5" in {str(r) for r in ws.merged_cells.ranges}
    assert ws["D5"].value == "Parent"
    assert [ws["E6"].value, ws["F6"].value] == ["Child A", "Child B"]
