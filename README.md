# NexusAI

An enterprise knowledge and compliance copilot for **Meridian Technologies**, a fictional technology consulting company. The platform will combine explicitly labeled synthetic internal records with authentic external sources and produce permission-aware answers with citations.

The company foundation and the 30-document internal Bronze corpus are implemented. The corpus includes one archived policy edition. External source collection and Bronze-to-Silver ingestion are the next stages.

## MVP scope

- 8 departments, 100 fictional employees, and 10 fictional clients.
- 30 synthetic internal documents and 10 authentic external documents.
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

The generator produces 30 current documents and one historical edition under `data/bronze/synthetic/`. The corpus includes five reference and policy drafts and 25 fictional operational records. Each operational record describes the case, evidence, decision, outstanding questions, and related internal policy facts.

Start with `manifest.json`. Its `document_versions` list identifies current documents and its `historical_versions` list identifies archived editions. Each version directory contains `content.md` and `metadata.json`. The current AI policy links to its archived predecessor, which expired on the date the current policy took effect. Use `--company` and `--output` to override the defaults.

Documents use authored Markdown templates rendered locally. The metadata records source fact and entity references, access rules, and hashes for provenance. Some records are available to all employees and others require a specific role, department, or employee ID. The permission helper exercises these rules against company fixture identities. Runtime authentication and access-filtered retrieval are future stages.

Same-version reruns preserve existing files. The generator rejects modifications to existing version files and publishes the manifest after all referenced files exist. It can still validate the original five-document manifests. Runtime LLM generation and additional document formats remain pending.

Local documentation: [document generation design](docs/document-generation.md) and [generated document review index](docs/generated-documents.md).
