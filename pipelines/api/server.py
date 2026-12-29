"""Start the NexusAI HTTP API on loopback for local development."""

import argparse
import json
from pathlib import Path

from pipelines.answers.openai_provider import OpenAIAnswerModel
from pipelines.api.app import create_app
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
    parser.add_argument("--enable-answers", action="store_true", help="Enable requests to the OpenAI answer model")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    try:
        company = json.loads(args.company.read_bytes())
        semantic = SemanticRanker(args.model_dir, args.vector_cache) if args.mode != "keyword" else None
        reranker = PassageReranker(args.reranker_dir) if args.mode == "reranked" else None
        search = SilverSearch(args.silver, company, semantic=semantic, reranker=reranker)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Error starting NexusAI API: {error}\n")
    provider = OpenAIAnswerModel() if args.enable_answers else None
    uvicorn.run(create_app(search, provider), host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
