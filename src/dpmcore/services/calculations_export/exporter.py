"""The calculations export pipeline.

Given a module code and a reference date, collects the module version's
calculation operations, parses them as one script, resolves every
operand against the dictionary, and emits the two JSON structures the
downstream deployment consumes: the calculations export (with the
module's URI in ``module_uri``) and its companion datapoint map.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import pandas as pd
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError

from dpmcore.errors import ConfigurationError, Invalid, NotFound
from dpmcore.services._parameters import accumulate_ast_parameters
from dpmcore.services.calculations_export.queries import (
    get_calculations,
    get_data_types,
    get_data_types_by_version,
    get_module_version_id,
    get_output_tables,
    get_output_variable_vids,
    get_release_info,
)
from dpmcore.services.calculations_export.visitors import (
    CalculationsOperandsChecking,
    DAGAnalyzer,
    OutputExtractor,
    VarIDDataEnricher,
    calculations_ast,
    unwrap_with_expressions,
)
from dpmcore.services.script_document.modules import (
    build_modules,
    reference_window,
)
from dpmcore.services.script_document.queries import (
    get_module_metadata,
    get_module_uri,
)
from dpmcore.services.script_document.script_format import FORMAT_VERSION
from dpmcore.services.script_document.visitors import (
    DependencyTableExtractor,
)
from dpmcore.services.syntax import SyntaxService

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from dpmcore.services.semantic import ParameterInfo

logger = logging.getLogger(__name__)

_OPERATION_OUTPUT_TABLE = "OperationOutput"


@dataclass(frozen=True)
class CalculationsExport:
    """A module version's exported calculations and its datapoint map.

    Attributes:
        calculations: The export, with the module's EBA taxonomy URI
            in ``module_uri``.
        datapoints: ``{variable_id: {table, row, column, sheet}}`` for
            every datapoint the calculations touch -- the companion file
            the deployment reads alongside the export.
    """

    calculations: Dict[str, Any]
    datapoints: Dict[str, Dict[str, Any]]


class CalculationsExporter:
    """Exports a module version's calculations set.

    Args:
        session: An open SQLAlchemy session.
    """

    def __init__(self, session: "Session") -> None:
        """Bind the exporter to ``session``."""
        self.session = session
        self._syntax = SyntaxService()

    def export(
        self,
        module_code: str,
        reference_date: str,
        publication_date: Optional[str] = None,
        release_id: Optional[int] = None,
    ) -> CalculationsExport:
        """Export ``module_code``'s calculations as of ``reference_date``.

        Args:
            module_code: Module code (e.g. ``"KRI"``).
            reference_date: Reference date, ``YYYY-MM-DD``, selecting
                the module version. Every version of a module the
                calculations read that their dates can land in is
                listed in ``modules``.
            publication_date: Publication date stamped into the
                ``dpm_release`` block; defaults to today.
            release_id: Release for the dictionary lookups, within the
                module version's window. Defaults to its latest release.

        Returns:
            The export and its datapoint map.

        Raises:
            ConfigurationError: If the database has no
                ``OperationOutput`` table.
            NotFound: If the module version, its owner or its
                calculations cannot be resolved.
            Invalid: If ``release_id`` is outside the module version's
                window, the parsed script does not have one statement
                per calculation, or holds a node Script Format 2.0
                cannot express.
            SemanticError: ``6-4`` if the calculations form a cycle,
                ``6-1`` if two of them assign the same output, or ``3-8``
                if a Parameter is read with two types.
        """
        session = self.session
        module_vid = get_module_version_id(
            session, module_code, reference_date
        )
        module_meta = get_module_metadata(session, module_vid)
        release_id = _release_id(session, module_vid, module_meta, release_id)
        window = reference_window(session, module_meta, release_id)
        module_owner = _module_owner(module_meta)
        module_uri, framework_code = get_module_uri(session, module_vid)
        release_info = get_release_info(session, release_id, publication_date)

        calculations = self._collect_calculations(
            module_vid, module_code, release_id
        )
        script = _build_expression(calculations)
        ast, operation_codes = self._parse(script, calculations)
        # Operand checking needs ``X :=`` before ``{oX}``
        operation_codes = self._order_by_dependency(
            ast, operation_codes, release_id
        )
        operands = CalculationsOperandsChecking(
            session,
            script,
            ast,
            release_id,
            is_scripting=True,
        )

        # The with-context is on the inner operands now, so the wrapper
        # carries nothing the export needs -- and every later pass sees
        # fully-resolved VarIDs.
        unwrap_with_expressions(ast)

        dependencies = DependencyTableExtractor()
        dependencies.visit(ast)
        enricher = VarIDDataEnricher(operands.data)
        enricher.visit(ast)
        outputs = OutputExtractor(data=operands.data)
        outputs.visit(ast)

        previous_read: Set[Any] = set()
        modules = build_modules(
            session,
            own=module_meta,
            window=window,
            module_uri=module_uri,
            reads=dependencies.reads,
            operation_codes=operation_codes,
            release_id=release_id,
            previous_read=previous_read,
        )
        # A previous: no version reads is left out: its tables are
        # listed nowhere.
        shifts = dict.fromkeys(
            read.shift[0]
            for read in dependencies.reads
            if read.shift is not None
        )
        for time_shift in shifts:
            if time_shift not in previous_read:
                time_shift.previous = None
        output_variables, output_tables = self._outputs(
            module_vid, outputs, release_id
        )

        script_ast = calculations_ast(ast, enricher.payloads)
        # The same {code: declared type} block as the validation script
        parameters: Dict[str, ParameterInfo] = {}
        accumulate_ast_parameters(parameters, script_ast)

        # Not keyed by URI: several owners can export over one version.
        export = {
            "owner": _owner(calculations, module_owner),
            "module_code": module_meta["code"],
            "module_version": module_meta["version_number"],
            "module_owner": module_owner,
            "module_uri": module_uri,
            "framework_code": framework_code,
            "format_version": FORMAT_VERSION,
            "dpm_release": release_info,
            "dates": {
                "from": _as_date_string(window[0]),
                "to": _as_date_string(window[1]),
            },
            "calculations": {
                "ast": script_ast,
                "operation_codes": operation_codes,
            },
            "parameters": {
                code: prm.declared_type
                for code, prm in sorted(parameters.items())
            },
            "output_variables": output_variables,
            "output_tables": output_tables,
            "modules": modules,
        }
        # The datapoints each previous: of a time_shift reads too
        frames = [
            frame
            for frame in (
                operands.data,
                *(
                    time_shift.previous_operands.data
                    for time_shift in shifts
                    if time_shift.previous is not None
                ),
            )
            if frame is not None
        ]
        return CalculationsExport(
            calculations=export,
            datapoints=_build_datapoint_mapping(
                pd.concat(frames) if frames else None
            ),
        )

    def _collect_calculations(
        self,
        module_vid: int,
        module_code: str,
        release_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Read the module version's calculations, or explain why not.

        The ``OperationOutput`` check runs only when the query has
        already failed: asking the inspector up front would report the
        table missing on any database that reaches it through a schema
        translation, which is how the EBA SQL Server databases are
        addressed.

        Args:
            module_vid: The module version to read.
            module_code: Its code, for the error message.
            release_id: Release to window the operation versions at.

        Returns:
            The calculation records that carry an expression.

        Raises:
            ConfigurationError: If the database has no
                ``OperationOutput`` table.
            NotFound: If the module version has no calculations.
        """
        try:
            rows = get_calculations(self.session, module_vid, release_id)
        except SQLAlchemyError as exc:
            if self._has_operation_output():
                raise
            raise ConfigurationError(
                title="OperationOutput table missing",
                description=(
                    "This database has no OperationOutput table, so a "
                    "module's calculations cannot be resolved. The table "
                    "exists in the EBA SQL Server DPM databases, and in "
                    "the Access DPM 2.0 distribution only from release "
                    "4.4 onwards."
                ),
            ) from exc

        calculations = [
            row for row in rows if (row["expression"] or "").strip()
        ]
        if not calculations:
            raise NotFound(
                title="No calculations for module",
                description=(
                    f"Module {module_code!r} (VID {module_vid}) has no "
                    "calculation operation with an expression."
                ),
            )
        return calculations

    def _has_operation_output(self) -> bool:
        """Whether the bound database exposes the link table at all."""
        try:
            inspector = sa_inspect(self.session.get_bind())
            return bool(inspector.has_table(_OPERATION_OUTPUT_TABLE))
        except SQLAlchemyError:
            # The inspector could not answer; assume the table is there
            # so the original query error is the one reported.
            return True

    def _parse(
        self, script: str, calculations: List[Dict[str, Any]]
    ) -> Tuple[Any, List[Optional[str]]]:
        """Parse the calculations as one script, paired with their codes.

        Args:
            script: The concatenated script text.
            calculations: The module's calculation records.

        Returns:
            ``(ast, operation_codes)`` where ``operation_codes[i]``
            belongs to ``ast.children[i]``.

        Raises:
            Invalid: If the script does not parse into exactly one
                statement per calculation -- the pairing is positional,
                so a mismatch would label statements with the wrong
                operation code.
        """
        ast = self._syntax.parse(script)
        if len(ast.children) != len(calculations):
            raise Invalid(
                title="Calculations do not pair with their operations",
                description=(
                    f"{len(calculations)} calculation expressions parsed "
                    f"into {len(ast.children)} statements; an expression "
                    "holding more than one statement cannot be attributed "
                    "to a single operation code."
                ),
            )
        return ast, [calc["operation_code"] for calc in calculations]

    def _order_by_dependency(
        self,
        ast: Any,
        operation_codes: List[Optional[str]],
        release_id: Optional[int],
    ) -> List[Optional[str]]:
        """Reorder the script into dependency order, codes in lockstep.

        Args:
            ast: The parsed script; reordered in place.
            operation_codes: Codes positionally matching ``ast.children``.
            release_id: Release the cell selections are resolved against.

        Returns:
            The codes in the new statement order.
        """
        if len(ast.children) <= 1:
            return operation_codes
        code_by_child = {
            id(child): code
            for child, code in zip(ast.children, operation_codes, strict=True)
        }
        DAGAnalyzer(self.session, release_id).create_dag(
            ast, operation_codes=operation_codes
        )
        return [code_by_child.get(id(child)) for child in ast.children]

    def _outputs(
        self,
        module_vid: int,
        outputs: OutputExtractor,
        release_id: Optional[int],
    ) -> Tuple[Dict[str, str], Dict[str, Dict[str, Dict[str, str]]]]:
        """Resolve what the calculations write, and where.

        Two disjoint ID spaces meet here. A ``VarRef`` target names a
        calculation variable by code, which resolves to a
        ``VariableVID`` -- the id ``TableVersionCell`` and therefore
        ``output_tables`` are keyed by. A ``VarID`` target resolves to
        the ``VariableID``s of the cells it covers, the same datapoint
        ids the operand ``data`` arrays carry. Each is looked up in its
        own space: crossing them matches nothing (so every data type
        falls back to ``"m"``) while occasionally colliding with an
        unrelated row.

        Both are reported under ``output_variables``, which is what the
        downstream deployment reads.

        Args:
            module_vid: The exported module version.
            outputs: The collected assignment targets.
            release_id: Release to resolve at.

        Returns:
            ``(output_variables, output_tables)``.
        """
        vid_by_code = get_output_variable_vids(
            self.session, outputs.output_variables, release_id
        )
        variable_vids = sorted(set(vid_by_code.values()))
        datapoint_ids = sorted(set(outputs.output_variable_ids))

        vid_types = get_data_types_by_version(
            self.session, variable_vids, release_id
        )
        datapoint_types = get_data_types(
            self.session, datapoint_ids, release_id
        )
        _warn_on_default_data_types("output", datapoint_ids, datapoint_types)

        output_variables: Dict[str, str] = {}
        for var_code in outputs.output_variables:
            var_vid = vid_by_code.get(var_code)
            if var_vid is not None:
                output_variables[str(var_vid)] = vid_types.get(
                    str(var_vid), "m"
                )
        for var_id in datapoint_ids:
            output_variables[str(var_id)] = datapoint_types.get(
                str(var_id), "m"
            )

        output_tables = get_output_tables(
            self.session, module_vid, variable_vids, release_id
        )
        for table_code, var_ids in outputs.output_table_variables.items():
            table_entry = output_tables.setdefault(
                table_code, {"variables": {}}
            )
            for var_id in var_ids:
                table_entry["variables"][str(var_id)] = datapoint_types.get(
                    str(var_id), "m"
                )
        return output_variables, output_tables


def _warn_on_default_data_types(
    what: str,
    wanted: Sequence[Any],
    resolved: Dict[str, str],
) -> None:
    """Warn when a datapoint's data type fell back to the ``"m"`` default.

    Operand datapoints come from the table versions at the export's
    release, and their data types from the variable versions in that
    release window. A variable version the window misses therefore
    resolves to nothing and silently becomes ``"m"``; saying which ones
    turns a wrong data type in the export into a visible one.

    Args:
        what: Short label naming the id set, for the log line.
        wanted: The datapoint ids looked up.
        resolved: The mapping that came back.
    """
    missing = sorted(
        {
            str(int(var_id))
            for var_id in wanted
            if not pd.isna(var_id) and str(int(var_id)) not in resolved
        }
    )
    if not missing:
        return
    logger.warning(
        "%s datapoint(s) have no data type in the export's release "
        "window and default to 'm' (%s): %s",
        len(missing),
        what,
        ", ".join(missing[:20]) + (", ..." if len(missing) > 20 else ""),
    )


def _release_id(
    session: "Session",
    module_vid: int,
    module_meta: Dict[str, Any],
    release_id: Optional[int],
) -> Optional[int]:
    """Return the release a module version's calculations are read at.

    By default the latest release in the module version's window, the
    one its validation script is resolved at; a given release must fall
    in that window. Either way a version a later one replaced is read
    with its own table versions, never with those of its successor.

    Args:
        session: SQLAlchemy session.
        module_vid: The exported module version.
        module_meta: Its metadata, for the start release fallback.
        release_id: The release asked for, or ``None``.

    Returns:
        That release's id; the start release when none matches.

    Raises:
        Invalid: If ``release_id`` is outside the module version's
            window.
    """
    from dpmcore.orm.infrastructure import Release
    from dpmcore.orm.packaging import ModuleVersion
    from dpmcore.services.ast_generator import ASTGeneratorService

    service = ASTGeneratorService(session)
    module_version = session.get(ModuleVersion, module_vid)
    if release_id is not None:
        release = session.get(Release, release_id)
        try:
            service._resolve_explicit_release(
                getattr(release, "code", None) or str(release_id),
                module_version,
                module_meta["code"],
                module_meta["version_number"],
            )
        except ValueError as exc:
            raise Invalid(
                title="Release outside the module version",
                description=str(exc),
            ) from exc
        return release_id
    latest = service._latest_release_in_window(module_version)
    if latest is None:
        return module_meta["start_release_id"]
    return int(latest.release_id)


def _module_owner(module_meta: Dict[str, Any]) -> str:
    """Return the acronym of the organisation owning the module.

    Raises:
        NotFound: If the module has no owner: the export's identity
            names it.
    """
    owner = module_meta.get("module_owner")
    if not owner:
        raise NotFound(
            title="Module owner not found",
            description=(
                f"Module {module_meta.get('code')!r} (VID "
                f"{module_meta.get('module_vid')}) has no owner "
                "organisation; the export names it as module_owner."
            ),
        )
    return str(owner)


def _owner(calculations: List[Dict[str, Any]], module_owner: str) -> str:
    """Return the organisation that defined the calculations.

    The owner of the calculations' operations; the most frequent one
    when they disagree, and the module's owner when none has one.

    Args:
        calculations: The module's calculation records.
        module_owner: The fallback, the module's owner.

    Returns:
        An organisation acronym.
    """
    owners = [str(calc["owner"]) for calc in calculations if calc.get("owner")]
    if not owners:
        logger.warning(
            "No calculation names an owner; the module owner %r is used",
            module_owner,
        )
        return module_owner
    ranked = sorted(dict.fromkeys(owners), key=owners.count, reverse=True)
    if len(ranked) > 1:
        logger.warning(
            "The calculations have several owners (%s); %r, the most "
            "frequent, is the export's owner",
            ", ".join(f"{owner}: {owners.count(owner)}" for owner in ranked),
            ranked[0],
        )
    return ranked[0]


def _build_expression(calculations: List[Dict[str, Any]]) -> str:
    """Concatenate the calculations into one parseable script.

    Each expression is terminated with ``;`` unless it already ends in
    one, so an expression that happens to contain a ``;`` inside a
    string literal is still separated from the next.

    Args:
        calculations: The module's calculation records.

    Returns:
        The full script text.
    """
    parts = []
    for calc in calculations:
        expr = (calc["expression"] or "").strip()
        parts.append(expr if expr.endswith(";") else f"{expr};")
    return "\n".join(parts)


def _as_date_string(value: Any) -> Optional[str]:
    """Render a reference date as a string, passing ``None`` through."""
    return str(value) if value is not None else None


def _build_datapoint_mapping(
    data: Optional[pd.DataFrame],
) -> Dict[str, Dict[str, Any]]:
    """Map every operand datapoint to the cell it sits in.

    Args:
        data: The operands frame, or ``None`` when nothing resolved.

    Returns:
        ``{variable_id: {table, row, column, sheet}}``.
    """
    if data is None or data.empty:
        return {}
    cols = [
        "variable_id",
        "table_code",
        "row_code",
        "column_code",
        "sheet_code",
    ]
    subset = (
        data[cols]
        .dropna(subset=["variable_id"])
        .drop_duplicates(subset=["variable_id"])
    )
    mapping: Dict[str, Dict[str, Any]] = {}
    for rec in subset.to_dict(orient="records"):
        mapping[str(int(rec["variable_id"]))] = {
            "table": _or_none(rec["table_code"]),
            "row": _or_none(rec["row_code"]),
            "column": _or_none(rec["column_code"]),
            "sheet": _or_none(rec["sheet_code"]),
        }
    return mapping


def _or_none(value: Any) -> Any:
    """Normalise pandas' missing markers to ``None`` for JSON output."""
    return None if pd.isna(value) else value
