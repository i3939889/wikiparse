from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Optional

DOB_RE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")

PERSON_TEMPLATE_HINTS = (
    "人物",
    "政治人物",
    "傳記",
    "藝人",
    "运动员",
    "運動員",
    "scientist",
    "football",
    "athlete",
    "actor",
    "singer",
)

PERSON_ROLE_HINTS = (
    "演員",
    "演员",
    "歌手",
    "作家",
    "政治人物",
    "政治家",
    "運動員",
    "运动员",
    "學者",
    "学者",
    "導演",
    "导演",
    "主持人",
    "教授",
)

NON_PERSON_CONTEXT_HINTS = (
    "成立",
    "建立",
    "建国",
    "建國",
    "创立",
    "創立",
    "位於",
    "位于",
    "国家",
    "國家",
    "城市",
    "组织",
    "組織",
)

NON_PERSON_CATEGORY_HINTS = (
    "國旗",
    "国旗",
    "歷史",
    "历史",
    "地理",
    "國家",
    "国家",
    "政黨",
    "政党",
    "公司",
    "組織",
    "组织",
    "事件",
    "戰爭",
    "战争",
    "學科",
    "学科",
)


@dataclass
class RuleResult:
    dob: Optional[str]
    precision: Optional[str]
    source: str
    evidence: Optional[str]
    notes: str


@dataclass
class PlaceRuleResult:
    birth_place: Optional[str]
    source: str
    evidence: Optional[str]
    notes: str


def normalize_dob(year: str, month: Optional[str] = None, day: Optional[str] = None) -> tuple[Optional[str], Optional[str]]:
    try:
        y = int(year)
    except (TypeError, ValueError):
        return None, None

    if y < 1 or y > 9999:
        return None, None

    if month is None:
        return f"{y:04d}", "year"

    try:
        m = int(month)
    except (TypeError, ValueError):
        return None, None

    if m < 1 or m > 12:
        return None, None

    if day is None:
        return f"{y:04d}-{m:02d}", "month"

    try:
        d = int(day)
        date(y, m, d)
    except (TypeError, ValueError):
        return None, None

    return f"{y:04d}-{m:02d}-{d:02d}", "day"


def validate_dob(value: Optional[str], precision: Optional[str]) -> bool:
    if value is None:
        return precision is None

    m = DOB_RE.match(value)
    if not m:
        return False

    has_month = m.group(2) is not None
    has_day = m.group(3) is not None
    expected = "day" if has_day else "month" if has_month else "year"
    if precision != expected:
        return False

    _, p = normalize_dob(m.group(1), m.group(2), m.group(3))
    return p == expected


def _strip_markup(text: str) -> str:
    text = re.sub(r"<ref[^>]*>.*?</ref>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<ref[^/]*/>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"{{[^{}]*}}", "", text)
    text = re.sub(r"'{2,}", "", text)
    return text


def _find_date_parts(text: str) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    cleaned = _strip_markup(text)

    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", cleaned)
    if m:
        return m.group(1), m.group(2), m.group(3), m.group(0)

    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", cleaned)
    if m:
        return m.group(1), m.group(2), None, m.group(0)

    m = re.search(r"(\d{4})\s*年", cleaned)
    if m:
        return m.group(1), None, None, m.group(0)

    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", cleaned)
    if m:
        return m.group(1), m.group(2), m.group(3), m.group(0)

    m = re.search(r"\b(\d{4})-(\d{1,2})\b", cleaned)
    if m:
        return m.group(1), m.group(2), None, m.group(0)

    m = re.search(r"\b(\d{4})\b", cleaned)
    if m:
        return m.group(1), None, None, m.group(0)

    return None, None, None, None


def _extract_infobox_birth_value(wikitext: str) -> Optional[str]:
    keys = ("出生日期", "birth_date", "birth date", "born")
    for key in keys:
        pattern = re.compile(rf"(?im)^\|\s*{re.escape(key)}\s*=\s*(.+)$")
        m = pattern.search(wikitext)
        if m:
            return m.group(1).strip()
    return None


def _extract_infobox_value(wikitext: str, keys: tuple[str, ...]) -> Optional[str]:
    for key in keys:
        pattern = re.compile(rf"(?im)^\|\s*{re.escape(key)}\s*=\s*(.+)$")
        m = pattern.search(wikitext)
        if m:
            return m.group(1).strip()
    return None


def _extract_lead(wikitext: str, max_chars: int = 2500) -> str:
    lead = wikitext.split("\n==", 1)[0]
    return lead[:max_chars]


def _extract_infobox_name(wikitext: str) -> str:
    m = re.search(r"{{\s*infobox\s*([^\n|}]*)", wikitext, flags=re.IGNORECASE)
    if not m:
        return ""
    return m.group(1).strip().lower()


def _extract_categories(wikitext: str) -> list[str]:
    categories = re.findall(r"\[\[\s*Category\s*:\s*([^\]]+)\]\]", wikitext, flags=re.IGNORECASE)
    return [c.strip() for c in categories if c.strip()]


def _lead_birth_windows(lead: str) -> list[str]:
    windows: list[str] = []
    for kw in ("出生", "生於", "生于", "诞生", "誕生", "born"):
        start = 0
        while True:
            idx = lead.find(kw, start)
            if idx == -1:
                break
            windows.append(lead[max(0, idx - 80): idx + 140])
            start = idx + len(kw)

    # 典型人名開頭括號形式：'''姓名'''（YYYY年...－）
    m = re.search(r"'''[^']+'''\s*（([^）]{1,120})）", lead)
    if m:
        inside = m.group(1)
        if re.search(r"\d{4}年", inside) and ("－" in inside or "-" in inside or "—" in inside or "生" in inside):
            windows.append(inside)

    return windows


def _clean_place_text(text: str) -> str:
    cleaned = _strip_markup(text)
    cleaned = re.sub(r"\{\{[^{}]*\|", "", cleaned)
    cleaned = re.sub(r"\}\}", "", cleaned)
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"[，。；;].*$", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;，。|")
    return cleaned.strip()


def validate_birth_place(value: Optional[str]) -> bool:
    if value is None:
        return False
    v = value.strip()
    if not v:
        return False
    if len(v) > 80:
        return False
    if re.fullmatch(r"[\d\W_]+", v):
        return False
    if any(x in v for x in ("{{", "}}", "[[", "]]", "<ref")):
        return False
    return True


def is_person_page(title: str, wikitext: str) -> bool:
    infobox_name = _extract_infobox_name(wikitext)
    signal_infobox_person = any(hint.lower() in infobox_name for hint in PERSON_TEMPLATE_HINTS)

    categories = _extract_categories(wikitext)
    signal_category_person = any(("人物" in c) or ("年出生" in c) or ("生人" in c) for c in categories)
    signal_category_non_person = any(any(h in c for h in NON_PERSON_CATEGORY_HINTS) for c in categories)

    lead = _extract_lead(wikitext, max_chars=1200)
    signal_lead_birth = False
    lead_windows = _lead_birth_windows(lead)
    for w in lead_windows:
        if not any(h in w for h in NON_PERSON_CONTEXT_HINTS):
            signal_lead_birth = True
            break

    signal_role = False
    if re.search(r"'''[^']+'''", lead):
        for role in PERSON_ROLE_HINTS:
            if role in lead:
                signal_role = True
                break

    signal_name_lifespan = bool(
        re.search(r"'''[^']+'''\s*（[^）]*\d{4}年[^）]*(?:－|—|-|生)[^）]*）", lead)
    )
    if signal_category_non_person and not (signal_infobox_person or signal_category_person or signal_role):
        return False

    score = sum(
        (
            signal_infobox_person,
            signal_category_person,
            signal_lead_birth,
            signal_role,
            signal_name_lifespan,
        )
    )
    if score >= 2:
        return True

    if signal_name_lifespan and (signal_lead_birth or signal_role):
        return True

    if (signal_infobox_person or signal_category_person) and (signal_lead_birth or signal_role):
        return True

    return False


def extract_rule_dob(wikitext: str) -> RuleResult:
    birth_value = _extract_infobox_birth_value(wikitext)
    if birth_value:
        y, m, d, ev = _find_date_parts(birth_value)
        if y:
            dob, precision = normalize_dob(y, m, d)
            if dob:
                return RuleResult(dob=dob, precision=precision, source="rule_infobox", evidence=ev, notes="")

    lead = _extract_lead(wikitext)
    lead_candidates = _lead_birth_windows(lead)

    if not lead_candidates:
        m = re.search(r"'''[^']+'''\s*（([^）]{1,120})）", lead)
        if m:
            inside = m.group(1)
            if re.search(r"\d{4}年", inside) and ("－" in inside or "-" in inside or "—" in inside or "生" in inside):
                lead_candidates.append(inside)

    for cand in lead_candidates:
        if any(h in cand for h in NON_PERSON_CONTEXT_HINTS):
            continue
        y, m, d, ev = _find_date_parts(cand)
        if y:
            dob, precision = normalize_dob(y, m, d)
            if dob:
                return RuleResult(dob=dob, precision=precision, source="rule_lead", evidence=ev, notes="")

    return RuleResult(dob=None, precision=None, source="none", evidence=None, notes="dob_not_found")


def extract_rule_birth_place(wikitext: str) -> PlaceRuleResult:
    infobox_value = _extract_infobox_value(
        wikitext,
        ("出生地", "出生地點", "birth_place", "birth place", "place_of_birth", "place of birth"),
    )
    if infobox_value:
        place = _clean_place_text(infobox_value)
        if validate_birth_place(place):
            return PlaceRuleResult(
                birth_place=place,
                source="rule_infobox",
                evidence=infobox_value[:240],
                notes="",
            )

    lead = _extract_lead(wikitext)
    for kw in ("生於", "生于", "出生於", "出生于", "出生在", "生在"):
        start = 0
        while True:
            idx = lead.find(kw, start)
            if idx == -1:
                break
            window = lead[idx: idx + 140]
            m = re.search(rf"{re.escape(kw)}\s*([^，。；;（）(){{}}<>\n]{{1,40}})", window)
            if m:
                candidate = _clean_place_text(m.group(1))
                if validate_birth_place(candidate):
                    return PlaceRuleResult(
                        birth_place=candidate,
                        source="rule_lead",
                        evidence=window[:240],
                        notes="",
                    )
            start = idx + len(kw)

    return PlaceRuleResult(birth_place=None, source="none", evidence=None, notes="birth_place_not_found")
