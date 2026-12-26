# Biopygeon v2.0

**Reproducible Literature, Bibliometrics & Protein Target Workbench**

Biopygeon v2.0 replaces sprawling chatbot/Streamlit prototypes with a lean, deterministic **3-stage research workbench** that runs **100% out-of-the-box with zero required API keys** — accessible via both a lightweight Python CLI and a standalone **HTML Desktop Dashboard** launched in its own Chrome/Edge app window.

Companion wet-lab tool: **[ChemFlow](https://krsdntr.github.io/chemflow/)** (deterministic protein buffer formulation).

---

## Core Pipeline

1. **Literature & SHA-256 Audit**
   - Queries **OpenAlex** and **PubMed** (plus optional **Semantic Scholar**).
   - Deterministically deduplicates by normalized DOI first, then normalized title.
   - Exports `corpus.csv`, Zotero/Mendeley-ready `references.bib`, and `audit_manifest.json` with **SHA-256 checksums**.
2. **Bibliometric Studio**
   - Works directly from Stage 1, any uploaded **Scopus / OpenAlex / Biopygeon CSV**, or the built-in offline demo corpus.
   - Computes KPIs (publications, citations, subset *h*-index, Open Access %, unique journals), publication trend, top journals, top authors, unigram/bigram keywords, and exports a **self-contained offline HTML report**.
3. **Protein Target & 3D Docking Prep**
   - Looks up **UniProt** accessions or parses pasted **FASTA** sequences.
   - Computes deterministic ProtParam descriptors (length, MW, EMBOSS `pI`, net charge at pH 7.4, Kyte–Doolittle `GRAVY`, Cys count, `ε280`).
   - Fetches **AlphaFold DB** & **RCSB PDB** structures, previews in 3D, and cleans PDB coordinates (`HOH`, non-target `HETATM`, `ANISOU`, `altLoc` duplicates) with SHA-256 verification.

---

## Installation

```bash
pip install -e ".[dev]"
```

Core dependencies are intentionally minimal and cross-platform: `typer`, `rich`, `requests`, and `pandas`.

---

## Quick Start

### Launch the Desktop Dashboard (Chrome/Edge Native App Window)
```bash
biopygeon app
```
*(Uses Python stdlib `ThreadingHTTPServer` — no Streamlit, Electron, or heavy runtime required. Automatically opens in Chrome or Microsoft Edge `--app=` mode.)*

### CLI Commands
```bash
# Search OpenAlex + PubMed, deduplicate, and save an audited run bundle
biopygeon lit search "sea cucumber lectin" --limit 25 --year-from 2018 --out run_lectin

# Generate a standalone offline HTML bibliometric report from any CSV
biopygeon lit report corpus.csv --out bibliometric_report.html

# Profile a protein target via UniProt accession or local FASTA file
biopygeon target profile P68082 --out myoglobin.json

# Clean a PDB structure for docking preparation (optional --keep-ions)
biopygeon target clean-pdb input.pdb --out input_clean.pdb

# Optional: configure academic polite-pool email or Semantic Scholar key
biopygeon auth set --email you@university.edu
biopygeon auth status
```

---

## Windows `.exe` Installer (PyInstaller + Inno Setup)

Ready-to-use packaging files live in [`packaging/`](packaging/):
- `packaging/launcher.py` — desktop entry point with idle auto-exit
- `packaging/biopygeon.spec` — PyInstaller bundle spec
- `packaging/biopygeon.iss` — Inno Setup installer script
- `packaging/BUILD_EXE.md` — build instructions

---

## Testing & CI

```bash
python -m pytest -v
```

---

## License

GPL-3.0-or-later — see [LICENSE](LICENSE).
