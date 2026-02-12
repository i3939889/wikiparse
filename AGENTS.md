# AGENTS.md

This file defines repository-level operating rules for coding agents working in this project.

## Scope
- Applies to the whole repository unless a deeper `AGENTS.md` overrides it.

## Mission
- Build a stable, resumable pipeline to extract DOB from Chinese Wikipedia dump pages.
- Stability and recoverability are more important than peak throughput.

## Core Constraints
- Parse dump by streaming (`.xml.bz2`), do not load full dump into memory.
- Read dump files from repository `data/` directory.
- Process only pages with `ns=0`; skip redirects.
- Perform person detection before DOB extraction, and drop non-person pages from output.
- Use rule-based extraction first; call LLM only as fallback.
- LLM output must be strict JSON and must not guess unknown DOB.
- Persist every processed record quickly (batch-small or per-record) for resume safety.

## Accepted DOB Format
- `YYYY-MM-DD`, `YYYY-MM`, `YYYY`, or `null`.
- Precision must match value: `day`, `month`, `year`, or `null`.

## Evidence and Validation
- Store an evidence snippet for each extracted DOB.
- Evidence must include at least the extracted year string when DOB is not null.
- Use `status=success|failed` only.
- Put details in `notes` (e.g. `dob_not_found`, parse errors).

## LLM Endpoint Defaults
- Base URL: `http://127.0.0.1:8000/v1`
- Model: `openai/gpt-oss-20b`
- Read from env vars first: `VLLM_BASE_URL`, `VLLM_API_KEY`, `VLLM_MODEL`.

## Suggested Output Schema
- `wiki`, `pageid`, `rev_id`, `title`, `dob`, `precision`, `source`, `evidence`, `birth_place`, `birth_place_source`, `birth_place_evidence`, `status`, `notes`, `attempts_rule`, `attempts_llm`, `updated_at`.

## Engineering Preferences
- Use Python + `uv` for dependency management and execution.
- Use `python-dotenv` for `.env` loading; prefer OS env vars over `.env` when both exist.
- Typical workflow is SMB-mounted project for editing and SSH on remote host for execution.
- Prefer explicit checkpoints and deterministic retry behavior.
- Add tests for parser edge cases and DOB normalization.
- Keep logs structured and resumable-state friendly.

## Non-goals
- Do not optimize prematurely for maximum speed.
- Do not broaden scope beyond DOB extraction unless explicitly requested.
