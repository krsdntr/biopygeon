import pytest
import responses

from biopygeon.engines.target import (
    analyze_sequence,
    clean_pdb_text,
    fetch_alphafold_entry,
    parse_fasta,
    search_rcsb_pdb,
)

MYOGLOBIN_FASTA = (
    ">sp|P68082|MYG_HORSE Myoglobin\n"
    "MGLSDGEWQQVLNVWGKVEADIAGHGQEVLIRLFTGHPETLEKFDKFKHLKTEAEMKASEDLKKHGTVVLTALGGILKKKGHHEAELKPLAQSHATKHKIPIKYLEFISDAIIHVLHSKHPGDFGADAQGAMTKALELFRNDIAAKYKELGFQG"
)

SAMPLE_PDB = "\n".join([
    "ATOM      1  N   GLY A   1      11.104  13.207  10.000  1.00 20.00           N",
    "ATOM      2  CA AGLY A   1      12.560  13.000  10.000  0.50 20.00           C",
    "ATOM      3  CA BGLY A   1      12.600  13.050  10.000  0.50 20.00           C",
    "ANISOU    1  N   GLY A   1    1000   1000   1000      0      0      0       N",
    "HETATM    4  O   HOH A 101      20.000  20.000  20.000  1.00 30.00           O",
    "HETATM    5 ZN    ZN A 201      15.000  15.000  15.000  1.00 10.00          ZN",
    "HETATM    6  C1  LIG A 301      14.000  14.000  14.000  1.00 18.00           C",
    "END",
])


def test_parse_fasta_and_protparam():
    parsed = parse_fasta(MYOGLOBIN_FASTA + "X*")
    assert parsed["header"] == "sp|P68082|MYG_HORSE Myoglobin"
    assert parsed["ignored_count"] == 1
    assert len(parsed["sequence"]) == 154

    props = analyze_sequence(MYOGLOBIN_FASTA)
    assert props["length"] == 154
    assert 16.5 <= props["molecular_weight_kda"] <= 17.5
    assert 6.5 <= props["pI"] <= 8.0
    assert props["cysteine_count"] == 0
    assert props["solubility_label"] == "Hydrophilic"
    assert len(props["sequence_sha256"]) == 64


def test_clean_pdb_with_and_without_ions():
    cleaned_no_ions, st1 = clean_pdb_text(SAMPLE_PDB, keep_ions=False)
    assert st1["atom_kept"] == 2
    assert st1["water_removed"] == 1
    assert st1["hetatm_removed"] == 2  # ZN + LIG
    assert st1["ions_kept"] == 0
    assert st1["altloc_removed"] == 1
    assert st1["anisou_removed"] == 1
    assert "HOH" not in cleaned_no_ions
    assert "LIG" not in cleaned_no_ions

    cleaned_ions, st2 = clean_pdb_text(SAMPLE_PDB, keep_ions=True)
    assert st2["ions_kept"] == 1
    assert st2["hetatm_removed"] == 1
    assert " ZN " in cleaned_ions
    assert st1["cleaned_sha256"] != st2["cleaned_sha256"]


@responses.activate
def test_alphafold_and_rcsb_lookups():
    responses.add(
        responses.GET,
        "https://alphafold.ebi.ac.uk/api/prediction/P68082",
        json=[{"entryId": "AF-P68082-F1", "pdbUrl": "https://alphafold.ebi.ac.uk/files/AF-P68082-F1-model_v4.pdb", "globalMetricValue": 94.2}],
        status=200,
    )
    af = fetch_alphafold_entry("P68082")
    assert af is not None and af["entry_id"] == "AF-P68082-F1"
    assert af["mean_plddt"] == 94.2

    responses.add(
        responses.POST,
        "https://search.rcsb.org/rcsbsearch/v2/query",
        json={"result_set": [{"identifier": "1wla"}]},
        status=200,
    )
    hits = search_rcsb_pdb("P68082")
    assert len(hits) == 1
    assert hits[0]["pdb_id"] == "1WLA"


def test_clean_pdb_rejects_empty():
    with pytest.raises(ValueError):
        clean_pdb_text("REMARK empty file only")
