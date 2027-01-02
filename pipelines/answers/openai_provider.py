"""OpenAI Responses API adapter for grounded, structured answers."""

import json
import os
from threading import Lock
from typing import Callable

from pipelines.answers.grounded import (
    ANSWER_SCHEMA, INSTRUCTIONS, AnswerProviderFailed, AnswerProviderUnavailable,
)

DEFAULT_MODEL = "gpt-5.4-mini-2026-03-17"

class OpenAIAnswerModel:
    def __init__(self, model: str = DEFAULT_MODEL, *, client=None,
                 on_usage: Callable[[dict[str, int]], None] | None = None):
        self.model = model
        self._client = client
        self._client_lock = Lock()
        self._on_usage = on_usage

    def generate(self, payload: dict) -> dict | None:
        try:
            from openai import OpenAI, OpenAIError
        except ImportError as error:
            raise AnswerProviderUnavailable("Install answer-generation support with pip install -e '.[answers]'.") from error
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    api_key = os.getenv("OPENAI_API_KEY")
                    if not api_key:
                        raise AnswerProviderUnavailable(
                            "Set OPENAI_API_KEY to use --generate. Search-only mode works without a key."
                        )
                    self._client = OpenAI(api_key=api_key, base_url="https://api.openai.com/v1", timeout=20, max_retries=1)
        try:
            response = self._client.responses.create(
                model=self.model,
                instructions=INSTRUCTIONS,
                input=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                text={"format": {"type": "json_schema", "name": "grounded_answer",
                                 "strict": True, "schema": ANSWER_SCHEMA}},
                max_output_tokens=1000,
                store=False,
            )
        except OpenAIError as error:
            status = getattr(error, "status_code", None)
            description = f" (HTTP {status})" if isinstance(status, int) else ""
            raise AnswerProviderFailed(f"OpenAI answer generation failed{description}.") from None

        usage = getattr(response, "usage", None)
        if self._on_usage is not None and usage is not None:
            cached_input = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0)
            self._on_usage({"input_tokens": usage.input_tokens, "cached_input_tokens": cached_input,
                            "output_tokens": usage.output_tokens})

        output = getattr(response, "output", None)
        if getattr(response, "status", None) != "completed" or not isinstance(output, list):
            return None
        for item in output:
            if getattr(item, "type", None) != "message":
                continue
            content = getattr(item, "content", None)
            if not isinstance(content, list) or any(getattr(part, "type", None) == "refusal" for part in content):
                return None
        try:
            result = json.loads(response.output_text)
        except (AttributeError, TypeError, ValueError):
            return None
        return result if isinstance(result, dict) else None
