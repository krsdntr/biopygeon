"""CLI commands for multi-source literature search, SHA-256 audit, and bibliometric reporting."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd
import typer
from rich.console import Console
from rich.table import Table

from biopygeon.engines.bibliometrics import (
    compute_bibliometrics,
    normalize_dataframe,
    render_standalone_report,
)
from biopygeon.engines.literature import (
    build_audit_manifest,
    records_to_bibtex,
    records_to_csv,
    save_run_bundle,
    search_literature,
)

app = typer.Typer(help="Literature search, deduplication, SHA-256 audit, and bibliometric reporting.")
console = Console()


@app.command("search")
def lit_search(
    query: str = typer.Argument(..., help="Academic search query."),
    limit: int = typer.Option(25, "--limit", "-n", min=1, max=500, help="Max results per source (up to 500 with pagination)."),
    sources: str = typer.Option("openalex,pubmed,europepmc", "--sources", "-s", help="Comma-separated: openalex,pubmed,europepmc,s2"),
    year_from: Optional[int] = typer.Option(None, "--year-from", help="Start publication year."),
    year_to: Optional[int] = typer.Option(None, "--year-to", help="End publication year."),
    oa: bool = typer.Option(False, "--oa", help="Open Access papers only (OpenAlex/S2)."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output folder for reproducible run bundle."),
) -> None:
    """Query scholarly APIs, deduplicate deterministically, and optionally save an audited run bundle."""
    src_list = [s.strip() for s in sources.split(",") if s.strip()]
    console.print(f"[bold teal]Searching[/bold teal] '{query}' across {src_list} (limit {limit}/source)...")
    res = search_literature(
        query=query,
        sources=src_list,
        max_results=limit,
        year_from=year_from,
        year_to=year_to,
        oa_only=oa,
    )
    records = res["records"]
    stats = res["stats"]

    table = Table(title=f"Biopygeon Results ({stats['unique_total']} unique / {stats['raw_total']} raw)")
    table.add_column("#", justify="right", style="dim")
    table.add_column("Year", justify="center")
    table.add_column("Cites", justify="right")
    table.add_column("OA", justify="center")
    table.add_column("Title", overflow="fold")
    table.add_column("Source", style="cyan")
    for idx, rec in enumerate(records[:15], start=1):
        table.add_row(str(idx), str(rec["year"] or "—"), str(rec["citations"]), rec["is_oa"], rec["title"][:90], rec["source"])
    console.print(table)

    if stats.get("errors"):
        for src, msg in stats["errors"].items():
            console.print(f"[yellow]Warning ({src}):[/yellow] {msg}")

    if out is not None or records:
        target_dir = out or Path(f"biopygeon_run_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        csv_text = records_to_csv(records)
        bib_text = records_to_bibtex(records)
        params = {"sources": src_list, "limit": limit, "year_from": year_from, "year_to": year_to, "oa_only": oa}
        manifest = build_audit_manifest(query, params, records, csv_text, bib_text, stats)
        biblio = compute_bibliometrics(records)
        html_report = render_standalone_report(query, biblio, manifest)
        paths = save_run_bundle(target_dir, csv_text, bib_text, manifest, html_report)
        console.print(f"[green]Bundle saved:[/green] {paths['folder']}")
        console.print(f"[dim]corpus.csv SHA-256:[/dim] {manifest['checksums_sha256']['corpus_csv']}")


@app.command("report")
def lit_report(
    csv_file: Path = typer.Argument(..., exists=True, readable=True, help="CSV file (Biopygeon/Scopus/OpenAlex)."),
    out: Path = typer.Option(Path("bibliometric_report.html"), "--out", "-o", help="Output standalone HTML report path."),
    title: Optional[str] = typer.Option(None, "--title", "-t", help="Report title."),
) -> None:
    """Generate a standalone offline HTML bibliometric report from a CSV file."""
    df_raw = pd.read_csv(csv_file)
    df_norm = normalize_dataframe(df_raw)
    records = df_norm.to_dict(orient="records")
    csv_text = records_to_csv(records)
    bib_text = records_to_bibtex(records)
    stats = {"raw_total": len(records), "unique_total": len(records), "duplicates_removed": 0, "source_counts": {"csv": len(records)}}
    report_title = title or csv_file.stem
    manifest = build_audit_manifest(report_title, {"mode": "csv_report"}, records, csv_text, bib_text, stats)
    biblio = compute_bibliometrics(records)
    html_out = render_standalone_report(report_title, biblio, manifest)
    out.write_text(html_out, encoding="utf-8")
    console.print(f"[green]Report written:[/green] {out.resolve()} ({len(records)} records)")
