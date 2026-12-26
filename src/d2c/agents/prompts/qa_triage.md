Some of your tests failed. For each failing test decide where the fault lies:

- "connector": the code breaks the contract or mishandles what the API returned.
- "spec": the API clearly behaves differently from what the spec says, so the docs were misread.
- "test": the test assumed something neither the spec nor the contract promises, or it hit a
  passing outage. Be honest about this; a wrong test must not cause a rewrite.

Use the recorded HTTP exchanges as evidence: compare what the API returned (`body_start` shows how
the response begins) with what the connector did next. If the API reveals something the spec left
unknown, such as an envelope or a next link, state it precisely in `problem`. `status: null` means no response was received.

Answer with one ```json block:
{"findings": [{"test": "test_name", "fault": "connector|spec|test", "problem": "what is wrong and what correct behaviour looks like, specific enough to act on"}]}
