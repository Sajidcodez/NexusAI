# NexusAI

An enterprise knowledge and compliance copilot for **Meridian Technologies**, a fictional technology consulting company. The platform will combine explicitly labeled synthetic internal records with authentic external sources and produce permission-aware answers with citations.

Bronze includes 33 current synthetic documents, one archived policy edition, and 15 official external sources. The Silver pipeline extracts their text and retains provenance, versions, and audience metadata. A local search command retrieves cited evidence from Silver.

## MVP scope

- 8 departments, 100 fictional employees, and 10 fictional clients.
- 33 synthetic internal documents and at least 10 authentic external documents. The current collection has 15 external sources.
- 50 evaluation questions and 4 permission roles.
- A basic RAG pipeline with source citations and access enforcement.

## Start here

- [Project context](docs/project_context.md): product scope and proposed stack.
- [Architecture](docs/architecture.md): repository layout and system boundaries.
- [Roadmap](docs/roadmap.md): phases and completion criteria.
- [Company data model](docs/company-data-model.md): canonical facts and validation rules.
- [Company dataset schema](schemas/company.schema.json): initial machine-readable contract.

The `docs/` directory is local documentation and is excluded from Git. These documentation links are available in the development workspace.

## Generate the fictional company

Use Python 3.11 or newer. Run from the repository root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pipelines.synthetic.company
python -m pipelines.synthetic.company --validate data/company/meridian.json
python -m unittest discover -s tests -v
```

The default seed is `42` and the explicit snapshot date is `2026-12-28`. Override them with `--seed` and `--as-of-date`; use `--output` for another destination. Generation replaces the selected output file. The same inputs produce identical JSON, without LLM calls or API credentials. Generated data is excluded from Git and can be recreated locally.

The snapshot includes 8 departments, 100 employees, 10 clients, 4 roles, and 12 fictional internal policy facts. Every entity is marked synthetic. Company country, headcounts, client industries, and policy statements are initial fictional design choices, not external regulatory findings. IDs remain stable across seed changes; names and hire dates can change. Role labels do not implement runtime authorization yet.

Validation covers JSON Schema (including dates), exact MVP counts, unique IDs and emails, references, reporting cycles, department ownership, and policy supersession.

## Generate the internal Bronze corpus

After generating the company snapshot, run:

```sh
python -m pipelines.synthetic.documents
python -m pipelines.synthetic.documents --validate
python -m unittest discover -s tests -v
```

The generator produces 33 current documents and one historical edition under `data/bronze/synthetic/`. The corpus includes five reference and policy drafts, three directories, and 25 fictional operational records. Each operational record describes the case, evidence, decision, outstanding questions, and related internal policy facts.

Start with `manifest.json`. Its `document_versions` list identifies current documents and its `historical_versions` list identifies archived editions. Each version directory contains `content.md` and `metadata.json`. The current AI policy links to its archived predecessor, which expired on the date the current policy took effect. Use `--company` and `--output` to override the defaults.

Documents use authored Markdown templates rendered locally. The metadata records source fact and entity references, access rules, and hashes for provenance. Some records are available to all employees and others require a specific role, department, or employee ID. The API applies these rules to the employee linked to the current session.

Same-version reruns preserve existing files. The generator rejects modifications to existing version files and publishes the manifest after all referenced files exist. It can still validate the original five-document manifests. Runtime LLM generation and additional document formats remain pending.

Local documentation: [document generation design](docs/document-generation.md) and [generated document review index](docs/generated-documents.md).

## Collect the external Bronze corpus

```sh
python -m pipelines.external.collect
python -m pipelines.external.collect --validate
```

The [source catalog](pipelines/external/sources.json) lists the 15 official publications. It records whether each source is a regulation, guidance, or vendor documentation. Downloads preserve the original PDF or HTML bytes in `data/bronze/external/`. The local manifest records the publication date and edition where available, the retrieval timestamp, both source and download URLs, and a SHA-256 checksum.

Use `--validate` to check the saved corpus offline. Use `--refresh` to download a new snapshot. Older originals are retained by checksum, and a failed refresh leaves the published manifest in place. The GDPR document is the original Official Journal edition, downloaded from the UK National Archives copy. The HIPAA sources are from a dated annual CFR edition. Use the recorded edition when citing them.

Running collection after adding catalog entries verifies previously collected originals and downloads the added sources. Use `--refresh` after intentionally replacing or removing an existing catalog entry.

## Ingest Bronze into Silver

After collecting external originals and generating the internal documents, run:

```sh
python -m pipelines.ingestion.silver
python -m pipelines.ingestion.silver --validate
```

Silver stores one JSON record per Bronze document version under `data/silver/`. The records preserve regulatory section identifiers and Microsoft Learn heading anchors when available, PDF page numbers, and Markdown source lines. The historical AI policy remains a distinct edition and each internal document retains its original access rules. The manifest flags identical normalized text while preserving separate records and permissions.

Ingestion runs offline and reuses unchanged records. It validates both Bronze manifests and replaces the Silver manifest after every source succeeds. PDF extraction uses the embedded text layer. Scanned PDFs require OCR before this pipeline can extract them. Silver prepares documents for retrieval, and access enforcement belongs in the retrieval layer.

## Search Silver

After ingesting Silver, run:

```sh
python -m pipelines.retrieval.search --employee emp_007 \
  'What approvals are required to upload confidential client data to external AI?'
```

The command returns JSON with relevant source excerpts and citations. Each citation identifies the source and version. It includes a page, heading, regulatory section, or Markdown line where the source parser captured one. When no passage meets the minimum keyword coverage, the command reports insufficient evidence. A result means the search found related text.

With **All sources** or **Company references**, both result modes look up names, counts, and lists directly from the cited directories. Try “Who are all our clients?”, “How many people work at Meridian?”, “Who leads Engineering?”, or “What can an admin see?” The Employee Directory contains names, IDs, job titles, and departments. The Company Directory contains client names, IDs, industries, and countries, along with department heads, access roles, and the company profile. The restricted Client Data Handling Policy contains account owners and data categories. The Project Directory contains 15 projects across 10 clients. Ask for all projects, projects open to join, projects not open to join, projects in progress, or projects for a specific client. With local Qwen enabled, unfamiliar project questions can use a structured lookup plan. Qwen classifies what to look up, and the server reads the results and computes counts from the cited roster.

Use `--source-type internal_policy` to search fictional policy or `--source-type regulation` to search regulatory sources. Use `--as-of YYYY-MM-DD` to test internal effective dates. An explicit date also limits external results to documents with a known publication date on or before that date. This is a publication filter and does not determine when a regulation applies. To open a returned citation, supply `--source DOCUMENT_ID VERSION_ID` with the same employee ID and, if used, the same date.

An explicit regulation section number or a named heading can use direct lookup in Silver. For example, ask about `45 CFR § 164.308` or `HIPAA administrative safeguards`. Direct lookup searches only structured regulation sections that are eligible for the query. A section that is missing from Silver is listed in `unmatched_section_references`; a neighboring section does not fill that gap. A subsection request can resolve to its parent section, which is the granularity currently stored in Silver. Use `--no-exact-sections` to compare with ranking alone.

The default search mode uses SQLite FTS5 and builds an in-memory index from documents the selected fictional employee can access. The source-opening command repeats the access check. The CLI accepts a test employee ID directly for local development. The HTTP API requires sign-in by default.

### Generate a cited answer

Install [Ollama](https://ollama.com/download) and run `OLLAMA_NO_CLOUD=1 ollama serve` in one terminal. In another terminal, download [Qwen3 4B](https://ollama.com/library/qwen3:4b) and try a question:

```sh
ollama pull qwen3:4b
python -m pipelines.retrieval.search --generate --employee emp_007 \
  --source-type internal_policy 'What approvals do external AI uploads require?'
```

The default answer provider sends the question and authorized excerpts to Ollama at `127.0.0.1:11434`. It requires no API key and incurs no per-request charges. With `--generate`, evidence checks apply even when the keyword ranker is selected. Retrieval calls the model only when it finds eligible evidence for the requested information. To opt into hosted generation, install `.[answers]`, set `OPENAI_API_KEY`, and add `--answer-provider openai`.

The app checks that each generated claim cites an excerpt supplied in the request and includes a quote that appears in that excerpt. It renders citation metadata locally and rejects the whole response if any citation fails validation. It also handles model refusals and incomplete responses. These checks verify the citation and quote. They do not prove that the model's paraphrase follows from the quote, so generated answer quality still needs a live evaluation. Tests use mocked API responses and can run without a key.

## Run the local HTTP API

```sh
python -m pip install -e '.[api]'
python -m pipelines.api.accounts init
python -m pipelines.api.accounts create myuser emp_007
python -m pipelines.api.server
```

The account command prompts for a password of at least four characters without putting it on the command line. Open `http://127.0.0.1:8000/docs` and use `POST /v1/session/login` with the new username and password. The browser keeps the session cookie for the other endpoints. The app binds to loopback. To serve HTTPS locally, supply both `--tls-cert` and `--tls-key`; session cookies then also use the Secure flag.

| Endpoint | Behavior |
| --- | --- |
| `GET /health` | Confirm the local API is running. |
| `POST /v1/session/login` | Sign in with a local username and password and set an HTTP-only cookie. |
| `GET /v1/session` | Return the employee tied to the current session. |
| `POST /v1/session/logout` | Revoke the current session and clear its cookie. |
| `POST /v1/search` | Search with a JSON body containing `question` and optional `as_of`, `source_type`, and `limit`. |
| `POST /v1/answers` | Accept the same JSON body and generate a cited answer when the server starts with `--enable-answers`. |
| `GET /v1/sources/{document_id}/{version_id}` | Open a version from a citation. Pass the same optional `as_of` date used for search. |

For fixture tests only, start with `python -m pipelines.api.server --fixture-identity` and use the employee header:

```sh
curl -sS http://127.0.0.1:8000/v1/search \
  -H 'Content-Type: application/json' \
  -H 'X-NexusAI-Employee: emp_007' \
  -d '{"question":"HIPAA administrative safeguards","source_type":"regulation","limit":1}'
```

With normal sign-in, the fixture header cannot select an employee. Roles and departments come from the company snapshot. The app checks account state and session expiry on each protected request. Use `python -m pipelines.api.accounts revoke myuser` to end all current sessions for an account, `disable myuser` to block further sign-ins, and `enable myuser` to restore sign-in. Use `python -m pipelines.api.accounts audit` to review local access outcomes. The identity database is ignored by Git. Audit events omit passwords, cookie values, and questions. Local accounts and audit storage are intended for development; enterprise SSO and deployment are separate work.

| Audience | Document access |
| --- | --- |
| Employee | Company-wide materials and restricted documents that explicitly allow the employee or their department. |
| Manager or Compliance | Employee access plus restricted documents that allow the corresponding role. |
| Admin | Access granted by the employee's roles, department, and ID. Admin membership carries no automatic access to confidential documents. |

All roles sign in on the same page. The 100 generated employee IDs represent fictional identities. The account CLI provisions a username against an existing identity, with no default credentials for privileged roles. In the default seed, `emp_001` is a manager, `emp_047` has Compliance access, and `emp_032` has the Admin role.

Use `--mode hybrid`, `--mode reranked`, or `--mode rewritten` to start the API with the corresponding local models already downloaded. For Qwen3 4B, start Ollama as shown above and run `python -m pipelines.api.server --port 8001 --enable-answers`. Use `--ollama-port` if Ollama is listening on a different local port. Denied and missing source versions return the same response. An insufficient-evidence result is a successful request, while a disabled or unavailable provider returns a service error.

Install `.[api,test,answers,semantic]` to run all local tests with `python -m unittest discover -s tests -v`. The HTTP cases cover session expiry and revocation, identity spoofing, independent and concurrent employee requests, historical cutovers, malformed and oversized JSON, damaged records, provider failures, and citation validation. Answer provider tests use mocks and do not call OpenAI.

### Try local hybrid search

```sh
python -m pip install -e '.[semantic]'
python -m pipelines.retrieval.minilm
python -m pipelines.retrieval.search --mode hybrid --employee emp_007 \
  --source-type internal_policy 'When someone quits, who takes away their system permissions?'
```

Hybrid mode combines SQLite keyword ranks with cosine similarity from a pinned ONNX build of `sentence-transformers/all-MiniLM-L6-v2`. Downloading the model requires network access. Inference runs locally and needs no API key. The first run computes passage vectors for eligible versions and stores them in `data/gold/minilm/`. Later runs reuse that cache. Both rankers receive the same passages after permission and effective-date checks. Source opening uses the same rules as keyword mode.

Hybrid search also checks for certain types of required evidence before ranking. A named client case requires a matching client record. Questions about an individual leave balance or an approved AI vendor inventory require a section explicitly tagged for that fact. The current corpus has neither type of section. General leave entitlement and AI approval policy questions still search the corresponding policies. These rules cover specific question types and cannot verify that an arbitrary passage answers an arbitrary question.

## Run the web workspace

With the NexusAI API running on port **8001**, start the frontend in a second terminal from the repository root:

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open `http://127.0.0.1:5173` and sign in with your existing NexusAI account. Search all sources or narrow by type and date, then use **Open source** to see the highlighted cited section. The workspace defaults to local source excerpts. **Generated answer** uses Qwen3 4B when Ollama is running and the API has started with `--enable-answers`.

The development server proxies API requests on the same browser origin so sign-in cookies work. If the API uses a different loopback port, set `NEXUSAI_API_URL` before starting Vite. To serve the built frontend and API from one process, run:

```sh
npm --prefix frontend run build
python -m pipelines.api.server --port 8001 --web-dir frontend/dist
```

Use this one-process setup instead of an existing server on the same port. Browser tests can use the Playwright Chromium download or installed Chrome:

```sh
NEXUSAI_BROWSER_CHANNEL=chrome npm --prefix frontend test
```

The browser suite covers sign-in, expired sessions, search, source dates, citation viewing, disabled synthesis, and a phone-sized layout. Generated answers are covered with test responses. Conversation history, document administration, enterprise SSO, and deployment testing are future work.

## Run the retrieval benchmark

```sh
python -m pipelines.evaluation.benchmark --k 3
python -m pipelines.evaluation.benchmark --mode hybrid --k 3
```

The [18 labeled cases](evals/retrieval_cases.json) include direct policy questions, paraphrases, questions requiring two sources, restricted records, an effective-date boundary, and questions with missing evidence. Each answerable case identifies the expected source and, where relevant, the passage or section that supports it. The runner also checks that cited excerpts can be opened by the test employee and probes direct access to versions expected to be unavailable.

Document recall measures how often the expected source appears in the top results. Evidence recall also requires a matching passage or locator. Both average over the answerable cases, with partial credit for cases that require several sources. Evidence MRR measures how early the first expected passage appears. Abstention and access checks are counted separately.

The initial keyword run on 46 Silver versions passed 12 of 18 cases. At three results, document recall was 79.2%, evidence recall was 58.3%, and evidence MRR was 0.528. It correctly abstained on five of six cases, and none of the cases exposed a forbidden record or edition. These are development results from the small annotated set. The JSON report defaults to `data/evals/keyword-baseline.json` and records the exact case set, corpus, company snapshot, and rank cutoff used.

On the original 18 cases, hybrid search found 70.8% of expected supporting passages and scored 0.653 evidence MRR. Adding the evidence checks increased the pass count from 10 to 14 and correct abstentions from two to six out of six, with the same evidence recall. The eight separate follow-up questions passed six cases and correctly abstained on four out of five. The remaining misses concern an unavailable insurance premium and an incorrect regulation section. Neither run exposed a forbidden record or edition. Keyword remains the default. The hybrid report defaults to `data/evals/hybrid-baseline.json` and includes the model revision and ranking settings.

Run the separate follow-up cases with:

```sh
python -m pipelines.evaluation.benchmark --mode hybrid \
  --cases evals/evidence_gate_holdout.json \
  --output data/evals/hybrid-evidence-gate-holdout.json
```

### Stage 6 evaluation

The [50-question suite](evals/stage6_cases.json) combines the first 18 questions, eight follow-ups, and 24 additional cases. Each case has an expected answer or reason to abstain, a fixture identity, and source or edition expectations where applicable. The runner verifies all 43 expected evidence references against Silver before scoring. It measures document and passage recall, first relevant citation rank, abstention, access and edition checks, and local search latency.

```sh
python -m pipelines.evaluation.benchmark --cases evals/stage6_cases.json \
  --mode keyword --output data/evals/stage6-keyword.json
```

Change the mode and filename to compare hybrid and reranked search on the same snapshot. In the recorded top-three run on 46 Silver versions:

| Mode | Cases passed | Evidence recall | Evidence MRR | Correct abstentions | Median search |
| --- | ---: | ---: | ---: | ---: | ---: |
| Keyword | 37/50 | 65.6% | 0.635 | 16/18 | 9.6 ms |
| Hybrid | 36/50 | 68.8% | 0.682 | 15/18 | 12.3 ms |
| Reranked | 39/50 | 78.1% | 0.766 | 15/18 | 24.1 ms |

There were zero access or edition violations in all three runs. Latencies describe these local runs, and retrieval incurred no external API charges. The suite includes cases used during development, so these results are a baseline for this corpus rather than a held-out quality estimate. Keyword remains the default.

To measure live synthesis, start Ollama, pull `qwen3:4b`, and run:

```sh
python -m pipelines.evaluation.answers --live --mode hybrid
```

The runner checks evidence before sending any excerpts. It records answer or abstention status, citation coverage and integrity, latency, and token usage. Local Qwen has zero API fees. For `--answer-provider openai`, provide `--input-rate` and `--output-rate` in USD per million tokens to estimate cost, with an optional `--cached-input-rate`. The report includes each answer, its citations, and the expected facts. A reviewer sets each `human_review.verdict` to `correct` or `incorrect` after checking the answer and its support. Leave cases that have not been reviewed as `null`. Summarize those verdicts with:

```sh
python -m pipelines.evaluation.answers --grade-report data/evals/stage6-live-answers.json
```

The automated citation checks verify that the quoted evidence exists. Reviewers assess whether each claim follows from its evidence.

### Try passage reranking

```sh
python -m pipelines.retrieval.rerank
python -m pipelines.retrieval.search --mode reranked --employee emp_007 \
  --source-type regulation 'HIPAA technical safeguards'
python -m pipelines.evaluation.benchmark --mode reranked --k 3
```

This optional mode uses the same local dependencies and embedding files as hybrid search. It downloads a separate pinned MS MARCO MiniLM CrossEncoder, then scores up to 40 hybrid candidates with a cap of six passages per document version. Both permission and evidence checks happen before scoring. The reranker changes passage order; the scores measure relevance and the existing evidence rules still decide which passages qualify.

Before direct section lookup, reranking passed 13 of the 18 development cases and found 62.5% of expected passages in the top three, compared with 14 passes and 70.8% for hybrid. Both abstained correctly on six of six and passed six of eight separate follow-up cases. With direct section lookup, both modes passed 14 development cases and seven follow-up cases. The unresolved follow-up asks for an employee health insurance premium that the corpus does not supply. Reranking remains opt-in. Run the benchmark with `--no-exact-sections` to reproduce the ranking-only comparison.

### Stage 7 query rewriting

```sh
python -m pipelines.retrieval.search --mode rewritten --employee emp_007 \
  --source-type internal_policy 'Do I need my boss to sign off before buying gear that costs 650 dollars?'
python -m pipelines.evaluation.benchmark --mode rewritten --cases evals/stage6_cases.json \
  --output data/evals/stage7-rewritten.json
```

The rewritten mode uses the local embedding and reranking models already installed for reranked search. It adds one alternate query when a phrase maps to Meridian's policy vocabulary. The alternate keyword results get a lower weight than the original search signals. If the alternate query finds matches, its wording also guides reranking. Exact regulation lookups bypass rewriting. The original question still determines permissions, date and case scope, evidence requirements, and the question sent to the optional answer model.

On the unchanged 50-case suite, rewritten search passed 40 cases, compared with 39 for reranked search. Supporting evidence recall rose from 78.1% to 81.3%, and both abstained correctly on 15 of 18 cases. The eight [query rewrite follow-ups](evals/query_rewrite_followup.json) passed 8 of 8 with rewriting and 7 of 8 without it. There were no access or edition violations. The rules apply to a small set of English phrases and these are development results. Rewritten search is opt-in.
