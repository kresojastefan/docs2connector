import json
from pathlib import Path

import pytest

from d2c import redact

ROOT = Path(__file__).parent.parent


def fake(prefix, n=30):
    return prefix + "a1B2" * (n // 4)  # assembled at run time so no scanner trips on this file


@pytest.mark.parametrize("prefix", ["sk-" + "ant-", "sk-" + "or-", "gh" + "p_", "sk_" + "test_"])
def test_key_shapes_are_scrubbed_and_found(prefix):
    text = f"error with {fake(prefix)} in it"
    assert redact.find_secrets(text)
    assert not redact.find_secrets(redact.scrub_text(text))


def test_env_values_are_scrubbed(monkeypatch):
    monkeypatch.setenv("WEIRD_API_KEY", "completely-unusual-value")
    assert "unusual" not in redact.scrub_text("boom completely-unusual-value")
    monkeypatch.setenv("PWD", "/some/project/folder")  # the current folder, not a password
    assert redact.scrub_text("/some/project/folder/x") == "/some/project/folder/x"


def test_urls_headers_and_json():
    url = redact.scrub_url("https://u:p@x.io/a?appid=123&q=1#f")
    assert "123" not in url and "u:p" not in url and "q=1" in url
    kept = redact.scrub_headers({"Set-Cookie": "a=b", "Link": "<x>", "Authorization": "Basic x"})
    assert kept == {"link": "<x>"}
    assert "123" not in redact.scrub_url("https://[x]/?token=123") + redact.scrub_url("http://[")
    data = redact.scrub_json({"token": "abc", "mail": "jo@corp.io", "n": [{"password": "x"}]})
    assert data == {
        "token": redact.REDACTED,
        "mail": redact.SAFE_EMAIL,
        "n": [{"password": redact.REDACTED}],
    }


def test_committed_artifacts_contain_nothing_key_shaped():
    """Guards every recorded fixture, generated connector, check file and benchmark result."""
    checked = 0
    for folder in ("evals", "connectors", "benchmarks"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix in {".json", ".yaml", ".md", ".py", ".jsonl"}:
                hits = redact.find_secrets(path.read_text())
                assert not hits, f"{path.relative_to(ROOT)}: {hits[:3]}"
                checked += 1
    for path in (ROOT / "evals" / "fixtures").rglob("http.json"):
        for r in json.loads(path.read_text()):
            assert set(r["headers"]) <= redact.KEPT_HEADERS, path
