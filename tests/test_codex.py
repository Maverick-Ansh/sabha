"""Tests for Sabha Code Codex (extractor, 2-agent multi-pass engine, HTML exporter, 2x T4 presets)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sabha import catalog
from sabha.codex_extract import extract_file, extract_text
from sabha.server import Config, Hub, create_app


def test_presets_2x_t4() -> None:
    gpus = [{"index": 0, "name": "Tesla T4", "mem_mb": 15360}, {"index": 1, "name": "Tesla T4", "mem_mb": 15360}]
    pre = catalog.presets(gpus)
    assert len(pre) >= 4, pre
    assert "Dual 9B" in pre[0]["title"], pre[0]
    assert len(pre[0]["servers"]) == 2
    assert pre[0]["servers"][0]["hf"] == "cyankiwi/Qwen3.5-9B-AWQ-4bit"
    assert pre[0]["servers"][1]["hf"] == "cyankiwi/Qwen3.5-9B-AWQ-4bit"
    assert pre[0]["servers"][0]["gpus"] == [0]
    assert pre[0]["servers"][1]["gpus"] == [1]
    assert "27B" in pre[1]["title"], pre[1]
    assert pre[1]["servers"][0]["hf"] == "cyankiwi/Qwen3.5-27B-AWQ-4bit"
    assert pre[1]["servers"][0]["tp"] == 2
    assert "14B" in pre[2]["title"], pre[2]
    assert len(pre[2]["servers"]) == 2
    print("PASS  2x T4 presets (Dual 9B default + Strong 27B + Dual 14B + Balanced)")


def test_extract_notebook_and_text() -> None:
    nb_doc = extract_file(ROOT / "kaggle" / "sabha_kaggle.ipynb")
    assert nb_doc["stats"]["cells"] == 2, nb_doc["stats"]
    assert nb_doc["stats"]["code_lines"] > 20
    print("PASS  2-cell Kaggle notebook extraction")

    sample = """Cell [00] | id: abc123 | type: code
import torch
x = torch.randn(4, 8)
print(x.shape)
Output:
torch.Size([4, 8])
Cell [01] | id: def456 | type: code
def norm(t):
    return t / (t.norm(dim=-1, keepdim=True) + 1e-6)
y = norm(x)
print(y.mean().item())
Output:
0.0123
"""
    txt_doc = extract_text(sample, title="sample_transcript")
    assert txt_doc["stats"]["cells"] == 2, txt_doc["stats"]
    assert txt_doc["stats"]["cells_with_output"] == 2
    assert "torch.Size([4, 8])" in txt_doc["cells"][0]["output"]
    assert txt_doc["cells"][1]["start_line"] == 4
    print("PASS  Transcript cell + output extraction")


async def test_codex_end_to_end() -> None:
    with tempfile.TemporaryDirectory() as td:
        hub = Hub(Config(data_dir=Path(td), demo=True, no_auth=True))
        app = create_app(hub)
        async with TestClient(TestServer(app)) as cli:
            nb_bytes = (ROOT / "kaggle" / "sabha_kaggle.ipynb").read_bytes()
            r = await cli.post("/api/codex/upload?name=sabha_kaggle.ipynb", data=nb_bytes)
            assert r.status == 201, await r.text()
            up = await r.json()

            r = await cli.post("/api/codex", json={"upload_id": up["upload_id"], "title": "Sabha Launcher"})
            assert r.status == 201, await r.text()
            cid = (await r.json())["id"]

            d = {}
            for _ in range(50):
                await asyncio.sleep(0.15)
                d = await (await cli.get(f"/api/codex/{cid}")).json()
                if d["status"] == "done":
                    break
            assert d["status"] == "done", d
            assert len(d["line_explanations"]) == d["doc"]["stats"]["code_lines"]
            assert len(d["blocks"]) >= 2
            assert len(d["multiblocks"]) >= 1
            assert d["architecture"] and d["architecture"]["headline"]

            r_html = await cli.get(f"/api/codex/{cid}/artifact.html")
            assert r_html.status == 200
            html = await r_html.text()
            assert "Sabha Launcher" in html and "codex-data" in html and "SeeEverything" in html

            r_arch = await cli.get("/api/archive")
            assert r_arch.status == 200
            arch = await r_arch.json()
            assert any(j["id"] == cid for j in arch["codex"])

            r_json = await cli.get(f"/api/codex/{cid}/artifact.json")
            assert r_json.status == 200
            parsed = json.loads(await r_json.text())
            assert parsed["id"] == cid

            r_del = await cli.delete(f"/api/codex/{cid}")
            assert r_del.status == 200
            print("PASS  Codex REST API + 2-agent demo + standalone HTML & JSON artifacts")


def main() -> None:
    test_presets_2x_t4()
    test_extract_notebook_and_text()
    asyncio.run(test_codex_end_to_end())
    print("ALL CODEX TESTS PASSED")


if __name__ == "__main__":
    main()
