"""Private, explicit review workflow for issue #3."""

import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import typer
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db import SessionLocal, engine
from app.models import AnalyticsMappingVersion
from app.services.analytical_identity import (
    Review,
    apply_review,
    candidates,
    export_review,
    validate_version,
)
from app.services.analytical_marts import calculate
from app.services.gmail import GmailIntegrationService
from app.services.receipt_enrichment import candidate_report, enrich_history
from app.services.secrets import FernetSecretStorage
from app.services.vat import vat_summary

cli = typer.Typer(no_args_is_help=True)


def write_private(path: Path, document):
    write_private_text(path, json.dumps(document, ensure_ascii=False, indent=2))


def write_private_text(path: Path, document: str):
    # Never overwrite an existing review or make private product rows world-readable.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(document)
        stream.write("\n")


@cli.command("vat-summary")
def receipt_vat_summary(start: str, end: str):
    """Report fiscal VAT by month, store and rate for a half-open date interval."""
    try:
        with SessionLocal() as session:
            summary = vat_summary(session, date.fromisoformat(start), date.fromisoformat(end))
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))


@cli.command("receipt-candidates")
def receipt_candidates(start: str, end: str, output: Path, mapping_version: str | None = None):
    """Export a new private review JSON for the half-open calendar period."""
    try:
        with SessionLocal() as session:
            report = candidate_report(
                session, date.fromisoformat(start), date.fromisoformat(end), mapping_version
            )
        write_private(output, report)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"Name groups: {len(report['name_groups'])}. EAN groups: {len(report['ean_groups'])}."
    )


@cli.command("enrich-receipts")
def enrich_receipts(
    start: str, end: str, limit: int = typer.Option(50, min=1, max=500), apply: bool = False,
    pending_vat_only: bool = False,
):
    """Compare saved receipts with Gmail. Writes details only with --apply."""
    try:
        begin, stop = date.fromisoformat(start), date.fromisoformat(end)
        if begin >= stop:
            raise ValueError("Начало периода должно предшествовать концу")
        settings = get_settings()
        with SessionLocal() as session:
            gmail = GmailIntegrationService(
                session, settings, FernetSecretStorage(settings.token_encryption_key)
            ).client(persist_refresh=False)
            counts = enrich_history(
                session, gmail.fetch_message, begin, stop, limit, apply=apply,
                pending_vat_only=pending_vat_only,
            )
    except (ValueError, RuntimeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps({"mode": "apply" if apply else "dry-run", **counts}, sort_keys=True))


@cli.command("candidates")
def list_candidates(base_month: str, current_month: str, output: Path):
    """Export exact audit-v1 candidates to a NEW private JSON file; no DB writes."""
    try:
        with SessionLocal() as session:
            document = candidates(
                session, date.fromisoformat(base_month), date.fromisoformat(current_month)
            )
        write_private(output, document)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Candidate keys: {len(document)}. File contains private review data.")


@cli.command("export")
def export_items(output: Path, item_ids: str, scope: str):
    """Export selected comma-separated IDs as unresolved decisions for explicit review."""
    try:
        ids = [int(value.strip()) for value in item_ids.split(",")]
        with SessionLocal() as session:
            review = export_review(session, ids, scope)
        write_private(output, review.model_dump(mode="json"))
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Unresolved items: {len(review.decisions)}")


@cli.command("revise")
def revise(version: str, output: Path, add_item_ids: str = ""):
    """Copy a valid version for correction/revocation; editing it creates a NEW version."""
    try:
        with SessionLocal() as session:
            validate_version(session, version)
            review = Review.model_validate_json(
                session.get(AnalyticsMappingVersion, version).manifest
            )
            review.parent_version = version
            if add_item_ids:
                ids = [int(value.strip()) for value in add_item_ids.split(",")]
                if set(ids) & {d.item_id for d in review.decisions}:
                    raise ValueError("Added IDs already exist in this version")
                review.decisions.extend(export_review(session, ids, review.scope).decisions)
        write_private(output, review.model_dump(mode="json"))
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo("Review copied; change decisions and remove unreferenced products before applying.")


@cli.command("apply")
def apply(path: Path):
    """Explicitly approve this review as one immutable snapshot. No automatic name matching."""
    try:
        review = Review.model_validate_json(path.read_text(encoding="utf-8"))
        with SessionLocal() as session:
            version = apply_review(session, review)
            session.commit()
    except (ValueError, OSError) as exc:
        # Pydantic errors can echo private input values. Keep them out of logs/stdout.
        raise typer.BadParameter(
            "Review rejected; check schema, IDs, units and source freshness"
        ) from exc
    typer.echo(version)


@cli.command("validate")
def validate(version: str):
    """Gate a calculation/backfill on intact source rows; exit nonzero if stale."""
    try:
        with SessionLocal() as session:
            result = validate_version(session, version)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, sort_keys=True))


@cli.command("marts")
def marts(
    output: Path, mapping_version: str | None = None, as_of: str | None = None,
    base_month: str | None = None, current_month: str | None = None, store: str | None = None,
):
    """Export private SQL datasets; validate the explicit mapping in the same read-only snapshot."""
    try:
        document = calculate(
            engine, as_of=datetime.fromisoformat(as_of) if as_of else datetime.now(UTC),
            base_month=base_month, current_month=current_month,
            mapping_version=mapping_version, store=store,
        )
        write_private_text(output, document)
    except (ValueError, OSError, SQLAlchemyError) as exc:
        raise typer.BadParameter(
            "Marts rejected; check parameters, mapping and output path"
        ) from exc
    typer.echo("Private marts exported; monetary values are preserved as PostgreSQL numerics.")


@cli.command("decompose")
def decompose(
    output: Path, mapping_version: str | None = None, as_of: str | None = None,
    base_month: str | None = None, current_month: str | None = None,
    store: str | None = None, category: str | None = None,
):
    """Export an accounting bridge and previous-price scenario in one validated snapshot."""
    try:
        document = calculate(
            engine, as_of=datetime.fromisoformat(as_of) if as_of else datetime.now(UTC),
            base_month=base_month, current_month=current_month, mapping_version=mapping_version,
            store=store, category=category, decomposition=True,
        )
        write_private_text(output, document)
    except (ValueError, OSError, SQLAlchemyError) as exc:
        raise typer.BadParameter(
            "Decomposition rejected; check parameters, mapping and output path"
        ) from exc
    typer.echo("Private accounting decomposition exported.")


@cli.command("dashboard-publish")
def dashboard_publish(
    mapping_version: str | None = None, as_of: str | None = None,
    base_month: str | None = None, current_month: str | None = None,
    store: str | None = None, category: str | None = None,
):
    """Publish an immutable scope in a separate BI database; no scheduler."""
    from sqlalchemy import create_engine

    from app.services.analytical_dashboard import publish

    destination_url = os.environ.get("TRATTE_BI_DATABASE_URL")
    if not destination_url:
        raise typer.BadParameter("Set private TRATTE_BI_DATABASE_URL for the BI writer")
    destination = create_engine(destination_url)
    try:
        snapshot_id = publish(
            engine, destination,
            as_of=datetime.fromisoformat(as_of) if as_of else datetime.now(UTC),
            base_month=base_month, current_month=current_month, mapping_version=mapping_version,
            store=store, category=category,
        )
    except (ValueError, SQLAlchemyError) as exc:
        raise typer.BadParameter(
            "Dashboard rejected; check mapping, scope and BI database"
        ) from exc
    finally:
        destination.dispose()
    typer.echo(f"Published snapshot {snapshot_id}; all dashboard objects share this scope.")
