import copy

import pytest
from pydantic import ValidationError

from d2c.spec import ConnectorSpec, unsupported_quotes


def test_valid_spec(spec_dict):
    spec = ConnectorSpec.model_validate(spec_dict)
    assert spec.low_confidence() == []
    assert unsupported_quotes(spec, "... `GET  /posts` returns *all* posts ...") == []
    assert len(unsupported_quotes(spec, "something else")) == 6


@pytest.mark.parametrize(
    "path,value",
    [
        (("auth",), {"type": "bearer"}),  # no env var
        (("auth",), {"type": "bearer", "env_var": "not a name but a value"}),  # a value, not a name
        (("api", "base_url"), "ftp://x"),
        (("endpoints", 1, "path"), "/posts/{post_id}"),  # does not match declared params
        (("endpoints", 1, "id"), "list_posts"),  # duplicate id
        (("confidence", "auth"), {"level": "high", "evidence": []}),  # claim without evidence
        (("extra",), 1),
    ],
)
def test_invalid_specs(spec_dict, path, value):
    data = copy.deepcopy(spec_dict)
    node = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(ValidationError):
        ConnectorSpec.model_validate(data)
