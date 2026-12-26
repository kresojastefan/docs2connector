"""The connector spec: what discovery produces and what the build agent consumes."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Confidence = Literal["high", "medium", "low"]
SECTIONS = ("api", "auth", "endpoints", "pagination", "rate_limits", "errors")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocsSource(Strict):
    url: str
    snapshot_hash: str = Field(description="sha256 of the normalised docs text")


class ApiInfo(Strict):
    name: str
    version: str | None = None
    base_url: str = Field(description="Production base URL, https")
    environments: dict[str, str] = Field(
        default_factory=dict, description="Other base URLs by environment name, e.g. sandbox"
    )
    docs_source: DocsSource
    docs_type: Literal["openapi", "html", "markdown", "mixed"]

    @field_validator("base_url")
    @classmethod
    def _http(cls, v: str) -> str:
        if not re.match(r"^https?://[^/\s]+", v):
            raise ValueError("base_url must be an absolute http(s) URL")
        return v.rstrip("/")


class Auth(Strict):
    type: Literal[
        "none",
        "api_key",
        "bearer",
        "basic",
        "oauth2_client_credentials",
        "oauth2_authorization_code",
        "custom",
    ]
    location: Literal["header", "query", "cookie"] | None = None
    param_name: str | None = None
    env_var: str | None = Field(
        default=None, description="Environment variable NAME holding the credential, never a value"
    )
    notes: str | None = None

    @field_validator("env_var")
    @classmethod
    def _name_only(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", v):
            raise ValueError("env_var must be an environment variable name like ACME_API_KEY")
        return v

    @model_validator(mode="after")
    def _needs_env(self) -> Auth:
        if self.type != "none" and not self.env_var:
            raise ValueError("env_var is required when auth.type is not 'none'")
        return self


class Param(Strict):
    name: str
    type: str = "string"
    required: bool = False
    description: str = ""


class ResponseShape(Strict):
    shape: Literal["array", "object", "object_map", "scalar_array", "xml", "other"]
    key_fields: list[str] = Field(default_factory=list)
    records_path: str = Field(
        default="", description="Dot path to the records; empty means the response root"
    )


class Endpoint(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(description="Path template relative to base_url, e.g. /posts/{id}")
    summary: str = ""
    operation_type: Literal["list", "get", "create", "update", "delete", "search"]
    path_params: list[Param] = Field(default_factory=list)
    query_params: list[Param] = Field(default_factory=list)
    body_params: list[Param] = Field(default_factory=list)
    response: ResponseShape
    read_only: bool = True

    @model_validator(mode="after")
    def _consistent(self) -> Endpoint:
        if not self.path.startswith("/"):
            raise ValueError("path must start with /")
        templated = set(re.findall(r"{([^{}]+)}", self.path))
        declared = {p.name for p in self.path_params}
        if templated != declared:
            raise ValueError(f"path params {sorted(declared)} do not match path {self.path}")
        return self


class Pagination(Strict):
    style: Literal["none", "page", "offset_limit", "cursor", "link_header", "next_url", "token"]
    request_params: list[str] = Field(default_factory=list)
    page_size_param: str | None = None
    response_fields: list[str] = Field(default_factory=list)
    first_page: int | None = Field(default=None, description="0 or 1 for page style")
    max_page_size: int | None = None
    notes: str | None = None


class RateLimits(Strict):
    documented: str | None = None
    headers: list[str] = Field(default_factory=list)
    backoff: str = "Honour Retry-After, otherwise exponential backoff"


class Errors(Strict):
    format: str = ""
    retryable_status: list[int] = Field(default_factory=lambda: [429, 500, 502, 503, 504])
    not_found: str = ""
    unauthorized: str = ""


class Evidence(Strict):
    claim: str
    quote: str = Field(max_length=300, description="Short verbatim quote from the docs snapshot")
    source: str = ""


class SectionConfidence(Strict):
    level: Confidence
    evidence: list[Evidence] = Field(default_factory=list)


class ConnectorSpec(Strict):
    api: ApiInfo
    auth: Auth
    endpoints: list[Endpoint] = Field(min_length=1)
    pagination: Pagination
    rate_limits: RateLimits
    errors: Errors
    quirks: list[str] = Field(default_factory=list)
    confidence: dict[str, SectionConfidence]
    unknowns: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ConnectorSpec:
        ids = [e.id for e in self.endpoints]
        if len(ids) != len(set(ids)):
            raise ValueError("endpoint ids must be unique")
        missing = [s for s in SECTIONS if s not in self.confidence]
        if missing:
            raise ValueError(f"confidence is missing sections: {missing}")
        for name, section in self.confidence.items():
            if section.level != "low" and not section.evidence:
                raise ValueError(
                    f"confidence.{name} is {section.level} but cites no evidence; "
                    "add a quote or mark it low"
                )
        return self

    def low_confidence(self) -> list[str]:
        return [k for k, v in self.confidence.items() if v.level == "low"]


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def unsupported_quotes(spec: ConnectorSpec, docs_text: str) -> list[str]:
    """Evidence quotes that do not occur in the docs (ignoring spacing and punctuation)."""
    haystack = _squash(docs_text)
    bad = []
    for name, section in spec.confidence.items():
        for ev in section.evidence:
            parts = [p for p in re.split(r"\.\.\.|…", ev.quote) if _squash(p)]
            if not parts or any(_squash(p) not in haystack for p in parts):
                bad.append(f"{name}: {ev.quote[:80]!r}")
    return bad


def json_schema() -> dict[str, Any]:
    return ConnectorSpec.model_json_schema()


def schema_text() -> str:
    return json.dumps(json_schema(), separators=(",", ":"))
