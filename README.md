# FamilyLifeOS

Running an Indian household means bills, medicines, documents, school dates and an elderly parent's appointments, spread across a dozen apps that each know one person. FamilyLifeOS is a design for one assistant that serves the whole family and never pays a bill or shares a record without a person saying yes.

It is built on India's public digital infrastructure (Account Aggregator, BBPS, ABHA/ABDM, DigiLocker, ONDC and Bhashini). A supervisor plans each request and hands it to a specialist module, and strict rules cover consent, payments and who may see what.

**It is not an app you can use yet.** It connects to no real bank, biller or hospital, and the family in its examples is made up.

**Status:** specifications, plans and one runnable demo of the database design; no product code yet. Portfolio-first scope: the kernel and one end-to-end bill-payment slice against DPI simulators, then a second slice for a managed profile's medication reminders. Where the project stands today: [project tracker → Current state](docs/PROJECT_TRACKER.md). What is being worked on: the [project board](https://github.com/users/shantanu2209/projects/2).

## Run it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and a running Docker. uv fetches Python 3.12 by itself.

```sh
git clone https://github.com/shantanu2209/FamilyLifeOS.git
cd FamilyLifeOS
uv run python -m familylifeos.devtools demo
```

The demo starts a throwaway PostgreSQL 15, builds the database from the SQL printed in the [Data Model](docs/specs/Data_Model_Schema.md), shows a made-up family and who may see what, then edits a logged payment to show the audit check catching it. `uv run pytest` runs the tests.

### Tested on

| System | uv | Container runtime | Date | Result |
|---|---|---|---|---|
| macOS 27.2.1 (Apple Silicon, arm64) | 0.5.9 | Docker Desktop 4.103.0 (Engine 29.10.2) | 2027-01-02 | Demo successful; 55 tests passed |

On macOS, start Docker Desktop and wait until the Docker Engine is running before executing the demo or tests. Verify connectivity with `docker info`. The first run may take longer while the PostgreSQL 15 image is downloaded.

## Take part

[CONTRIBUTING.md](CONTRIBUTING.md) says what helps today and how to send a change. You don't need to read the specs first, and you don't need to write code.

## How the project works

Work on the core starts with [AGENTS.md](AGENTS.md): the reading order, the non-negotiable invariants, the technology decisions and the known gaps. [coordination/README.md](coordination/README.md) is the working protocol for issues, branches and reviews.

## Documents

[docs/INDEX.md](docs/INDEX.md) lists every document with its version, state and last change. It is generated from the documents' own headers, so it is the one list that cannot drift. Starting points:

| For | Read |
|---|---|
| What the product is and why | [Master Context](docs/strategy/Master_Context.md), [Core PRD](docs/strategy/PRD_FamilyLifeOS_Core.md) |
| How it must behave | [docs/specs/](docs/specs/) and [docs/runbooks/](docs/runbooks/), starting with the [Data Model](docs/specs/Data_Model_Schema.md) |
| The order of work | [Roadmap](docs/strategy/Roadmap.md) (phases, gates, milestones) and [Execution Plan](docs/Execution_Plan.md) (work packages) |
| Decisions, open gaps, the Build Gate | [Project tracker](docs/PROJECT_TRACKER.md) |
| How the agents work together | [coordination/README.md](coordination/README.md), [STATUS](coordination/STATUS.md) |
| Setting up a machine | [Workstation setup](docs/reference/Workstation_Setup.md) |

All foundational documents are in the repository as of 2026-09-16; the Core PRD, Supervisor State Machine spec, NFR spec and Vision Parking Lot were recovered from the claude.ai project. The only referenced document not yet written is the Security Threat Model. See AGENTS.md §3.1.

## Tools

`tools/docx2md.py` converts a Word document to Markdown (headings, lists, tables, code boxes as fenced blocks, callouts as quotes). It is what produced the files under `docs/` and is the way to bring any future Word document into the repository. Standard library only, no dependencies.

`tools/agent-local.ps1` and `tools/codex-config.example.toml` are an optional manual harness for running a local Ollama model through Codex CLI. Local models are not part of the agent roster; Gemini orchestrates them inside Antigravity (AGENTS.md §6). What to install on the PC: [docs/reference/Workstation_Setup.md](docs/reference/Workstation_Setup.md).

`tools/docs_index.py`, `tools/living_docs_check.py` and `tools/board_sync.py` keep the living documents honest: the first generates `docs/INDEX.md`, the second fails the build when status or plans are duplicated or go stale, the third sets the project board from issue state and labels.

## Licence

Copyright 2026 Shantanu Chaudhary. The code and documents here are under the [Apache License 2.0](LICENSE): you may use, change and share them, commercially too, if you keep the notices.

Every module stays free. Payment approval, consent, the audit log and safety alerts also stay free, always: they protect every family and will never be premium. Premium features may come later as separate additions, and nothing in this repository will depend on them.

## Archive

`archive/` (not in this repository; it lives only on the founder's machine and is gitignored) holds every file as it was before the September 2026 consolidation: the Word documents, superseded spec versions, duplicate text exports, AI review notes and the raw claude.ai exports. Everything current was carried into `docs/`.
