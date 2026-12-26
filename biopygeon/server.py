"""Lightweight stdlib local server and native Chrome/Edge app-window launcher for Biopygeon."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import pandas as pd

from biopygeon import __version__
from biopygeon.config import get_runs_dir, load_config, save_config
from biopygeon.engines.bibliometrics import (
    compute_bibliometrics,
    normalize_dataframe,
    render_standalone_report,
)
from biopygeon.engines.literature import (
    build_audit_manifest,
    compute_prisma_counts,
    records_to_bibtex,
    records_to_csv,
    save_run_bundle,
    search_literature,
)
from biopygeon.engines.target import (
    analyze_sequence,
    clean_pdb_text,
    download_allowed_pdb,
    fetch_alphafold_entry,
    fetch_uniprot_target,
    search_rcsb_pdb,
)


def _get_web_index_path() -> Path:
    """Resolve biopygeon/web/index.html both in normal Python and PyInstaller bundles."""
    if hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "biopygeon" / "web" / "index.html"  # type: ignore[attr-defined]
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "web" / "index.html"


class WorkspaceState:
    """Thread-safe active research run state shared across dashboard tabs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.query: str = ""
        self.records: List[Dict[str, Any]] = []
        self.csv_text: str = ""
        self.bib_text: str = ""
        self.manifest: Optional[Dict[str, Any]] = None
        self.biblio: Optional[Dict[str, Any]] = None
        self.html_report: str = ""
        self.params: Dict[str, Any] = {}
        self.stats: Dict[str, Any] = {}
        self.target: Optional[Dict[str, Any]] = None
        self.last_heartbeat: float = time.monotonic()

    def touch(self) -> None:
        with self._lock:
            self.last_heartbeat = time.monotonic()

    def set_literature_run(
        self,
        query: str,
        params: Dict[str, Any],
        records: List[Dict[str, Any]],
        stats: Dict[str, Any],
    ) -> Dict[str, Any]:
        csv_text = records_to_csv(records)
        bib_text = records_to_bibtex(records)
        manifest = build_audit_manifest(query, params, records, csv_text, bib_text, stats)
        biblio = compute_bibliometrics(records)
        html_report = render_standalone_report(query, biblio, manifest)
        with self._lock:
            self.query = query
            self.params = params
            self.stats = stats
            self.records = records
            self.csv_text = csv_text
            self.bib_text = bib_text
            self.manifest = manifest
            self.biblio = biblio
            self.html_report = html_report
        return {
            "query": query,
            "records": records,
            "stats": stats,
            "manifest": manifest,
            "prisma": manifest.get("prisma"),
            "bibliometrics": biblio,
        }

    def update_screening(self, index: int, status: str, reason: str = "") -> Dict[str, Any]:
        with self._lock:
            if index < 0 or index >= len(self.records):
                raise ValueError(f"Invalid record index: {index}")
            norm_status = status.strip().capitalize()
            if norm_status not in {"Pending", "Included", "Excluded"}:
                raise ValueError(f"Invalid screening status: {status}")
            self.records[index]["screening_status"] = norm_status
            self.records[index]["exclusion_reason"] = reason.strip() if norm_status == "Excluded" else ""
            records_copy = list(self.records)
            query = self.query
            params = dict(self.params)
            stats = dict(self.stats)
        csv_text = records_to_csv(records_copy)
        bib_text = records_to_bibtex(records_copy)
        manifest = build_audit_manifest(query, params, records_copy, csv_text, bib_text, stats)
        html_report = render_standalone_report(query, self.biblio or compute_bibliometrics(records_copy), manifest)
        with self._lock:
            self.csv_text = csv_text
            self.bib_text = bib_text
            self.manifest = manifest
            self.html_report = html_report
        return {
            "record": records_copy[index],
            "prisma": manifest["prisma"],
            "manifest": manifest,
            "workspace": self.summary(),
        }

    def set_target(self, target_payload: Dict[str, Any]) -> None:
        with self._lock:
            self.target = target_payload

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            sha = ((self.manifest or {}).get("checksums_sha256") or {}).get("corpus_csv", "")
            return {
                "query": self.query,
                "record_count": len(self.records),
                "sha256_prefix": sha[:12] if sha else "",
                "has_report": bool(self.html_report),
                "target_label": (self.target or {}).get("label", ""),
            }


def create_server(port: int = 0, host: str = "127.0.0.1") -> tuple[ThreadingHTTPServer, WorkspaceState, threading.Event]:
    """Create and configure the local Biopygeon ThreadingHTTPServer."""
    state = WorkspaceState()
    stop_event = threading.Event()
    index_path = _get_web_index_path()

    class BiopygeonHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep terminal clean

        def _send_bytes(self, status: int, data: bytes, content_type: str, filename: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8")

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            if length > 25 * 1024 * 1024:
                raise ValueError("Request body too large (max 25 MB).")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path in {"/", "/index.html"}:
                if not index_path.exists():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Dashboard UI file missing."})
                    return
                self._send_bytes(HTTPStatus.OK, index_path.read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/health":
                state.touch()
                self._send_json(
                    HTTPStatus.OK,
                    {"status": "ok", "version": __version__, "workspace": state.summary()},
                )
                return

            if path == "/api/config":
                cfg = load_config()
                self._send_json(
                    HTTPStatus.OK,
                    {"email": cfg.get("email", ""), "has_s2_key": bool(cfg.get("s2_key", ""))},
                )
                return

            if path == "/api/runs":
                runs_dir = get_runs_dir()
                entries: List[Dict[str, Any]] = []
                if runs_dir.exists():
                    for child in sorted(runs_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                        if not child.is_dir():
                            continue
                        mf = child / "audit_manifest.json"
                        cf = child / "corpus.csv"
                        if mf.exists() and cf.exists():
                            try:
                                meta = json.loads(mf.read_text(encoding="utf-8"))
                                entries.append(
                                    {
                                        "folder_name": child.name,
                                        "query": meta.get("query", child.name),
                                        "generated_at_utc": meta.get("generated_at_utc", ""),
                                        "unique_total": (meta.get("counts") or {}).get("unique_total", 0),
                                        "sha256_prefix": ((meta.get("checksums_sha256") or {}).get("corpus_csv", ""))[:12],
                                    }
                                )
                            except Exception:
                                continue
                        if len(entries) >= 15:
                            break
                self._send_json(HTTPStatus.OK, {"runs": entries, "runs_dir": str(runs_dir)})
                return

            if path == "/api/export/csv":
                if not state.csv_text:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No active literature corpus."})
                    return
                self._send_bytes(HTTPStatus.OK, state.csv_text.encode("utf-8"), "text/csv; charset=utf-8", "corpus.csv")
                return

            if path == "/api/export/bibtex":
                if not state.bib_text:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No active literature corpus."})
                    return
                self._send_bytes(
                    HTTPStatus.OK, state.bib_text.encode("utf-8"), "application/x-bibtex; charset=utf-8", "references.bib"
                )
                return

            if path == "/api/export/manifest":
                if not state.manifest:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No active audit manifest."})
                    return
                raw = json.dumps(state.manifest, indent=2, ensure_ascii=False).encode("utf-8")
                self._send_bytes(HTTPStatus.OK, raw, "application/json; charset=utf-8", "audit_manifest.json")
                return

            if path == "/api/export/report":
                if not state.html_report:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No active bibliometric report."})
                    return
                self._send_bytes(
                    HTTPStatus.OK,
                    state.html_report.encode("utf-8"),
                    "text/html; charset=utf-8",
                    "bibliometric_report.html",
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return

            if path == "/api/heartbeat":
                state.touch()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/shutdown":
                self._send_json(HTTPStatus.OK, {"shutting_down": True})
                stop_event.set()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if path == "/api/config":
                email = body.get("email")
                s2_key = body.get("s2_key")
                cfg = save_config(
                    email=str(email) if email is not None else None,
                    s2_key=str(s2_key) if s2_key is not None and str(s2_key) != "" else None,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"saved": True, "email": cfg.get("email", ""), "has_s2_key": bool(cfg.get("s2_key", ""))},
                )
                return

            if path == "/api/lit/search":
                try:
                    query = str(body.get("query") or "").strip()
                    sources = body.get("sources") or ["openalex", "pubmed", "europepmc"]
                    limit = max(1, min(500, int(body.get("limit") or 25)))
                    year_from = int(body["year_from"]) if body.get("year_from") not in (None, "") else None
                    year_to = int(body["year_to"]) if body.get("year_to") not in (None, "") else None
                    oa_only = bool(body.get("oa_only", False))
                    result = search_literature(
                        query=query,
                        sources=sources,
                        max_results=limit,
                        year_from=year_from,
                        year_to=year_to,
                        oa_only=oa_only,
                    )
                    params = {
                        "sources": list(sources),
                        "limit": limit,
                        "year_from": year_from,
                        "year_to": year_to,
                        "oa_only": oa_only,
                    }
                    payload = state.set_literature_run(query, params, result["records"], result["stats"])
                    payload["workspace"] = state.summary()
                    self._send_json(HTTPStatus.OK, payload)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/lit/upload":
                try:
                    csv_content = str(body.get("csv_text") or "")
                    label = str(body.get("label") or "Uploaded CSV Corpus").strip()
                    if not csv_content.strip():
                        raise ValueError("CSV content is empty.")
                    df_raw = pd.read_csv(io.StringIO(csv_content))
                    df_norm = normalize_dataframe(df_raw)
                    records = df_norm.to_dict(orient="records")
                    stats = {
                        "raw_total": len(records),
                        "unique_total": len(records),
                        "duplicates_removed": 0,
                        "matched_by_doi": 0,
                        "matched_by_title": 0,
                        "source_counts": {"csv_import": len(records)},
                        "errors": {},
                    }
                    payload = state.set_literature_run(label, {"mode": "csv_upload"}, records, stats)
                    payload["workspace"] = state.summary()
                    self._send_json(HTTPStatus.OK, payload)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/lit/screen":
                try:
                    idx = int(body["index"])
                    status = str(body.get("status") or "Pending")
                    reason = str(body.get("reason") or "")
                    res = state.update_screening(idx, status, reason)
                    self._send_json(HTTPStatus.OK, res)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/runs/load":
                try:
                    folder_name = str(body.get("folder_name") or "").strip()
                    if not folder_name or "/" in folder_name or "\\" in folder_name or ".." in folder_name:
                        raise ValueError("Invalid folder name.")
                    run_path = (get_runs_dir() / folder_name).resolve()
                    if run_path.parent != get_runs_dir().resolve() or not run_path.is_dir():
                        raise ValueError("Saved run folder not found.")
                    cf = run_path / "corpus.csv"
                    mf = run_path / "audit_manifest.json"
                    if not cf.exists():
                        raise ValueError("corpus.csv missing in saved run.")
                    meta = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else {}
                    df_raw = pd.read_csv(cf)
                    df_norm = normalize_dataframe(df_raw)
                    records = df_norm.to_dict(orient="records")
                    # Preserve screening_status / exclusion_reason if present in saved CSV
                    cols_l = {c.lower().strip(): c for c in df_raw.columns}
                    for i, rec in enumerate(records):
                        if "screening_status" in cols_l:
                            val = str(df_raw.iloc[i][cols_l["screening_status"]] or "Pending").strip()
                            rec["screening_status"] = val if val in {"Pending", "Included", "Excluded"} else "Pending"
                        else:
                            rec["screening_status"] = "Pending"
                        if "exclusion_reason" in cols_l:
                            rval = df_raw.iloc[i][cols_l["exclusion_reason"]]
                            rec["exclusion_reason"] = "" if pd.isna(rval) else str(rval).strip()
                        else:
                            rec["exclusion_reason"] = ""
                    stats = meta.get("counts") or {
                        "raw_total": len(records),
                        "unique_total": len(records),
                        "duplicates_removed": 0,
                        "source_counts": {"saved_run": len(records)},
                    }
                    stats = {**stats, "errors": meta.get("errors", {})}
                    payload = state.set_literature_run(
                        str(meta.get("query") or folder_name),
                        meta.get("parameters") or {"mode": "loaded_run"},
                        records,
                        stats,
                    )
                    payload["workspace"] = state.summary()
                    self._send_json(HTTPStatus.OK, payload)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/run/save":
                try:
                    if not state.manifest:
                        raise ValueError("No active literature run to save.")
                    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", state.query or "run").strip("_")[:40] or "run"
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    out_dir = get_runs_dir() / f"{slug}_{stamp}"
                    paths = save_run_bundle(out_dir, state.csv_text, state.bib_text, state.manifest, state.html_report)
                    self._send_json(HTTPStatus.OK, {"saved": True, "paths": paths})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/target/analyze":
                try:
                    uniprot_id = str(body.get("uniprot_id") or "").strip().upper()
                    fasta_raw = str(body.get("fasta") or "").strip()
                    metadata: Optional[Dict[str, Any]] = None
                    alphafold: Optional[Dict[str, Any]] = None
                    pdb_hits: List[Dict[str, Any]] = []
                    warnings: List[str] = []

                    if uniprot_id and not fasta_raw:
                        metadata = fetch_uniprot_target(uniprot_id)
                        fasta_raw = metadata["fasta"]

                    if not fasta_raw:
                        raise ValueError("Provide a UniProt accession ID or a FASTA sequence.")

                    prot = analyze_sequence(fasta_raw)
                    lookup_id = uniprot_id or ""
                    if not lookup_id and prot.get("header"):
                        m = re.search(r"\|([A-Z0-9_-]{6,12})\|", str(prot["header"]))
                        if m:
                            lookup_id = m.group(1)

                    if lookup_id and body.get("fetch_structures", True):
                        try:
                            alphafold = fetch_alphafold_entry(lookup_id)
                        except Exception as exc:
                            warnings.append(f"AlphaFold DB lookup failed: {exc}")
                        try:
                            pdb_hits = search_rcsb_pdb(lookup_id, limit=6)
                        except Exception as exc:
                            warnings.append(f"RCSB PDB search failed: {exc}")

                    label = (
                        f"{metadata['protein_name']} ({metadata['accession']})"
                        if metadata
                        else (prot.get("header") or "Custom Sequence")[:64]
                    )
                    payload = {
                        "label": label,
                        "metadata": metadata,
                        "protparam": prot,
                        "alphafold": alphafold,
                        "pdb_hits": pdb_hits,
                        "warnings": warnings,
                    }
                    state.set_target(payload)
                    payload["workspace"] = state.summary()
                    self._send_json(HTTPStatus.OK, payload)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/target/clean-pdb":
                try:
                    pdb_text = str(body.get("pdb_text") or "")
                    pdb_url = str(body.get("pdb_url") or "").strip()
                    keep_ions = bool(body.get("keep_ions", False))
                    raw_chains = body.get("chains")
                    chains = (
                        [str(c).strip() for c in raw_chains if str(c).strip()]
                        if isinstance(raw_chains, list)
                        else None
                    )
                    if not pdb_text and pdb_url:
                        pdb_text = download_allowed_pdb(pdb_url)
                    if not pdb_text.strip():
                        raise ValueError("Provide PDB file text or a valid AlphaFold/RCSB PDB URL.")
                    cleaned, stats = clean_pdb_text(pdb_text, keep_ions=keep_ions, chains=chains)
                    self._send_json(HTTPStatus.OK, {"cleaned_pdb": cleaned, "stats": stats, "inspection": stats.get("inspection")})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    server = ThreadingHTTPServer((host, port), BiopygeonHandler)
    server.daemon_threads = True
    return server, state, stop_event


def find_app_browser() -> Optional[str]:
    """Locate Google Chrome or Microsoft Edge for native --app= window launch."""
    candidates = [
        # Windows Chrome
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        # Windows Edge (built into Windows 10/11)
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        # macOS
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path

    for bin_name in ["google-chrome", "chromium", "chromium-browser", "microsoft-edge"]:
        found = shutil.which(bin_name)
        if found:
            return found
    return None


def open_native_window(url: str) -> str:
    """Open URL in standalone Chrome/Edge app window, falling back to default browser."""
    browser = find_app_browser()
    if browser:
        try:
            subprocess.Popen(
                [browser, f"--app={url}", "--window-size=1320,860", "--disable-extensions"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return Path(browser).name
        except Exception:
            pass
    webbrowser.open(url)
    return "default-browser"


def launch_desktop_app(
    port: int = 0,
    open_browser: bool = True,
    auto_exit: bool = False,
    idle_timeout_s: int = 180,
) -> None:
    """Start the local server and optionally launch the native app window."""
    server, state, stop_event = create_server(port=port, host="127.0.0.1")
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"

    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()

    launcher_name = "headless"
    if open_browser:
        launcher_name = open_native_window(url)

    print(f"Biopygeon v{__version__} running at {url} (launcher: {launcher_name})")
    print("Press Ctrl+C in this window (or click Quit App in the sidebar) to exit.")

    try:
        while not stop_event.is_set():
            time.sleep(1.0)
            if auto_exit and (time.monotonic() - state.last_heartbeat) > idle_timeout_s:
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
