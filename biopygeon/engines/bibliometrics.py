"""Deterministic bibliometric analytics and offline standalone HTML report generator."""

from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Sequence, Union

import pandas as pd

from biopygeon import __version__

STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "been",
    "have", "has", "had", "not", "but", "can", "will", "into", "their", "our", "its",
    "between", "using", "used", "based", "study", "results", "analysis", "method",
    "methods", "data", "approach", "new", "model", "models", "review", "also", "such",
    "these", "those", "more", "most", "both", "than", "then", "when", "where", "which",
    "while", "about", "after", "before", "during", "through", "over", "under", "high",
    "low", "two", "one", "three", "may", "potential", "role", "roles", "effect", "effects",
    "different", "activity", "properties", "characterization", "evaluation", "showed",
    "found", "including", "among", "within", "well", "non", "per", "via", "however",
    "respectively", "significant", "significantly", "further", "across", "there", "all",
    "other", "some", "any", "only", "very", "tldr",
}


def normalize_dataframe(data: Union[pd.DataFrame, Sequence[Dict[str, Any]]]) -> pd.DataFrame:
    """Normalize Biopygeon, Scopus, or OpenAlex CSV/records into canonical columns."""
    df = data.copy() if isinstance(data, pd.DataFrame) else pd.DataFrame(list(data))
    if df.empty:
        return pd.DataFrame(
            columns=["title", "authors", "journal", "year", "citations", "is_oa", "doi", "doi_url", "source", "abstract"]
        )

    col_map = {c.lower().strip(): c for c in df.columns}

    def pick(*candidates: str, default: Any = "") -> pd.Series:
        for cand in candidates:
            actual = col_map.get(cand.lower())
            if actual is not None:
                return df[actual]
        return pd.Series([default] * len(df), index=df.index)

    out = pd.DataFrame(index=df.index)
    out["title"] = pick("title", "document title", default="").fillna("").astype(str).str.strip()
    out["authors"] = pick("authors", "author", "author full names", default="Unknown").fillna("Unknown").astype(str).str.strip()
    out["journal"] = pick("journal", "source title", "venue", "publisher", default="Unknown").fillna("Unknown").astype(str).str.strip()

    raw_year = pick("year", "publication_year", "date", "published", default="0").astype(str)
    out["year"] = pd.to_numeric(raw_year.str.extract(r"(\d{4})")[0], errors="coerce").fillna(0).astype(int)

    raw_cits = pick("citations", "cited by", "cited_by_count", default=0)
    out["citations"] = pd.to_numeric(raw_cits, errors="coerce").fillna(0).astype(int)

    raw_oa = pick("is_oa", "open access", default="No").fillna("No").astype(str).str.strip().str.lower()
    out["is_oa"] = raw_oa.apply(lambda v: "Yes" if v in {"yes", "ya", "true", "1", "all open access"} or "open access" in v else "No")

    raw_doi = pick("doi", default="").fillna("").astype(str).str.strip()
    out["doi"] = raw_doi.str.replace(r"^https?://(dx\.)?doi\.org/", "", regex=True).str.lower()
    out["doi_url"] = pick("doi_url", "link", default="").fillna("").astype(str).str.strip()
    missing_url = (out["doi_url"] == "") & (out["doi"] != "")
    out.loc[missing_url, "doi_url"] = "https://doi.org/" + out.loc[missing_url, "doi"]

    out["source"] = pick("source", "database", default="CSV Import").fillna("CSV Import").astype(str).str.strip()
    out["abstract"] = pick("abstract", default="").fillna("").astype(str).str.strip()
    return out


def compute_bibliometrics(data: Union[pd.DataFrame, Sequence[Dict[str, Any]]]) -> Dict[str, Any]:
    """Compute summary KPIs, yearly trend, top journals/authors/keywords, OA ratio, and top cited papers."""
    df = normalize_dataframe(data)
    total = len(df)
    if total == 0:
        return {
            "summary": {
                "total_papers": 0,
                "total_citations": 0,
                "avg_citations": 0.0,
                "h_index_subset": 0,
                "oa_count": 0,
                "oa_percent": 0.0,
                "unique_journals": 0,
                "year_span": "—",
            },
            "yearly_trend": [],
            "top_journals": [],
            "top_authors": [],
            "top_keywords": [],
            "source_breakdown": [],
            "top_cited": [],
        }

    cits_sorted = sorted(df["citations"].tolist(), reverse=True)
    h_idx = 0
    for i, c in enumerate(cits_sorted, start=1):
        if c >= i:
            h_idx = i
        else:
            break

    oa_count = int((df["is_oa"] == "Yes").sum())
    valid_years = df.loc[df["year"] > 1800, "year"]
    year_span = f"{int(valid_years.min())}–{int(valid_years.max())}" if not valid_years.empty else "—"

    # Yearly trend
    yearly_trend: List[Dict[str, Any]] = []
    if not valid_years.empty:
        grouped = (
            df.loc[df["year"] > 1800]
            .groupby("year")
            .agg(papers=("title", "count"), citations=("citations", "sum"))
        )
        y_min, y_max = int(grouped.index.min()), int(grouped.index.max())
        # Cap huge gaps gracefully if CSV has outliers
        if y_max - y_min <= 40:
            grouped = grouped.reindex(range(y_min, y_max + 1), fill_value=0)
        for yr, row in grouped.iterrows():
            yearly_trend.append(
                {"year": int(yr), "papers": int(row["papers"]), "citations": int(row["citations"])}
            )

    # Top journals
    j_counts: Dict[str, int] = defaultdict(int)
    j_cits: Dict[str, int] = defaultdict(int)
    for _, row in df.iterrows():
        j = row["journal"]
        if j and j.lower() not in {"unknown", "nan", "none"}:
            j_counts[j] += 1
            j_cits[j] += int(row["citations"])
    top_journals = [
        {"name": name, "papers": cnt, "citations": j_cits[name]}
        for name, cnt in sorted(j_counts.items(), key=lambda x: (-x[1], -j_cits[x[0]]))[:10]
    ]

    # Top authors
    a_counts: Dict[str, int] = defaultdict(int)
    for raw_authors in df["authors"]:
        if not raw_authors or raw_authors.lower() in {"unknown", "nan", "none"}:
            continue
        sep = ";" if ";" in raw_authors else ","
        for part in raw_authors.split(sep):
            name = part.strip()
            if len(name) > 2:
                a_counts[name] += 1
    top_authors = [
        {"name": name, "papers": cnt}
        for name, cnt in sorted(a_counts.items(), key=lambda x: (-x[1], x[0].lower()))[:10]
    ]

    # Top keywords (unigrams + meaningful bigrams)
    kw_counter: Counter[str] = Counter()
    for _, row in df.iterrows():
        text = f"{row['title']} {row['abstract']}".lower()
        text = re.sub(r"[^a-z0-9\s-]", " ", text)
        tokens = [t for t in text.split() if len(t) > 2 and t not in STOP_WORDS and not t.isdigit()]
        seen_uni = set(tokens)
        kw_counter.update(seen_uni)
        bigrams = {f"{tokens[i]} {tokens[i+1]}" for i in range(len(tokens) - 1)}
        kw_counter.update(bigrams)
    top_keywords = [{"term": term, "count": cnt} for term, cnt in kw_counter.most_common(18)]

    # Source breakdown
    src_counts = Counter(str(s) for s in df["source"])
    source_breakdown = [{"source": s, "count": c} for s, c in src_counts.most_common()]

    # Top cited papers
    top_df = df.sort_values(by=["citations", "year"], ascending=[False, False]).head(12)
    top_cited = [
        {
            "title": row["title"],
            "authors": row["authors"],
            "journal": row["journal"],
            "year": int(row["year"]),
            "citations": int(row["citations"]),
            "is_oa": row["is_oa"],
            "doi": row["doi"],
            "doi_url": row["doi_url"],
        }
        for _, row in top_df.iterrows()
    ]

    return {
        "summary": {
            "total_papers": int(total),
            "total_citations": int(df["citations"].sum()),
            "avg_citations": round(float(df["citations"].mean()), 1),
            "h_index_subset": int(h_idx),
            "oa_count": oa_count,
            "oa_percent": round((oa_count / total) * 100.0, 1),
            "unique_journals": len(j_counts),
            "year_span": year_span,
        },
        "yearly_trend": yearly_trend,
        "top_journals": top_journals,
        "top_authors": top_authors,
        "top_keywords": top_keywords,
        "source_breakdown": source_breakdown,
        "top_cited": top_cited,
    }


def _svg_yearly_bars(yearly: Sequence[Dict[str, Any]]) -> str:
    if not yearly:
        return '<p class="muted">No publication year data available.</p>'
    max_p = max(1, max(item["papers"] for item in yearly))
    w, h = 640, 210
    pad_l, pad_r, pad_t, pad_b = 36, 16, 18, 30
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    n = len(yearly)
    step = plot_w / max(1, n)
    bar_w = max(8, min(38, step * 0.65))
    bars = []
    for i, item in enumerate(yearly):
        bh = (item["papers"] / max_p) * plot_h
        x = pad_l + i * step + (step - bar_w) / 2
        y = pad_t + plot_h - bh
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="3" fill="#0f766e"/>'
            f'<text x="{x + bar_w/2:.1f}" y="{max(12, y - 4):.1f}" text-anchor="middle" font-size="10" fill="#334155">{item["papers"]}</text>'
        )
        if n <= 16 or i % max(1, n // 10) == 0 or i == n - 1:
            bars.append(
                f'<text x="{x + bar_w/2:.1f}" y="{h - 10}" text-anchor="middle" font-size="10" fill="#64748b">{item["year"]}</text>'
            )
    return (
        f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;display:block">'
        f'<line x1="{pad_l}" y1="{pad_t+plot_h}" x2="{w-pad_r}" y2="{pad_t+plot_h}" stroke="#cbd5e1" stroke-width="1"/>'
        + "".join(bars)
        + "</svg>"
    )


def _html_horiz_bars(items: Sequence[Dict[str, Any]], label_key: str, value_key: str) -> str:
    if not items:
        return '<p class="muted">No data available.</p>'
    max_v = max(1, max(int(i[value_key]) for i in items))
    rows = []
    for item in items:
        lbl = html.escape(str(item[label_key]))
        val = int(item[value_key])
        pct = (val / max_v) * 100
        rows.append(
            f'<div class="hbar-row">'
            f'<div class="hbar-head"><span class="hbar-lbl">{lbl}</span><span class="hbar-val">{val}</span></div>'
            f'<div class="hbar-track"><div class="hbar-fill" style="width:{pct:.1f}%"></div></div>'
            f'</div>'
        )
    return "".join(rows)


def render_standalone_report(
    query: str,
    biblio: Dict[str, Any],
    manifest: Dict[str, Any] | None = None,
) -> str:
    """Generate a self-contained offline HTML bibliometric & reproducibility report."""
    s = biblio["summary"]
    q_esc = html.escape(query or "Uploaded Corpus")
    gen_at = html.escape((manifest or {}).get("generated_at_utc", "—"))
    csv_hash = html.escape(((manifest or {}).get("checksums_sha256") or {}).get("corpus_csv", "—"))
    bib_hash = html.escape(((manifest or {}).get("checksums_sha256") or {}).get("references_bib", "—"))

    kw_chips = "".join(
        f'<span class="chip">{html.escape(k["term"])} <b>{k["count"]}</b></span>'
        for k in biblio["top_keywords"]
    ) or '<p class="muted">No keywords extracted.</p>'

    rows_html = []
    for idx, p in enumerate(biblio["top_cited"], start=1):
        title_esc = html.escape(p["title"])
        title_cell = (
            f'<a href="{html.escape(p["doi_url"])}" target="_blank" rel="noreferrer">{title_esc}</a>'
            if p.get("doi_url")
            else title_esc
        )
        rows_html.append(
            f"<tr>"
            f"<td>{idx}</td>"
            f"<td>{title_cell}<div class='sub'>{html.escape(p['authors'][:90])}</div></td>"
            f"<td>{html.escape(p['journal'][:45])}</td>"
            f"<td class='mono'>{p['year'] or '—'}</td>"
            f"<td class='mono'><b>{p['citations']}</b></td>"
            f"<td>{html.escape(p['is_oa'])}</td>"
            f"</tr>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Biopygeon Bibliometric Report — {q_esc}</title>
<style>
  body{{margin:0;background:#f8fafc;color:#0f172a;font-family:Inter,Segoe UI,system-ui,sans-serif;line-height:1.45}}
  .wrap{{max-width:1040px;margin:0 auto;padding:28px 20px}}
  header{{border-bottom:2px solid #0f766e;padding-bottom:14px;margin-bottom:22px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px;align-items:flex-end}}
  h1{{margin:0;font-size:24px;color:#0f172a}}
  .eyebrow{{font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#0f766e}}
  .meta{{font-size:12px;color:#475569;font-family:ui-monospace,Consolas,monospace}}
  .kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin-bottom:20px}}
  .kpi{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:14px}}
  .kpi .lbl{{font-size:11px;text-transform:uppercase;color:#64748b;font-weight:600}}
  .kpi .val{{font-size:24px;font-weight:700;color:#0f172a;font-family:ui-monospace,Consolas,monospace;margin-top:4px}}
  .grid2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px;margin-bottom:20px}}
  .card{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px;margin-bottom:16px}}
  .card h2{{margin:0 0 12px;font-size:14px;text-transform:uppercase;letter-spacing:.04em;color:#334155}}
  .hbar-row{{margin-bottom:9px}}
  .hbar-head{{display:flex;justify-content:space-between;font-size:12px;gap:8px;margin-bottom:3px}}
  .hbar-lbl{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#1e293b}}
  .hbar-val{{font-family:ui-monospace,Consolas,monospace;font-weight:700;color:#0f766e}}
  .hbar-track{{height:7px;background:#f1f5f9;border-radius:99px;overflow:hidden}}
  .hbar-fill{{height:100%;background:#0f766e;border-radius:99px}}
  .chips{{display:flex;flex-wrap:wrap;gap:6px}}
  .chip{{background:#f0fdfa;border:1px solid #99f6e4;color:#115e59;font-size:12px;padding:4px 9px;border-radius:99px}}
  .audit{{background:#0f172a;color:#e2e8f0;border-radius:10px;padding:14px 16px;font-family:ui-monospace,Consolas,monospace;font-size:11px;overflow-x:auto;margin-bottom:20px}}
  .audit div{{margin:3px 0}} .audit b{{color:#5eead4}}
  table{{width:100%;border-collapse:collapse;font-size:12px}}
  th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid #e2e8f0;vertical-align:top}}
  th{{background:#f8fafc;color:#475569;font-size:11px;text-transform:uppercase}}
  td a{{color:#0f766e;text-decoration:none;font-weight:600}} td a:hover{{text-decoration:underline}}
  .sub{{font-size:11px;color:#64748b;margin-top:2px}}
  .mono{{font-family:ui-monospace,Consolas,monospace}}
  .muted{{color:#64748b;font-size:12px}}
  footer{{text-align:center;font-size:11px;color:#64748b;margin-top:20px}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <div class="eyebrow">Biopygeon v{__version__} • Standalone Bibliometric Report</div>
      <h1>{q_esc}</h1>
    </div>
    <div class="meta">Generated: {gen_at}<br>Year span: {html.escape(s['year_span'])}</div>
  </header>

  <div class="kpis">
    <div class="kpi"><div class="lbl">Publications</div><div class="val">{s['total_papers']}</div></div>
    <div class="kpi"><div class="lbl">Total Citations</div><div class="val">{s['total_citations']}</div></div>
    <div class="kpi"><div class="lbl">Avg Citations</div><div class="val">{s['avg_citations']}</div></div>
    <div class="kpi"><div class="lbl">Subset h-index</div><div class="val">{s['h_index_subset']}</div></div>
    <div class="kpi"><div class="lbl">Open Access</div><div class="val">{s['oa_percent']}%</div></div>
    <div class="kpi"><div class="lbl">Unique Journals</div><div class="val">{s['unique_journals']}</div></div>
  </div>

  <div class="card">
    <h2>Publication Trend by Year</h2>
    {_svg_yearly_bars(biblio['yearly_trend'])}
  </div>

  <div class="grid2">
    <div class="card">
      <h2>Top Journals</h2>
      {_html_horiz_bars(biblio['top_journals'], 'name', 'papers')}
    </div>
    <div class="card">
      <h2>Top Authors</h2>
      {_html_horiz_bars(biblio['top_authors'], 'name', 'papers')}
    </div>
  </div>

  <div class="card">
    <h2>Top Terms &amp; Bigrams</h2>
    <div class="chips">{kw_chips}</div>
  </div>

  <div class="audit">
    <div><b>SHA-256 Reproducibility Audit</b></div>
    <div>corpus.csv     : {csv_hash}</div>
    <div>references.bib : {bib_hash}</div>
  </div>

  <div class="card" style="overflow-x:auto">
    <h2>Most Cited Publications</h2>
    <table>
      <thead><tr><th>#</th><th>Title &amp; Authors</th><th>Journal</th><th>Year</th><th>Cites</th><th>OA</th></tr></thead>
      <tbody>{"".join(rows_html) if rows_html else '<tr><td colspan="6" class="muted">No records.</td></tr>'}</tbody>
    </table>
  </div>

  <footer>Generated locally by Biopygeon v{__version__} • 100% offline-readable report</footer>
</div>
</body>
</html>"""
