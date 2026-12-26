"""Deterministic protein target profiling, AlphaFold/RCSB lookup, and PDB docking prep."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from biopygeon import __version__

STANDARD_AA = set("ACDEFGHIKLMNPQRSTVWY")

# EMBOSS / Biopython pKa values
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

# Kyte-Doolittle hydropathy scale
HYDROPATHY = {
    "A": 1.8, "R": -4.5, "N": -3.5, "D": -3.5, "C": 2.5,
    "Q": -3.5, "E": -3.5, "G": -0.4, "H": -3.2, "I": 4.5,
    "L": 3.8, "K": -3.9, "M": 1.9, "F": 2.8, "P": -1.6,
    "S": -0.8, "T": -0.7, "W": -0.9, "Y": -1.3, "V": 4.2,
}

# Residue average molecular weights (free amino acid; subtract H2O per peptide bond)
MW_FREE = {
    "A": 89.09, "R": 174.20, "N": 132.12, "D": 133.10, "C": 121.16,
    "Q": 146.15, "E": 147.13, "G": 75.07, "H": 155.16, "I": 131.18,
    "L": 131.18, "K": 146.19, "M": 149.21, "F": 165.19, "P": 115.13,
    "S": 105.09, "T": 119.12, "W": 204.23, "Y": 181.19, "V": 117.15,
}

CATALYTIC_IONS = {"ZN", "MG", "CA", "MN", "FE", "CU", "CO", "NI"}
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

    # Pace et al. (1995) molar extinction coefficient at 280 nm (M^-1 cm^-1)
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


def clean_pdb_text(pdb_text: str, keep_ions: bool = False) -> Tuple[str, Dict[str, Any]]:
    """Clean PDB coordinate text for docking preparation and compute SHA-256 checksum."""
    kept: List[str] = []
    atom_kept = 0
    water_removed = 0
    hetatm_removed = 0
    ions_kept = 0
    altloc_removed = 0
    anisou_removed = 0

    for line in str(pdb_text or "").splitlines():
        rec = line[:6].strip()
        if rec == "ANISOU":
            anisou_removed += 1
            continue
        if rec == "ATOM":
            altloc = line[16] if len(line) > 16 else " "
            if altloc not in {" ", "A"}:
                altloc_removed += 1
                continue
            kept.append(line)
            atom_kept += 1
        elif rec == "HETATM":
            resname = line[17:20].strip().upper() if len(line) >= 20 else ""
            if resname in {"HOH", "WAT", "DOD"}:
                water_removed += 1
                continue
            if keep_ions and resname in CATALYTIC_IONS:
                kept.append(line)
                ions_kept += 1
            else:
                hetatm_removed += 1
        elif rec in {"TER", "END"}:
            kept.append(line)

    if not kept or not any(l.startswith("ATOM") for l in kept):
        raise ValueError("PDB input contains no valid ATOM coordinates.")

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
        "keep_ions": keep_ions,
        "cleaned_sha256": hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
    }
    return cleaned, stats
