# -*- coding: utf-8 -*-
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from retrieval.triple_extract import collect_drug_text, parse_triples  # noqa: E402


def test_parse_triples_array():
    raw = '''```json
    [
      {"head":"人参","head_type":"drug","relation":"主治","tail":"脾虚食少","tail_type":"disease"},
      {"head":"人参","relation":"性味","tail":"甘","tail_type":"flavor"},
      {"head":"人参","relation":"编造关系","tail":"xxx"}
    ]
    ```'''
    triples = parse_triples(raw, "人参")
    rels = {(t["relation"], t["tail"]) for t in triples}
    assert ("主治", "脾虚食少") in rels
    assert ("性味", "甘") in rels
    assert all(t["relation"] != "编造关系" for t in triples)


def test_parse_triples_rejects_empty():
    assert parse_triples("抱歉无法抽取", "人参") == []


def test_collect_drug_text_skips_assay():
    class Store:
        def filter(self, drug_name=None):
            return [
                {"section": "含量测定", "content": "以乙腈为流动相，精密称定，即得。", "table_markdown": ""},
                {"section": "规格", "content": "每片重0.26g", "table_markdown": ""},
                {
                    "section": "性味与归经",
                    "content": "【性味与归经】甘，温。【功能与主治】益气。用于气虚乏力。",
                    "table_markdown": "",
                },
            ]

    text = collect_drug_text(Store(), "黄芪")
    assert "乙腈" not in text
    assert "0.26g" not in text
    assert "气虚乏力" in text


def test_parse_truncated_array():
    raw = '[{"head":"人参","relation":"性味","tail":"甘","tail_type":"flavor"}, {"head":"人参","relation":"归经","tail":'
    triples = parse_triples(raw, "人参")
    assert any(t["tail"] == "甘" for t in triples)
