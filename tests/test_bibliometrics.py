import pandas as pd

from biopygeon.engines.bibliometrics import (
    compute_bibliometrics,
    normalize_dataframe,
    render_standalone_report,
)


def test_normalize_scopus_style_csv():
    df_scopus = pd.DataFrame(
        [
            {
                "Title": "Sea Cucumber Lectin",
                "Authors": "Sato M; Tanaka K",
                "Source title": "Marine Drugs",
                "Year": "2024",
                "Cited by": 30,
                "Open Access": "All Open Access",
                "DOI": "https://doi.org/10.3390/md1",
                "Abstract": "Calcium dependent lectin from Holothuria.",
            },
            {
                "Title": "Glycan Binding Assay",
                "Authors": "Sato M; Patel R",
                "Source title": "Glycobiology",
                "Year": "2023",
                "Cited by": 12,
                "Open Access": "",
                "DOI": "10.1093/glycob/2",
                "Abstract": "Cancer glycan recognition.",
            },
        ]
    )
    norm = normalize_dataframe(df_scopus)
    assert list(norm["citations"]) == [30, 12]
    assert norm.loc[0, "is_oa"] == "Yes"
    assert norm.loc[1, "is_oa"] == "No"
    assert norm.loc[0, "doi"] == "10.3390/md1"

    biblio = compute_bibliometrics(df_scopus)
    assert biblio["summary"]["total_papers"] == 2
    assert biblio["summary"]["total_citations"] == 42
    assert biblio["summary"]["h_index_subset"] == 2
    assert biblio["summary"]["oa_percent"] == 50.0
    assert biblio["top_authors"][0]["name"] == "Sato M"
    assert biblio["top_authors"][0]["papers"] == 2

    html_report = render_standalone_report(
        "Sea Cucumber Lectin",
        biblio,
        {"generated_at_utc": "2026-12-26T00:00:00Z", "checksums_sha256": {"corpus_csv": "abc", "references_bib": "def"}},
    )
    assert "<svg" in html_report
    assert "SHA-256 Reproducibility Audit" in html_report
    assert "Sea Cucumber Lectin" in html_report
