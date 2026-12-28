"""Independence checks, with no upstream Git objects or network."""
import hashlib
import json
from pathlib import Path
import pytest
from state_checkpoint import direct_contract_digest, _historical_digest, _historical_equal

ROOT = Path(__file__).resolve().parents[2]

def test_contract_bytes():
    contract = json.loads((ROOT / "frt/tests/decoupling-contract.json").read_text())
    assert direct_contract_digest(ROOT) == contract["digest"]
    for path, digest in contract["files"].items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest

def test_exact_historical_evidence():
    history = json.loads((ROOT / "src/checkpoint_history.json").read_text())
    for ref, evidence in history.items():
        for files, digest in evidence["digests"].items():
            assert _historical_digest(ROOT, ref, files.split("|")) == digest
        file = next(iter(evidence["files"]))
        assert not _historical_equal(ref, file, b"unreviewed")
    with pytest.raises(OSError):
        _historical_digest(ROOT, "unknown", ["src/pipeline.py"])
    with pytest.raises(OSError):
        _historical_digest(ROOT, next(iter(history)), ["unknown"])

def test_local_workflows():
    assert not (ROOT / "frt/bootstrap.py").exists()
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        s = workflow.read_text()
        assert "frt/bootstrap.py" not in s
        assert "fafagoback/FoodRadar@" not in s
        assert "github.com/fafagoback/FoodRadar.git" not in s
    assert not (ROOT / "web/sqlite-catalog.js").exists()
    assert (ROOT / "frt/sql-serving/reader-core/web/sqlite-catalog.js").is_file()
