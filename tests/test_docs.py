import pytest

from d2c import docs
from d2c.netguard import BlockedURL, check_public_url


def test_html_keeps_structure_and_drops_scripts():
    text = docs.html_to_text(
        "<h2>Posts</h2><script>evil()</script><p>Use <code>GET /posts</code>.</p>"
        "<table><tr><th>page</th><td>number</td></tr></table>"
    )
    assert "## Posts" in text and "GET /posts" in text and "page | number" in text
    assert "evil" not in text


def test_openapi_is_condensed():
    body = """
openapi: 3.0.0
info: {title: Pets, version: "2"}
servers: [{url: "https://pets.example.com/v2"}]
paths:
  /pets:
    get:
      summary: List pets
      parameters: [{$ref: "#/components/parameters/Limit"}]
      responses:
        "200":
          description: ok
          content: {application/json: {schema: {type: array, items: {$ref: "#/components/schemas/Pet"}}}}
components:
  parameters: {Limit: {name: limit, in: query, schema: {type: integer, maximum: 50}}}
  schemas: {Pet: {type: object, properties: {id: {type: integer}, name: {type: string}}}}
"""  # noqa: E501
    kind, text = docs.to_text(body, "text/plain", "https://x.io/openapi.yml")
    assert kind == "openapi"
    assert "## GET /pets" in text and '"maximum": 50' in text
    assert "[{id: integer, name: string}]" in text


def test_snapshot_records_truncation(caplog):
    snap = docs.make_snapshot("u", "html", "x" * (docs.MAX_DOC_CHARS + 5))
    assert snap.truncated and snap.full_chars == docs.MAX_DOC_CHARS + 5
    assert "only the first" in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://127.0.0.1/x",
        "http://169.254.169.254/latest/meta-data",
        "http://localhost:8080",
        "http://[::1]/",
    ],
)
def test_private_addresses_are_refused(url):
    with pytest.raises(BlockedURL):
        check_public_url(url)


def test_host_allowlist():
    with pytest.raises(BlockedURL, match="allowed hosts"):
        check_public_url("https://evil.example.net/x", {"api.example.com"})
