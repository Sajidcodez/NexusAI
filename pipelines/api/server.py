"""Start the NexusAI HTTP API on loopback for local development."""

import argparse
import json
import sqlite3
from pathlib import Path

from pipelines.answers.ollama_provider import DEFAULT_OLLAMA_PORT, OllamaAnswerModel
from pipelines.answers.providers import ANSWER_PROVIDERS, create_answer_model
from pipelines.api.app import create_app
from pipelines.api.identity import DEFAULT_DB, IdentityStore
from pipelines.retrieval.minilm import MODEL_DIRECTORY
from pipelines.retrieval.rerank import RERANKER_DIRECTORY, PassageReranker
from pipelines.retrieval.search import SEARCH_MODES, SilverSearch
from pipelines.retrieval.semantic import VECTOR_CACHE, SemanticRanker


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--company", type=Path, default=Path("data/company/meridian.json"))
    parser.add_argument("--silver", type=Path, default=Path("data/silver"))
    parser.add_argument("--mode", choices=SEARCH_MODES, default="keyword")
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIRECTORY)
    parser.add_argument("--reranker-dir", type=Path, default=RERANKER_DIRECTORY)
    parser.add_argument("--vector-cache", type=Path, default=VECTOR_CACHE)
    parser.add_argument("--enable-answers", action="store_true", help="Enable generated answers using local Qwen3 by default")
    parser.add_argument("--answer-provider", choices=ANSWER_PROVIDERS, default="ollama")
    parser.add_argument("--ollama-port", type=int, default=DEFAULT_OLLAMA_PORT)
    parser.add_argument("--identity-db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--fixture-identity", action="store_true", help="Trust fictional employee headers for local tests")
    parser.add_argument("--tls-cert", type=Path, help="Certificate file for HTTPS on loopback")
    parser.add_argument("--tls-key", type=Path, help="Private key file for HTTPS on loopback")
    parser.add_argument("--web-dir", type=Path, help="Serve a built frontend on the same local origin")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if (args.tls_cert is None) != (args.tls_key is None):
        parser.error("--tls-cert and --tls-key must be supplied together")

    try:
        company = json.loads(args.company.read_bytes())
        store = None if args.fixture_identity else IdentityStore(args.identity_db)
        semantic = SemanticRanker(args.model_dir, args.vector_cache) if args.mode != "keyword" else None
        reranker = PassageReranker(args.reranker_dir) if args.mode in ("reranked", "rewritten") else None
        provider = create_answer_model(args.answer_provider, ollama_port=args.ollama_port) if args.enable_answers else None
        search = SilverSearch(args.silver, company, semantic=semantic, reranker=reranker,
                              evidence_checks=True, rewrite_queries=args.mode == "rewritten",
                              project_planner=provider.plan_project_lookup if isinstance(provider, OllamaAnswerModel) else None)
        app = create_app(search, provider, identity_store=store, fixture_identity=args.fixture_identity,
                         secure_cookies=args.tls_cert is not None, web_dir=args.web_dir)
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Error starting NexusAI API: {error}\n")
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False,
                ssl_certfile=args.tls_cert, ssl_keyfile=args.tls_key)


if __name__ == "__main__":
    main()
