"""Deterministic protein target profiling, AlphaFold/RCSB lookup, ligand grid-box & PDB docking prep."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse

import requests

from biopygeon import __version__

STANDARD_AA = set("ACDEFGHIKLMNPQRSTVWY")

PKA = {
    "D": 3.9,
    "E": 4.07,
    "H": 6.04,
    "C": 8.18,
    "Y": 10.46,
    "K": 10.54,
    "R": 12.48,
    "N_TERM": 8.2,
    "C_TERM": 3.65,
}

HYDROPATHY = {
    "A": 1.8, "R": -4.5, "N": -3.5, "D": -3.5, "C": 2.5,
    "Q": -3.5, "E": -3.5, "G": -0.4, "H": -3.2, "I": 4.5,
    "L": 3.8, "K": -3.9, "M": 1.9, "F": 2.8, "P": -1.6,
    "S": -0.8, "T": -0.7, "W": -0.9, "Y": -1.3, "V": 4.2,
}

MW_FREE = {
    "A": 89.09, "R": 174.20, "N": 132.12, "D": 133.10, "C": 121.16,
    "Q": 146.15, "E": 147.13, "G": 75.07, "H": 155.16, "I": 131.18,
    "L": 131.18, "K": 146.19, "M": 149.21, "F": 165.19, "P": 115.13,
    "S": 105.09, "T": 119.12, "W": 204.23, "Y": 181.19, "V": 117.15,
}

CATALYTIC_IONS = {"ZN", "MG", "CA", "MN", "FE", "CU", "CO", "NI"}
IGNORE_LIGAND_RESNAMES = CATALYTIC_IONS | {
    "HOH", "WAT", "DOD", "SO4", "PO4", "GOL", "EDO", "DMS", "ACT",
    "CL", "NA", "K", "BR", "PEG", "MPD", "FMT", "CIT", "TRS", "MES",
}
ALLOWED_PDB_HOSTS = {"alphafold.ebi.ac.uk", "files.rcsb.org"}


def _make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": f"Biopygeon/{__version__} (https://github.com/krsdntr/biopygeon)"})
    return s


def parse_fasta(raw_text: str) -> Dict[str, Any]:
    """Strip FASTA headers and retain only the 20 standard amino acids."""
    header: Optional[str] = None
    seq_lines: List[str] = []
    for line in str(raw_text or "").splitlines():
        trimmed = line.strip()
        if not trimmed:
            continue
        if trimmed.startswith(">"):
            if header is None:
                header = trimmed[1:].strip() or None
            continue
        seq_lines.append(trimmed)

    letters = re.sub(r"[^A-Z]", "", "".join(seq_lines).upper())
    valid = [ch for ch in letters if ch in STANDARD_AA]
    return {
        "header": header,
        "sequence": "".join(valid),
        "ignored_count": len(letters) - len(valid),
    }


def _net_charge_at_ph(counts: Dict[str, int], ph: float) -> float:
    pos = (
        1.0 / (1.0 + 10 ** (ph - PKA["N_TERM"]))
        + counts.get("K", 0) / (1.0 + 10 ** (ph - PKA["K"]))
        + counts.get("R", 0) / (1.0 + 10 ** (ph - PKA["R"]))
        + counts.get("H", 0) / (1.0 + 10 ** (ph - PKA["H"]))
    )
    neg = (
        1.0 / (1.0 + 10 ** (PKA["C_TERM"] - ph))
        + counts.get("D", 0) / (1.0 + 10 ** (PKA["D"] - ph))
        + counts.get("E", 0) / (1.0 + 10 ** (PKA["E"] - ph))
        + counts.get("C", 0) / (1.0 + 10 ** (PKA["C"] - ph))
        + counts.get("Y", 0) / (1.0 + 10 ** (PKA["Y"] - ph))
    )
    return pos - neg


def analyze_sequence(raw_text: str) -> Dict[str, Any]:
    """Compute deterministic ProtParam-equivalent physicochemical descriptors."""
    parsed = parse_fasta(raw_text)
    seq = parsed["sequence"]
    if not seq:
        raise ValueError("No valid amino acid sequence found.")

    counts: Dict[str, int] = {}
    for ch in seq:
        counts[ch] = counts.get(ch, 0) + 1

    length = len(seq)
    mw_da = sum((MW_FREE[aa] - 18.01528) * cnt for aa, cnt in counts.items()) + 18.01528
    gravy = sum(HYDROPATHY[ch] for ch in seq) / length

    lo, hi = 0.0, 14.0
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if _net_charge_at_ph(counts, mid) > 0:
            lo = mid
        else:
            hi = mid
    pi = (lo + hi) / 2.0

    n_w = counts.get("W", 0)
    n_y = counts.get("Y", 0)
    n_c = counts.get("C", 0)
    ext_reduced = n_w * 5500 + n_y * 1490
    ext_oxidized = ext_reduced + (n_c // 2) * 125

    aromaticity = (counts.get("F", 0) + n_w + n_y) / length
    seq_sha256 = hashlib.sha256(seq.encode("utf-8")).hexdigest()

    return {
        "header": parsed["header"],
        "length": length,
        "ignored_count": parsed["ignored_count"],
        "molecular_weight_da": round(mw_da, 2),
        "molecular_weight_kda": round(mw_da / 1000.0, 2),
        "pI": round(pi, 2),
        "charge_at_ph_7_4": round(_net_charge_at_ph(counts, 7.4), 2),
        "gravy": round(gravy, 3),
        "solubility_label": "Hydrophilic" if gravy < 0 else "Hydrophobic",
        "cysteine_count": n_c,
        "aromaticity": round(aromaticity, 4),
        "extinction_reduced": ext_reduced,
        "extinction_oxidized": ext_oxidized,
        "sequence_sha256": seq_sha256,
        "aa_composition": counts,
    }


def fetch_uniprot_target(accession: str, timeout: int = 20) -> Dict[str, Any]:
    """Fetch protein metadata and canonical FASTA sequence from UniProt REST API."""
    acc = accession.strip().upper()
    if not re.match(r"^[A-Z0-9_-]{4,16}$", acc):
        raise ValueError(f"Invalid UniProt accession format: '{accession}'")

    session = _make_session()
    r_json = session.get(f"https://rest.uniprot.org/uniprotkb/{acc}.json", timeout=timeout)
    r_json.raise_for_status()
    data = r_json.json()

    desc = data.get("proteinDescription") or {}
    rec_name = (desc.get("recommendedName") or {}).get("fullName", {}).get("value")
    if not rec_name:
        subs = desc.get("submissionNames") or []
        rec_name = subs[0].get("fullName", {}).get("value") if subs else acc

    organism = (data.get("organism") or {}).get("scientificName", "Unknown")
    genes = data.get("genes") or []
    gene_name = ((genes[0].get("geneName") or {}).get("value", "")) if genes else ""
    seq = (data.get("sequence") or {}).get("value", "")
    header = f">sp|{acc}|{data.get('uniProtkbId', acc)} {rec_name} OS={organism}"
    fasta = f"{header}\n{seq}"

    return {
        "accession": acc,
        "entry_name": data.get("uniProtkbId", acc),
        "protein_name": rec_name,
        "organism": organism,
        "gene": gene_name,
        "fasta": fasta,
        "sequence": seq,
        "uniprot_url": f"https://www.uniprot.org/uniprotkb/{acc}/entry",
    }


def fetch_alphafold_entry(uniprot_id: str, timeout: int = 15) -> Optional[Dict[str, Any]]:
    """Query AlphaFold DB API for predicted 3D model metadata and PDB URL."""
    acc = uniprot_id.strip().upper()
    session = _make_session()
    resp = session.get(f"https://alphafold.ebi.ac.uk/api/prediction/{acc}", timeout=timeout)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    items = resp.json()
    if not isinstance(items, list) or not items:
        return None
    top = items[0]
    return {
        "entry_id": top.get("entryId", f"AF-{acc}-F1"),
        "pdb_url": top.get("pdbUrl", ""),
        "cif_url": top.get("cifUrl", ""),
        "mean_plddt": top.get("globalMetricValue"),
        "model_version": top.get("latestVersion"),
        "page_url": f"https://alphafold.ebi.ac.uk/entry/{acc}",
    }


def search_rcsb_pdb(query: str, limit: int = 6, timeout: int = 15) -> List[Dict[str, Any]]:
    """Search RCSB PDB v2 API for experimental structures matching a UniProt ID or keyword."""
    q = query.strip()
    if not q:
        return []
    payload = {
        "query": {
            "type": "terminal",
            "service": "full_text",
            "parameters": {"value": q},
        },
        "return_type": "entry",
        "request_options": {"paginate": {"start": 0, "rows": max(1, min(12, int(limit)))}},
    }
    session = _make_session()
    resp = session.post("https://search.rcsb.org/rcsbsearch/v2/query", json=payload, timeout=timeout)
    if resp.status_code == 204:
        return []
    resp.raise_for_status()
    results = []
    for item in resp.json().get("result_set", []):
        pdb_id = str(item.get("identifier") or "").upper()
        if pdb_id:
            results.append(
                {
                    "pdb_id": pdb_id,
                    "pdb_url": f"https://files.rcsb.org/download/{pdb_id}.pdb",
                    "page_url": f"https://www.rcsb.org/structure/{pdb_id}",
                }
            )
    return results


def download_allowed_pdb(pdb_url: str, timeout: int = 25) -> str:
    """Safely download PDB text strictly from AlphaFold DB or RCSB PDB."""
    parsed = urlparse(pdb_url.strip())
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_PDB_HOSTS:
        raise ValueError(f"Blocked untrusted PDB host: {parsed.hostname}")
    session = _make_session()
    resp = session.get(pdb_url, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def inspect_pdb_structure(pdb_text: str, padding_angstrom: float = 8.0, min_box: float = 20.0) -> Dict[str, Any]:
    """Inspect chains, missing-residue chain breaks, and co-crystallized ligand AutoDock Vina boxes."""
    chain_atoms: Dict[str, int] = defaultdict(int)
    chain_res: Dict[str, Set[int]] = defaultdict(set)
    lig_coords: Dict[Tuple[str, str, int], List[Tuple[float, float, float]]] = defaultdict(list)

    for line in str(pdb_text or "").splitlines():
        rec = line[:6].strip()
        if rec == "ATOM" and len(line) >= 26:
            chain = line[21].strip() or "_"
            chain_atoms[chain] += 1
            try:
                resseq = int(line[22:26].strip())
                chain_res[chain].add(resseq)
            except ValueError:
                pass
        elif rec == "HETATM" and len(line) >= 54:
            resname = line[17:20].strip().upper()
            if not resname or resname in IGNORE_LIGAND_RESNAMES:
                continue
            chain = line[21].strip() or "_"
            try:
                resseq = int(line[22:26].strip())
                x = float(line[30:38].strip())
                y = float(line[38:46].strip())
                z = float(line[46:54].strip())
                lig_coords[(resname, chain, resseq)].append((x, y, z))
            except ValueError:
                continue

    chains = [
        {"chain": ch, "residue_count": len(chain_res[ch]), "atom_count": chain_atoms[ch]}
        for ch in sorted(chain_atoms.keys())
    ]

    chain_breaks: List[Dict[str, Any]] = []
    for ch in sorted(chain_res.keys()):
        nums = sorted(chain_res[ch])
        for a, b in zip(nums, nums[1:]):
            if b - a > 1:
                chain_breaks.append(
                    {"chain": ch, "after_resseq": a, "before_resseq": b, "missing_count": b - a - 1}
                )

    ligand_boxes: List[Dict[str, Any]] = []
    for (resname, chain, resseq), pts in sorted(lig_coords.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(pts) < 5:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        zs = [p[2] for p in pts]
        cx = round(sum(xs) / len(xs), 2)
        cy = round(sum(ys) / len(ys), 2)
        cz = round(sum(zs) / len(zs), 2)
        sx = round(max(min_box, (max(xs) - min(xs)) + padding_angstrom), 2)
        sy = round(max(min_box, (max(ys) - min(ys)) + padding_angstrom), 2)
        sz = round(max(min_box, (max(zs) - min(zs)) + padding_angstrom), 2)
        vina_args = f"--center_x {cx} --center_y {cy} --center_z {cz} --size_x {sx} --size_y {sy} --size_z {sz}"
        ligand_boxes.append(
            {
                "resname": resname,
                "chain": chain,
                "resseq": resseq,
                "atom_count": len(pts),
                "center": {"x": cx, "y": cy, "z": cz},
                "size": {"x": sx, "y": sy, "z": sz},
                "vina_args": vina_args,
            }
        )

    return {
        "chains": chains,
        "chain_breaks": chain_breaks,
        "ligand_boxes": ligand_boxes,
    }


def clean_pdb_text(
    pdb_text: str,
    keep_ions: bool = False,
    chains: Optional[Sequence[str]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Inspect chains/ligands, clean PDB coordinates for docking prep, and compute SHA-256."""
    inspection = inspect_pdb_structure(pdb_text)
    chain_filter = {c.strip().upper() for c in chains if c.strip()} if chains else None

    kept: List[str] = []
    atom_kept = 0
    water_removed = 0
    hetatm_removed = 0
    ions_kept = 0
    altloc_removed = 0
    anisou_removed = 0
    chains_removed_atoms = 0

    for line in str(pdb_text or "").splitlines():
        rec = line[:6].strip()
        if rec == "ANISOU":
            anisou_removed += 1
            continue
        if rec == "ATOM":
            chain_id = (line[21].strip() or "_").upper() if len(line) > 21 else "_"
            if chain_filter is not None and chain_id not in chain_filter:
                chains_removed_atoms += 1
                continue
            altloc = line[16] if len(line) > 16 else " "
            if altloc not in {" ", "A"}:
                altloc_removed += 1
                continue
            kept.append(line)
            atom_kept += 1
        elif rec == "HETATM":
            resname = line[17:20].strip().upper() if len(line) >= 20 else ""
            chain_id = (line[21].strip() or "_").upper() if len(line) > 21 else "_"
            if resname in {"HOH", "WAT", "DOD"}:
                water_removed += 1
                continue
            if keep_ions and resname in CATALYTIC_IONS and (chain_filter is None or chain_id in chain_filter):
                kept.append(line)
                ions_kept += 1
            else:
                hetatm_removed += 1
        elif rec in {"TER", "END"}:
            if rec == "TER" and chain_filter is not None and len(line) > 21:
                chain_id = (line[21].strip() or "_").upper()
                if chain_id not in chain_filter:
                    continue
            kept.append(line)

    if not kept or not any(l.startswith("ATOM") for l in kept):
        raise ValueError("No valid ATOM coordinates remain after filtering.")

    if not kept[-1].startswith("END"):
        kept.append("END")

    cleaned = "\n".join(kept) + "\n"
    stats = {
        "atom_kept": atom_kept,
        "ions_kept": ions_kept,
        "water_removed": water_removed,
        "hetatm_removed": hetatm_removed,
        "altloc_removed": altloc_removed,
        "anisou_removed": anisou_removed,
        "chains_removed_atoms": chains_removed_atoms,
        "keep_ions": keep_ions,
        "selected_chains": sorted(chain_filter) if chain_filter else [],
        "cleaned_sha256": hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
        "inspection": inspection,
    }
    return cleaned, stats
