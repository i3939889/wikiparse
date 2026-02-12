from __future__ import annotations

import argparse
import bz2
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
import xml.etree.ElementTree as ET

from dotenv import load_dotenv

from extractors import extract_rule_birth_place, extract_rule_dob, is_person_page
from llm_client import LLMClient


@dataclass
class Config:
    input_file: Path
    output_file: Path
    state_file: Path
    mode: str
    base_output: Path | None
    wiki_id: str
    max_pages: int | None
    disable_llm: bool
    llm_retries: int
    llm_workers: int
    http_timeout_seconds: int
    llm_timeout_seconds: int
    log_every: int
    vllm_base_url: str
    vllm_api_key: str
    vllm_model: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract DOB and birth_place from wiki dump")
    parser.add_argument("--input", dest="input_file", default=None, help="Path to .xml.bz2 dump")
    parser.add_argument("--output", dest="output_file", default=None)
    parser.add_argument("--state-file", dest="state_file", default=None)
    parser.add_argument("--mode", choices=("full", "update"), default="full")
    parser.add_argument("--base-output", dest="base_output", default=None, help="Previous full output jsonl for update mode")
    parser.add_argument("--wiki-id", dest="wiki_id", default=None, help="Wiki id, e.g. zhwiki")
    parser.add_argument("--max-pages", dest="max_pages", type=int, default=None)
    parser.add_argument("--disable-llm", action="store_true")
    parser.add_argument("--llm-retries", type=int, default=2)
    parser.add_argument("--llm-workers", type=int, default=None, help="Number of LLM fallback worker threads")
    parser.add_argument("--log-every", type=int, default=200)
    return parser.parse_args()


def infer_wiki_id(input_file: Path) -> str:
    stem = input_file.name
    if "-" in stem:
        return stem.split("-", 1)[0]
    return "wiki"


def resolve_config(args: argparse.Namespace) -> Config:
    load_dotenv()

    if args.input_file:
        input_file = Path(args.input_file)
    else:
        candidates = sorted(Path("data").glob("*.xml.bz2"))
        if not candidates:
            raise FileNotFoundError("No .xml.bz2 found under data/")
        input_file = candidates[0]

    wiki_id = args.wiki_id or infer_wiki_id(input_file)

    if args.output_file:
        output_file = Path(args.output_file)
    elif args.mode == "update":
        output_file = Path(f"output/{wiki_id}_update_delta.jsonl")
    else:
        output_file = Path(f"output/{wiki_id}_dob_birthplace.jsonl")

    if args.state_file:
        state_file = Path(args.state_file)
    elif args.mode == "update":
        state_file = Path(f"output/{wiki_id}_update_state.json")
    else:
        state_file = Path(f"output/{wiki_id}_state.json")

    base_output = Path(args.base_output) if args.base_output else None
    if args.mode == "update" and base_output is None:
        raise ValueError("--base-output is required in update mode")

    return Config(
        input_file=input_file,
        output_file=output_file,
        state_file=state_file,
        mode=args.mode,
        base_output=base_output,
        wiki_id=wiki_id,
        max_pages=args.max_pages,
        disable_llm=args.disable_llm,
        llm_retries=max(0, int(args.llm_retries)),
        llm_workers=max(1, int(args.llm_workers if args.llm_workers is not None else os.getenv("LLM_WORKERS", "1"))),
        log_every=max(1, int(args.log_every)),
        http_timeout_seconds=int(os.getenv("HTTP_TIMEOUT_SECONDS", "30")),
        llm_timeout_seconds=int(os.getenv("LLM_TIMEOUT_SECONDS", "60")),
        vllm_base_url=os.getenv("VLLM_BASE_URL", "http://127.0.0.1:8000/v1"),
        vllm_api_key=os.getenv("VLLM_API_KEY", ""),
        vllm_model=os.getenv("VLLM_MODEL", "openai/gpt-oss-20b"),
    )


def strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def iter_pages_bz2(path: Path) -> Iterable[dict]:
    with bz2.open(path, "rb") as fh:
        context = ET.iterparse(fh, events=("end",))
        for event, elem in context:
            if event != "end" or strip_ns(elem.tag) != "page":
                continue

            title = ""
            ns = ""
            pageid = ""
            rev_id = ""
            text = ""
            redirect = False

            for child in elem:
                t = strip_ns(child.tag)
                if t == "title":
                    title = child.text or ""
                elif t == "ns":
                    ns = child.text or ""
                elif t == "id" and not pageid:
                    pageid = child.text or ""
                elif t == "redirect":
                    redirect = True
                elif t == "revision":
                    for rev_child in child:
                        rev_tag = strip_ns(rev_child.tag)
                        if rev_tag == "id" and not rev_id:
                            rev_id = rev_child.text or ""
                        elif rev_tag == "text":
                            text = rev_child.text or ""

            yield {
                "pageid": pageid,
                "rev_id": rev_id,
                "title": title,
                "ns": ns,
                "redirect": redirect,
                "text": text,
            }

            elem.clear()


def read_seen_pageids(output_file: Path) -> set[str]:
    seen: set[str] = set()
    if not output_file.exists():
        return seen

    with output_file.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            pageid = str(obj.get("pageid", "")).strip()
            if pageid:
                seen.add(pageid)
    return seen


def load_base_index(base_output: Path) -> dict[str, dict]:
    index: dict[str, dict] = {}
    if not base_output.exists():
        return index

    with base_output.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            pageid = str(obj.get("pageid") or "").strip()
            if pageid:
                index[pageid] = obj
    return index


def _int_or_none(v) -> int | None:
    try:
        if v is None or v == "":
            return None
        return int(v)
    except Exception:
        return None


def should_process_update(pageid: str, rev_id: str, old: dict | None) -> bool:
    if old is None:
        return True

    old_status = old.get("status")
    old_birth_place = old.get("birth_place")
    if old_status != "success":
        return True
    if old_birth_place in (None, ""):
        return True

    new_rev = _int_or_none(rev_id)
    old_rev = _int_or_none(old.get("rev_id"))
    if new_rev is not None and old_rev is not None and new_rev > old_rev:
        return True

    return False


def write_state(state_file: Path, payload: dict) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def run_llm_task(
    llm_client: LLMClient,
    title: str,
    wikitext: str,
    need_dob: bool,
    need_birth_place: bool,
    llm_retries: int,
):
    return llm_client.extract_profile(
        title=title,
        wikitext=wikitext,
        need_dob=need_dob,
        need_birth_place=need_birth_place,
        max_retries=llm_retries,
    )


def run(config: Config) -> None:
    if not config.input_file.exists():
        raise FileNotFoundError(f"Input file not found: {config.input_file}")

    if config.mode == "update" and (config.base_output is None or not config.base_output.exists()):
        raise FileNotFoundError(f"Base output not found: {config.base_output}")

    config.output_file.parent.mkdir(parents=True, exist_ok=True)
    seen_pageids = read_seen_pageids(config.output_file)
    base_index = load_base_index(config.base_output) if config.mode == "update" and config.base_output else {}

    llm_client = None
    if not config.disable_llm:
        llm_client = LLMClient(
            base_url=config.vllm_base_url,
            model=config.vllm_model,
            api_key=config.vllm_api_key,
            timeout_seconds=config.llm_timeout_seconds,
        )

    total_pages = 0
    eligible_pages = 0
    written_records = 0
    dropped_non_person = 0
    skipped_seen = 0
    skipped_up_to_date = 0

    with config.output_file.open("a", encoding="utf-8") as out:
        def write_record(record: dict, pageid: str, title: str, rev_id: str) -> None:
            nonlocal written_records
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            written_records += 1

            if pageid:
                seen_pageids.add(pageid)

            write_state(
                config.state_file,
                {
                    "mode": config.mode,
                    "wiki_id": config.wiki_id,
                    "input_file": str(config.input_file),
                    "base_output": str(config.base_output) if config.base_output else None,
                    "total_pages": total_pages,
                    "eligible_pages": eligible_pages,
                    "written_records": written_records,
                    "dropped_non_person": dropped_non_person,
                    "skipped_seen": skipped_seen,
                    "skipped_up_to_date": skipped_up_to_date,
                    "last_pageid": pageid or None,
                    "last_rev_id": rev_id or None,
                    "last_title": title,
                    "updated_at": now_iso(),
                },
            )

            if written_records % config.log_every == 0:
                print(
                    f"[progress] mode={config.mode} written={written_records} eligible={eligible_pages} "
                    f"dropped_non_person={dropped_non_person} skipped_seen={skipped_seen} "
                    f"skipped_up_to_date={skipped_up_to_date}"
                )

        def max_reached() -> bool:
            return config.max_pages is not None and written_records >= config.max_pages

        executor = ThreadPoolExecutor(max_workers=config.llm_workers) if llm_client and config.llm_workers > 1 else None
        pending: dict[Future, dict] = {}
        max_in_flight = max(2, config.llm_workers * 4)

        def drain_pending(block: bool) -> bool:
            if not pending:
                return False

            if block:
                done, _ = wait(set(pending.keys()), return_when=FIRST_COMPLETED)
            else:
                done = {f for f in list(pending.keys()) if f.done()}

            for future in done:
                meta = pending.pop(future)
                pageid = meta["pageid"]
                rev_id = meta["rev_id"]
                title = meta["title"]
                source = meta["source"]
                evidence = meta["evidence"]
                birth_place = meta["birth_place"]
                birth_place_source = meta["birth_place_source"]
                birth_place_evidence = meta["birth_place_evidence"]
                notes = meta["notes"]
                dob = meta["dob"]
                precision = meta["precision"]
                attempts_rule = meta["attempts_rule"]
                need_dob = meta["need_dob"]

                attempts_llm = 0
                status = "success" if dob else "failed"

                try:
                    llm = future.result()
                    attempts_llm = llm.attempts
                    if llm.dob is not None:
                        dob = llm.dob
                        precision = llm.precision
                        source = "llm"
                        evidence = llm.evidence
                        status = "success"
                        if need_dob:
                            notes = llm.notes
                    else:
                        if need_dob:
                            status = "failed"
                            notes = llm.notes or "dob_not_found"

                    if llm.birth_place is not None:
                        birth_place = llm.birth_place
                        birth_place_source = "llm"
                        birth_place_evidence = llm.birth_place_evidence
                except Exception:
                    if need_dob:
                        status = "failed"
                        notes = "llm_unexpected_error"

                record = {
                    "wiki": config.wiki_id,
                    "pageid": pageid or None,
                    "rev_id": rev_id or None,
                    "title": title,
                    "dob": dob,
                    "precision": precision,
                    "source": source,
                    "evidence": evidence,
                    "birth_place": birth_place,
                    "birth_place_source": birth_place_source,
                    "birth_place_evidence": birth_place_evidence,
                    "status": status,
                    "notes": notes,
                    "attempts_rule": attempts_rule,
                    "attempts_llm": attempts_llm,
                    "updated_at": now_iso(),
                }
                write_record(record=record, pageid=pageid, title=title, rev_id=rev_id)
                if max_reached():
                    return True
            return False

        for page in iter_pages_bz2(config.input_file):
            if max_reached():
                break

            total_pages += 1

            if page["ns"] != "0" or page["redirect"]:
                continue

            eligible_pages += 1
            pageid = str(page["pageid"] or "").strip()
            rev_id = str(page["rev_id"] or "").strip()

            if pageid and pageid in seen_pageids:
                skipped_seen += 1
                continue

            if config.mode == "update":
                old = base_index.get(pageid) if pageid else None
                if not should_process_update(pageid=pageid, rev_id=rev_id, old=old):
                    skipped_up_to_date += 1
                    continue

            title = page["title"]
            text = page["text"]

            if not is_person_page(title=title, wikitext=text):
                dropped_non_person += 1
                continue

            rule = extract_rule_dob(text)
            place_rule = extract_rule_birth_place(text)
            attempts_rule = 1
            attempts_llm = 0

            dob = rule.dob
            precision = rule.precision
            source = rule.source
            evidence = rule.evidence
            birth_place = place_rule.birth_place
            birth_place_source = place_rule.source
            birth_place_evidence = place_rule.evidence
            status = "success" if rule.dob else "failed"
            notes = rule.notes

            need_dob = rule.dob is None
            need_birth_place = place_rule.birth_place is None

            if (need_dob or need_birth_place) and llm_client is not None:
                if executor is None:
                    llm = llm_client.extract_profile(
                        title=title,
                        wikitext=text,
                        need_dob=need_dob,
                        need_birth_place=need_birth_place,
                        max_retries=config.llm_retries,
                    )
                    attempts_llm = llm.attempts
                    if llm.dob is not None:
                        dob = llm.dob
                        precision = llm.precision
                        source = "llm"
                        evidence = llm.evidence
                        status = "success"
                        if need_dob:
                            notes = llm.notes
                    else:
                        if need_dob:
                            status = "failed"
                            notes = llm.notes or "dob_not_found"

                    if llm.birth_place is not None:
                        birth_place = llm.birth_place
                        birth_place_source = "llm"
                        birth_place_evidence = llm.birth_place_evidence

                    record = {
                        "wiki": config.wiki_id,
                        "pageid": pageid or None,
                        "rev_id": rev_id or None,
                        "title": title,
                        "dob": dob,
                        "precision": precision,
                        "source": source,
                        "evidence": evidence,
                        "birth_place": birth_place,
                        "birth_place_source": birth_place_source,
                        "birth_place_evidence": birth_place_evidence,
                        "status": status,
                        "notes": notes,
                        "attempts_rule": attempts_rule,
                        "attempts_llm": attempts_llm,
                        "updated_at": now_iso(),
                    }
                    write_record(record=record, pageid=pageid, title=title, rev_id=rev_id)
                else:
                    fut = executor.submit(
                        run_llm_task,
                        llm_client,
                        title,
                        text,
                        need_dob,
                        need_birth_place,
                        config.llm_retries,
                    )
                    pending[fut] = {
                        "pageid": pageid,
                        "rev_id": rev_id,
                        "title": title,
                        "dob": dob,
                        "precision": precision,
                        "source": source,
                        "evidence": evidence,
                        "birth_place": birth_place,
                        "birth_place_source": birth_place_source,
                        "birth_place_evidence": birth_place_evidence,
                        "notes": notes,
                        "attempts_rule": attempts_rule,
                        "need_dob": need_dob,
                    }
                    if len(pending) >= max_in_flight and drain_pending(block=True):
                        break
            else:
                record = {
                    "wiki": config.wiki_id,
                    "pageid": pageid or None,
                    "rev_id": rev_id or None,
                    "title": title,
                    "dob": dob,
                    "precision": precision,
                    "source": source,
                    "evidence": evidence,
                    "birth_place": birth_place,
                    "birth_place_source": birth_place_source,
                    "birth_place_evidence": birth_place_evidence,
                    "status": status,
                    "notes": notes,
                    "attempts_rule": attempts_rule,
                    "attempts_llm": attempts_llm,
                    "updated_at": now_iso(),
                }
                write_record(record=record, pageid=pageid, title=title, rev_id=rev_id)

            if executor is not None and pending:
                if drain_pending(block=False):
                    break

        if executor is not None:
            while pending and not max_reached():
                if drain_pending(block=True):
                    break

            if pending:
                for fut in pending:
                    fut.cancel()
            executor.shutdown(wait=False, cancel_futures=True)

    summary = {
        "mode": config.mode,
        "wiki_id": config.wiki_id,
        "input_file": str(config.input_file),
        "base_output": str(config.base_output) if config.base_output else None,
        "total_pages": total_pages,
        "eligible_pages": eligible_pages,
        "written_records": written_records,
        "dropped_non_person": dropped_non_person,
        "skipped_seen": skipped_seen,
        "skipped_up_to_date": skipped_up_to_date,
        "output_file": str(config.output_file),
        "state_file": str(config.state_file),
        "finished_at": now_iso(),
    }
    write_state(config.state_file, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main() -> None:
    args = parse_args()
    config = resolve_config(args)
    run(config)


if __name__ == "__main__":
    main()
