"""Excel workbook writer for table layouts.

Takes processed TableLayout dataclasses and renders them to an
openpyxl Workbook with formatting, merged headers, annotations,
comments, and outline groups.
"""

from __future__ import annotations

from copy import copy
from typing import Any, NamedTuple, Optional

from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.colors import Color
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink

from dpmcore.services.layout_exporter.models import (
    CellData,
    DimensionMember,
    Enumeration,
    EnumValue,
    ExportConfig,
    LayoutHeader,
    TableLayout,
)

# --- Style constants ---

_THIN = Side(style="thin")
_BORDER_ALL = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_GREY_FILL = PatternFill(
    start_color="D8D8D8", end_color="D8D8D8", fill_type="solid"
)
_EXCLUDED_FILL = PatternFill(
    start_color="999999", end_color="999999", fill_type="solid"
)
# Void cells are excluded too, so they get a darker grey to stand out
# from the cells that are merely not reportable.
_VOID_FILL = PatternFill(
    start_color="595959", end_color="595959", fill_type="solid"
)
# Cells whose datapoint is shared with another cell of the workbook:
# "identities" in DPM terms — the same figure reported in two places.
_IDENTITY_FILL = PatternFill(
    start_color="FFFF00", end_color="FFFF00", fill_type="solid"
)
# Key cells of open tables: the variables that identify a reported row
# rather than carrying a reported figure.
_KEY_FILL = PatternFill(
    start_color="C4D79B", end_color="C4D79B", fill_type="solid"
)
# Cells of a table under construction, whose variable has not been
# generated yet: what they show comes from the table's structure.
_PENDING_FILL = PatternFill(
    start_color="FDE9D9", end_color="FDE9D9", fill_type="solid"
)
_PENDING_NOTE = "No variable generated for this cell yet."
# Modelling set on the table itself rather than on one of its headers.
_TABLE_LEVEL_LABEL = "Whole table"
# Its box is blue so it is not taken for a sheet (Z-axis) header, which
# sits right below it in the grey of the other headers.
_TABLE_LEVEL_FILL = PatternFill(
    start_color="BDD7EE", end_color="BDD7EE", fill_type="solid"
)
_TABLE_LEVEL_NOTE = "Set on the table itself: applies to every cell."
_DERIVED_NOTE = "Property and dimensions derived from the table structure."
# Excel worksheet titles are limited to 31 characters.
_MAX_SHEET_TITLE = 31
# Cap the identity list in a tooltip; a few datapoints are reported in
# dozens of cells and the comment box would be unreadable.
_MAX_IDENTITIES_IN_TOOLTIP = 15
# Excel rejects a comment longer than 32,767 characters and shows a
# repair dialog for the whole workbook, so the list of possible values
# of a very large hierarchy (NACE runs to 841 codes) is cut short.
_MAX_TOOLTIP_CHARS = 30000
# Comment box geometry: it grows with the text so a long value list is
# readable without resizing, up to a height that still fits a screen.
_COMMENT_WIDTH = 400
_COMMENT_MIN_HEIGHT = 200
_COMMENT_MAX_HEIGHT = 600
_COMMENT_LINE_HEIGHT = 14

_TITLE_FONT = Font(bold=True, size=11)
_HEADER_FONT = Font(bold=True, size=10)
_DATA_FONT = Font(size=9)

# Data type code -> display symbol (matching EBA convention)
_DATA_TYPE_SYMBOLS: dict[str, str] = {
    "b": "TRUE/FALSE",
    "t": "TRUE",
    "d": "yyyy-mm-dd",
    "m": "\u20ac\u00a3$",  # €£$
    "p": "%",
    "i": "#",
    "r": "#.###",
    "s": "text",
}

# Dimension annotation colors (cycling palette)
_DIM_COLORS = [
    "0000CC",
    "CC0000",
    "006600",
    "990099",
    "CC6600",
    "006666",
    "660066",
    "336699",
    "993333",
    "339933",
    "666699",
    "996633",
    "339966",
    "993366",
    "669933",
]


class _IndexEntry(NamedTuple):
    """One worksheet written for a table (one per Z-axis sheet)."""

    title: str
    layout: TableLayout
    sheet_label: str
    pending: int


class ExcelLayoutWriter:
    """Writes one or more TableLayouts to an openpyxl Workbook."""

    def __init__(
        self,
        layouts: list[TableLayout],
        config: Optional[ExportConfig] = None,
    ) -> None:
        """Initialise with the layouts to render and optional config."""
        self.layouts = layouts
        self.config = config or ExportConfig()
        # {variable_vid: [cell location, ...]} for shared datapoints;
        # filled in write().
        self.identities: dict[int, list[str]] = {}
        self.wb = Workbook()
        # Remove default sheet (Workbook() always creates one).
        if self.wb.sheetnames:  # pragma: no branch
            del self.wb[self.wb.sheetnames[0]]

    def write(self) -> Workbook:
        """Write all table layouts and return the workbook."""
        # Sort layouts alphabetically by table code
        sorted_layouts = sorted(self.layouts, key=lambda lo: lo.table_code)

        # Identities are shared datapoints, so they are computed over
        # the whole workbook — one module for export_module().
        self.identities = _build_identity_index(sorted_layouts)

        entries: list[_IndexEntry] = []
        used_titles: set[str] = set()
        for layout in sorted_layouts:
            for active_sheets, sheet_id, sheet in _sheet_renderings(layout):
                title = _worksheet_title(
                    layout.table_code,
                    sheet,
                    used_titles,
                )
                self._write_table(layout, active_sheets, sheet_id, title)
                entries.append(
                    _IndexEntry(
                        title=title,
                        layout=layout,
                        sheet_label=sheet.label if sheet else "",
                        pending=_count_pending_cells(
                            layout,
                            sheet_id,
                            active_sheets,
                        ),
                    ),
                )

        # Add index sheet at the beginning
        self._write_index(entries)

        return self.wb

    def _write_index(self, entries: list[_IndexEntry]) -> None:
        """Write an index sheet with hyperlinks to each worksheet."""
        ws = self.wb.create_sheet(title="Index", index=0)

        # Title
        ws.cell(row=1, column=1, value="Table Index").font = Font(
            bold=True,
            size=14,
        )

        # A "Sheet" column is only meaningful when at least one table
        # was split into one worksheet per Z-axis sheet.
        has_sheets = any(e.sheet_label for e in entries)
        # So is a "Pending" one: it counts the cells still waiting for
        # a variable, which is zero for a finished dictionary.
        has_pending = any(e.pending for e in entries)

        # Column headers
        headers = ["#", "Table Code", "Table Name"]
        if has_sheets:
            headers.append("Sheet")
        if has_pending:
            headers.append("Cells without a variable")
        for col, header in enumerate(headers, start=1):
            cell = ws.cell(row=3, column=col, value=header)
            cell.font = _HEADER_FONT
            cell.fill = _GREY_FILL
            cell.border = _BORDER_ALL

        # Table entries with hyperlinks
        for i, entry in enumerate(entries):
            row = 4 + i
            ws.cell(row=row, column=1, value=i + 1).border = _BORDER_ALL

            code_cell = ws.cell(
                row=row, column=2, value=entry.layout.table_code
            )
            code_cell.border = _BORDER_ALL
            code_cell.font = Font(color="0000CC", underline="single")
            # An internal link needs a quoted location: titles carry
            # dots, spaces and parentheses, which Excel rejects
            # unquoted.
            code_cell.hyperlink = Hyperlink(
                ref=code_cell.coordinate,
                location=f"'{entry.title}'!A1",
            )

            name_cell = ws.cell(
                row=row, column=3, value=entry.layout.table_name
            )
            name_cell.border = _BORDER_ALL

            if has_sheets:
                sheet_cell = ws.cell(
                    row=row, column=4, value=entry.sheet_label
                )
                sheet_cell.border = _BORDER_ALL

            if has_pending:
                count = entry.pending
                pending_cell = ws.cell(
                    row=row,
                    column=5 if has_sheets else 4,
                    value=count,
                )
                pending_cell.border = _BORDER_ALL
                if count:
                    pending_cell.fill = _PENDING_FILL

        # Column widths
        ws.column_dimensions["A"].width = 6
        ws.column_dimensions["B"].width = 18
        ws.column_dimensions["C"].width = 80
        if has_sheets:
            ws.column_dimensions["D"].width = 50
        if has_pending:
            ws.column_dimensions["E" if has_sheets else "D"].width = 26

    def _write_table(  # noqa: C901
        self,
        layout: TableLayout,
        active_sheets: list[LayoutHeader],
        sheet_id: Optional[int],
        title: str,
    ) -> None:
        """Write one grid of a table layout to a worksheet.

        ``active_sheets`` are the Z-axis headers annotated on this
        worksheet and ``sheet_id`` the sheet its data cells are read
        from: one worksheet per Z sheet for sheet-scoped tables, a
        single worksheet carrying every Z header otherwise.
        """
        ws = self.wb.create_sheet(title=title)

        # True when this worksheet renders one specific Z sheet (rather
        # than a single grid whose Z headers are fixed context).
        per_sheet = bool(active_sheets) and (
            active_sheets[0].header_id == sheet_id
        )
        sheet_code = active_sheets[0].code if per_sheet else ""

        cfg = self.config
        code_row_offset = 1 if cfg.show_code_row else 0
        code_col_offset = 1 if cfg.show_code_column else 0

        # Layout geometry
        # Row 1: title
        # Next: a gap row, one row per table-level dimension, then
        #       another gap row (only for tables with modelling of
        #       their own)
        # Next: one row per annotated Z header, the first one taking
        #       as many as its annotations need, then a gap row (only
        #       for tables with sheets)
        # Next: "Columns" label + row annotation dimension headers
        # Next: column header depth levels (start + 1 + depth)
        # Then: column code row (if enabled)
        # Then: data rows

        # The table's own modelling is an annotation like those around
        # the grid, so it goes with them.
        table_dims = _table_level_dimensions(layout) if cfg.annotate else []
        # One annotation row per item of the first Z header's modelling
        # (context items and property), then one for its subcategory;
        # the header's label takes a row even without annotations.
        sheet_label_dims = (
            active_sheets[0].categorisations if active_sheets else []
        )
        first_sheet_rows = len(sheet_label_dims)
        if active_sheets and _has_subcategory(active_sheets[0]):
            first_sheet_rows += 1
        first_sheet_rows = max(first_sheet_rows, 1)
        table_block_row, first_sheet_row, col_header_start_row = _top_rows(
            len(table_dims),
            len(active_sheets),
            first_sheet_rows,
        )
        col_label_rows = layout.max_col_depth + 1
        col_code_row = (
            col_header_start_row + 1 + col_label_rows
            if cfg.show_code_row
            else 0
        )
        data_start_row = (
            col_header_start_row + 1 + col_label_rows + code_row_offset
        )

        # Column geometry
        # Col A: "Rows" label (merged)
        # Col B: row labels
        # Col C: row codes (if enabled)
        # Cols after: data columns
        row_label_col = 2  # B
        row_code_col = 3 if cfg.show_code_column else 0
        data_start_col = (
            2 + code_col_offset + 1
        )  # after labels + optional codes

        # --- Build column position map ---
        # VBA logic: if the previous header was abstract, the current one
        # shares its position (abstract occupies same column as first child).
        # Otherwise, increment. An abstract header placed after its
        # children (parent_first=False) shares the column of the one
        # before it, its last descendant, instead of the next one's.
        col_positions: dict[int, int] = {}
        pos = 0
        prev_abstract = False
        for ch in layout.columns:
            if ch.is_abstract and not ch.parent_first and pos > 0:
                col_positions[ch.header_id] = pos  # share with last child
                continue
            if prev_abstract:
                col_positions[ch.header_id] = pos  # share with abstract
            else:
                pos += 1
                col_positions[ch.header_id] = pos
            prev_abstract = ch.is_abstract

        num_visible_cols = pos

        # --- Title ---
        title_text = f"{layout.table_code} - {layout.table_name}"
        title_cell = ws.cell(row=1, column=1, value=title_text)
        title_cell.font = _TITLE_FONT
        title_cell.fill = _GREY_FILL
        title_cell.border = _BORDER_ALL
        # Merge title across all columns. data_start_col is always
        # >= 3 (label cols + optional code col), so end_col is always
        # > 1 when there's any content; the guard is defensive.
        end_col = data_start_col + num_visible_cols - 1
        if end_col > 1:  # pragma: no branch
            ws.merge_cells(
                start_row=1,
                start_column=1,
                end_row=1,
                end_column=max(end_col, 1),
            )

        # --- Sheet header (Z-axis) ---
        # For tables with sheets:
        #   First row: "Sheet: {label}" (one worksheet per sheet) or
        #           "Sheet per {label}" (Z header as fixed context).
        #           The data columns hold its annotations from that row
        #           down: one per item of its modelling, then its
        #           subcategory
        #   Next rows: one per further Z header, with its label and
        #           its subcategory
        #   Following row: empty gap
        if active_sheets:
            # Annotation labels in data_start_col, in the
            # "(member_code:domain_code) label" format
            for offset, dm in enumerate(sheet_label_dims):
                label_text = (
                    f"({dm.member_code}:{dm.domain_code}) {dm.member_label}"
                )
                ann_label_cell = ws.cell(
                    row=first_sheet_row + offset,
                    column=data_start_col,
                    value=label_text,
                )
                ann_label_cell.font = Font(bold=True, size=9)
                ann_label_cell.alignment = Alignment(horizontal="left")

            for sheet_idx, sh in enumerate(active_sheets):
                if sheet_idx == 0:
                    sheet_row = first_sheet_row
                    subcategory_row = first_sheet_row + len(sheet_label_dims)
                else:
                    sheet_row = (
                        first_sheet_row + first_sheet_rows + sheet_idx - 1
                    )
                    subcategory_row = sheet_row

                # Sheet header label + annotation value
                prefix = "Sheet: " if per_sheet else "Sheet per "
                sc = ws.cell(
                    row=sheet_row,
                    column=row_label_col,
                    value=f"{prefix}{sh.label}",
                )
                sc.font = _HEADER_FONT
                sc.fill = _GREY_FILL
                sc.border = _BORDER_ALL
                sc.alignment = Alignment(
                    horizontal="center", vertical="center"
                )

                # Annotation value: SubCategory info
                if _has_subcategory(sh):
                    cat = sh.subcategory_cat_code
                    sc_code = sh.subcategory_code
                    sc_desc = sh.subcategory_description
                    ann_val = f"({cat}:{sc_code}({cat}))  ({sc_desc})"
                    if sh.is_key:
                        ann_val += " <Key value> "
                    ann_val_cell = ws.cell(
                        row=subcategory_row,
                        column=data_start_col,
                        value=ann_val,
                    )
                    ann_val_cell.font = Font(size=9)
                    ann_val_cell.alignment = Alignment(horizontal="left")

                if cfg.add_header_comments:
                    # An open-sheet table keys its sheets off the Z
                    # header's variable, so its possible values belong
                    # here — there is no key cell to hang them on.
                    parts = []
                    if sh.categorisations:
                        parts.append(
                            _format_categorisations(sh.categorisations)
                        )
                    if sh.is_key:
                        parts.append(_key_cell_tooltip(sh))
                    if parts:
                        sc.comment = _comment("\n\n".join(parts))

        # --- "Columns" label ---
        col_cell = ws.cell(
            row=col_header_start_row, column=data_start_col, value="Columns"
        )
        col_cell.font = _HEADER_FONT
        col_cell.fill = _GREY_FILL
        col_cell.border = Border(
            left=_THIN, right=_THIN, top=_THIN, bottom=Side(style=None)
        )
        col_cell.alignment = Alignment(horizontal="center")
        if num_visible_cols > 1:
            ws.merge_cells(
                start_row=col_header_start_row,
                start_column=data_start_col,
                end_row=col_header_start_row,
                end_column=data_start_col + num_visible_cols - 1,
            )

        # --- Column headers ---
        for ch in layout.columns:
            col_offset = col_positions[ch.header_id]
            if col_offset == 0:  # pragma: no cover
                # Defensive: pos starts at 0 and is always incremented
                # before assignment, so col_positions values are >= 1.
                continue

            excel_col = data_start_col - 1 + col_offset

            # Column label at (col_header_start_row + 1 + depth)
            label_row = col_header_start_row + 1 + ch.depth
            label_text = ch.label
            if not cfg.show_code_row and not ch.is_abstract:
                label_text = f"{ch.code} {ch.label}"
            if ch.is_abstract and cfg.show_abstract_header_codes:
                label_text = f"{ch.code} {ch.label}"

            cell = ws.cell(row=label_row, column=excel_col, value=label_text)
            cell.fill = _GREY_FILL
            cell.border = _BORDER_ALL
            cell.alignment = Alignment(
                horizontal="center",
                vertical="top",
                wrap_text=True,
            )
            cell.font = _HEADER_FONT

            # Column code row
            if cfg.show_code_row and not ch.is_abstract and col_code_row:
                code_cell = ws.cell(row=col_code_row, column=excel_col)
                code_cell.value = ch.code
                code_cell.number_format = "@"  # text format
                code_cell.fill = _GREY_FILL
                code_cell.border = _BORDER_ALL
                code_cell.alignment = Alignment(horizontal="center")

            # Header tooltip
            if cfg.add_header_comments and ch.categorisations:
                cell.comment = _comment(
                    _format_categorisations(ch.categorisations)
                )

        # Grey-fill the entire column header grid (including empty cells)
        if num_visible_cols > 0 and layout.max_col_depth >= 0:
            header_top = col_header_start_row
            header_bottom = col_header_start_row + 1 + layout.max_col_depth
            if cfg.show_code_row:
                header_bottom += 1
            for r in range(header_top, header_bottom + 1):
                for c_off in range(1, num_visible_cols + 1):
                    ec = data_start_col - 1 + c_off
                    cell = ws.cell(row=r, column=ec)
                    if cell.fill.fill_type is None:  # unfilled
                        cell.fill = _GREY_FILL

        # Merge column headers: vertical borders for leaves,
        # horizontal merges for parents.
        _merge_column_headers(
            ws,
            layout.columns,
            col_positions,
            col_header_start_row + 1,
            data_start_col,
            layout.max_col_depth,
        )

        # --- Row headers ---
        # "Rows" label
        rows_label_cell = ws.cell(
            row=data_start_row,
            column=1,
            value="Rows",
        )
        rows_label_cell.font = _HEADER_FONT
        rows_label_cell.fill = _GREY_FILL
        rows_label_cell.border = _BORDER_ALL
        rows_label_cell.alignment = Alignment(
            horizontal="center",
            vertical="center",
            text_rotation=90,
        )

        # Merge "Rows" label vertically
        if len(layout.rows) > 1:
            ws.merge_cells(
                start_row=data_start_row,
                start_column=1,
                end_row=data_start_row + len(layout.rows) - 1,
                end_column=1,
            )

        # Row header entries
        row_positions: dict[int, int] = {}
        for i, rh in enumerate(layout.rows):
            excel_row = data_start_row + i
            row_positions[rh.header_id] = excel_row

            # Row label with indentation
            if rh.is_abstract or not cfg.show_code_column:
                label_text = f"{rh.code} {rh.label}"
            else:
                label_text = rh.label

            indent = max(0, rh.depth) * 2
            label_cell = ws.cell(
                row=excel_row,
                column=row_label_col,
                value=label_text,
            )
            label_cell.fill = _GREY_FILL
            label_cell.border = _BORDER_ALL
            label_cell.alignment = Alignment(
                horizontal="left",
                vertical="center",
                indent=indent,
                wrap_text=True,
            )

            if rh.is_abstract:
                label_cell.font = Font(bold=True, size=10)
                # Merge abstract row across all data columns
                if num_visible_cols > 0:
                    merge_end = data_start_col + num_visible_cols - 1
                    ws.merge_cells(
                        start_row=excel_row,
                        start_column=row_label_col,
                        end_row=excel_row,
                        end_column=merge_end,
                    )
            else:
                label_cell.font = Font(size=10)

            # Row code column
            if cfg.show_code_column and not rh.is_abstract:
                code_cell = ws.cell(row=excel_row, column=row_code_col)
                code_cell.value = rh.code
                code_cell.number_format = "@"  # text format
                code_cell.border = _BORDER_ALL

            # Header tooltip
            if cfg.add_header_comments and rh.categorisations:
                label_cell.comment = _comment(
                    _format_categorisations(rh.categorisations)
                )

        # --- Open-row tables ---
        if layout.is_open_row:
            self._write_open_row_data(
                ws,
                layout,
                data_start_row,
                data_start_col,
                col_positions,
                row_label_col,
                row_code_col,
                cfg,
                sheet_id,
                sheet_code,
            )

        # --- Data cells ---
        for rh in layout.rows:
            if rh.is_abstract:
                continue
            excel_row = row_positions[rh.header_id]

            for ch in layout.columns:
                if ch.is_abstract:
                    continue
                col_offset = col_positions[ch.header_id]
                excel_col = data_start_col - 1 + col_offset

                # Try to find cell data
                cell_data = layout.cells.get(
                    (rh.header_id, ch.header_id, sheet_id),
                )

                cell = ws.cell(row=excel_row, column=excel_col)
                cell.font = _DATA_FONT
                cell.border = _BORDER_ALL

                if cell_data is not None and cell_data.is_void:
                    cell.fill = _VOID_FILL
                elif cell_data is None or cell_data.is_excluded:
                    cell.fill = _EXCLUDED_FILL
                else:
                    cell.value = _cell_content(cell_data) or None
                    cell.alignment = Alignment(
                        horizontal="center",
                        vertical="center",
                        wrap_text=True,
                    )

                    # Identities: highlight datapoints reported by more
                    # than one cell of the workbook.
                    others: list[str] = []
                    if cell_data.variable_vid:
                        location = _cell_location(
                            layout.table_code,
                            rh.code,
                            ch.code,
                            sheet_code,
                        )
                        others = self._other_identity_locations(
                            cell_data.variable_vid,
                            location,
                        )
                        if others:
                            cell.fill = _IDENTITY_FILL
                    else:
                        cell.fill = _PENDING_FILL

                    # Cell tooltip
                    if cfg.add_cell_comments:
                        cell.comment = _comment(
                            _cell_tooltip(cell_data, others),
                        )

        # --- Annotations ---
        if cfg.annotate:
            self._write_annotations(
                ws,
                layout,
                data_start_row,
                data_start_col,
                row_positions,
                col_positions,
                num_visible_cols,
                row_label_col,
                col_header_start_row,
                sheet_id,
                table_dims,
                table_block_row,
            )

        # --- Outline groups ---
        _apply_row_groups(ws, layout.rows, row_positions)
        _apply_col_groups(
            ws,
            layout.columns,
            col_positions,
            data_start_col,
        )

        # --- Freeze panes ---
        freeze_ref = f"{get_column_letter(data_start_col)}{data_start_row}"
        ws.freeze_panes = freeze_ref

        # --- Column widths ---
        ws.column_dimensions["A"].width = 5
        ws.column_dimensions[get_column_letter(row_label_col)].width = 40
        if cfg.show_code_column:
            ws.column_dimensions[get_column_letter(row_code_col)].width = 8
        for col_offset in range(1, num_visible_cols + 1):
            col_letter = get_column_letter(data_start_col - 1 + col_offset)
            ws.column_dimensions[col_letter].width = 18

    def _write_open_row_data(  # noqa: C901
        self,
        ws: Any,
        layout: TableLayout,
        data_start_row: int,
        data_start_col: int,
        col_positions: dict[int, int],
        row_label_col: int,
        row_code_col: int,
        cfg: ExportConfig,
        sheet_id: Optional[int],
        sheet_code: str,
    ) -> None:
        """Write the single 'Open Rows' data row for open-row tables."""
        open_rows_cell = ws.cell(
            row=data_start_row,
            column=row_label_col,
            value="Open Rows",
        )
        open_rows_cell.fill = _GREY_FILL
        open_rows_cell.border = _BORDER_ALL
        open_rows_cell.alignment = Alignment(
            horizontal="left", vertical="center"
        )
        open_rows_cell.font = _HEADER_FONT

        # Open rows have no code, so the row code column would sit there
        # empty: merge it into the label instead.
        if row_code_col:
            ws.merge_cells(
                start_row=data_start_row,
                start_column=row_label_col,
                end_row=data_start_row,
                end_column=row_code_col,
            )
            # Merging resets the covered cell's style, so fill it after
            # the merge: Excel paints the range from the top-left cell,
            # but the trailing border has to sit on the last one.
            code_cell = ws.cell(row=data_start_row, column=row_code_col)
            code_cell.fill = _GREY_FILL
            code_cell.border = _BORDER_ALL

        for ch in layout.columns:
            if ch.is_abstract:
                continue
            col_offset = col_positions[ch.header_id]
            excel_col = data_start_col - 1 + col_offset

            cell = ws.cell(row=data_start_row, column=excel_col)
            cell.font = _DATA_FONT
            cell.border = _BORDER_ALL

            if ch.is_key:
                cell.fill = _KEY_FILL
                if ch.key_data_type_code == "e":
                    type_symbol = f"[{ch.key_property_name}]"
                else:
                    type_symbol = _DATA_TYPE_SYMBOLS.get(
                        ch.key_data_type_code,
                        ch.key_data_type_code,
                    )
                lines = (
                    []
                    if ch.key_variable_id is None
                    else [str(ch.key_variable_id)]
                )
                if type_symbol:
                    lines.append(type_symbol)
                if ch.key_property_name:
                    lines.append(f"<{ch.key_property_name}>")
                cell.value = "\n".join(lines)
                cell.alignment = Alignment(
                    horizontal="center",
                    vertical="center",
                    wrap_text=True,
                )
                if cfg.add_cell_comments:
                    cell.comment = _comment(_key_cell_tooltip(ch))
            else:
                cell_data = layout.cells.get((None, ch.header_id, sheet_id))
                if cell_data is not None and cell_data.is_void:
                    cell.fill = _VOID_FILL
                elif cell_data is None or cell_data.is_excluded:
                    cell.fill = _EXCLUDED_FILL
                else:
                    cell.value = _cell_content(cell_data) or None
                    cell.alignment = Alignment(
                        horizontal="center",
                        vertical="center",
                        wrap_text=True,
                    )

                    others = []
                    if cell_data.variable_vid:
                        location = _cell_location(
                            layout.table_code,
                            "",
                            ch.code,
                            sheet_code,
                        )
                        others = self._other_identity_locations(
                            cell_data.variable_vid,
                            location,
                        )
                        if others:
                            cell.fill = _IDENTITY_FILL
                    else:
                        cell.fill = _PENDING_FILL
                    if cfg.add_cell_comments:
                        cell.comment = _comment(
                            _cell_tooltip(cell_data, others),
                        )

    def _other_identity_locations(
        self,
        variable_vid: int,
        location: str,
    ) -> list[str]:
        """Other cells of the workbook reporting the same datapoint."""
        return [
            loc
            for loc in self.identities.get(variable_vid, [])
            if loc != location
        ]

    def _write_annotations(  # noqa: C901
        self,
        ws: Any,
        layout: TableLayout,
        data_start_row: int,
        data_start_col: int,
        row_positions: dict[int, int],
        col_positions: dict[int, int],
        num_visible_cols: int,
        row_label_col: int,
        col_header_start_row: int,
        sheet_id: Optional[int] = None,
        table_dims: Optional[list[DimensionMember]] = None,
        table_block_row: int = 3,
    ) -> None:
        """Write dimensional annotations around the data grid.

        ``table_dims`` is the table's own modelling, written as a block
        of its own from ``table_block_row`` down.
        """
        table_dims = table_dims or []
        table_members = {dm.property_id: dm for dm in table_dims}
        col_dims = _collect_axis_dimensions(layout.columns)

        # Some dimensions only appear in cell dp_categorisations but
        # not in any row header context. Add those as supplemental row
        # annotation dimensions, but only if they are NOT already shown
        # as column annotation dimensions (dimensions that vary by
        # column are column-level, not row-level). What a cell merely
        # inherits from the table is not row-level either: it has its
        # own block, and would only repeat itself on every row here.
        col_dim_set = set(col_dims)
        row_dp_cats: dict[int, list[DimensionMember]] = {}
        for cell_key, cell_data in layout.cells.items():
            row_id, _col_id, cell_sheet_id = cell_key
            if row_id is None or cell_sheet_id != sheet_id:
                continue
            if cell_data.dp_categorisations:
                extra = [
                    dm
                    for dm in cell_data.dp_categorisations
                    if _dim_display_label(dm) not in col_dim_set
                    and not _is_table_level(dm, table_members)
                ]
                if extra:
                    row_dp_cats.setdefault(row_id, []).extend(extra)

        row_dims = _collect_axis_dimensions(
            layout.rows, supplemental_cats=row_dp_cats
        )

        # Assign colors consistently across the axes and the table's
        # own block (keyed by display label)
        table_dim_labels = [_dim_display_label(dm) for dm in table_dims]
        all_dim_labels = list(
            dict.fromkeys(col_dims + row_dims + table_dim_labels),
        )
        dim_color_map: dict[str, str] = {
            label: _DIM_COLORS[i % len(_DIM_COLORS)]
            for i, label in enumerate(all_dim_labels)
        }

        # --- Table-level annotations (under the title) ---
        if table_dims:
            self._write_table_level_block(
                ws,
                table_dims,
                table_block_row,
                row_label_col,
                data_start_col,
                dim_color_map,
            )

        # --- Column annotations (below the data grid, no gap row) ---
        if col_dims:
            # Open-row tables have no layout.rows but one
            # "Open Rows" data row.
            ann_start_row = data_start_row + (
                1 if layout.is_open_row else len(layout.rows)
            )

            for dim_idx, dim_label in enumerate(col_dims):
                ann_row = ann_start_row + dim_idx
                color = dim_color_map[dim_label]

                # Dimension label in row_label_col (col B)
                label_cell = ws.cell(
                    row=ann_row,
                    column=row_label_col,
                    value=dim_label,
                )
                label_cell.font = Font(bold=True, size=9, color=color)
                label_cell.alignment = Alignment(horizontal="right")

                # Member values per column
                for ch in layout.columns:
                    if ch.is_abstract:
                        continue
                    col_offset = col_positions[ch.header_id]
                    excel_col = data_start_col - 1 + col_offset

                    member = _find_member_by_label(
                        ch.categorisations, dim_label
                    )
                    if member:
                        display = _annotation_display(member, ch)
                    elif ch.is_key:
                        key_dm = _find_member_by_label(
                            ch.key_categorisations, dim_label
                        )
                        if key_dm:
                            display = _key_member_display(key_dm, ch)
                            # Use key_dm as sentinel for the write below.
                            member = key_dm
                    if member:
                        mc = ws.cell(
                            row=ann_row, column=excel_col, value=display
                        )
                        mc.font = Font(size=9, color=color)
                        mc.alignment = Alignment(
                            horizontal="center",
                            wrap_text=True,
                        )

        # --- Row annotations (right of the data grid, no gap column) ---
        if row_dims:
            ann_start_col = data_start_col + num_visible_cols
            # Span: col_header_start_row + max_col_depth to +1
            ann_header_row = col_header_start_row + layout.max_col_depth

            for dim_idx, dim_label in enumerate(row_dims):
                ann_col = ann_start_col + dim_idx
                color = dim_color_map[dim_label]

                # Dimension label at ann_header_row, merged with next row
                label_cell = ws.cell(
                    row=ann_header_row,
                    column=ann_col,
                    value=dim_label,
                )
                label_cell.font = Font(bold=True, size=9, color=color)
                label_cell.alignment = Alignment(
                    horizontal="left",
                    vertical="bottom",
                    wrap_text=True,
                )
                ws.merge_cells(
                    start_row=ann_header_row,
                    start_column=ann_col,
                    end_row=ann_header_row + 1,
                    end_column=ann_col,
                )

                # Member values per row
                for rh in layout.rows:
                    if rh.is_abstract:
                        continue
                    excel_row = row_positions[rh.header_id]

                    member = _find_member_by_label(
                        rh.categorisations, dim_label
                    )
                    if member is None and rh.header_id in row_dp_cats:
                        member = _find_member_by_label(
                            row_dp_cats[rh.header_id], dim_label
                        )
                    if member:
                        display = _annotation_display(member, rh)
                        mc = ws.cell(
                            row=excel_row, column=ann_col, value=display
                        )
                        mc.font = Font(size=9, color=color)
                        mc.alignment = Alignment(horizontal="left")

                # Set annotation column width
                ws.column_dimensions[get_column_letter(ann_col)].width = 25

    def _write_table_level_block(
        self,
        ws: Any,
        table_dims: list[DimensionMember],
        start_row: int,
        row_label_col: int,
        data_start_col: int,
        dim_color_map: dict[str, str],
    ) -> None:
        """Write the modelling that applies to the whole table.

        It is laid out like the sheet block right below it — a box in
        the row label column naming the scope, and the annotation
        itself in the data columns, one row per dimension in the
        colour the dimension has around the grid — but its box is
        blue, so the two are not taken for one another.
        """
        end_row = start_row + len(table_dims) - 1
        box = ws.cell(
            row=start_row,
            column=row_label_col,
            value=_TABLE_LEVEL_LABEL,
        )
        if end_row > start_row:
            ws.merge_cells(
                start_row=start_row,
                start_column=row_label_col,
                end_row=end_row,
                end_column=row_label_col,
            )
        # Styled after the merge, which resets the covered cells: the
        # box is painted from its top-left cell, but each row draws
        # its own side borders.
        for row in range(start_row, end_row + 1):
            covered = ws.cell(row=row, column=row_label_col)
            covered.fill = _TABLE_LEVEL_FILL
            covered.border = _BORDER_ALL
        box.font = _HEADER_FONT
        box.alignment = Alignment(horizontal="center", vertical="center")
        if self.config.add_header_comments:
            box.comment = _comment(
                f"{_TABLE_LEVEL_NOTE}\n\n{_format_categorisations(table_dims)}"
            )

        for offset, dm in enumerate(table_dims):
            color = dim_color_map[_dim_display_label(dm)]
            cell = ws.cell(row=start_row + offset, column=data_start_col)
            cell.value = _table_level_text(dm, color)
            cell.alignment = Alignment(horizontal="left")


def _top_rows(
    table_dim_count: int,
    sheet_count: int,
    first_sheet_rows: int = 1,
) -> tuple[int, int, int]:
    """Rows of the blocks between the title and the column headers.

    Returns ``(table-level block row, first Z header row, "Columns"
    row)``. The first Z header takes ``first_sheet_rows`` rows, its
    annotations included, and any other takes one. Each block is
    followed by a gap row, and the table-level one is kept a row away
    from the title as well; a table with neither keeps the two empty
    rows it always had under its title.
    """
    table_block_row = 3
    next_row = 2
    if table_dim_count:
        next_row = table_block_row + table_dim_count + 1
    first_sheet_row = next_row
    if sheet_count:
        # First Z header, one row per further one, gap.
        next_row += first_sheet_rows + (sheet_count - 1) + 1
    if not table_dim_count and not sheet_count:
        next_row += 2
    return table_block_row, first_sheet_row, next_row


def _has_subcategory(header: LayoutHeader) -> bool:
    """Whether the header's members are restricted to a subcategory."""
    return bool(header.subcategory_code and header.subcategory_cat_code)


def _table_level_dimensions(layout: TableLayout) -> list[DimensionMember]:
    """The table's own modelling, in the order dimensions are listed."""
    return sorted(
        layout.table_categorisations,
        key=lambda dm: dm.property_id,
    )


def _is_table_level(
    dm: DimensionMember,
    table_members: dict[int, DimensionMember],
) -> bool:
    """Whether a cell's member is the one it inherits from the table.

    A header may set the dimension again with another member; that one
    is the header's own and stays where the header is annotated.
    """
    table_dm = table_members.get(dm.property_id)
    return (
        table_dm is not None
        and table_dm.member_code == dm.member_code
        and table_dm.member_label == dm.member_label
    )


def _table_level_text(dm: DimensionMember, color: str) -> CellRichText:
    """``Dimension  =  Member`` with the dimension in bold.

    Both go in one cell so the text can run over the empty cells to
    its right, whatever the width of the grid below.
    """
    ink = Color(rgb=color)
    blocks = [
        TextBlock(
            InlineFont(b=True, sz=9, color=ink),
            _dim_display_label(dm),
        ),
    ]
    member = _member_display_label(dm)
    if member:
        blocks.append(
            TextBlock(InlineFont(sz=9, color=ink), f"  =  {member}"),
        )
    return CellRichText(*blocks)


def _sheet_renderings(
    layout: TableLayout,
) -> list[tuple[list[LayoutHeader], Optional[int], Optional[LayoutHeader]]]:
    """Split a layout into the worksheets it needs.

    Cells of a Z-axis table are keyed by the sheet they belong to, so
    such a table is rendered as one worksheet per Z sheet. Tables whose
    cells carry no sheet get a single worksheet on which every Z header
    is annotated as fixed context.

    Returns ``(annotated Z headers, sheet id for cell lookup, sheet)``
    per worksheet; ``sheet`` is None for a single-worksheet table.
    """
    cell_sheet_ids = {key[2] for key in layout.cells if key[2] is not None}
    if layout.sheets and cell_sheet_ids:
        per_sheet: list[
            tuple[list[LayoutHeader], Optional[int], Optional[LayoutHeader]]
        ] = [
            ([sh], sh.header_id, sh)
            for sh in layout.sheets
            if sh.header_id in cell_sheet_ids
        ]
        if per_sheet:
            return per_sheet

    # Single grid: the sheet id the cells were keyed with (usually None).
    default_sheet_id = None
    for key in layout.cells:
        default_sheet_id = key[2]
        break
    return [(layout.sheets, default_sheet_id, None)]


def _worksheet_title(
    table_code: str,
    sheet: Optional[LayoutHeader],
    used: set[str],
) -> str:
    """Build a unique worksheet title of at most 31 characters."""
    suffix = f" ({sheet.code or sheet.label})" if sheet is not None else ""
    title = table_code[: _MAX_SHEET_TITLE - len(suffix)] + suffix
    if title in used:
        # Distinct sheets can collide once truncated; keep them apart.
        counter = 2
        while True:
            tag = f"~{counter}"
            candidate = title[: _MAX_SHEET_TITLE - len(tag)] + tag
            if candidate not in used:
                title = candidate
                break
            counter += 1
    used.add(title)
    return title


def _cell_location(
    table_code: str,
    row_code: str,
    col_code: str,
    sheet_code: str,
) -> str:
    """Human-readable cell address used to report identities."""
    parts = [table_code]
    if sheet_code:
        parts.append(f"s{sheet_code}")
    if row_code:
        parts.append(f"r{row_code}")
    if col_code:
        parts.append(f"c{col_code}")
    return " ".join(parts)


def _build_identity_index(layouts: list[TableLayout]) -> dict[int, list[str]]:
    """Map VariableVID to the cells reporting it, for shared datapoints.

    Cells sharing a datapoint are "identities": the same figure is
    reported in more than one place. Only variables used by at least
    two cells are returned.
    """
    locations: dict[int, list[str]] = {}
    for layout in layouts:
        codes: dict[int, str] = {
            h.header_id: h.code
            for h in layout.rows + layout.columns + layout.sheets
        }
        for (row_id, col_id, sheet_id), cd in layout.cells.items():
            if not cd.variable_vid or cd.is_excluded or cd.is_void:
                continue
            locations.setdefault(cd.variable_vid, []).append(
                _cell_location(
                    layout.table_code,
                    codes.get(row_id, "") if row_id is not None else "",
                    codes.get(col_id, ""),
                    codes.get(sheet_id, "") if sheet_id is not None else "",
                ),
            )
    return {vvid: locs for vvid, locs in locations.items() if len(locs) > 1}


def _count_pending_cells(
    layout: TableLayout,
    sheet_id: Optional[int],
    active_sheets: list[LayoutHeader],
) -> int:
    """Reportable cells of one worksheet that have no variable yet.

    A Z-axis-split table is written one worksheet per sheet, each
    rendering only the cells keyed with its own ``sheet_id``, so the
    count is taken over those alone — counting the whole layout would
    repeat the table's total on every one of its rows in the index.

    An open table draws one key cell per key column on every one of
    its worksheets, from the header rather than from a cell, and those
    count as well. So does the Z key header of an open-sheet table,
    over ``active_sheets`` — the Z headers this worksheet annotates.
    """
    pending = sum(
        1
        for (_row_id, _col_id, cell_sheet_id), cd in layout.cells.items()
        if cell_sheet_id == sheet_id
        and not cd.variable_vid
        and not cd.is_excluded
        and not cd.is_void
    )
    # The key cells of an open table are rendered from their header
    # and have no ``cells`` entry of their own, so they have to be
    # counted here too — the worksheet already flags them as pending.
    if not layout.rows:
        pending += sum(
            1
            for ch in layout.columns
            if ch.is_key and not ch.is_abstract and not ch.key_variable_vid
        )
    # An open-sheet table keys its sheets off the Z header's variable,
    # which the worksheet flags as pending in the header's comment
    # rather than in a cell of its own.
    pending += sum(
        1
        for sh in active_sheets
        if sh.is_key and not sh.is_abstract and not sh.key_variable_vid
    )
    return pending


def _cell_content(cell_data: CellData) -> str:
    """What a data cell shows: variable id, data type and sign.

    A cell whose variable has not been generated yet has no id to
    show, so it starts at the data type — blank when even that is
    unknown.
    """
    lines = []
    if cell_data.variable_vid:
        lines.append(str(cell_data.variable_id or cell_data.variable_vid))
    if cell_data.data_type_code:
        if cell_data.data_type_code == "e" and cell_data.domain_label:
            lines.append(f"[{cell_data.domain_label}]")
        elif cell_data.data_type_code in _DATA_TYPE_SYMBOLS:
            lines.append(_DATA_TYPE_SYMBOLS[cell_data.data_type_code])
    # Only the sign stored on the cell is shown: a NULL sign is
    # "No Sign" in DPM Studio and must not be reported as positive
    # (DRR-1967, DRR-1970).
    if cell_data.sign:
        lines.append(cell_data.sign)
    return "\n".join(lines)


def _cell_tooltip(cell_data: CellData, identities: list[str]) -> str:
    """Tooltip for a data cell: variable ids, identities, dimensions."""
    lines = []
    if not cell_data.variable_vid:
        lines.append(_PENDING_NOTE)
        if cell_data.is_derived:
            lines.append(_DERIVED_NOTE)
    if cell_data.variable_id:
        lines.append(f"VariableID = {cell_data.variable_id}")
    if cell_data.variable_vid:
        lines.append(f"VariableVID = {cell_data.variable_vid}")
    if identities:
        shown = identities[:_MAX_IDENTITIES_IN_TOOLTIP]
        lines.append("")
        lines.append("Identity - same datapoint also reported in:")
        lines.extend(f"  {loc}" for loc in shown)
        hidden = len(identities) - len(shown)
        if hidden:
            lines.append(f"  ... and {hidden} more")
    if cell_data.dp_categorisations:
        lines.append("")
        lines.append(_format_categorisations(cell_data.dp_categorisations))
    if cell_data.enumeration:
        lines.append("")
        lines.append(_format_enumeration(cell_data.enumeration))
    return _fit_tooltip("\n".join(lines))


def _key_cell_tooltip(header: LayoutHeader) -> str:
    """Tooltip for the key cell of an open table."""
    lines = []
    if not header.key_variable_vid:
        lines.append(_PENDING_NOTE)
        if header.key_property_name:
            lines.append(_DERIVED_NOTE)
    if header.key_variable_id:
        lines.append(f"VariableID = {header.key_variable_id}")
    if header.key_variable_vid:
        lines.append(f"VariableVID = {header.key_variable_vid}")
    if header.key_property_name:
        lines.append(f"Property = {header.key_property_name}")
    if header.key_enumeration:
        lines.append("")
        lines.append(_format_enumeration(header.key_enumeration))
    return _fit_tooltip("\n".join(lines))


def _format_enumeration(enum: Enumeration) -> str:
    """Format the possible values of an enumerated cell.

    Child values are indented under their parent, matching the order
    and nesting of the hierarchy.
    """
    title = f"Possible values - ({enum.code}) {enum.name}"
    lines = [f"{title} [{len(enum.values)}]:"]
    lines.extend(
        f"  {'  ' * value.depth}({_member_signature(enum, value)}) "
        f"{value.label}"
        for value in enum.values
    )
    return "\n".join(lines)


def _member_signature(enum: Enumeration, value: EnumValue) -> str:
    """Fully qualified member signature, e.g. ``eba_CU:ALL``.

    Members imported without a signature fall back to the plain
    ``domain:code`` pair — the domain being the category the member is
    filed in, which is the hierarchy's own unless it hangs from a
    super-category.
    """
    domain = value.category_code or enum.category_code
    return value.signature or f"{domain}:{value.code}"


def _fit_tooltip(text: str) -> str:
    """Cut a tooltip down to what Excel accepts, on a line boundary."""
    if len(text) <= _MAX_TOOLTIP_CHARS:
        return text
    lines = text.split("\n")
    # The marker counts against the cap too, so reserve its longest
    # possible form up front. Without this the result overshoots by the
    # marker's length, which would also make a second pass over an
    # already-fitted tooltip truncate it again.
    budget = _MAX_TOOLTIP_CHARS - len(f"... and {len(lines)} more lines\n")
    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        used += len(line) + 1
        if used > budget:
            hidden = len(lines) - index
            if not kept:
                # A first line longer than the whole budget would leave
                # the tooltip with nothing but the marker, so cut the
                # line itself instead of dropping it.
                kept.append(line[:budget])
                hidden -= 1
            if hidden:
                kept.append(f"... and {hidden} more lines")
            break
        kept.append(line)
    return "\n".join(kept)


def _comment(text: str) -> Comment:
    """Build a comment sized to its content.

    The text is fitted here rather than by the callers: several
    tooltips are assembled from parts that were each fitted on their
    own, and only their concatenation can breach Excel's limit.
    """
    fitted = _fit_tooltip(text)
    height = _COMMENT_MIN_HEIGHT + _COMMENT_LINE_HEIGHT * max(
        0, fitted.count("\n") - 8
    )
    return Comment(
        fitted,
        "dpmcore",
        width=_COMMENT_WIDTH,
        height=min(height, _COMMENT_MAX_HEIGHT),
    )


def _collect_axis_dimensions(
    headers: list[LayoutHeader],
    supplemental_cats: Optional[dict[int, list[DimensionMember]]] = None,
) -> list[str]:
    """Collect dimensions that have at least one value on this axis.

    Returns a sorted list of dimension display labels, deduplicated by label
    (so "Main Property" / ATY appears once). ATY dimensions sort first.

    supplemental_cats: optional dict mapping header_id ->
    list[DimensionMember] from dp_categorisations, to pick up
    dimensions not in header categorisations.
    """
    # key=label -> (first_property_id, dimension_code) for sort ordering
    seen: dict[str, tuple[int, str]] = {}
    for h in headers:
        if h.is_abstract:
            continue
        all_cats = list(h.categorisations)
        if supplemental_cats and h.header_id in supplemental_cats:
            all_cats.extend(supplemental_cats[h.header_id])
        if h.is_key:
            all_cats.extend(h.key_categorisations)
        for dm in all_cats:
            label = _dim_display_label(dm)
            if label not in seen:
                seen[label] = (dm.property_id, dm.dimension_code or "")

    def _sort_key(label: str) -> tuple[int, int]:
        prop_id, dim_code = seen[label]
        # ATY dimensions (Main Property) sort before all others
        return (0 if dim_code == "ATY" else 1, prop_id)

    return sorted(seen.keys(), key=_sort_key)


def _dim_display_label(dm: DimensionMember) -> str:
    """Format a dimension header label: ``(DimCode:DomainCode) Label``."""
    if dm.dimension_code == "ATY" or not dm.dimension_code:
        return dm.dimension_label
    return f"({dm.dimension_code}:{dm.domain_code}) {dm.dimension_label}"


def _member_display_label(dm: DimensionMember) -> str:
    """Format a member annotation: ``(DomainCode:MemberCode) Label``."""
    if dm.dimension_code == "ATY":
        if dm.member_code:
            return f"({dm.member_code}) {dm.member_label}"
        return dm.member_label
    if dm.domain_code and dm.member_code:
        return f"({dm.domain_code}:{dm.member_code}) {dm.member_label}"
    return dm.member_label


def _annotation_display(dm: DimensionMember, header: LayoutHeader) -> str:
    """Format an axis annotation member of *header*.

    The header's subcategory restricts the values of its own property
    (the main property), so only that member gets the
    ``[cat:subcat]`` suffix; context items are shown plain.
    """
    display = _member_display_label(dm)
    if (
        header.subcategory_code
        and header.subcategory_cat_code
        and dm.property_id == header.property_id
    ):
        display += f"[{header.subcategory_cat_code}:{header.subcategory_code}]"
    return display


def _key_member_display(dm: DimensionMember, ch: LayoutHeader) -> str:
    """Format the member value for a key column annotation as '<Key value>'."""
    if ch.subcategory_code and ch.subcategory_cat_code:
        return (
            f"({dm.domain_code}:"
            f"{ch.subcategory_code}({ch.subcategory_cat_code})) "
            f"<Key value>[{ch.subcategory_cat_code}:"
            f"{ch.subcategory_code}]"
        )
    return f"({dm.domain_code}:) <Key value>"


def _find_member_by_label(
    cats: list[DimensionMember],
    dim_display_label: str,
) -> Optional[DimensionMember]:
    """Find a DimensionMember matching a given dimension display label."""
    for dm in cats:
        if _dim_display_label(dm) == dim_display_label:
            return dm
    return None


def _format_categorisations(cats: list[DimensionMember]) -> str:
    """Format categorisations as tooltip text: Dimension = Member."""
    lines = [f"{dm.dimension_label}  =  {dm.member_label}" for dm in cats]
    return "\n".join(lines)


def _merge_column_headers(  # noqa: C901
    ws: Any,
    columns: list[LayoutHeader],
    col_positions: dict[int, int],
    col_header_start_row: int,
    data_start_col: int,
    max_depth: int,
) -> None:
    """Apply column header merging and border patterns.

    col_header_start_row is the FIRST column header row (depth-0 row).

    - Leaf columns at depth < max_depth: remove bottom border, add empty
      cells below with vertical border pattern (no merge).
    - Non-leaf parent columns (abstract or not): horizontal merge across
      their descendant span; add empty cells below with border pattern.
    """
    parent_ids: set[int] = set()
    for ch in columns:
        if ch.parent_header_id is not None:
            parent_ids.add(ch.parent_header_id)

    by_id: dict[int, LayoutHeader] = {ch.header_id: ch for ch in columns}

    # Pass 1: border pattern for non-abstract columns at depth < max_depth
    for ch in columns:
        if ch.is_abstract:
            continue
        col_offset = col_positions.get(ch.header_id, 0)
        if col_offset == 0:
            continue
        excel_col = data_start_col - 1 + col_offset
        label_row = col_header_start_row + ch.depth
        last_depth_row = col_header_start_row + max_depth

        if ch.depth < max_depth:
            # Remove bottom border so the empty cells below visually connect
            # with the label. Non-abstract parents need this too: descendants
            # sit at other column positions, so the parent's own column has
            # only empty cells below the label. The descendant columns get
            # their separator from the next-depth label's own top border.
            cell = ws.cell(row=label_row, column=excel_col)
            cell.border = Border(
                left=_THIN,
                top=_THIN,
                right=_THIN,
                bottom=Side(style=None),
            )

            # Empty cells below: intermediate=L+R, last=L+R+B (no top)
            for r in range(label_row + 1, last_depth_row + 1):
                empty_cell = ws.cell(row=r, column=excel_col)
                empty_cell.fill = _GREY_FILL
                if r < last_depth_row:
                    empty_cell.border = Border(left=_THIN, right=_THIN)
                else:
                    empty_cell.border = Border(
                        left=_THIN,
                        right=_THIN,
                        bottom=_THIN,
                    )

    # Pass 2: horizontal merge for all parent headers
    # (abstract and non-abstract).
    for ch in columns:
        if ch.header_id not in parent_ids:
            continue
        col_offset = col_positions.get(ch.header_id, 0)
        if col_offset == 0:
            continue

        # Find positions of all non-abstract descendants
        desc_positions: list[int] = []
        for other in columns:
            if other.header_id == ch.header_id:
                continue
            if not other.is_abstract and _is_descendant(
                other, ch.header_id, by_id
            ):
                p = col_positions.get(other.header_id, 0)
                if p > 0:
                    desc_positions.append(p)

        if desc_positions:
            # The parent's own column is left of its descendants, or
            # right of them when it is placed after them
            # (parent_first=False); an abstract parent has none.
            own = [] if ch.is_abstract else [col_offset]
            min_pos = min(desc_positions + own)
            max_pos = max(desc_positions + own)
            start_col = data_start_col - 1 + min_pos
            end_col = data_start_col - 1 + max_pos
            label_row = col_header_start_row + ch.depth

            if start_col != data_start_col - 1 + col_offset:
                # Only the top-left cell of a merge keeps its content.
                _move_cell(
                    ws.cell(
                        row=label_row,
                        column=data_start_col - 1 + col_offset,
                    ),
                    ws.cell(row=label_row, column=start_col),
                )

            if end_col > start_col:
                ws.merge_cells(
                    start_row=label_row,
                    start_column=start_col,
                    end_row=label_row,
                    end_column=end_col,
                )


def _move_cell(source: Any, target: Any) -> None:
    """Move a header label cell's value, style and comment."""
    target.value = source.value
    target.font = copy(source.font)
    target.fill = copy(source.fill)
    target.border = copy(source.border)
    target.alignment = copy(source.alignment)
    target.comment = source.comment
    source.value = None
    source.comment = None


def _is_descendant(
    header: LayoutHeader,
    ancestor_id: int,
    by_id: dict[int, LayoutHeader],
) -> bool:
    """Check if header is a descendant of ancestor_id."""
    current = header
    visited: set[int] = set()
    while current.parent_header_id is not None:
        if current.parent_header_id in visited:
            break
        visited.add(current.parent_header_id)
        if current.parent_header_id == ancestor_id:
            return True
        current = by_id.get(current.parent_header_id)  # type: ignore[assignment]
        if current is None:
            break
    return False


def _apply_row_groups(
    ws: Any,
    rows: list[LayoutHeader],
    row_positions: dict[int, int],
) -> None:
    """Apply Excel outline grouping to hierarchical rows."""
    for rh in rows:
        if rh.depth > 0:
            excel_row = row_positions.get(rh.header_id)
            if excel_row:
                ws.row_dimensions[excel_row].outline_level = min(rh.depth, 7)


def _apply_col_groups(
    ws: Any,
    columns: list[LayoutHeader],
    col_positions: dict[int, int],
    data_start_col: int,
) -> None:
    """Apply Excel outline grouping to hierarchical columns."""
    for ch in columns:
        if ch.depth > 0 and not ch.is_abstract:
            col_offset = col_positions.get(ch.header_id, 0)
            if col_offset > 0:
                excel_col = data_start_col - 1 + col_offset
                col_letter = get_column_letter(excel_col)
                ws.column_dimensions[col_letter].outline_level = min(
                    ch.depth,
                    7,
                )
