"""Select a local or explicitly opted-in hosted answer model."""

from typing import Callable

from pipelines.answers.grounded import AnswerModel
from pipelines.answers.ollama_provider import DEFAULT_OLLAMA_PORT, OllamaAnswerModel
from pipelines.answers.openai_provider import OpenAIAnswerModel

ANSWER_PROVIDERS = ("ollama", "openai")


def create_answer_model(provider: str, *, ollama_port: int = DEFAULT_OLLAMA_PORT,
                        on_usage: Callable[[dict[str, int]], None] | None = None) -> AnswerModel:
    if provider == "ollama":
        return OllamaAnswerModel(ollama_port, on_usage=on_usage)
    if provider == "openai":
        return OpenAIAnswerModel(on_usage=on_usage)
    raise ValueError("Unknown answer provider")
