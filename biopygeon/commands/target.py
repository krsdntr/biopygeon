"""CLI commands for protein target profiling and deterministic PDB docking prep."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from biopygeon.engines.target import (
    analyze_sequence,
    clean_pdb_text,
    fetch_alphafold_entry,
    fetch_uniprot_target,
    search_rcsb_pdb,
)

app = typer.Typer(help="Protein target profiling (UniProt/FASTA), AlphaFold/RCSB lookup, and PDB cleaning.")
console = Console()


@app.command("profile")
def target_profile(
    target: str = typer.Argument(..., help="UniProt accession (e.g. P68082) or path to a local FASTA file."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Optional JSON output file."),
    no_structures: bool = typer.Option(False, "--no-structures", help="Skip AlphaFold DB & RCSB PDB lookups."),
) -> None:
    """Compute ProtParam descriptors and optionally check AlphaFold DB / RCSB PDB structures."""
    path = Path(target)
    metadata = None
    uniprot_id = ""

    if path.exists() and path.is_file():
        fasta_raw = path.read_text(encoding="utf-8")
    elif re.match(r"^[A-Za-z0-9_-]{4,16}$", target.strip()):
        metadata = fetch_uniprot_target(target)
        fasta_raw = metadata["fasta"]
        uniprot_id = metadata["accession"]
    else:
        raise typer.BadParameter("Provide an existing FASTA file path or a valid UniProt accession.")

    prot = analyze_sequence(fasta_raw)
    af = None
    pdb_hits = []
    if uniprot_id and not no_structures:
        try:
            af = fetch_alphafold_entry(uniprot_id)
        except Exception as exc:
            console.print(f"[yellow]AlphaFold lookup skipped:[/yellow] {exc}")
        try:
            pdb_hits = search_rcsb_pdb(uniprot_id, limit=6)
        except Exception as exc:
            console.print(f"[yellow]RCSB lookup skipped:[/yellow] {exc}")

    label = f"{metadata['protein_name']} ({metadata['accession']})" if metadata else (prot["header"] or target)
    tbl = Table(title=f"Target Profile — {label}")
    tbl.add_column("Descriptor", style="bold")
    tbl.add_column("Value")
    tbl.add_row("Length", f"{prot['length']} aa")
    tbl.add_row("Molecular Weight", f"{prot['molecular_weight_kda']} kDa ({prot['molecular_weight_da']} Da)")
    tbl.add_row("Isoelectric Point (pI)", f"{prot['pI']:.2f}")
    tbl.add_row("Net Charge @ pH 7.4", f"{prot['charge_at_ph_7_4']:+.2f}")
    tbl.add_row("GRAVY", f"{prot['gravy']:.3f} ({prot['solubility_label']})")
    tbl.add_row("Cysteines", str(prot["cysteine_count"]))
    tbl.add_row("ε280 (reduced / oxidized)", f"{prot['extinction_reduced']} / {prot['extinction_oxidized']} M⁻¹cm⁻¹")
    tbl.add_row("Sequence SHA-256", prot["sequence_sha256"][:24] + "...")
    if af:
        tbl.add_row("AlphaFold DB", f"{af['entry_id']} (mean pLDDT {af.get('mean_plddt')})")
    if pdb_hits:
        tbl.add_row("RCSB PDB Hits", ", ".join(h["pdb_id"] for h in pdb_hits))
    console.print(tbl)

    if out is not None:
        payload = {"label": label, "metadata": metadata, "protparam": prot, "alphafold": af, "pdb_hits": pdb_hits}
        out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        console.print(f"[green]Profile saved:[/green] {out.resolve()}")


@app.command("clean-pdb")
def target_clean_pdb(
    input_pdb: Path = typer.Argument(..., exists=True, readable=True, help="Input .pdb file."),
    out: Path = typer.Option(..., "--out", "-o", help="Output cleaned .pdb path."),
    keep_ions: bool = typer.Option(False, "--keep-ions", help="Retain catalytic metal ions (ZN, MG, CA, MN, FE, ...)."),
    chains: Optional[str] = typer.Option(None, "--chains", "-c", help="Optional comma-separated chain IDs to keep (e.g. A,B)."),
) -> None:
    """Inspect ligands/breaks, strip waters/HETATM/altLoc/ANISOU, and export a docking-ready PDB."""
    raw = input_pdb.read_text(encoding="utf-8", errors="replace")
    chain_list = [c.strip() for c in chains.split(",") if c.strip()] if chains else None
    cleaned, stats = clean_pdb_text(raw, keep_ions=keep_ions, chains=chain_list)
    out.write_text(cleaned, encoding="utf-8")
    console.print(f"[green]Cleaned PDB saved:[/green] {out.resolve()}")
    console.print(
        f"Kept {stats['atom_kept']} ATOMs, {stats['ions_kept']} ions | "
        f"Removed {stats['water_removed']} HOH, {stats['hetatm_removed']} HETATM, {stats['altloc_removed']} altLoc"
    )
    insp = stats.get("inspection") or {}
    if insp.get("chain_breaks"):
        console.print(f"[yellow]Detected {len(insp['chain_breaks'])} chain break(s)/missing residue gap(s).[/yellow]")
    for lig in insp.get("ligand_boxes") or []:
        console.print(f"[cyan]Ligand {lig['resname']} (chain {lig['chain']}:{lig['resseq']}):[/cyan] {lig['vina_args']}")
    console.print(f"[dim]SHA-256:[/dim] {stats['cleaned_sha256']}")
