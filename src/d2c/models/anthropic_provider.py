from __future__ import annotations

import os
from typing import Any, cast

import anthropic
from anthropic.types import TextBlockParam

from d2c.cost import Usage
from d2c.models.base import Completion, ModelError, Request
from d2c.redact import scrub_text


class AnthropicProvider:
    name = "anthropic"
    env_var = "ANTHROPIC_API_KEY"

    def __init__(self) -> None:
        self._client = anthropic.Anthropic(
            api_key=os.environ[self.env_var], timeout=600.0, max_retries=4
        )

    def complete(self, request: Request) -> Completion:
        content: list[TextBlockParam] = []
        if request.context:
            content.append(
                {
                    "type": "text",
                    "text": request.context,
                    "cache_control": {"type": "ephemeral"},
                }
            )
        content.append({"type": "text", "text": request.prompt})
        try:
            with self._client.messages.stream(
                model=request.model,
                max_tokens=request.max_tokens,
                system=request.system,
                thinking={"type": "adaptive"},
                output_config={"effort": cast(Any, request.effort)},
                messages=[{"role": "user", "content": content}],
            ) as stream:
                msg = stream.get_final_message()
        except anthropic.APIStatusError as e:
            raise ModelError(
                scrub_text(f"{type(e).__name__} {e.status_code}: {e.message}")
            ) from None
        except anthropic.APIConnectionError as e:
            raise ModelError(scrub_text(f"{type(e).__name__}: {e}")) from None
        u = msg.usage
        return Completion(
            text="".join(b.text for b in msg.content if b.type == "text"),
            usage=Usage(
                u.input_tokens,
                u.output_tokens,
                u.cache_read_input_tokens or 0,
                u.cache_creation_input_tokens or 0,
            ),
            model=request.model,
            stop_reason=str(msg.stop_reason),
        )
