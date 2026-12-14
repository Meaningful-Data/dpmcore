"""AST walks shared by the documents written in Script Format 2.0.

:class:`DependencyTableExtractor` collects what each statement reads,
and at which lag, for the ``modules`` section.
"""

from __future__ import annotations

from typing import Any, List, Optional, Tuple

from dpmcore.dpm_xl.ast.nodes import (
    Constant,
    ParExpr,
    PersistentAssignment,
    UnaryOp,
    VarID,
)
from dpmcore.dpm_xl.ast.template import ASTTemplate
from dpmcore.dpm_xl.ast.where_clause import WhereClauseChecker
from dpmcore.dpm_xl.utils import tokens
from dpmcore.errors import Invalid
from dpmcore.services.script_document.modules import (
    AT_T,
    Read,
    RefDateLag,
    combine_lags,
)


def _constrains_ref_period(condition: Any) -> bool:
    """Whether a ``where`` or ``sub`` condition names ``refPeriod``."""
    if condition is None:
        return False
    checker = WhereClauseChecker()
    checker.visit(condition)
    return tokens.REF_PERIOD in checker.key_components


class DependencyTableExtractor(ASTTemplate):
    """Collect what each statement reads, and at which lag.

    Must run *after* operand resolution: a ``VarID`` inside a ``with``
    block has no table of its own until the with-context has been
    grafted onto it, and would otherwise be skipped silently.

    Every ``VarID`` read becomes a :class:`~.modules.Read`. A
    ``time_shift`` without component, or on ``refPeriod``, moves its
    operand's lag by the period shifted, or by a lag only known at run
    time when the shift is not a literal. An analytic ordered by
    ``refPeriod`` over a ``range`` window bounded on both sides reads its
    operand once per period of the window. A ``where`` or ``sub`` on
    ``refPeriod``, and any other analytic ordered by it, read periods no
    lag describes, so their operands get the lag ``None``. Each read also
    records the ``if-then-else`` branches it sits in, and the side of the
    ``time_shift`` with ``previous`` it sits in.
    """

    def __init__(self) -> None:
        """Start with no reads collected."""
        super().__init__()
        self.reads: List[Read] = []
        self._statement = 0
        self._lag: Optional[RefDateLag] = AT_T
        self._branch: Tuple[Tuple[int, str], ...] = ()
        self._conditionals = 0
        self._shift: Optional[Tuple[Any, str]] = None

    def visit_Start(self, node: Any) -> None:
        """Visit each statement, numbered by its position."""
        for index, child in enumerate(node.children):
            self._statement = index
            self.visit(child)

    def visit_PersistentAssignment(self, node: PersistentAssignment) -> None:
        """Walk the expression only -- the target is written, not read.

        ``ASTTemplate`` visits the assignment target as well, which
        would register the cell the calculation *writes* as one of the
        tables it depends on.
        """
        self.visit(node.right)

    def _visit_at(self, operand: Any, lag: Optional[RefDateLag]) -> None:
        """Visit ``operand`` as read at ``lag``."""
        previous = self._lag
        self._lag = lag
        self.visit(operand)
        self._lag = previous

    def visit_CondExpr(self, node: Any) -> None:
        """Mark the reads of each branch with the branch they sit in."""
        self.visit(node.condition)
        self._conditionals += 1
        conditional = self._conditionals
        previous = self._branch
        for side, operand in (
            ("then", node.then_expr),
            ("else", node.else_expr),
        ):
            if operand is not None:
                self._branch = (*previous, (conditional, side))
                self.visit(operand)
        self._branch = previous

    def visit_TimeShiftOp(self, node: Any) -> None:
        """A shift without component, or on ``refPeriod``, moves the lag.

        ``previous`` is read at the same lag, in place of the operand in
        the previous module version, so the reads of each side say so.
        """
        lag = self._lag
        if node.component in (None, tokens.REF_PERIOD):
            lag = combine_lags(lag, _time_shift_lag(node))
        if node.previous is None:
            self._visit_at(node.operand, lag)
            return
        outer = self._shift
        for side, operand in (
            ("operand", node.operand),
            ("previous", node.previous),
        ):
            self._shift = (node, side)
            self._visit_at(operand, lag)
        self._shift = outer

    def visit_WhereClauseOp(self, node: Any) -> None:
        """A ``where`` constraining ``refPeriod`` reads other periods."""
        shifted = _constrains_ref_period(node.condition)
        self._visit_at(node.operand, None if shifted else self._lag)
        self.visit(node.condition)

    def visit_SubOp(self, node: Any) -> None:
        """A ``sub`` on, or constrained by, ``refPeriod`` is shifted."""
        shifted = any(
            sub.property_code == tokens.REF_PERIOD
            or _constrains_ref_period(sub.value)
            for sub in node.substitutions
        )
        self._visit_at(node.operand, None if shifted else self._lag)
        for sub in node.substitutions:
            self.visit(sub.value)

    def visit_AggregationOp(self, node: Any) -> None:
        """An analytic ordered by ``refPeriod`` reads other periods.

        A ``range`` window bounded on both sides, such as ``between 4 Q
        preceding and 1 Q preceding``, reads every period it covers, each
        at its own lag. Any other window reads periods no lag describes.
        """
        clause = node.analytic_clause
        if clause is None or not any(
            item.key_name == tokens.REF_PERIOD for item in clause.order_by
        ):
            self.visit(node.operand)
            return

        lags: List[Optional[RefDateLag]] = [None]
        window = clause.window
        if window is not None and window.frame_type == "range":
            start, end = (
                AT_T
                if bound.bound_type == "current_data_point"
                else RefDateLag.of_time_shift(
                    bound.period,
                    bound.n if bound.bound_type == "n_preceding" else -bound.n,
                )
                if bound.bound_type in ("n_preceding", "n_following")
                and bound.period
                and bound.n is not None
                else None
                for bound in (window.start, window.end)
            )
            if start is not None and end is not None:
                # Both bounds in one unit: the other's when one is the
                # current period, months or days when they differ.
                if start.value and end.value and start.unit != end.unit:
                    start, end = start.in_base_unit(), end.in_base_unit()
                unit = start.unit if start.value else end.unit
                if (
                    start.value is not None
                    and end.value is not None
                    and start.value <= end.value
                    and (end.value == 0 or end.unit == unit)
                ):
                    lags = [
                        RefDateLag(value, unit) if value else AT_T
                        for value in range(start.value, end.value + 1)
                    ]
        for lag in lags:
            self._visit_at(node.operand, combine_lags(self._lag, lag))

    def _variable_ids(self, table: str, node: VarID) -> List[int]:
        """Return the datapoint ids *node* selects.

        Read off the data that operand checking attached to it, so they
        come from the table versions the script is resolved at.

        Args:
            table: The operand's table code, already known non-empty.
            node: The resolved operand.

        Returns:
            The distinct ``VariableID``s the selection covers.
        """
        data = node.data
        if data is None or data.empty:
            return []
        # A grey cell carries no variable: it is part of the rendering,
        # never a datapoint, and its NaN would poison the id list.
        return [int(v) for v in data["variable_id"].dropna().unique()]

    def visit_VarID(self, node: VarID) -> None:
        """Record the datapoints the node selects, at the current lag.

        One in ``previous`` keeps the datapoints and the table version
        it was resolved at, in the previous module version.
        """
        table = node.table
        if not table:
            return
        table_vid: Optional[int] = None
        if self._shift is not None and self._shift[1] == "previous":
            data = node.data
            variable_ids = (
                []
                if data is None or data.empty
                else [int(v) for v in data["variable_id"].dropna().unique()]
            )
            if variable_ids:
                table_vid = int(data["table_vid"].dropna().min())
        else:
            variable_ids = self._variable_ids(table, node)
        if not variable_ids:
            return
        self.reads.append(
            Read(
                self._statement,
                table,
                frozenset(variable_ids),
                self._lag,
                self._branch,
                self._shift,
                table_vid,
            )
        )


def _time_shift_lag(node: Any) -> Optional[RefDateLag]:
    """Return the lag a ``time_shift`` adds.

    A shift that is not an integer literal, such as a Parameter, gives a
    lag only known at run time.
    """
    try:
        shift: Optional[int] = int(shift_number_text(node.shift_number))
    except Invalid:
        shift = None
    return RefDateLag.of_time_shift(node.period_indicator, shift)


def shift_number_text(node: Any) -> str:
    """Render a ``time_shift`` shift number as a signed integer string.

    The same written literal arrives in several shapes -- ``-1`` is a
    ``UnaryOp`` over a ``Constant``, ``( -1 )`` a ``ParExpr`` around one,
    ``(-1)`` a negative ``Constant`` -- and all of them mean the same
    integer.

    Args:
        node: The ``shift_number`` sub-expression.

    Returns:
        The signed integer as a string, e.g. ``"-1"``.

    Raises:
        Invalid: If the shift is not an integer literal, so its lag is
            only known at run time.
    """
    sign = 1
    current = node
    while True:
        if isinstance(current, ParExpr):
            current = current.expression
        elif isinstance(current, UnaryOp) and current.op in ("+", "-"):
            if current.op == "-":
                sign = -sign
            current = current.operand
        else:
            break
    if isinstance(current, Constant):
        try:
            return str(sign * int(current.value))
        except (TypeError, ValueError):
            pass
    raise Invalid(
        title="Shift number is not a literal",
        description=(
            "time_shift was given a computed shift number "
            f"({node}); the export can only carry an "
            "integer literal."
        ),
    )
