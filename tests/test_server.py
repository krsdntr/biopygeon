import threading

import requests

from biopygeon.server import create_server


def test_server_end_to_end():
    server, state, _ = create_server(port=0, host="127.0.0.1")
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    session = requests.Session()
    session.trust_env = False  # Talk directly to loopback server regardless of HTTP_PROXY env
    try:
        r_idx = session.get(f"{base}/", timeout=5)
        assert r_idx.status_code == 200
        assert "Biopygeon v2.0" in r_idx.text

        r_health = session.get(f"{base}/api/health", timeout=5)
        assert r_health.status_code == 200
        assert r_health.json()["version"] == "2.1.0"

        csv_payload = (
            "title,authors,journal,year,citations,is_oa,doi,source,abstract\n"
            '"Test Lectin","Doe J","Marine Drugs",2025,11,Yes,"10.1/test","OpenAlex","Lectin glycan binding"\n'
        )
        r_up = session.post(f"{base}/api/lit/upload", json={"csv_text": csv_payload, "label": "Unit Test"}, timeout=5)
        assert r_up.status_code == 200
        assert r_up.json()["bibliometrics"]["summary"]["total_papers"] == 1

        assert session.get(f"{base}/api/export/csv", timeout=5).status_code == 200
        assert "@article{" in session.get(f"{base}/api/export/bibtex", timeout=5).text
        assert "checksums_sha256" in session.get(f"{base}/api/export/manifest", timeout=5).text
        assert session.get(f"{base}/api/export/report", timeout=5).text.find("<svg") != -1

        r_scr = session.post(f"{base}/api/lit/screen", json={"index": 0, "status": "Included"}, timeout=5)
        assert r_scr.status_code == 200
        assert r_scr.json()["prisma"]["included"] == 1

        r_runs = session.get(f"{base}/api/runs", timeout=5)
        assert r_runs.status_code == 200
        assert "runs" in r_runs.json()

        fasta = ">sp|P68082|MYG_HORSE\nMGLSDGEWQQVLNVWGKVEADIAGHGQEVLIRLFTGHPETLEKFDKFKHLK"
        r_tgt = session.post(f"{base}/api/target/analyze", json={"fasta": fasta, "fetch_structures": False}, timeout=5)
        assert r_tgt.status_code == 200
        assert r_tgt.json()["protparam"]["length"] == 51

        pdb = (
            "ATOM      1  N   GLY A   1      11.104  13.207  10.000  1.00 20.00           N\n"
            "HETATM    2  O   HOH A 101      20.000  20.000  20.000  1.00 30.00           O\n"
            "END\n"
        )
        r_pdb = session.post(f"{base}/api/target/clean-pdb", json={"pdb_text": pdb, "keep_ions": False}, timeout=5)
        assert r_pdb.status_code == 200
        assert r_pdb.json()["stats"]["water_removed"] == 1
        assert state.summary()["record_count"] == 1
    finally:
        session.close()
        server.shutdown()
        server.server_close()
