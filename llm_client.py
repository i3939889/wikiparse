from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

from extractors import validate_dob


@dataclass
class LLMResult:
    dob: Optional[str]
    precision: Optional[str]
    evidence: Optional[str]
    notes: str
    attempts: int


class LLMClient:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout_seconds: int = 60):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def extract_dob(self, title: str, wikitext: str, max_retries: int = 2) -> LLMResult:
        snippet = self._build_snippet(wikitext)
        attempts = 0
        last_error = "dob_not_found"

        for _ in range(max_retries + 1):
            attempts += 1
            try:
                payload = self._build_payload(title=title, snippet=snippet)
                raw = self._post_json(payload)
                parsed = self._parse_response(raw)
                if validate_dob(parsed.get("dob"), parsed.get("precision")):
                    if parsed.get("dob") is None:
                        note = "llm_no_dob"
                    else:
                        note = "llm_dob_found"
                    return LLMResult(
                        dob=parsed.get("dob"),
                        precision=parsed.get("precision"),
                        evidence=parsed.get("evidence"),
                        notes=note,
                        attempts=attempts,
                    )
                last_error = "llm_invalid_schema"
            except urllib.error.HTTPError as e:
                last_error = f"llm_http_{e.code}"
            except urllib.error.URLError:
                last_error = "llm_network_error"
            except json.JSONDecodeError:
                last_error = "llm_json_decode_error"
            except Exception:
                last_error = "llm_unexpected_error"

        return LLMResult(dob=None, precision=None, evidence=None, notes=last_error, attempts=attempts)

    def _build_payload(self, title: str, snippet: str) -> dict:
        system = (
            "You extract date of birth from Chinese wiki text. "
            "Return JSON only with keys: dob, precision, evidence, notes. "
            "dob must be YYYY or YYYY-MM or YYYY-MM-DD or null. "
            "precision must be year/month/day/null. Never guess. "
            "Set notes to one of: llm_dob_found, llm_no_dob. "
            "No markdown. No explanation. Output must be one JSON object."
        )
        user = (
            f"title: {title}\n"
            f"snippet:\n{snippet}\n\n"
            "Output JSON only."
        )
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }

    def _post_json(self, payload: dict) -> dict:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url=f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}),
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _parse_response(self, payload: dict) -> dict:
        content = payload["choices"][0]["message"]["content"]
        obj = self._extract_json(content)

        dob = obj.get("dob")
        precision = obj.get("precision")
        evidence = obj.get("evidence")
        notes = obj.get("notes")

        if dob in ("", "null"):
            dob = None
        if precision in ("", "null"):
            precision = None

        if isinstance(dob, str):
            dob = dob.strip()
        if isinstance(precision, str):
            precision = precision.strip().lower()
        if isinstance(evidence, str):
            evidence = evidence.strip()[:240]
        if isinstance(notes, str):
            notes = notes.strip()
        if notes not in ("llm_dob_found", "llm_no_dob", None, ""):
            notes = ""

        return {
            "dob": dob,
            "precision": precision,
            "evidence": evidence if evidence else None,
            "notes": notes if notes else "",
        }

    @staticmethod
    def _extract_json(text: str) -> dict:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not m:
            raise json.JSONDecodeError("No JSON object found", text, 0)
        return json.loads(m.group(0))

    @staticmethod
    def _build_snippet(wikitext: str, max_chars: int = 2000) -> str:
        lead = wikitext.split("\n==", 1)[0]
        lead = lead[:max_chars]

        snippets = []
        for kw in ("出生", "生於", "生于", "birth"):
            idx = lead.find(kw)
            if idx != -1:
                snippets.append(lead[max(0, idx - 120): idx + 160])

        if snippets:
            text = "\n---\n".join(snippets)
        else:
            text = lead

        return text[:max_chars]
