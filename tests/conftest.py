import json
from pathlib import Path

import pytest

from d2c.sandbox.runner import docker_available

HERE = Path(__file__).parent


def pytest_collection_modifyitems(items):
    if any("docker" in i.keywords for i in items) and not docker_available():
        for item in items:
            if "docker" in item.keywords:
                item.add_marker(pytest.mark.skip(reason="Docker is not running"))


@pytest.fixture
def connector_source():
    return (HERE / "sample_connector.py").read_text()


@pytest.fixture
def tape():
    """Recorded responses for a tiny paginated API: 3 pages of 2, then an empty page."""

    def row(path, body, status=200):
        return {
            "method": "GET",
            "url": f"https://api.example.com{path}",
            "status": status,
            "headers": {"content-type": "application/json"},
            "body": json.dumps(body),
        }

    pages = [[{"id": n, "title": f"t{n}"} for n in (2 * p - 1, 2 * p)] for p in (1, 2, 3)]
    rows = [row(f"/posts?page={i}", page) for i, page in enumerate(pages, 1)]
    rows += [
        row("/posts?page=4", []),
        row("/posts?page=1&author=7", [{"id": 5, "title": "t5"}]),
        row("/posts?page=2&author=7", []),
        row("/posts/1", {"id": 1, "title": "t1"}),
        row("/posts/999", {}, 404),
    ]
    return rows


@pytest.fixture
def spec_dict():
    evidence = [{"claim": "c", "quote": "GET /posts returns all posts", "source": "docs"}]
    section = {"level": "high", "evidence": evidence}
    return {
        "api": {
            "name": "Example",
            "version": "1",
            "base_url": "https://api.example.com",
            "docs_source": {"url": "https://example.com/docs", "snapshot_hash": "abc"},
            "docs_type": "html",
        },
        "auth": {"type": "none"},
        "endpoints": [
            {
                "id": "list_posts",
                "method": "GET",
                "path": "/posts",
                "operation_type": "list",
                "query_params": [{"name": "page", "type": "integer"}],
                "response": {"shape": "array", "key_fields": ["id"]},
            },
            {
                "id": "get_post",
                "method": "GET",
                "path": "/posts/{id}",
                "operation_type": "get",
                "path_params": [{"name": "id", "type": "integer", "required": True}],
                "response": {"shape": "object", "key_fields": ["id"]},
            },
        ],
        "pagination": {"style": "page", "request_params": ["page"], "first_page": 1},
        "rate_limits": {},
        "errors": {"not_found": "404"},
        "confidence": {
            s: section for s in ("api", "auth", "endpoints", "pagination", "rate_limits", "errors")
        },
    }
