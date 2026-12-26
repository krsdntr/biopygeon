import json
import responses

from biopygeon.engines.literature import (
    build_audit_manifest,
    compute_prisma_counts,
    deduplicate_records,
    records_to_bibtex,
    records_to_csv,
    search_europepmc,
    search_literature,
    search_openalex,
    search_pubmed,
    search_semanticscholar,
)


@responses.activate
def test_search_openalex_reconstructs_abstract():
    responses.add(
        responses.GET,
        "https://api.openalex.org/works",
        json={
            "results": [
                {
                    "title": "Marine Lectin Discovery",
                    "publication_year": 2024,
                    "cited_by_count": 15,
                    "doi": "https://doi.org/10.1000/Test.DOI",
                    "open_access": {"is_oa": True},
                    "authorships": [{"author": {"display_name": "Jane Doe"}}],
                    "primary_location": {"source": {"display_name": "Marine Drugs"}},
                    "abstract_inverted_index": {"Sea": [0], "cucumber": [1], "lectin": [2]},
                }
            ]
        },
        status=200,
    )
    res = search_openalex("sea cucumber lectin", max_results=5, email="test@ipb.ac.id")
    assert len(res) == 1
    assert res[0]["doi"] == "10.1000/test.doi"
    assert res[0]["is_oa"] == "Yes"
    assert res[0]["abstract"] == "Sea cucumber lectin"
    assert res[0]["citations"] == 15


@responses.activate
def test_search_pubmed_esearch_esummary():
    responses.add(
        responses.GET,
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        json={"esearchresult": {"idlist": ["123456"]}},
        status=200,
    )
    responses.add(
        responses.GET,
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        json={
            "result": {
                "uids": ["123456"],
                "123456": {
                    "title": "Holothuria lectin binding.",
                    "authors": [{"name": "Smith J"}],
                    "fulljournalname": "Glycobiology",
                    "pubdate": "2023 May",
                    "articleids": [
                        {"idtype": "doi", "value": "10.1093/glycob/test"},
                        {"idtype": "pmc", "value": "PMC999"},
                    ],
                },
            }
        },
        status=200,
    )
    responses.add(
        responses.GET,
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
        body=(
            "<PubmedArticleSet><PubmedArticle>"
            "<MedlineCitation><PMID>123456</PMID>"
            "<Article><Abstract><AbstractText Label='RESULTS'>Binds GalNAc strongly.</AbstractText></Abstract></Article>"
            "</MedlineCitation></PubmedArticle></PubmedArticleSet>"
        ),
        status=200,
    )
    res = search_pubmed("Holothuria lectin", max_results=5, oa_only=True)
    assert len(res) == 1
    assert res[0]["title"] == "Holothuria lectin binding"
    assert res[0]["year"] == 2023
    assert res[0]["is_oa"] == "Yes"
    assert res[0]["doi"] == "10.1093/glycob/test"
    assert "Binds GalNAc strongly" in res[0]["abstract"]
    assert "open+access" in responses.calls[0].request.url.lower()


def test_prisma_counts_in_manifest():
    recs = [
        {"title": "P1", "screening_status": "Included", "exclusion_reason": ""},
        {"title": "P2", "screening_status": "Excluded", "exclusion_reason": "Wrong organism"},
        {"title": "P3", "screening_status": "Pending", "exclusion_reason": ""},
    ]
    prisma = compute_prisma_counts(recs, raw_total=5, duplicates_removed=2)
    assert prisma["identified"] == 5
    assert prisma["duplicates_removed"] == 2
    assert prisma["included"] == 1
    assert prisma["excluded"] == 1
    assert prisma["pending"] == 1
    assert prisma["exclusion_reasons"] == {"Wrong organism": 1}


@responses.activate
def test_search_semanticscholar():
    responses.add(
        responses.GET,
        "https://api.semanticscholar.org/graph/v1/paper/search",
        json={
            "data": [
                {
                    "title": "AlphaFold Lectins",
                    "year": 2025,
                    "citationCount": 9,
                    "isOpenAccess": False,
                    "authors": [{"name": "Lee K"}],
                    "venue": "Bioinformatics",
                    "externalIds": {"DOI": "10.1093/bioinf/1"},
                    "abstract": "Modeling CRDs.",
                }
            ]
        },
        status=200,
    )
    res = search_semanticscholar("AlphaFold lectins", max_results=5)
    assert len(res) == 1
    assert res[0]["source"] == "Semantic Scholar"
    assert res[0]["citations"] == 9


def test_deduplicate_csv_bibtex_and_sha256_manifest():
    raw = [
        {"title": "Paper A!", "authors": "Doe J", "journal": "J1", "year": 2024, "citations": 5, "is_oa": "No", "doi": "10.1/abc", "source": "PubMed", "abstract": ""},
        {"title": "Paper A", "authors": "Doe J", "journal": "J1", "year": 2024, "citations": 20, "is_oa": "Yes", "doi": "https://doi.org/10.1/ABC", "source": "OpenAlex", "abstract": "Full abs."},
        {"title": "Paper B", "authors": "Kim S", "journal": "J2", "year": 2022, "citations": 3, "is_oa": "No", "doi": "", "source": "OpenAlex", "abstract": ""},
        {"title": "paper b.", "authors": "Kim S", "journal": "J2", "year": 2022, "citations": 7, "is_oa": "No", "doi": "", "source": "PubMed", "abstract": ""},
    ]
    deduped, stats = deduplicate_records(raw)
    assert stats["raw_total"] == 4
    assert stats["unique_total"] == 2
    assert stats["duplicates_removed"] == 2
    assert stats["matched_by_doi"] == 1
    assert stats["matched_by_title"] == 1
    assert deduped[0]["citations"] == 20
    assert deduped[0]["abstract"] == "Full abs."
    assert deduped[0]["is_oa"] == "Yes"
    assert "OpenAlex + PubMed" == deduped[0]["source"]

    csv_text = records_to_csv(deduped)
    bib_text = records_to_bibtex(deduped)
    assert "@article{" in bib_text
    assert "10.1/abc" in bib_text

    m1 = build_audit_manifest("test", {"limit": 10}, deduped, csv_text, bib_text, stats)
    m2 = build_audit_manifest("test", {"limit": 10}, deduped, csv_text, bib_text, stats)
    assert m1["checksums_sha256"] == m2["checksums_sha256"]
    assert len(m1["checksums_sha256"]["corpus_csv"]) == 64


@responses.activate
def test_search_europepmc():
    responses.add(
        responses.GET,
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        json={
            "resultList": {
                "result": [
                    {
                        "title": "Sea cucumber lectin review.",
                        "authorString": "Sato M, Tanaka K.",
                        "journalTitle": "Marine Drugs",
                        "pubYear": "2024",
                        "citedByCount": 14,
                        "isOpenAccess": "Y",
                        "doi": "10.3390/md2024",
                        "abstractText": "C-type lectins from Holothuria.",
                    }
                ]
            }
        },
        status=200,
    )
    res = search_europepmc("sea cucumber lectin", max_results=5, oa_only=True)
    assert len(res) == 1
    assert res[0]["source"] == "Europe PMC"
    assert res[0]["is_oa"] == "Yes"
    assert res[0]["doi"] == "10.3390/md2024"
    assert "OPEN_ACCESS%3Ay" in responses.calls[0].request.url


@responses.activate
def test_search_literature_graceful_partial_error():
    responses.add(
        responses.GET,
        "https://api.openalex.org/works",
        json={"results": [{"title": "Resilient Search", "publication_year": 2024, "cited_by_count": 2, "doi": "", "open_access": {"is_oa": False}, "authorships": [], "primary_location": {}}]},
        status=200,
    )
    responses.add(
        responses.GET,
        "https://api.semanticscholar.org/graph/v1/paper/search",
        body="rate limited",
        status=429,
    )
    out = search_literature("lectin", sources=("openalex", "semanticscholar"), max_results=5, s2_retries=0)
    assert len(out["records"]) == 1
    err_msg = out["stats"]["errors"]["semanticscholar"]
    assert "HTTP 429" in err_msg
    assert "?query=" not in err_msg
    assert json.dumps(out)
