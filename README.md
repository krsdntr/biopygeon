# Biopygeon

**Reproducible Scientific Literature, Bibliometrics & Protein Target Workbench**

[![CI](https://github.com/krsdntr/biopygeon/actions/workflows/ci.yml/badge.svg)](https://github.com/krsdntr/biopygeon/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.1.0-0f766e.svg)](pyproject.toml)
[![Python](https://img.shields.io/badge/python-3.9%2B-0f172a.svg)](https://www.python.org/)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-334155.svg)](LICENSE)

Biopygeon v2.0 is a lean, deterministic **3-stage research workbench** that runs **out-of-the-box with zero required API keys** — available as both a lightweight Python CLI and a standalone **HTML Desktop Dashboard** launched in its own Chrome/Edge app window (no Streamlit, no Electron bloat).

---

## Why Biopygeon v2.0?

Instead of bundling fragile LLM chatbots and OS-specific dependencies into one monolithic package, Biopygeon v2.0 focuses tightly on a **reproducible, auditable research workflow** that researchers actually need every day:

```mermaid
flowchart LR
    A["OpenAlex + PubMed\n+ Europe PMC\n(+ optional Semantic Scholar)"] --> B["Deterministic Deduplication\n(DOI -> Title)\n+ SHA-256 Audit Manifest"]
    B --> C["Exports:\ncorpus.csv | references.bib\naudit_manifest.json"]
    B --> D["Bibliometric Studio\n& Offline SVG HTML Report"]
    E["UniProt / FASTA\n/ Local PDB"] --> F["ProtParam + AlphaFold/RCSB\n+ PDB Docking Cleaner"]
    F --> G["Downstream Wet-Lab:\nChemFlow Buffer Formulator"]
```

---

## Key Capabilities

### 1. Multi-Source Literature Search, PRISMA Screening & SHA-256 Audit
- Queries **OpenAlex**, **PubMed** (with full **`efetch` XML abstracts**), and **Europe PMC** by default with **pagination up to 500 records/source** (**zero API key required**), plus optional **Semantic Scholar**.
- Consistent **Open Access filter** across OpenAlex, PubMed (`"open access"[filter]`), and Europe PMC (`OPEN_ACCESS:y`).
- Deterministic deduplication (normalized DOI first, then normalized title), keeping the highest citation count, non-empty abstract, Open Access flag, and merged provenance (`OpenAlex + PubMed`).
- Live **PRISMA screening strip** (`Identified → Deduplicated → Included / Excluded / Pending`) with per-row status & exclusion reasons stored inside `corpus.csv` and `audit_manifest.json`!
- Persistent **Recent Saved Runs** sidebar to reload past `Biopygeon_Runs` bundles in 1 click.

### 2. Bibliometric Studio & Offline Standalone Report
- Auto-loads from Stage 1, accepts **drag-and-drop CSV uploads** (Scopus, OpenAlex, or Biopygeon formats), or previews instantly via **Load Demo Corpus**.
- Computes KPIs (publications, total & average citations, subset *h*-index, Open Access %, unique journals), yearly trend (with **1-click Download SVG** vector export), top journals, top authors, unigram/bigram keywords, and most-cited publications.
- Generates a **100% offline-readable standalone HTML report** using inline CSS and inline SVG charts.

### 3. Protein Target Profiling & AutoDock Vina Docking Prep
- Accepts **UniProt accessions** (with 1-click presets: `P02769` BSA, `P00698` Lysozyme, `P68082` Myoglobin) or pasted **raw/FASTA sequences** (including an offline FASTA demo).
- Computes deterministic ProtParam descriptors: length, MW (`kDa`/`Da`), EMBOSS `pI`, net charge at pH 7.4, Kyte–Doolittle `GRAVY`, cysteine count, and `ε280` (reduced/oxidized).
- Fetches **AlphaFold DB** & **RCSB PDB** metadata, previews structures in 3D, inspects **chains, missing-residue gaps / chain breaks, and co-crystallized ligand centroid + AutoDock Vina grid box** *before* stripping `HETATM`, supports **chain filtering (`--chains A,B`)**, and exports cleaned PDB with SHA-256 verification.
- Links directly into **[ChemFlow](https://krsdntr.github.io/chemflow/)** for downstream protein purification buffer formulation.

---

## Sample `audit_manifest.json`

```json
{
  "schema": "biopygeon-audit-v2",
  "biopygeon_version": "2.0.0",
  "generated_at_utc": "2026-12-26T10:15:00+00:00",
  "query": "sea cucumber lectin",
  "counts": {
    "raw_total": 60,
    "unique_total": 44,
    "duplicates_removed": 16,
    "matched_by_doi": 14,
    "matched_by_title": 2
  },
  "checksums_sha256": {
    "records_json": "<64-hex sha256>",
    "corpus_csv": "<64-hex sha256>",
    "references_bib": "<64-hex sha256>"
  }
}
```

---

## Quick Start

### Install (Lightweight Core: `typer`, `rich`, `requests`, `pandas`)
```bash
git clone https://github.com/krsdntr/biopygeon.git
cd biopygeon
pip install -e ".[dev]"
```

### Launch the Native Desktop Dashboard
```bash
biopygeon app
```
Starts a stdlib `ThreadingHTTPServer` on `127.0.0.1` and opens the single-page dashboard in a standalone **Google Chrome** or **Microsoft Edge** `--app=` window (no browser tabs or address bar).

### CLI Command Reference

| Command | Purpose |
|---|---|
| `biopygeon app [--port N] [--no-browser]` | Launch the integrated HTML desktop workbench |
| `biopygeon lit search "<query>" --limit 25 --year-from 2018 --oa --out run_dir` | Search OpenAlex + PubMed + Europe PMC and save full audited bundle |
| `biopygeon lit report corpus.csv --out report.html` | Build a standalone offline HTML bibliometric report from any CSV |
| `biopygeon target profile P68082 --out myoglobin.json` | Run ProtParam + AlphaFold DB / RCSB PDB lookup from UniProt or FASTA |
| `biopygeon target clean-pdb input.pdb --out clean.pdb [--keep-ions]` | Clean PDB coordinates for docking and print SHA-256 checksum |
| `biopygeon auth set --email you@uni.edu [--s2-key ...]` | Configure optional polite-pool email or Semantic Scholar key |
| `biopygeon auth status` | Show current local config status |

---

## Building the Windows `.exe` Installer (PyInstaller + Inno Setup)

Ready-to-use packaging files are included under [`packaging/`](packaging/):
- `packaging/launcher.py` — desktop entry point with idle heartbeat auto-exit
- `packaging/biopygeon.spec` — PyInstaller bundle spec (excludes Streamlit/SciPy/Matplotlib)
- `packaging/biopygeon.iss` — Inno Setup per-user Windows installer script
- [`packaging/BUILD_EXE.md`](packaging/BUILD_EXE.md) — step-by-step compile guide

---

## Testing & Repository Layout

```bash
python -m pytest -v    # Runs 14 unit & integration tests (all offline/mocked)
```

```text
biopygeon/
├── .github/workflows/ci.yml    # Automated CI (Python 3.10 & 3.12, pytest, CLI smoke)
├── biopygeon/
│   ├── commands/               # Typer CLI (lit, target, auth)
│   ├── engines/                # Pure deterministic modules (literature, bibliometrics, target)
│   ├── web/index.html          # Self-contained single-page desktop dashboard
│   ├── config.py               # Optional polite-pool email & S2 key
│   ├── server.py               # Stdlib HTTP server + Chrome/Edge --app= launcher
│   └── main.py                 # CLI entrypoint
├── packaging/                  # PyInstaller + Inno Setup Windows .exe kit
├── tests/                      # 12 unit & server integration tests
├── pyproject.toml
└── LICENSE                     # GPL-3.0-or-later
```

---

## Companion Wet-Lab Tool

Need to turn a protein sequence from Biopygeon into an actual purification buffer recipe? Use **[ChemFlow](https://krsdntr.github.io/chemflow/)** — a deterministic, mobile-ready buffer formulation web app.

---

## License & Author

Released under the [GPL-3.0-or-later License](LICENSE).

Built by **Krisdiantoro** — M.Sc. Candidate in Biochemistry (IPB University) & Research Assistant (BRIN).
