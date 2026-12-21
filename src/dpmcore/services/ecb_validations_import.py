"""Import ECB validation rules from a CSV or Excel file into the DPM database.

Two layouts are accepted, as CSV or as an Excel workbook (``.xlsx`` /
``.xlsm``):

* the dpmcore layout: ``vr_code``, ``start_release`` (required) and
  optionally ``end_release``, ``expression``, ``precondition``,
  ``description``, ``is_active``, ``severity``, ``from_submission_date``;
* the validator's validations import/export template: ``Code``,
  ``StartRelease``, ``EndRelease``, ``Expression``, ``Precondition
  Expression``, ``Description``, ``Default Severity``, ``Default
  IsActive``, ``Default FromSubmissionDate`` (its other columns are
  ignored). Empty ``Default Severity`` / ``Default IsActive`` mean
  ``Error`` / ``Yes``, as the template documents.

A workbook is read from its ``Validations`` sheet, or its first sheet
when there is none.

ECB's IDs are pinned to a reserved block so they stay stable across
releases, instead of drifting with the rest of the dataset. That only
holds the first time this runs against a database -- ``update-db`` and
``meili-build`` always start from a fresh one, but running this twice
directly against an already-imported database can leave ECB IDs split
across two ranges.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import md5
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import func, or_
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from dpmcore.dpm_xl.ast.operands import OperandsChecking
from dpmcore.errors import DpmCoreError
from dpmcore.orm.infrastructure import Concept, DpmClass, Organisation, Release
from dpmcore.orm.operations import (
    OperandReference,
    OperandReferenceLocation,
    Operation,
    OperationNode,
    OperationScope,
    OperationVersion,
)
from dpmcore.orm.rendering import Cell, TableVersion
from dpmcore.services.scope_calculator import ScopeCalculatorService
from dpmcore.services.syntax import SyntaxService

_RELEASE_CODE_MAP = {"3.2": "3.4"}
_EXCEL_SUFFIXES = frozenset({".xlsx", ".xlsm"})
_EXCEL_SHEET = "Validations"

# Validator template header (lower-cased) -> dpmcore column.
_TEMPLATE_COLUMNS = {
    "code": "vr_code",
    "precondition expression": "precondition",
    "startrelease": "start_release",
    "endrelease": "end_release",
    "default severity": "severity",
    "default isactive": "is_active",
    "default fromsubmissiondate": "from_submission_date",
}
# Template defaults for empty cells (see its "How to fill" sheet).
_TEMPLATE_DEFAULTS = {"severity": "Error", "is_active": "Yes"}
_ECB_UUID_NAMESPACE = uuid.UUID("2aa31856-3c3b-4e53-9e37-ef7c7dd2486a")


def _stable_uuid(*parts: object) -> str:
    """Generate deterministic Access-style UUIDs for ECB-derived records."""
    text = "|".join("" if part is None else str(part) for part in parts)
    return f"{{{str(uuid.uuid5(_ECB_UUID_NAMESPACE, text)).upper()}}}"


def _format_warnings(warnings: List[str], limit: int = 20) -> str:
    """Render at most *limit* warnings.

    Caps the rendered text so a large warning list (e.g. hundreds of
    rows repeating the same cascading transaction-abort message)
    can't flood a terminal or log.
    """
    if not warnings:
        return " No warnings were logged during the run."
    shown = warnings[:limit]
    omitted = len(warnings) - len(shown)
    tail = f" (+{omitted} more omitted)" if omitted > 0 else ""
    return f" Warnings logged: {shown}{tail}"


class EcbValidationsImportError(DpmCoreError):
    """Raised when ECB validations cannot be imported."""


@dataclass(frozen=True)
class EcbValidationsImportResult:
    """Outcome of a successful ECB validations import run."""

    operations_created: int
    operation_versions_created: int
    preconditions_created: int
    references_created: int
    scopes_created: int
    scope_compositions_created: int
    warnings: List[str] = field(default_factory=list)


class EcbValidationsImportService:
    """Import ECB validation rules from a CSV or Excel file into a DPM DB."""

    # Pinned instead of computed via max+1, so they no longer drift as
    # organisations/prefixes are added upstream.
    _ECB_ID_PREFIX = 103
    _ECB_ID_BASE = _ECB_ID_PREFIX * 10_000_000
    _ECB_ORG_ID = 1_030_000

    # Required headroom between the native max ID and `_ECB_ID_BASE`.
    _ECB_ID_BASE_MIN_MARGIN = 1_000_000

    def __init__(self, engine: Engine) -> None:
        """Initialise the service with a SQLAlchemy engine."""
        self._engine = engine

    def import_csv(self, csv_path: str) -> EcbValidationsImportResult:
        """Parse *csv_path* and persist the ECB validations it contains.

        Despite the name, *csv_path* may also be an Excel workbook and
        may use the validator template layout; see
        :meth:`read_validations_file`.
        """
        df = self.read_validations_file(csv_path)

        warnings: List[str] = []
        session = sessionmaker(bind=self._engine)()
        try:
            result = self._import_ecb_validations_df(session, df, warnings)
            session.commit()
        except Exception as exc:
            session.rollback()
            if isinstance(exc, EcbValidationsImportError):
                raise
            raise EcbValidationsImportError(
                f"Failed to import ECB validations from '{csv_path}':"
                f" {exc}.{_format_warnings(warnings)}"
            ) from exc
        finally:
            session.close()

        self._verify_persisted(warnings)
        return result

    @staticmethod
    def read_validations_file(file_path: str) -> Any:
        """Load an ECB validations file into a dpmcore-layout DataFrame.

        CSV (UTF-8) and Excel (``.xlsx`` / ``.xlsm``) files are read
        with every cell as text. Column names are stripped and
        lower-cased, and the validator template's columns are renamed
        to their dpmcore equivalents (see the module docstring).
        """
        path = Path(file_path)
        if not path.exists():
            raise EcbValidationsImportError(
                f"ECB validations file '{file_path}' does not exist."
            )
        if not path.is_file():
            raise EcbValidationsImportError(
                f"ECB validations file path '{file_path}' is not a file."
            )

        import pandas as pd  # lazy

        if path.suffix.lower() in _EXCEL_SUFFIXES:
            df = EcbValidationsImportService._read_excel(pd, path)
        else:
            try:
                df = pd.read_csv(
                    path, dtype=str, keep_default_na=False, na_values=[""]
                )
            except UnicodeDecodeError as exc:
                raise EcbValidationsImportError(
                    f"ECB validations file '{file_path}' is not valid UTF-8"
                    " text. Pass a UTF-8 CSV or an Excel workbook"
                    " (.xlsx / .xlsm)."
                ) from exc

        df.columns = [str(col).strip().lower() for col in df.columns]
        return EcbValidationsImportService._from_template_layout(df)

    @staticmethod
    def _read_excel(pd: Any, path: Path) -> Any:
        try:
            import openpyxl  # lazy, pandas' xlsx engine
        except ImportError as exc:
            raise EcbValidationsImportError(
                "Reading ECB validations from Excel requires openpyxl:"
                " pip install 'dpmcore[migration]'."
            ) from exc
        try:
            workbook = openpyxl.load_workbook(path, read_only=True)
            try:
                sheet_names = workbook.sheetnames
            finally:
                workbook.close()
            sheet = _EXCEL_SHEET if _EXCEL_SHEET in sheet_names else 0
            return pd.read_excel(
                path,
                sheet_name=sheet,
                dtype=str,
                keep_default_na=False,
                na_values=[""],
                engine="openpyxl",
            )
        except Exception as exc:
            raise EcbValidationsImportError(
                f"Could not read ECB validations workbook '{path}': {exc}"
            ) from exc

    @staticmethod
    def _from_template_layout(df: Any) -> Any:
        """Rename validator template columns to the dpmcore layout.

        A no-op for files already in the dpmcore layout. Only applied
        when the file has ``code`` and no ``vr_code``, so a dpmcore
        file with an extra column of the same name is left alone.
        """
        if "vr_code" in df.columns or "code" not in df.columns:
            return df
        df = df.rename(
            columns={
                template: target
                for template, target in _TEMPLATE_COLUMNS.items()
                if target not in df.columns
            }
        )
        for column, default in _TEMPLATE_DEFAULTS.items():
            if column in df.columns:
                df[column] = df[column].fillna(default)
            else:
                df[column] = default
        return df

    def _verify_persisted(self, warnings: List[str]) -> None:
        """Confirm the commit actually reached the database.

        A DB-level error inside the per-row loop (e.g. a transient
        network failure against a remote target) can be swallowed by
        an inner ``except Exception`` without an explicit rollback.
        SQLAlchemy then silently recovers the ``Session`` on next use,
        discarding every already-flushed-but-uncommitted row from
        earlier in the same transaction -- so ``session.commit()``
        succeeds trivially with nothing left to persist. Re-checking
        with a fresh connection after commit catches that hollow
        "success" instead of reporting it as one.
        """
        verify_session = sessionmaker(bind=self._engine)()
        try:
            ecb_org_count = (
                verify_session.query(Organisation)
                .filter(Organisation.acronym == "ECB")
                .count()
            )
        finally:
            verify_session.close()

        if not ecb_org_count:
            raise EcbValidationsImportError(
                "ECB validations import reported success but no data "
                "was persisted (missing 'ECB' Organisation row)."
                f"{_format_warnings(warnings)}"
            )

    @staticmethod
    def _normalize_text(value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() == "nan":
            return None
        return text

    @staticmethod
    def _is_active_value(value: Any) -> int:
        text = str(value).strip().lower()
        return -1 if text in {"active", "yes", "-1", "true", "1"} else 0

    @staticmethod
    def _parse_submission_date(value: Any) -> Optional[date]:
        text = EcbValidationsImportService._normalize_text(value)
        if text is None or text == "-":
            return None
        # "%Y-%m-%d %H:%M:%S" is how Excel date cells arrive when the
        # workbook is read as text.
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt).date()  # noqa: DTZ007
            except ValueError:  # noqa: PERF203
                continue
        raise EcbValidationsImportError(
            f"Unsupported submission date {value!r}"
        )

    @staticmethod
    def _is_parent_operation_code(code: str) -> bool:
        return re.search(r"_\d+$", code) is None

    @staticmethod
    def _get_parent_operation_code(code: str) -> Optional[str]:
        match = re.match(r"^(.+)_\d+$", code)
        return match.group(1) if match else None

    @staticmethod
    def _next_int_id(
        session: Session,
        model: Any,
        attr_name: str,
        *,
        floor: Optional[int] = None,
    ) -> int:
        """Return the next available ID for ``attr_name`` on ``model``.

        Without ``floor`` this is a plain "max + 1" over the whole table,
        which drifts release to release as the surrounding EBA/DPM dataset
        grows. Passing ``floor`` scopes the scan to IDs already inside that
        reserved block, so the first ID handed out from it stays the same
        regardless of how large the rest of the table has become.

        This does not guarantee a stable ID per ECB code across a full
        reimport: codes are enumerated via ``sorted(unique_codes)``, so
        adding a new code that sorts before existing ones shifts every
        code after it.
        """
        column = getattr(model, attr_name)
        query = session.query(func.max(column))
        if floor is not None:
            query = query.filter(column >= floor)
        current = query.scalar()
        if current is None:
            return floor if floor is not None else 1
        return int(current) + 1

    @staticmethod
    def _assert_id_floor_margin(
        session: Session,
        model: Any,
        attr_name: str,
        *,
        floor: int,
        min_margin: int,
        ecb_org_id: int,
    ) -> None:
        """Fail loudly if the reserved block isn't exclusively ECB's.

        Two independent ways that can happen: a native ID below ``floor``
        has grown within ``min_margin`` of it, or a native row already
        sits at/above ``floor`` (e.g. the pinned ``id_prefix``/``org_id``
        got taken by another organisation upstream). Only ``Operation``
        records ownership (``owner_id``); the other tables are joined back
        to it through their FKs to answer the same question.
        """
        column = getattr(model, attr_name)

        native_max = (
            session.query(func.max(column)).filter(column < floor).scalar()
        )
        if native_max is not None and floor - int(native_max) < min_margin:
            raise EcbValidationsImportError(
                f"Native {model.__name__}.{attr_name} max ({native_max})"
                f" is too close to the ECB block ({floor})."
            )

        query = session.query(func.count(column)).filter(column >= floor)
        if model is OperationVersion:
            query = query.join(
                Operation,
                Operation.operation_id == OperationVersion.operation_id,
            )
        elif model is OperationNode:
            query = query.join(
                OperationVersion,
                OperationVersion.operation_vid == OperationNode.operation_vid,
            ).join(
                Operation,
                Operation.operation_id == OperationVersion.operation_id,
            )
        elif model is OperationScope:
            query = query.join(
                OperationVersion,
                OperationVersion.operation_vid == OperationScope.operation_vid,
            ).join(
                Operation,
                Operation.operation_id == OperationVersion.operation_id,
            )
        elif model is OperandReference:
            query = (
                query.join(
                    OperationNode,
                    OperationNode.node_id == OperandReference.node_id,
                )
                .join(
                    OperationVersion,
                    OperationVersion.operation_vid
                    == OperationNode.operation_vid,
                )
                .join(
                    Operation,
                    Operation.operation_id == OperationVersion.operation_id,
                )
            )
        elif model is not Operation:
            raise ValueError(f"No owner join defined for {model.__name__}")

        native_in_block = query.filter(
            or_(
                Operation.owner_id != ecb_org_id,
                Operation.owner_id.is_(None),
            )
        ).scalar()
        if native_in_block:
            raise EcbValidationsImportError(
                f"{native_in_block} non-ECB {model.__name__}.{attr_name}"
                f" row(s) already inside the ECB block ({floor})."
            )

    def _create_operation_concept(
        self,
        session: Session,
        *,
        operation_class: Optional[DpmClass],
        owner: Optional[Organisation],
        stable_key: str,
    ) -> Optional[str]:
        if operation_class is None or owner is None:
            return None

        concept_guid = _stable_uuid("concept", owner.org_id, stable_key)
        session.add(
            Concept(
                concept_guid=concept_guid,
                class_id=operation_class.class_id,
                owner_id=owner.org_id,
            )
        )
        return concept_guid

    def _get_or_create_ecb_organisation(
        self, session: Session
    ) -> Organisation:
        org = (
            session.query(Organisation)
            .filter(Organisation.acronym == "ECB")
            .one_or_none()
        )
        if org is not None:
            return org

        conflicting = (
            session.query(Organisation)
            .filter(
                or_(
                    Organisation.org_id == self._ECB_ORG_ID,
                    Organisation.id_prefix == self._ECB_ID_PREFIX,
                )
            )
            .first()
        )
        if conflicting is not None:
            raise EcbValidationsImportError(
                f"Organisation {conflicting.acronym!r} already occupies"
                " the reserved ECB org_id/id_prefix."
            )

        org = Organisation(
            org_id=self._ECB_ORG_ID,
            name="European Central Bank",
            acronym="ECB",
            id_prefix=self._ECB_ID_PREFIX,
        )
        session.add(org)
        session.flush()
        return org

    @staticmethod
    def _resolve_release(
        release_cache: Dict[str, Release], raw_value: Any
    ) -> Optional[Release]:
        text = EcbValidationsImportService._normalize_text(raw_value)
        if text is None:
            return None
        release = release_cache.get(_RELEASE_CODE_MAP.get(text, text))
        if release is None and text.isdigit():
            # An Excel numeric cell holding "4.0" is read back as "4".
            text = f"{text}.0"
            release = release_cache.get(_RELEASE_CODE_MAP.get(text, text))
        return release

    @staticmethod
    def _get_valid_release_ids(
        session: Session,
        *,
        start_release_id: int,
        end_release_id: Optional[int],
    ) -> List[int]:
        """Release IDs in [start, end) ordered by ``Release.date``.

        Comparison runs against the date-based sort order of each release
        (``Release.date``), not the opaque ``ReleaseID`` FK, so releases
        place correctly within their version lineage regardless of the
        ``code`` format. An "always latest" ``end_release_id`` (undated or
        non-chronological) is included too, since it never closes the range.
        """
        from dpmcore.orm.release_sort_order import (
            compute_sort_order,
            load_release_sort_orders,
            release_ids_for_sort_order,
        )

        sort_orders = load_release_sort_orders(session)
        start_sort = sort_orders.get(start_release_id)
        if start_sort is None:
            raise EcbValidationsImportError(
                f"Release {start_release_id} has no sort_order — "
                "no Release row matches that ID."
            )
        if end_release_id is None:
            return release_ids_for_sort_order(sort_orders, ge=start_sort)
        end_sort = sort_orders.get(end_release_id)
        if end_sort is None:
            raise EcbValidationsImportError(
                f"Release {end_release_id} has no sort_order — "
                "no Release row matches that ID."
            )
        ids = release_ids_for_sort_order(
            sort_orders, ge=start_sort, lt=end_sort
        )
        # A row ending at an "always latest" release (undated or
        # non-chronological) is still open even when queried at that release.
        if end_sort >= compute_sort_order(None, None):
            ids += release_ids_for_sort_order(
                sort_orders, ge=compute_sort_order(None, None)
            )
        return ids

    def _collect_table_codes_from_ast(self, node: Any) -> Set[str]:
        table_codes: Set[str] = set()

        def visit(obj: Any) -> None:
            if obj is None:
                return

            table = getattr(obj, "table", None)
            is_table_group = getattr(obj, "is_table_group", False)
            if isinstance(table, str) and table and not is_table_group:
                table_codes.add(table)

            if not hasattr(obj, "__dict__"):
                return

            for value in vars(obj).values():
                if isinstance(value, list):
                    for item in value:
                        visit(item)
                else:
                    visit(value)

        visit(node)
        return table_codes

    def _extract_table_codes_for_expression(
        self,
        session: Session,
        *,
        expression: Optional[str],
        start_release_id: int,
        latest_release_id: Optional[int],
        warnings: Optional[List[str]] = None,
    ) -> Set[str]:
        if expression is None or not str(expression).strip():
            return set()

        syntax = SyntaxService()
        ast = syntax.parse(str(expression))

        def try_with_release(release_id: Optional[int]) -> Set[str]:
            if release_id is None:
                return set()

            checker = OperandsChecking(
                session=session,
                expression=str(expression),
                ast=ast,
                release_id=release_id,
            )
            return set(checker.tables.keys())

        try:
            table_codes = try_with_release(start_release_id)
        except Exception as exc:
            table_codes = set()
            if warnings is not None:
                warnings.append(
                    "Table code resolution failed for expression"
                    f" {expression!r} at release {start_release_id}:"
                    f" {exc}"
                )

        if not table_codes and latest_release_id not in {
            None,
            start_release_id,
        }:
            try:
                table_codes = try_with_release(latest_release_id)
            except Exception as exc:
                table_codes = set()
                if warnings is not None:
                    warnings.append(
                        "Table code resolution failed for expression"
                        f" {expression!r} at release {latest_release_id}:"
                        f" {exc}"
                    )

        return table_codes

    @staticmethod
    def _table_version_for_release_query(query: Any, release_id: int) -> Any:
        return query.filter(
            TableVersion.start_release_id <= release_id,
            func.coalesce(TableVersion.end_release_id, 999999999) > release_id,
        )

    def _find_table_version(
        self, session: Session, *, table_code: str
    ) -> Optional[TableVersion]:
        return (
            session.query(TableVersion)
            .filter(TableVersion.code == table_code)
            .order_by(TableVersion.start_release_id.asc())
            .first()
        )

    def _create_table_references(
        self, session: Session, *, operation_vid: int, table_codes: Set[str]
    ) -> int:
        if not table_codes:
            return 0

        next_node_id = self._next_int_id(
            session, OperationNode, "node_id", floor=self._ECB_ID_BASE
        )
        next_ref_id = self._next_int_id(
            session,
            OperandReference,
            "operand_reference_id",
            floor=self._ECB_ID_BASE,
        )

        node = OperationNode(
            node_id=next_node_id,
            operation_vid=operation_vid,
            use_interval_arithmetics=False,
            is_leaf=True,
        )
        session.add(node)

        created = 0
        for table_code in sorted(table_codes):
            table_version = self._find_table_version(
                session, table_code=table_code
            )
            if table_version is None or table_version.table_id is None:
                continue

            cell = (
                session.query(Cell)
                .filter(Cell.table_id == table_version.table_id)
                .order_by(Cell.cell_id)
                .first()
            )

            ref = OperandReference(
                operand_reference_id=next_ref_id,
                node_id=next_node_id,
                operand_reference=table_code,
            )
            session.add(ref)
            session.add(
                OperandReferenceLocation(
                    operand_reference_id=next_ref_id,
                    cell_id=cell.cell_id if cell is not None else None,
                    table=table_code,
                )
            )

            next_ref_id += 1
            created += 1

        return created

    def _get_or_create_precondition_version(
        self,
        session: Session,
        *,
        expression: Any,
        release: Release,
        operation_class: Optional[DpmClass],
        owner: Optional[Organisation],
        counters: Dict[str, int],
        cache: Dict[tuple[str, int], int],
    ) -> tuple[Optional[int], int]:
        text = self._normalize_text(expression)
        if text is None:
            return None, 0

        cache_key = (text, release.release_id)
        if cache_key in cache:
            return cache[cache_key], 0

        precondition_code = (
            "precond_EGDQ_"
            + md5(text.encode(), usedforsecurity=False).hexdigest()[:8]
        )
        operation = (
            session.query(Operation)
            .filter(
                Operation.code == precondition_code,
                Operation.type == "precondition",
            )
            .one_or_none()
        )

        created_count = 0
        if operation is None:
            concept_guid = self._create_operation_concept(
                session,
                operation_class=operation_class,
                owner=owner,
                stable_key=f"precondition:{precondition_code}",
            )
            operation = Operation(
                operation_id=counters["operation_id"],
                code=precondition_code,
                type="precondition",
                source="user_defined",
                row_guid=concept_guid,
                owner_id=owner.org_id if owner is not None else None,
            )
            session.add(operation)
            counters["operation_id"] += 1

        existing_version = (
            session.query(OperationVersion)
            .filter(
                OperationVersion.operation_id == operation.operation_id,
                OperationVersion.start_release_id == release.release_id,
                OperationVersion.expression == text,
            )
            .one_or_none()
        )
        if existing_version is not None:
            cache[cache_key] = existing_version.operation_vid
            return existing_version.operation_vid, 0

        op_version = OperationVersion(
            operation_vid=counters["operation_vid"],
            operation_id=operation.operation_id,
            start_release_id=release.release_id,
            expression=text,
            description=f"Precondition: {text}",
        )
        session.add(op_version)
        cache[cache_key] = counters["operation_vid"]
        counters["operation_vid"] += 1
        created_count += 1

        return op_version.operation_vid, created_count

    def _import_ecb_validations_df(  # noqa: C901
        self, session: Session, df: Any, warnings: List[str]
    ) -> EcbValidationsImportResult:
        required_columns = {"vr_code", "start_release"}
        missing = required_columns - set(df.columns)
        if missing:
            raise EcbValidationsImportError(
                "ECB validations file is missing required"
                f" columns: {sorted(missing)}"
            )

        ecb_org = self._get_or_create_ecb_organisation(session)
        operation_class = (
            session.query(DpmClass)
            .filter(DpmClass.name == "Operation")
            .one_or_none()
        )

        releases = session.query(Release).all()
        release_cache = {
            str(release.code).strip(): release
            for release in releases
            if release.code is not None
        }
        latest_release_id = max(
            (release.release_id for release in releases),
            default=None,
        )

        for model, attr_name in (
            (Operation, "operation_id"),
            (OperationVersion, "operation_vid"),
            (OperationNode, "node_id"),
            (OperandReference, "operand_reference_id"),
            (OperationScope, "operation_scope_id"),
        ):
            self._assert_id_floor_margin(
                session,
                model,
                attr_name,
                floor=self._ECB_ID_BASE,
                min_margin=self._ECB_ID_BASE_MIN_MARGIN,
                ecb_org_id=ecb_org.org_id,
            )

        counters = {
            "operation_id": self._next_int_id(
                session, Operation, "operation_id", floor=self._ECB_ID_BASE
            ),
            "operation_vid": self._next_int_id(
                session,
                OperationVersion,
                "operation_vid",
                floor=self._ECB_ID_BASE,
            ),
            "operation_scope_id": self._next_int_id(
                session,
                OperationScope,
                "operation_scope_id",
                floor=self._ECB_ID_BASE,
            ),
        }
        operations_created = 0
        versions_created = 0
        preconditions_created = 0
        references_created = 0
        scopes_created = 0
        compositions_created = 0

        unique_codes: Set[str] = set()
        for raw_code in df["vr_code"].tolist():
            code = self._normalize_text(raw_code)
            if code is None:
                continue
            unique_codes.add(code)
            parent_code = self._get_parent_operation_code(code)
            if parent_code is not None:
                unique_codes.add(parent_code)

        operations_by_code: Dict[str, Operation] = {}
        for code in sorted(unique_codes):
            existing = (
                session.query(Operation)
                .filter(Operation.code == code)
                .one_or_none()
            )
            if existing is not None:
                operations_by_code[code] = existing
                continue

            concept_guid = self._create_operation_concept(
                session,
                operation_class=operation_class,
                owner=ecb_org,
                stable_key=f"operation:{code}",
            )
            operation = Operation(
                operation_id=counters["operation_id"],
                code=code,
                type="validation",
                source="user_defined",
                row_guid=concept_guid,
                owner_id=ecb_org.org_id,
            )
            session.add(operation)
            operations_by_code[code] = operation
            counters["operation_id"] += 1
            operations_created += 1

        session.flush()

        for code, operation in operations_by_code.items():
            if self._is_parent_operation_code(code):
                continue
            parent_code = self._get_parent_operation_code(code)
            if parent_code and parent_code in operations_by_code:
                operation.group_operation_id = operations_by_code[
                    parent_code
                ].operation_id

        session.flush()

        precondition_cache: Dict[tuple[str, int], int] = {}
        created_versions: Dict[tuple[str, int], OperationVersion] = {}

        records = df.to_dict(orient="records")

        for _index, row in enumerate(records, start=1):
            code = self._normalize_text(row.get("vr_code"))
            if code is None:
                continue

            release = self._resolve_release(
                release_cache, row.get("start_release")
            )
            if release is None:
                warnings.append(
                    f"Skipping validation '{code}': release "
                    f"{row.get('start_release')!r} not found"
                )
                continue

            version_key = (code, release.release_id)
            if version_key in created_versions:
                continue

            if code not in operations_by_code:
                continue
            operation = operations_by_code[code]

            end_release = self._resolve_release(
                release_cache,
                row.get("end_release"),
            )

            precondition_vid, precondition_created = (
                self._get_or_create_precondition_version(
                    session,
                    expression=row.get("precondition"),
                    release=release,
                    operation_class=operation_class,
                    owner=ecb_org,
                    counters=counters,
                    cache=precondition_cache,
                )
            )
            preconditions_created += precondition_created

            expression = self._normalize_text(row.get("expression")) or ""
            description = self._normalize_text(row.get("description"))

            existing_version = (
                session.query(OperationVersion)
                .filter(
                    OperationVersion.operation_id == operation.operation_id,
                    OperationVersion.start_release_id == release.release_id,
                )
                .one_or_none()
            )
            if existing_version is not None:
                created_versions[version_key] = existing_version
                continue

            operation_version = OperationVersion(
                operation_vid=counters["operation_vid"],
                operation_id=operation.operation_id,
                precondition_operation_vid=precondition_vid,
                start_release_id=release.release_id,
                end_release_id=(
                    end_release.release_id if end_release is not None else None
                ),
                expression=expression,
                description=description,
            )
            session.add(operation_version)
            created_versions[version_key] = operation_version
            counters["operation_vid"] += 1
            versions_created += 1

            table_codes = self._extract_table_codes_for_expression(
                session,
                expression=expression,
                start_release_id=release.release_id,
                latest_release_id=latest_release_id,
                warnings=warnings,
            )
            references_created += self._create_table_references(
                session,
                operation_vid=operation_version.operation_vid,
                table_codes=table_codes,
            )

            session.flush()

            if expression:
                valid_release_ids = self._get_valid_release_ids(
                    session,
                    start_release_id=release.release_id,
                    end_release_id=(
                        end_release.release_id
                        if end_release is not None
                        else None
                    ),
                )
                active_value = self._is_active_value(row.get("is_active"))
                severity_value = (
                    self._normalize_text(row.get("severity")) or "warning"
                ).lower()
                submission_date = self._parse_submission_date(
                    row.get("from_submission_date")
                )

                # Dedup by module-vid set: open-ended validations
                # recompute the same scope across many releases.
                seen_module_vid_sets: Set[tuple[int, ...]] = set()

                for release_id in valid_release_ids:
                    scope_result = ScopeCalculatorService(
                        session
                    ).calculate_from_expression(
                        expression=expression,
                        release_id=release_id,
                    )
                    if scope_result.has_error:
                        warnings.append(
                            f"Scope calculation failed for"
                            f" '{code}' in release {release_id}:"
                            f" {scope_result.error_message}"
                        )
                        continue

                    def _module_vids(scope_obj: Any) -> tuple[int, ...]:
                        return tuple(
                            sorted(
                                comp.module_vid
                                for comp in (
                                    scope_obj.operation_scope_compositions
                                )
                            )
                        )

                    ordered_scopes = sorted(
                        scope_result.scopes, key=_module_vids
                    )

                    for scope_index, scope in enumerate(ordered_scopes):
                        module_vids = _module_vids(scope)
                        if module_vids in seen_module_vid_sets:
                            continue
                        seen_module_vid_sets.add(module_vids)

                        scope.operation_scope_id = counters[
                            "operation_scope_id"
                        ]
                        counters["operation_scope_id"] += 1
                        scope.operation_vid = operation_version.operation_vid
                        scope.is_active = active_value
                        scope.severity = severity_value
                        scope.from_submission_date = submission_date
                        scope.row_guid = _stable_uuid(
                            "operation-scope",
                            operation_version.operation_vid,
                            release_id,
                            scope_index,
                            module_vids,
                        )

                        session.add(scope)

                        ordered_compositions = sorted(
                            scope.operation_scope_compositions,
                            key=lambda comp: comp.module_vid,
                        )

                        for comp_index, comp in enumerate(
                            ordered_compositions
                        ):
                            comp.row_guid = _stable_uuid(
                                "operation-scope-composition",
                                operation_version.operation_vid,
                                release_id,
                                scope_index,
                                comp_index,
                                comp.module_vid,
                            )
                            session.add(comp)
                            compositions_created += 1
                        scopes_created += 1

                    session.flush()

        return EcbValidationsImportResult(
            operations_created=operations_created,
            operation_versions_created=versions_created,
            preconditions_created=preconditions_created,
            references_created=references_created,
            scopes_created=scopes_created,
            scope_compositions_created=compositions_created,
            warnings=warnings,
        )
