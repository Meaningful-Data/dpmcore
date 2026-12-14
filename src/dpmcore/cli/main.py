r"""CLI entry point for dpmcore.

Usage::

    dpmcore migrate --source /path/to/file.accdb --database sqlite:///dpm.db
    dpmcore migrate --source-db mssql+pyodbc://... --database sqlite:///dpm.db
    dpmcore serve --database sqlite:///dpm.db
    dpmcore generate-script --expressions ./rules.json \
        --module-code COREP_Con --module-version 2.0.1 \
        --database sqlite:///dpm.db --output ./script.json
    dpmcore generate-graph ./calculations_script.csv \
        --database sqlite:///dpm.db -o ./graph.html
    dpmcore generate-graph -e "c1={tA,r1,c1} <- {tB,r1,c1}" \
        --database sqlite:///dpm.db -o ./graph.html
    dpmcore generate-graph --database sqlite:///dpm.db --table C_01.00 \
        -o ./graph.html
    dpmcore export-calculations --module-code KRI \
        --reference-date 2026-12-31 --database sqlite:///dpm.db
    dpmcore --version
"""

from __future__ import annotations

import sys
from datetime import datetime
from typing import Any, cast

import click

from dpmcore import __version__


def _print_capped_warnings(
    console: Any, label: str, warnings: list[str], limit: int = 20
) -> None:
    """Print at most *limit* warnings.

    Caps output so a large list can't flood the terminal (e.g. many
    rows repeating the same underlying error).
    """
    for warning in warnings[:limit]:
        console.print(f"[yellow]{label}:[/yellow] {warning}")
    omitted = len(warnings) - limit
    if omitted > 0:
        console.print(
            f"[yellow]... and {omitted} more {label.lower()}(s) "
            "omitted.[/yellow]"
        )


@click.group()
@click.version_option(version=__version__, prog_name="dpmcore")
def main() -> None:
    """Dpmcore — Data Point Model toolkit."""


@main.command()
@click.option(
    "--source",
    default=None,
    type=click.Path(exists=True),
    help="Path to Access .accdb / .mdb file.",
)
@click.option(
    "--source-db",
    default=None,
    help=(
        "SQLAlchemy URL of an existing DPM database to copy from "
        "(SQLite, PostgreSQL or SQL Server). Mutually exclusive "
        "with --source."
    ),
)
@click.option(
    "--source-schema",
    default=None,
    help=(
        "Schema holding the DPM tables in --source-db. Defaults to "
        "the source connection's default schema."
    ),
)
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL (e.g. sqlite:///dpm.db).",
)
@click.option(
    "--output",
    "output_path",
    default=None,
    type=click.Path(dir_okay=False, path_type=str),
    help=(
        "Final path for the resulting SQLite file. When omitted, "
        "defaults to '<stem>_<release>_<YYYYMMDD>.db' next to the "
        "input --database path. Ignored for non-SQLite engines."
    ),
)
def migrate(
    source: str | None,
    source_db: str | None,
    source_schema: str | None,
    database: str,
    output_path: str | None,
) -> None:
    """Build a SQL database from an Access file or another DPM database."""
    from pathlib import Path

    if (source is None) == (source_db is None):
        raise click.UsageError(
            "Provide exactly one of --source or --source-db."
        )
    if source_schema is not None and source_db is None:
        raise click.UsageError("--source-schema requires --source-db.")

    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    from sqlalchemy import create_engine

    from dpmcore.loaders.migration import (
        MigrationError,
        MigrationService,
    )

    console = Console()

    engine = create_engine(database)
    service = MigrationService(engine)
    output = Path(output_path) if output_path else None

    try:
        if source_db is not None:
            source_engine = create_engine(source_db)
            try:
                result = service.migrate_from_database(
                    source_engine,
                    source_schema=source_schema,
                    output_path=output,
                )
            finally:
                source_engine.dispose()
        else:
            result = service.migrate_from_access(
                cast("str", source),
                output_path=output,
            )
    except MigrationError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        sys.exit(1)

    # Display results.
    table = Table(title="Migration Results")
    table.add_column("Table", style="cyan")
    table.add_column("Rows", justify="right", style="green")

    for name, rows in result.table_details.items():
        table.add_row(name, str(rows))

    console.print(table)
    console.print(
        f"\n[bold]Total:[/bold] {result.tables_migrated} tables, "
        f"{result.total_rows} rows "
        f"(backend: {result.backend_used})"
    )
    if result.database_path is not None:
        console.print(
            f"[bold]Database:[/bold] [green]{result.database_path}[/green]"
        )

    for warning in result.warnings:
        console.print(f"[yellow]Warning:[/yellow] {warning}")


@main.command("export-csv")
@click.argument(
    "source",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
)
@click.option(
    "--output-dir",
    default="data/DPM",
    show_default=True,
    type=click.Path(file_okay=False, dir_okay=True, path_type=str),
    help="Directory to write CSV files.",
)
def export_csv(source: str, output_dir: str) -> None:
    """Export all tables from an Access database to CSV files."""
    from pathlib import Path

    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)
    from dpmcore.services.export_csv import ExportCsvError, ExportCsvService

    console = Console()
    service = ExportCsvService()

    try:
        result = service.export_safely(source, Path(output_dir))
    except ExportCsvError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        sys.exit(1)

    for name in result.table_names:
        console.print(f"  exported [cyan]{name}[/cyan]")

    console.print(
        f"\n[bold]{result.tables_exported} tables[/bold] exported to "
        f"[green]{result.output_dir}[/green]"
    )
    console.print("Review results with manual inspection and/or git diff.")


@main.command("build-meili-json")
@click.option(
    "--source-dir",
    type=click.Path(exists=True, file_okay=False, path_type=str),
    default=None,
    help="Directory containing exported CSV tables. Required unless "
    "--access-file is given.",
)
@click.option(
    "--access-file",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default=None,
    help=(
        "Access .accdb / .mdb file. Exported to a temporary"
        " CSV directory before building. Required unless --source-dir "
        "is given."
    ),
)
@click.option(
    "--ecb-validations-file",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default=None,
    help=(
        "Optional ECB validations CSV file to import"
        " before generating the JSON."
    ),
)
@click.option(
    "--output",
    default="operations.json",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=str),
    help="Output JSON file.",
)
def build_meili_json(
    source_dir: str | None,
    access_file: str | None,
    ecb_validations_file: str | None,
    output: str,
) -> None:
    """Build the Meilisearch operations JSON from CSV tables or Access."""
    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    from dpmcore.services.meili_build import MeiliBuildError, MeiliBuildService

    console = Console()

    try:
        result = MeiliBuildService().build(
            output_file=output,
            source_dir=source_dir,
            access_file=access_file,
            ecb_validations_file=ecb_validations_file,
        )
    except MeiliBuildError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        sys.exit(1)

    console.print(
        f"[green]Generated[/green] {result.operations_written} operations "
        f"into [cyan]{result.output_file}[/cyan]"
    )

    if result.used_access_file:
        console.print("[green]Main DPM source loaded from Access file[/green]")
    else:
        console.print(
            "[green]Main DPM source loaded from CSV directory[/green]"
        )

    if result.ecb_validations_imported:
        console.print("[green]ECB validations imported[/green]")


@main.command("update-db")
@click.option(
    "--target",
    required=True,
    help="Target DB.",
)
@click.option(
    "--access-file",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default=None,
    help="Access file. Mutually exclusive with --source-dir; one is required.",
)
@click.option(
    "--source-dir",
    type=click.Path(exists=True, file_okay=False, path_type=str),
    default=None,
    help="Directory containing exported CSV tables. Mutually exclusive "
    "with --access-file; one is required.",
)
@click.option(
    "--ecb-validations-file",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default=None,
    help="Optional ECB validations CSV file.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Load and validate data without replacing the active database.",
)
@click.option(
    "--keep-staging",
    is_flag=True,
    default=False,
    help="Keep temporary SQLite file or staging/backup schemas for debugging.",
)
def update_db(
    target: str,
    access_file: str | None,
    source_dir: str | None,
    ecb_validations_file: str | None,
    dry_run: bool,
    keep_staging: bool,
) -> None:
    """Safely update a DPM database."""
    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    from dpmcore.services.database_update import (
        DatabaseUpdateError,
        DatabaseUpdateService,
    )

    console = Console(soft_wrap=True)

    if access_file is not None:
        console.print(
            f"Updating [cyan]{target}[/cyan] from Access file "
            f"[cyan]{access_file}[/cyan]..."
        )
    elif source_dir is not None:
        console.print(
            f"Updating [cyan]{target}[/cyan] from CSV directory "
            f"[cyan]{source_dir}[/cyan]..."
        )

    try:
        result = DatabaseUpdateService().update(
            target=target,
            access_file=access_file,
            source_dir=source_dir,
            ecb_validations_file=ecb_validations_file,
            dry_run=dry_run,
            keep_staging=keep_staging,
        )
    except DatabaseUpdateError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        sys.exit(1)

    migration = result.migration_result

    console.print(
        f"[green]Updated[/green] {result.target_type} target "
        f"[cyan]{result.target}[/cyan]"
    )
    console.print(
        f"[bold]{migration.tables_migrated} tables[/bold], "
        f"{migration.total_rows} rows loaded"
    )

    if result.used_access_file:
        console.print("[green]Source loaded from Access file[/green]")
    else:
        console.print("[green]Source loaded from CSV directory[/green]")

    if result.ecb_validations_imported:
        console.print("[green]ECB validations imported[/green]")

    _print_capped_warnings(console, "Warning", migration.warnings)

    if result.dry_run:
        console.print(
            "[yellow]Dry run completed. "
            "Active database was not modified.[/yellow]"
        )

    if result.staging_location:
        console.print(
            f"[yellow]Staging artifact:[/yellow] "
            f"[cyan]{result.staging_location}[/cyan]"
        )


@main.command()
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL.",
)
@click.option("--host", default="127.0.0.1", help="Bind host.")
@click.option("--port", default=8000, type=int, help="Bind port.")
def serve(database: str, host: str, port: int) -> None:
    """Start the dpmcore REST API server."""
    try:
        import uvicorn
    except ImportError:
        click.echo(
            "Server dependencies not installed. Run:\n"
            "  pip install dpmcore[server]",
            err=True,
        )
        sys.exit(1)

    # Import here so the server module is only loaded when needed.
    from dpmcore.server.app import create_app

    app = create_app(database)
    uvicorn.run(app, host=host, port=port)


def _process_preconditions_from_json(
    preconditions_raw: list[Any],
) -> list[tuple[str, list[str]] | dict[str, Any]] | None:
    """Convert raw precondition entries to script() format."""
    if not preconditions_raw:
        return None

    preconditions: list[tuple[str, list[str]] | dict[str, Any]] = []
    for entry in preconditions_raw:
        has_custom = "code" in entry or "version_id" in entry
        if isinstance(entry, dict) and has_custom:
            preconditions.append(entry)
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            preconditions.append((entry[0], list(entry[1])))
        elif isinstance(entry, dict) and "expression" in entry:
            preconditions.append(
                (
                    entry["expression"],
                    list(entry.get("affected_operations", [])),
                )
            )
    return preconditions or None


@main.command("generate-script")
@click.option(
    "--expressions",
    "expressions_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help=(
        "Path to a JSON file with shape "
        '{"expressions": [[expr, code], ...], '
        '"preconditions": [[pre_expr, [code, ...]], ...], '
        '"severities": {code: severity}, '
        '"from_submission_dates": {code: "YYYY-MM-DD"}}. '
        "The 'preconditions', 'severities' and "
        "'from_submission_dates' keys are optional."
    ),
)
@click.option(
    "--module-code",
    required=True,
    help="Primary module code (e.g. COREP_Con).",
)
@click.option(
    "--module-version",
    required=True,
    help="Primary module version (e.g. 2.0.1).",
)
@click.option(
    "--severity",
    default=None,
    help=(
        "Global default severity (error/warning/info). Defaults to "
        "'warning' when omitted. Per-validation overrides go in the "
        "'severities' map of the input JSON."
    ),
)
@click.option(
    "--release",
    default=None,
    help=(
        "Release code (e.g. '4.2'). When omitted, resolves to the "
        "latest release whose window contains the requested module "
        "version."
    ),
)
@click.option(
    "--owner",
    default=None,
    help=(
        "Acronym of the organisation that defined the expressions, "
        "the script's 'owner'. Defaults to the module's owner."
    ),
)
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL.",
)
@click.option(
    "--output",
    required=True,
    type=click.Path(dir_okay=False),
    help="Path to write the generated script JSON.",
)
def generate_script(
    expressions_path: str,
    module_code: str,
    module_version: str,
    severity: str | None,
    release: str | None,
    owner: str | None,
    database: str,
    output: str,
) -> None:
    """Generate an engine-ready DPM-XL validations script."""
    import json
    from pathlib import Path

    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from dpmcore.services.ast_generator import ASTGeneratorService

    console = Console()

    try:
        raw_text = Path(expressions_path).read_text(encoding="utf-8")
    except OSError as exc:
        click.echo(f"Could not read {expressions_path}: {exc}", err=True)
        sys.exit(1)
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        click.echo(
            f"Invalid JSON in {expressions_path}: {exc}",
            err=True,
        )
        sys.exit(1)
    if not isinstance(raw, dict) or "expressions" not in raw:
        click.echo(
            "Invalid expressions file: expected a JSON object with an "
            "'expressions' key (and optional 'preconditions', "
            "'severities', 'from_submission_dates'). The flat-list form "
            "is no longer supported.",
            err=True,
        )
        sys.exit(1)

    items = [tuple(pair) for pair in raw["expressions"]]
    preconditions_raw = raw.get("preconditions") or []
    preconditions = _process_preconditions_from_json(preconditions_raw)

    severities_raw = raw.get("severities")
    severities: dict[str, str] | None = None
    if severities_raw is not None:
        if not isinstance(severities_raw, dict):
            click.echo(
                "Invalid 'severities' field: expected an object keyed "
                "by validation_code.",
                err=True,
            )
            sys.exit(1)
        severities = {str(k): str(v) for k, v in severities_raw.items()}

    dates_raw = raw.get("from_submission_dates")
    from_submission_dates: dict[str, Any] | None = None
    if dates_raw is not None:
        if not isinstance(dates_raw, dict):
            click.echo(
                "Invalid 'from_submission_dates' field: expected an "
                "object keyed by validation_code.",
                err=True,
            )
            sys.exit(1)
        # Values pass through untouched so the service's error message
        # quotes what the user wrote (a JSON null stays None).
        from_submission_dates = dict(dates_raw)

    engine = create_engine(database)
    with Session(engine) as session:
        svc = ASTGeneratorService(session)
        result = svc.script(
            expressions=items,
            module_code=module_code,
            module_version=module_version,
            preconditions=preconditions or None,
            severity=severity,
            severities=severities,
            from_submission_dates=from_submission_dates,
            release=release,
            owner=owner,
        )

    if not result.get("success"):
        console.print(
            f"[red]Script generation failed:[/red] {result.get('error')}"
        )
        sys.exit(1)

    Path(output).write_text(
        json.dumps(result, indent=2, default=str), encoding="utf-8"
    )

    _n_ops, n_skipped, n_dep = _script_result_counts(result)
    console.print(
        f"[green]Wrote script to[/green] {output} "
        f"({len(items)} expressions, {n_skipped} skipped, "
        f"{n_dep} dependency modules)"
    )
    _report_skipped_operations(console, result)


@main.command("export-script")
@click.option(
    "--module-code",
    default=None,
    help="Primary module code (e.g. COREP_Con). Required unless "
    "--all-modules is given.",
)
@click.option(
    "--module-version",
    default=None,
    help="Primary module version (e.g. 2.0.1). Mutually exclusive with "
    "--all-versions and --release; one of the three is required.",
)
@click.option(
    "--all-modules",
    is_flag=True,
    default=False,
    help="Sweep every module in the database, instead of --module-code.",
)
@click.option(
    "--all-versions",
    is_flag=True,
    default=False,
    help="Sweep every active version of the selected module(s), "
    "instead of --module-version. Mutually exclusive with "
    "--module-version and --release.",
)
@click.option(
    "--release",
    default=None,
    help=(
        "Release code (e.g. '4.2'). Mutually exclusive with "
        "--module-version and --all-versions: on its own, resolves each "
        "selected module to its single version active at this release. "
        "One of --module-version, --all-versions, or --release is "
        "required."
    ),
)
@click.option(
    "--dpm-publication-date",
    default=None,
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Publication date (YYYY-MM-DD) stamped into the dpm_release "
    "block (default: the date of the database's latest release).",
)
@click.option(
    "--owner",
    default=None,
    help=(
        "Acronym of the organisation whose validations are exported, "
        "the script's 'owner'. Defaults to the module's owner."
    ),
)
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL.",
)
@click.option(
    "--output",
    default=None,
    type=click.Path(),
    help="Where to write the generated script(s). For a single "
    "module/version target, a JSON file path (defaults to "
    "'<owner>-<module_code>-<module_version>.json' in the current "
    "directory). When sweeping (--all-modules/--all-versions), a "
    "directory to write one '<owner>-<module_code>-<version>.json' file "
    "per target into (defaults to the current directory).",
)
def export_script(
    module_code: str | None,
    module_version: str | None,
    all_modules: bool,
    all_versions: bool,
    release: str | None,
    dpm_publication_date: datetime | None,
    owner: str | None,
    database: str,
    output: str | None,
) -> None:
    """Generate engine-ready DPM-XL validations scripts from the database.

    Unlike ``generate-script``, no ``--expressions`` file is needed: the
    active validations, preconditions and severities for each module
    version are discovered directly from the database. Pass
    ``--module-code``/``--module-version`` for a single target, or
    ``--all-modules``/``--all-versions`` to sweep many at once.
    ``--release`` on its own (no ``--module-version``/``--all-versions``)
    selects each targeted module's version active at that release instead.

    The ``dpm_release`` block names the database's latest release, the
    same for every target; ``--dpm-publication-date`` overrides its
    publication date.

    The output file holds only the ``enriched_ast`` content — the
    Script Format 2.0 document — not the
    ``success``/``error``/``failed_operations`` wrapper ``script()``
    returns internally. Skipped validations are reported on the console
    instead, not written into the file.

    Run ``dpmcore fix-script`` on the output afterwards: a fixed set of
    validations carry a known EBA source-data error that this command
    faithfully reproduces (it's not a generation bug), and EBA doesn't
    amend published releases, so it stays wrong indefinitely until
    patched.
    """
    import json
    from pathlib import Path

    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    from sqlalchemy import create_engine
    from sqlalchemy.exc import ArgumentError
    from sqlalchemy.orm import Session

    from dpmcore.services.ast_generator import ASTGeneratorService
    from dpmcore.services.script_document.script_format import script_file_name

    console = Console()

    _validate_export_script_args(
        console,
        module_code=module_code,
        module_version=module_version,
        all_modules=all_modules,
        all_versions=all_versions,
        release=release,
        output=output,
    )
    sweeping = module_version is None
    publication_date = (
        dpm_publication_date.strftime("%Y-%m-%d")
        if dpm_publication_date
        else None
    )

    try:
        engine = create_engine(database)
    except ArgumentError:
        console.print(
            f"[red]--database is not a valid SQLAlchemy URL:[/red] "
            f"{database!r}\n"
            "Pass a URL such as "
            "[bold]sqlite:////absolute/path/to.sqlite[/bold] or "
            "[bold]sqlite:///relative/path.sqlite[/bold], not a bare "
            "filesystem path."
        )
        sys.exit(1)
    with Session(engine) as session:
        svc = ASTGeneratorService(session)

        if sweeping:
            try:
                targets = svc.list_module_versions(
                    module_code=None if all_modules else module_code,
                    release=release,
                )
            except ValueError as exc:
                console.print(f"[red]{exc}[/red]")
                sys.exit(1)
            if not targets:
                console.print("[red]No active module versions matched.[/red]")
                sys.exit(1)

            out_dir = Path(output) if output else Path(".")
            out_dir.mkdir(parents=True, exist_ok=True)

            succeeded: list[tuple[str, str]] = []
            failed: list[tuple[str, str]] = []
            total_skipped = 0
            for code, version in targets:
                result = svc.script_for_module(
                    module_code=code,
                    module_version=version,
                    release=release,
                    publication_date=publication_date,
                    owner=owner,
                )
                if not result.get("success"):
                    console.print(
                        f"[yellow]Skipped {code} {version}:[/yellow] "
                        f"{result.get('error')}"
                    )
                    failed.append((code, version))
                    continue

                out_path = out_dir / script_file_name(
                    result["enriched_ast"]["owner"], code, version
                )
                out_path.write_text(
                    json.dumps(result["enriched_ast"], indent=2, default=str),
                    encoding="utf-8",
                )
                n_ops, n_skipped, n_dep = _script_result_counts(result)
                total_skipped += n_skipped
                console.print(
                    f"[green]Wrote[/green] {out_path} "
                    f"({n_ops} validations discovered, "
                    f"{n_skipped} skipped, "
                    f"{n_dep} dependency modules)"
                )
                _report_skipped_operations(console, result)
                succeeded.append((code, version))

            _print_sweep_summary(
                console,
                n_succeeded=len(succeeded),
                n_failed=len(failed),
                n_targets=len(targets),
                total_skipped=total_skipped,
            )
            if failed:
                sys.exit(1)
            return

        # _validate_export_script_args guarantees both are set here (the
        # sweeping branch, which allows either to be None, returned above).
        result = svc.script_for_module(
            module_code=cast(str, module_code),
            module_version=cast(str, module_version),
            release=release,
            publication_date=publication_date,
            owner=owner,
        )

    if not result.get("success"):
        console.print(
            f"[red]Script generation failed:[/red] {result.get('error')}"
        )
        sys.exit(1)

    out_path = (
        Path(output)
        if output
        else Path(
            script_file_name(
                result["enriched_ast"]["owner"],
                cast(str, module_code),
                cast(str, module_version),
            )
        )
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(result["enriched_ast"], indent=2, default=str),
        encoding="utf-8",
    )

    n_ops, n_skipped, n_dep = _script_result_counts(result)
    console.print(
        f"[green]Wrote script to[/green] {out_path} "
        f"({n_ops} validations discovered, {n_skipped} skipped, "
        f"{n_dep} dependency modules)"
    )
    _report_skipped_operations(console, result)


def _validate_version_selector_args(
    console: Any,
    *,
    module_version: str | None,
    all_versions: bool,
    release: str | None,
) -> None:
    """Validate the version-selector option combination, exiting on error.

    ``--module-version``, ``--all-versions`` and a bare ``--release`` (no
    version selector) are pairwise mutually exclusive, and exactly one of
    the three is required.
    """
    if module_version and all_versions:
        console.print(
            "[red]--module-version and --all-versions are mutually "
            "exclusive.[/red]"
        )
        sys.exit(1)
    if release is not None and (module_version or all_versions):
        console.print(
            "[red]--release is mutually exclusive with "
            "--module-version and --all-versions.[/red]"
        )
        sys.exit(1)
    if not module_version and not all_versions and release is None:
        console.print(
            "[red]Specify one of --module-version, --all-versions, or "
            "--release.[/red]"
        )
        sys.exit(1)


def _validate_export_script_args(
    console: Any,
    *,
    module_code: str | None,
    module_version: str | None,
    all_modules: bool,
    all_versions: bool,
    release: str | None,
    output: str | None,
) -> None:
    """Validate ``export-script``'s option combination, exiting on error."""
    from pathlib import Path

    if bool(module_code) == bool(all_modules):
        console.print(
            "[red]Specify exactly one of --module-code or --all-modules.[/red]"
        )
        sys.exit(1)
    _validate_version_selector_args(
        console,
        module_version=module_version,
        all_versions=all_versions,
        release=release,
    )
    if module_version and all_modules:
        console.print(
            "[red]--module-version requires --module-code, not "
            "--all-modules.[/red]"
        )
        sys.exit(1)

    sweeping = module_version is None
    if sweeping and output and Path(output).is_file():
        console.print(
            "[red]--output must be a directory when sweeping "
            "(--all-modules/--all-versions/--release).[/red]"
        )
        sys.exit(1)


def _print_sweep_summary(
    console: Any,
    *,
    n_succeeded: int,
    n_failed: int,
    n_targets: int,
    total_skipped: int,
) -> None:
    """Print the closing tally of an ``export-script`` sweep."""
    console.print(
        f"\n[bold]{n_succeeded} succeeded, {n_failed} failed[/bold] "
        f"out of {n_targets} module versions"
    )
    if total_skipped:
        console.print(
            f"[yellow]{total_skipped} validations skipped[/yellow] — see "
            "the per-target detail printed above for the reason per "
            "validation."
        )


def _report_skipped_operations(
    console: Any, result: dict[str, Any], limit: int = 10
) -> None:
    """Print why each skipped validation was left out of the script.

    A console line that only counts what made it gives no hint that
    anything was dropped (#355) — the output file no longer carries
    ``failed_operations`` for ``export-script`` (only the ``enriched_ast``
    content, matching mdpm's own script shape), so this is the only place
    skipped validations are reported for that command.

    Reasons are escaped before printing: a message naming an item, e.g.
    ``[eba_AS:x2]``, reads as rich markup and would otherwise be
    swallowed on its way to the terminal.
    """
    from rich.markup import escape

    failed_ops: dict[str, str] = result.get("failed_operations") or {}
    if not failed_ops:
        return
    console.print(f"[yellow]{len(failed_ops)} validations skipped[/yellow]:")
    for code, reason in list(failed_ops.items())[:limit]:
        console.print(f"  [yellow]{escape(code)}[/yellow]: {escape(reason)}")
    if len(failed_ops) > limit:
        console.print(f"  ... and {len(failed_ops) - limit} more skipped")


@main.command("fix-script")
@click.option(
    "--input-path",
    required=True,
    type=click.Path(exists=True),
    help="A single script .json file, or a directory of them with --bulk.",
)
@click.option(
    "--bulk",
    is_flag=True,
    default=False,
    help="Treat --input-path as a directory and fix every .json file "
    "in it, instead of a single file.",
)
def fix_script(input_path: str, bulk: bool) -> None:
    """Patch known EBA source-data errors into already-generated scripts.

    Rewrites each file in place. Ported from mdpm's
    ``mdm-fix-json-values.py``: see
    ``dpmcore.services.script_fixups`` for the fixed validations and
    why they're wrong at the data level, not a generation bug — EBA
    doesn't amend past releases, so run this after every
    ``export-script`` generation, not just once.
    """
    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    console = Console()
    json_files = _resolve_fix_script_targets(console, input_path, bulk)

    total_fixed = 0
    for json_file in json_files:
        total_fixed += _fix_script_file(console, json_file)

    if not total_fixed:
        console.print("[yellow]No known data-quality issues found.[/yellow]")


def _resolve_fix_script_targets(
    console: Any, input_path: str, bulk: bool
) -> list[Any]:
    """Resolve ``fix-script``'s ``--input-path``/``--bulk`` to files."""
    from pathlib import Path

    path = Path(input_path)
    if bulk:
        if not path.is_dir():
            console.print(
                f"[red]--bulk requires --input-path to be a "
                f"directory:[/red] {input_path}"
            )
            sys.exit(1)
        json_files = sorted(path.glob("*.json"))
        if not json_files:
            console.print(f"[red]No .json files found in:[/red] {input_path}")
            sys.exit(1)
        return json_files

    if not path.is_file() or path.suffix != ".json":
        console.print(
            f"[red]--input-path is not a .json file:[/red] {input_path}"
        )
        sys.exit(1)
    return [path]


def _fix_script_file(console: Any, json_file: Any) -> int:
    """Apply known fixups to one script file, rewriting it in place.

    Returns the number of validations changed (0 leaves the file
    untouched, so an already-fixed file is never rewritten).
    """
    import json

    from dpmcore.services.script_fixups import fix_module_operations

    data = json.loads(json_file.read_text(encoding="utf-8"))
    operations = data.get("operations")
    changed_codes: list[str] = (
        fix_module_operations(operations) if operations else []
    )
    if not changed_codes:
        return 0

    json_file.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    console.print(
        f"[green]Fixed[/green] {json_file} "
        f"({len(changed_codes)} validations: "
        f"{', '.join(sorted(set(changed_codes)))})"
    )
    return len(changed_codes)


def _script_result_counts(result: dict[str, Any]) -> tuple[int, int, int]:
    """Count validations/skipped/dependency modules in a script() result.

    The skipped count is the size of ``failed_operations``: validations
    that were discovered in the database but rejected by semantic
    validation, so they are not in the script. Reporting only the
    validations that made it hides them (#355).
    """
    document = result.get("enriched_ast") or {}
    # The versions of one validation are entries with the same ``code``.
    n_ops = len(
        {op["code"] for op in (document.get("operations") or {}).values()}
    )
    codes: set[str] = set()
    for group in (document.get("dependency_groups") or {}).values():
        _required_codes(group["requires"], codes)
    n_dep = len(codes - {document.get("module_code")})
    return n_ops, len(result.get("failed_operations") or {}), n_dep


def _required_codes(requires: dict[str, Any], codes: set[str]) -> None:
    """Add to ``codes`` the modules a ``requires`` names."""
    if "code" in requires:
        codes.add(requires["code"])
    for key in ("is", "and", "or", "xor", "left", "right"):
        if key in requires:
            _required_codes(requires[key], codes)


@main.command()
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL (e.g. sqlite:///dpm.db).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit the result as JSON instead of a rich table.",
)
def validate(database: str, as_json: bool) -> None:
    """Validate that a database has the expected DPM schema and seed data."""
    import json as _json

    from dpmcore.connection import connect

    with connect(database) as db:
        result = db.validate_schema()

    if as_json:
        click.echo(
            _json.dumps(
                {
                    "is_valid": result.is_valid,
                    "backend": result.backend,
                    "missing_tables": result.missing_tables,
                    "missing_columns": result.missing_columns,
                    "empty_required_tables": result.empty_required_tables,
                    "elapsed_ms": round(result.elapsed_ms, 2),
                },
                indent=2,
            )
        )
        sys.exit(0 if result.is_valid else 1)

    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    console = Console()
    status = (
        "[green]valid[/green]" if result.is_valid else "[red]invalid[/red]"
    )
    console.print(
        f"Schema: {status}  "
        f"(backend: {result.backend}, "
        f"{result.elapsed_ms:.1f} ms)"
    )

    if result.missing_tables:
        table = Table(title="Missing tables")
        table.add_column("Table", style="red")
        for name in result.missing_tables:
            table.add_row(name)
        console.print(table)

    if result.missing_columns:
        table = Table(title="Missing columns")
        table.add_column("Table", style="cyan")
        table.add_column("Columns", style="red")
        for tname, cols in result.missing_columns.items():
            table.add_row(tname, ", ".join(cols))
        console.print(table)

    if result.empty_required_tables:
        table = Table(title="Empty required tables")
        table.add_column("Table", style="yellow")
        for name in result.empty_required_tables:
            table.add_row(name)
        console.print(table)

    sys.exit(0 if result.is_valid else 1)


@main.command("export-layout")
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL (e.g. sqlite:///dpm.db).",
)
@click.option(
    "--module",
    "module_code",
    default=None,
    help="Module version code to export (e.g. FINREP9).",
)
@click.option(
    "--tables",
    "table_codes",
    default=None,
    help="Comma-separated table codes (e.g. F_01.01,F_01.02).",
)
@click.option(
    "--release",
    "release_code",
    default=None,
    help="Release code filter (e.g. 4.2).",
)
@click.option(
    "--output",
    "output_path",
    default=None,
    type=click.Path(),
    help="Output file path (.xlsx).",
)
@click.option("--no-annotate", is_flag=True, help="Disable annotations.")
@click.option("--no-comments", is_flag=True, help="Disable cell comments.")
@click.option(
    "--derive-missing-variables/--no-derive-missing-variables",
    default=True,
    show_default=True,
    help=(
        "For cells whose variable has not been generated yet, derive "
        "the property and dimensions from the table structure."
    ),
)
def export_layout(
    database: str,
    module_code: str | None,
    table_codes: str | None,
    release_code: str | None,
    output_path: str | None,
    no_annotate: bool,
    no_comments: bool,
    derive_missing_variables: bool,
) -> None:
    """Export annotated table layouts to Excel."""
    if not module_code and not table_codes:
        raise click.UsageError("Provide --module or --tables.")

    from dpmcore.connection import connect
    from dpmcore.services.layout_exporter.models import ExportConfig

    config = ExportConfig(
        annotate=not no_annotate,
        add_cell_comments=not no_comments,
        add_header_comments=not no_comments,
        derive_missing_variables=derive_missing_variables,
    )

    with connect(database) as db:
        svc = db.services.layout_exporter
        if module_code:
            path = svc.export_module(
                module_code,
                release_code,
                output_path,
                config,
            )
        elif table_codes:
            codes = [c.strip() for c in table_codes.split(",")]
            path = svc.export_tables(
                codes,
                release_code,
                output_path,
                config,
            )

    click.echo(f"Exported to {path}")


@main.command("export-calculations")
@click.option(
    "--module-code",
    required=True,
    help="Module code whose calculations to export (e.g. KRI).",
)
@click.option(
    "--reference-date",
    required=True,
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Reference date (YYYY-MM-DD) selecting the module version.",
)
@click.option(
    "--publication-date",
    default=None,
    help="Publication date stamped into the dpm_release block "
    "(YYYY-MM-DD, default: today).",
)
@click.option(
    "--release",
    "release_code",
    default=None,
    help="Release code for the dictionary lookups (e.g. 4.2), within "
    "the module version's window (default: its latest release).",
)
@click.option(
    "--database",
    required=True,
    help="SQLAlchemy database URL.",
)
@click.option(
    "--output",
    default=None,
    type=click.Path(),
    help="Where to write the export (default: "
    "'<owner>-<module_code>-<module_version>.json' in the current "
    "directory).",
)
@click.option(
    "--datapoints-output",
    default=None,
    type=click.Path(),
    help="Where to write the companion datapoint map (default: "
    "'<output-base>_datapoints.json').",
)
def export_calculations(
    module_code: str,
    reference_date: datetime,
    publication_date: str | None,
    release_code: str | None,
    database: str,
    output: str | None,
    datapoints_output: str | None,
) -> None:
    """Export a module version's calculations set as JSON.

    Writes two files: the calculations export, with the module's URI in
    ``module_uri``, and the companion datapoint map that names the cell
    behind every datapoint it references.

    Requires a database with an ``OperationOutput`` table — the link
    from an operation to the module version it writes to, which the
    Access DPM 2.0 distribution only carries from release 4.4 onwards.
    """
    import json
    from pathlib import Path

    from dpmcore.connection import connect
    from dpmcore.errors import DpmCoreError
    from dpmcore.services.script_document.script_format import script_file_name

    try:
        with connect(database) as db:
            export = db.services.ast_generator.calculations_export(
                module_code,
                reference_date.strftime("%Y-%m-%d"),
                publication_date,
                release_code,
            )
    except (DpmCoreError, ValueError) as exc:
        click.echo(f"Calculations export failed: {exc}", err=True)
        sys.exit(1)

    document: dict[str, Any] = export.calculations
    out_path = (
        Path(output)
        if output
        else Path(
            script_file_name(
                document["owner"],
                document["module_code"],
                document["module_version"],
            )
        )
    )
    dp_path = (
        Path(datapoints_output)
        if datapoints_output
        else out_path.with_name(f"{out_path.stem}_datapoints.json")
    )
    for path, payload in (
        (out_path, export.calculations),
        (dp_path, export.datapoints),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="\n" keeps the bytes identical on Windows, so two
        # exports of the same module compare byte for byte.
        path.write_text(
            json.dumps(payload, indent=2, default=str),
            encoding="utf-8",
            newline="\n",
        )

    n_calcs = len(document.get("calculations", {}).get("operation_codes", []))
    n_modules = len(document.get("modules", {}))
    click.echo(
        f"Wrote {out_path} ({n_calcs} calculations, {n_modules} modules)"
    )
    click.echo(f"Wrote {dp_path} ({len(export.datapoints)} datapoints)")


def _validate_graph_inputs(
    database: str | None,
    csv: str | None,
    expressions: tuple[str, ...],
    module_code: str | None,
    table_code: str | None,
) -> tuple[str, list[tuple[str, str]]]:
    """Validate ``generate-graph`` inputs and parse inline expressions.

    Returns ``(database, rows)`` where ``rows`` are the ``(code, expression)``
    pairs from ``--expression`` (empty for the CSV and dictionary modes).
    Raises ``click.UsageError`` on any invalid combination.
    """
    if database is None:  # required=True guarantees this; narrows for mypy
        raise click.UsageError("--database is required.")
    if csv is not None and expressions:
        raise click.UsageError(
            "Provide either a CSV path argument or --expression options, "
            "not both."
        )
    reads_dictionary = csv is None and not expressions
    if not reads_dictionary and (module_code or table_code):
        raise click.UsageError(
            "--module / --table only apply when reading the dictionary "
            "directly (omit the CSV argument and --expression)."
        )
    rows: list[tuple[str, str]] = []
    for item in expressions:
        code, sep, expr = item.partition("=")
        if not sep:
            raise click.UsageError(
                f"Invalid --expression {item!r}; expected CODE=EXPRESSION."
            )
        rows.append((code.strip(), expr.strip()))
    return database, rows


@main.command("generate-graph")
@click.argument(
    "csv",
    required=False,
    type=click.Path(exists=True, dir_okay=False, path_type=str),
)
@click.option(
    "--expression",
    "-e",
    "expressions",
    multiple=True,
    metavar="CODE=EXPRESSION",
    help=(
        "Inline operation as CODE=EXPRESSION (repeatable). Use instead "
        "of the CSV argument for a quick, ad-hoc graph. Resolved against "
        "--database like the CSV mode."
    ),
)
@click.option(
    "--output",
    "-o",
    "output_path",
    default="calculations_graph.html",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=str),
    help="Output HTML path.",
)
@click.option(
    "--database",
    default=None,
    required=True,
    help=(
        "SQLAlchemy database URL (required). The engine resolves every "
        "selection's cells against this DPM dictionary, so dependencies "
        "are exact in all input modes."
    ),
)
@click.option(
    "--module",
    "module_code",
    default=None,
    help=(
        "Dictionary mode only (no CSV/-e): restrict to operations in this "
        "module version code."
    ),
)
@click.option(
    "--table",
    "table_code",
    default=None,
    help=(
        "Dictionary mode only (no CSV/-e): restrict to operations "
        "referencing this table code."
    ),
)
@click.option(
    "--release",
    "release_code",
    default=None,
    help="Resolve against this release code (default: the latest release).",
)
@click.option(
    "--title",
    "-t",
    default=None,
    help="Graph title (default: derived from the input).",
)
def generate_graph(
    csv: str | None,
    expressions: tuple[str, ...],
    database: str | None,
    module_code: str | None,
    table_code: str | None,
    release_code: str | None,
    output_path: str,
    title: str | None,
) -> None:
    r"""Build a self-contained HTML dependency graph of a calculations script.

    ``--database URL`` is always required: the engine resolves every
    selection's cells against the DPM dictionary, so dependencies are exact
    (ranges and wildcards are expanded, never approximated). Choose the
    operations to graph with one input source:

    \b
    * a ``Code,Expression`` CSV file (the CSV argument);
    * one or more inline ``-e CODE=EXPRESSION`` operations; or
    * neither — read the DPM dictionary directly (filter with
      ``--module`` / ``--table``).

    ``--release`` selects the release to resolve against (default: latest).
    The output is a single HTML file with its rendering libraries embedded
    inline, so it opens offline.
    """
    from pathlib import Path

    try:
        from rich.console import Console
    except ImportError:
        click.echo(
            "Install 'rich' for pretty output: pip install dpmcore[cli]",
            err=True,
        )
        sys.exit(1)

    from dpmcore.errors import DpmCoreError
    from dpmcore.services.calculations_graph import CalculationsGraphService

    database, rows = _validate_graph_inputs(
        database, csv, expressions, module_code, table_code
    )

    console = Console()

    from dpmcore.connection import connect

    svc = CalculationsGraphService()
    try:
        with connect(database) as db:
            if csv is not None:
                result = svc.generate(
                    Path(csv), db.session, title, release_code
                )
            elif expressions:
                result = svc.generate_from_rows(
                    rows,
                    db.session,
                    title or "Execution graph",
                    release_code,
                )
            else:
                result = svc.generate_from_database(
                    db.session,
                    release_code=release_code,
                    module_code=module_code,
                    table_code=table_code,
                    title=title,
                )
    except DpmCoreError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        sys.exit(1)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(result.html, encoding="utf-8")

    size_kib = out.stat().st_size // 1024
    console.print(
        f"[green]Wrote graph to[/green] {out} "
        f"({result.n_nodes} operations, {result.n_edges} dependencies, "
        f"{result.n_roots} roots; {size_kib} KiB, self-contained)."
    )
    for warning in result.warnings:
        console.print(f"[yellow]Warning:[/yellow] {warning}")
