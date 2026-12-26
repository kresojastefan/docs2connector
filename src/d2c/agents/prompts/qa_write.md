Write tests for this connector. They run against the live API from a sandbox.

- One Python module. `import connector`, plus only modules the contract allows. No pytest.
- 5 to 8 functions named `test_<what>`, no arguments, using plain `assert` with a helpful message.
- Start with the spec's low-confidence sections and unknowns, then cover: listing records with their
  key fields, three distinct pages without duplicates (if the API paginates), a small page size being
  respected, get by id using an id obtained from a list call, a parameter that filters, and an
  unknown id raising NotFoundError.
- Assert only what the spec or the contract supports. Live data changes, so do not assert on exact
  totals or on content that can change, and do not assume an ordering the spec does not promise.
- Be gentle: always pass `max_pages` or `limit`, use small page sizes, and stay under 8 HTTP requests
  per test. Never call write endpoints.

Answer with one ```python block.
