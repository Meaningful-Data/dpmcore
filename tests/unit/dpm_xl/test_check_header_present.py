from unittest.mock import MagicMock

import pandas as pd
import pytest

from dpmcore.dpm_xl.ast import operands
from dpmcore.dpm_xl.ast.nodes import VarID
from dpmcore.dpm_xl.ast.operands import OperandsChecking
from dpmcore.dpm_xl.model_queries import _filter_elements
from dpmcore.errors import SemanticError


def _varid(table: str, rows=None, cols=None, sheets=None) -> VarID:
    return VarID(
        table=table,
        rows=rows,
        cols=cols,
        sheets=sheets,
        default=None,
        interval=False,
    )


def _make_oc(
    operands: list[VarID],
    partial_selection: VarID | None = None,
) -> OperandsChecking:
    oc = object.__new__(OperandsChecking)
    table = operands[0].table
    assert table is not None
    oc.operands = {table: operands}
    oc.partial_selection = partial_selection
    return oc


class TestCheckHeaderPresentUniformOmission:
    """Uniform omission of a header means 'apply to all', must NOT raise 1-20."""

    def test_all_operands_omit_cols_no_raise(self):
        """All operands omit cols (row-only expression) are valid."""
        nodes = [
            _varid("C_02.00.a", rows=["r0010"]),
            _varid("C_02.00.a", rows=["r0040"]),
            _varid("C_02.00.a", rows=["r0490"]),
        ]
        oc = _make_oc(nodes)
        oc._check_header_present("C_02.00.a", "cols")  # must not raise

    def test_all_operands_omit_rows_no_raise(self):
        """All operands omit rows (column-only expression) are valid."""
        nodes = [
            _varid("C_07.00.a", cols=["c0215"]),
            _varid("C_07.00.a", cols=["c0216"]),
            _varid("C_07.00.a", cols=["c0220"]),
        ]
        oc = _make_oc(nodes)
        oc._check_header_present("C_07.00.a", "rows")  # must not raise

    def test_single_operand_omits_cols_no_raise(self):
        """Single operand without cols (e.g. {tTable, c0020} <= 1) are valid."""
        nodes = [_varid("C_34.07", cols=["c0020"])]
        oc = _make_oc(nodes)
        oc._check_header_present("C_34.07", "rows")  # must not raise

    def test_partial_selection_without_cols_all_operands_omit_no_raise(self):
        """partial_selection without cols and all operands omit cols must be valid."""
        ps = _varid("C_02.00.a")  # partial_selection: no cols
        nodes = [
            _varid("C_02.00.a", rows=["r0010"]),
            _varid("C_02.00.a", rows=["r0040"]),
        ]
        oc = _make_oc(nodes, partial_selection=ps)
        oc._check_header_present("C_02.00.a", "cols")  # must not raise


class TestCheckHeaderPresentMixedSpecification:
    """Mixed specification raises 1-20."""

    def test_mixed_cols_raises(self):
        """Some operands have cols and one does not must raise 1-20."""
        nodes = [
            _varid("SomeTable", rows=["r0010"], cols=["c0010"]),
            _varid("SomeTable", rows=["r0040"]),  # no cols
        ]
        oc = _make_oc(nodes)
        with pytest.raises(SemanticError, match="Missing explicit"):
            oc._check_header_present("SomeTable", "cols")

    def test_partial_selection_with_cols_skips_check(self):
        """partial_selection that specifies cols must skip the check entirely."""
        ps = _varid("SomeTable", cols=["c0010"])
        nodes = [
            _varid("SomeTable", rows=["r0010"]),  # no cols in operand
        ]
        oc = _make_oc(nodes, partial_selection=ps)
        oc._check_header_present("SomeTable", "cols")  # must not raise


class TestCheckHeaderPresentSheetsAlwaysExplicit:
    """Unlike rows/cols, omitting sheets always raises, even uniformly."""

    def test_single_operand_omits_sheets_raises(self):
        nodes = [_varid("C_07.00.b", rows=["r0110"], cols=["c0210"])]
        oc = _make_oc(nodes)
        with pytest.raises(SemanticError) as exc_info:
            oc._check_header_present("C_07.00.b", "sheets")
        assert str(exc_info.value) == (
            "Missing explicit sheets on the expression for table C_07.00.b"
        )

    def test_all_operands_omit_sheets_raises(self):
        nodes = [
            _varid("C_07.00.b", rows=["r0110"], cols=["c0210"]),
            _varid("C_07.00.b", rows=["r0120"], cols=["c0210"]),
        ]
        oc = _make_oc(nodes)
        with pytest.raises(SemanticError) as exc_info:
            oc._check_header_present("C_07.00.b", "sheets")
        assert str(exc_info.value) == (
            "Missing explicit sheets on the expression for table C_07.00.b"
        )

    def test_all_operands_declare_sheets_no_raise(self):
        nodes = [
            _varid(
                "C_07.00.b", rows=["r0110"], cols=["c0210"], sheets=["s0010"]
            ),
        ]
        oc = _make_oc(nodes)
        oc._check_header_present("C_07.00.b", "sheets")  # must not raise

    def test_partial_selection_with_sheets_skips_check(self):
        ps = _varid("C_07.00.b", sheets=["s0010"])
        nodes = [
            _varid("C_07.00.b", rows=["r0110"], cols=["c0210"]),
        ]
        oc = _make_oc(nodes, partial_selection=ps)
        oc._check_header_present("C_07.00.b", "sheets")  # must not raise


def test_range_filter_uses_between():
    """A range like r0090-0110 must translate to BETWEEN, not an exact match."""
    col = MagicMock()
    _filter_elements(MagicMock(), col, ["0090-0110"])
    col.between.assert_called_once_with("0090", "0110")


def test_exact_value_filter_does_not_use_between():
    """A single exact value must use equality, not BETWEEN."""
    col = MagicMock()
    _filter_elements(MagicMock(), col, ["0090"])
    col.between.assert_not_called()


def _grey_table_oc(monkeypatch, node: VarID) -> OperandsChecking:
    """An ``OperandsChecking`` over table T whose column 0020 is grey.

    T has rows 0010-0020 and columns 0010-0030; every cell of column
    0020 is a grey cell, with no variable and no data type, and so is
    the cell (r0020, c0030).
    """
    grey = {("0010", "0020"), ("0020", "0020"), ("0020", "0030")}
    cells = [
        (row, col, None if (row, col) in grey else int(row + col))
        for row in ("0010", "0020")
        for col in ("0010", "0020", "0030")
    ]
    frame = pd.DataFrame(
        {
            "table_code": "T",
            "row_code": [row for row, _, _ in cells],
            "column_code": [col for _, col, _ in cells],
            "sheet_code": None,
            "cell_code": [f"{{T, r{r}, c{c}}}" for r, c, _ in cells],
            "variable_id": [vid for _, _, vid in cells],
            "data_type": [None if vid is None else "PER" for *_, vid in cells],
        }
    )
    monkeypatch.setattr(
        operands.ViewDatapointsQuery,
        "get_table_data",
        staticmethod(lambda *args, **kwargs: frame.copy()),
    )
    monkeypatch.setattr(
        operands.ViewKeyComponentsQuery,
        "get_by_table",
        staticmethod(lambda *args, **kwargs: pd.DataFrame()),
    )
    oc = object.__new__(OperandsChecking)
    oc.session = MagicMock()
    oc.release_id = 1
    oc.live_table_versions = False
    oc.data = None
    oc.key_components = {}
    oc.tables = {
        "T": {"rows": node.rows, "cols": node.cols, "sheets": node.sheets}
    }
    oc.operands = {"T": [node]}
    return oc


class TestCheckTablesGreyCells:
    """Grey cells swept in by a range, wildcard or omitted axis are dropped."""

    @pytest.mark.parametrize(
        "cols",
        [["0010-0030"], ["*"], None],
        ids=["range", "wildcard", "omitted"],
    )
    def test_swept_grey_cells_are_left_out(self, monkeypatch, cols):
        node = _varid("T", rows=["0010"], cols=cols)
        oc = _grey_table_oc(monkeypatch, node)

        oc.check_tables()

        assert node.data["column_code"].tolist() == ["0010", "0030"]
        assert oc.data["variable_id"].notnull().all()

    def test_a_range_is_expanded_to_the_reportable_codes(self, monkeypatch):
        node = _varid("T", rows=["0010"], cols=["0010-0030"])

        _grey_table_oc(monkeypatch, node).check_tables()

        assert node.cols == ["0010", "0030"]

    @pytest.mark.parametrize(
        "cols", [["0020"], ["0010", "0020"]], ids=["cell", "list"]
    )
    def test_a_named_grey_cell_is_rejected(self, monkeypatch, cols):
        node = _varid("T", rows=["0010"], cols=cols)

        with pytest.raises(SemanticError) as excinfo:
            _grey_table_oc(monkeypatch, node).check_tables()

        assert excinfo.value.code == "1-17"

    def test_a_named_header_keeping_a_cell_drops_its_grey_ones(
        self, monkeypatch
    ):
        node = _varid("T", rows=["*"], cols=["0010", "0030"])

        _grey_table_oc(monkeypatch, node).check_tables()

        assert node.data["cell_code"].tolist() == [
            "{T, r0010, c0010}",
            "{T, r0010, c0030}",
            "{T, r0020, c0010}",
        ]

    def test_a_named_header_with_only_grey_cells_is_rejected(
        self, monkeypatch
    ):
        node = _varid("T", rows=["*"], cols=["0010", "0020"])

        with pytest.raises(SemanticError) as excinfo:
            _grey_table_oc(monkeypatch, node).check_tables()

        assert excinfo.value.code == "1-17"
        assert "{T, r0020, c0020}" in str(excinfo.value)
        assert "c0010" not in str(excinfo.value)

    def test_a_sweep_with_only_grey_cells_is_rejected(self, monkeypatch):
        node = _varid("T", rows=["*"], cols=["0020"])

        with pytest.raises(SemanticError) as excinfo:
            _grey_table_oc(monkeypatch, node).check_tables()

        assert excinfo.value.code == "1-17"
        assert "{T, r0020, c0020}" in str(excinfo.value)
