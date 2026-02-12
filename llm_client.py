from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

from extractors import validate_birth_place, validate_dob


@dataclass
class LLMResult:
    dob: Optional[str]
    precision: Optional[str]
    birth_place: Optional[str]
    evidence: Optional[str]
    birth_place_evidence: Optional[str]
    notes: str
    attempts: int


class LLMClient:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout_seconds: int = 60):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def extract_dob(self, title: str, wikitext: str, max_retries: int = 2) -> LLMResult:
        return self.extract_profile(
            title=title,
            wikitext=wikitext,
            need_dob=True,
            need_birth_place=False,
            max_retries=max_retries,
        )

    def extract_profile(
        self,
        title: str,
        wikitext: str,
        need_dob: bool = True,
        need_birth_place: bool = True,
        max_retries: int = 2,
    ) -> LLMResult:
        snippet = self._build_snippet(wikitext)
        attempts = 0
        last_error = "llm_no_fields"

        for _ in range(max_retries + 1):
            attempts += 1
            try:
                payload = self._build_payload(
                    title=title,
                    snippet=snippet,
                    need_dob=need_dob,
                    need_birth_place=need_birth_place,
                )
                raw = self._post_json(payload)
                parsed = self._parse_response(raw)
                dob_ok = (not need_dob) or validate_dob(parsed.get("dob"), parsed.get("precision"))
                place_ok = (not need_birth_place) or (
                    parsed.get("birth_place") is None or validate_birth_place(parsed.get("birth_place"))
                )
                if dob_ok and place_ok:
                    has_any = (parsed.get("dob") is not None) or (parsed.get("birth_place") is not None)
                    note = "llm_dob_found" if has_any else "llm_no_dob"
                    return LLMResult(
                        dob=parsed.get("dob"),
                        precision=parsed.get("precision"),
                        birth_place=parsed.get("birth_place"),
                        evidence=parsed.get("evidence"),
                        birth_place_evidence=parsed.get("birth_place_evidence"),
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

        return LLMResult(
            dob=None,
            precision=None,
            birth_place=None,
            evidence=None,
            birth_place_evidence=None,
            notes=last_error,
            attempts=attempts,
        )

    def _build_payload(self, title: str, snippet: str, need_dob: bool, need_birth_place: bool) -> dict:
        system = (
            "You extract profile fields from Chinese wiki text. "
            "Return JSON only with keys: dob, precision, birth_place, evidence, birth_place_evidence, notes. "
            "dob must be YYYY or YYYY-MM or YYYY-MM-DD or null. "
            "birth_place must be a short place string or null. "
            "precision must be year/month/day/null. Never guess. "
            "Set notes to one of: llm_dob_found, llm_no_dob. "
            "No markdown. No explanation. Output must be one JSON object."
        )
        target_fields = []
        if need_dob:
            target_fields.append("dob")
        if need_birth_place:
            target_fields.append("birth_place")
        targets = ", ".join(target_fields) if target_fields else "none"
        user = (
            f"title: {title}\n"
            f"snippet:\n{snippet}\n\n"
            f"Need to extract: {targets}\n"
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
        birth_place = obj.get("birth_place")
        evidence = obj.get("evidence")
        birth_place_evidence = obj.get("birth_place_evidence")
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
        if isinstance(birth_place, str):
            birth_place = birth_place.strip()[:80]
        if isinstance(birth_place_evidence, str):
            birth_place_evidence = birth_place_evidence.strip()[:240]
        if isinstance(notes, str):
            notes = notes.strip()
        if notes not in ("llm_dob_found", "llm_no_dob", None, ""):
            notes = ""

        return {
            "dob": dob,
            "precision": precision,
            "birth_place": birth_place if birth_place else None,
            "evidence": evidence if evidence else None,
            "birth_place_evidence": birth_place_evidence if birth_place_evidence else None,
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
