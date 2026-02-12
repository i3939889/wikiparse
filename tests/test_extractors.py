from extractors import (
    extract_rule_birth_place,
    extract_rule_dob,
    is_person_page,
    normalize_dob,
    validate_dob,
)


def test_normalize_dob_day():
    dob, precision = normalize_dob("1987", "3", "2")
    assert dob == "1987-03-02"
    assert precision == "day"


def test_normalize_dob_month():
    dob, precision = normalize_dob("1987", "3", None)
    assert dob == "1987-03"
    assert precision == "month"


def test_validate_dob_precision_mismatch():
    assert not validate_dob("1987-03", "year")


def test_extract_rule_infobox():
    text = """
{{Infobox 人物
| 出生日期 = 1987年3月2日
}}
'''王小明'''（1987年3月2日－）
"""
    r = extract_rule_dob(text)
    assert r.dob == "1987-03-02"
    assert r.precision == "day"
    assert r.source == "rule_infobox"


def test_extract_rule_lead_fallback():
    text = "'''王小明'''（1987年3月出生）是台灣作家。"
    r = extract_rule_dob(text)
    assert r.dob == "1987-03"
    assert r.source == "rule_lead"


def test_non_person_country_should_not_match_person():
    text = "'''中華人民共和國'''（1949年10月1日成立）是一個位於東亞的國家。"
    assert not is_person_page("中華人民共和國", text)


def test_person_page_with_dash_variant():
    text = "'''王小明'''（1987年3月2日—）是台灣演員。"
    assert is_person_page("王小明", text)
    r = extract_rule_dob(text)
    assert r.dob == "1987-03-02"


def test_non_person_flag_category_should_not_match():
    text = """{{Infobox flag
| name = 中华人民共和国国旗
}}
'''中华人民共和国国旗'''（1949年9月27日启用）是中华人民共和国的国家象征。
[[Category:國旗]]
"""
    assert not is_person_page("中华人民共和国国旗", text)


def test_extract_birth_place_infobox():
    text = """
{{Infobox 人物
| 出生地 = [[臺灣省 (1945年—2018年)|臺灣省]] [[臺北市]]
}}
"""
    r = extract_rule_birth_place(text)
    assert r.birth_place == "臺灣省 臺北市"
    assert r.source == "rule_infobox"


def test_extract_birth_place_lead():
    text = "'''王小明'''（1987年3月2日生於台北市）是台灣演員。"
    r = extract_rule_birth_place(text)
    assert r.birth_place == "台北市"
    assert r.source == "rule_lead"


def test_extract_birth_place_not_found():
    text = "'''王小明'''是台灣作家。"
    r = extract_rule_birth_place(text)
    assert r.birth_place is None
    assert r.source == "none"
