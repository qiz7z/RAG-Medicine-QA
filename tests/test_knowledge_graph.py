# -*- coding: utf-8 -*-
"""药品—病证知识图谱。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from indexing.metadata_store import MetadataStore  # noqa: E402
from retrieval.knowledge_graph import (  # noqa: E402
    build_drug_graph,
    cleanup_stored_triples,
    invalidate_graph_cache,
    parse_indications,
    query_graph,
    repair_entity_name,
    repair_entity_names,
    resolve_disease_name,
    resolve_drug_name,
    sanitize_extracted_triples,
)


def _chunk(drug, content, **extra):
    return {
        "chunk_id": extra.get("chunk_id", f"{drug}-临床"),
        "content": content,
        "drug_name": drug,
        "pinyin_name": extra.get("pinyin", ""),
        "latin_name": "",
        "category": extra.get("category", "药材和饮片"),
        "section": extra.get("section", "性味与归经"),
        "chunk_type": extra.get("chunk_type", "clinical"),
        "is_yinpian": extra.get("is_yinpian", False),
        "is_sub_formulation": False,
        "parent_drug": extra.get("parent_drug", ""),
        "table_markdown": "",
        "char_count": len(content),
    }


def _store(tmp_path):
    invalidate_graph_cache()
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.add_chunks([
        _chunk(
            "人参",
            "人参 · 性味与归经\n【功能与主治】大补元气，复脉固脱。用于体虚欲脱，肢冷脉微，"
            "脾虚食少，肺虚喘咳，内热消渴，惊悸失眠。",
            pinyin="Renshen",
        ),
        _chunk(
            "人参-饮片",
            "【功能与主治】大补元气。用于体虚欲脱，惊悸失眠。",
            is_yinpian=True,
            parent_drug="人参",
        ),
        _chunk(
            "双黄连口服液",
            "【功能与主治】疏风解表，清热解毒。用于外感风热所致的感冒，症见发热、咳嗽、咽痛。",
            category="成方制剂",
        ),
        _chunk(
            "黄芪",
            "【功能与主治】补气升阳。用于气虚乏力，食少便溏。",
        ),
    ])
    return store


def test_parse_indications_stops_before_hplc():
    func, inds = parse_indications(
        "【功能与主治】益气补中。用于气虚乏力，食少便溏。"
        "毛蕊异黄酮葡萄糖苷照高效液相色谱法（通则0512）测定。"
        "以乙腈为流动相A，以0.2%甲酸溶液为流动相B，按下表中的规定进行梯度洗脱；"
        "检测波长为260nm。精密称定，即得。"
    )
    assert "益气补中" in func
    assert "气虚乏力" in inds
    assert "食少便溏" in inds
    joined = "".join(inds)
    assert "乙腈" not in joined
    assert "即得" not in inds
    assert "精密称定" not in joined
    assert "毛蕊异黄酮葡萄糖苷" not in joined


def test_parse_splits_used_for_and_zhengjian():
    func, inds = parse_indications(
        "【功能与主治】疏风解表。用于外感风热所致的感冒，症见发热、咳嗽、咽痛。"
        "【用法与用量】口服。"
    )
    assert "疏风解表" in func
    assert "感冒" in inds
    assert "发热" in inds
    assert "咳嗽" in inds
    assert "口服" not in "".join(inds)


def test_drug_graph_shows_diseases(tmp_path):
    store = _store(tmp_path)
    graph = build_drug_graph(store, "人参")
    assert graph["center"]["kind"] == "drug"
    labels = {n["label"]: n for n in graph["nodes"]}
    assert labels["人参"]["relation"] == "center"
    assert labels["体虚欲脱"]["kind"] == "disease"
    assert labels["惊悸失眠"]["kind"] == "disease"
    assert "人参-饮片" not in labels


def test_disease_graph_shows_drugs(tmp_path):
    store = _store(tmp_path)
    assert resolve_disease_name("感冒", store) == "感冒"
    graph = build_drug_graph(store, "感冒")
    assert graph["center"]["kind"] == "disease"
    labels = {n["label"]: n for n in graph["nodes"]}
    assert labels["双黄连口服液"]["kind"] == "drug"
    assert labels["双黄连口服液"]["relation"] == "treated_by"


def test_resolve_prefers_exact_drug(tmp_path):
    store = _store(tmp_path)
    assert resolve_drug_name("人参的性味归经", store) == "人参"


def test_full_graph_merges_triples_and_overview(tmp_path):
    store = _store(tmp_path)
    store.upsert_kg_triples([
        {
            "head": "人参",
            "relation": "性味",
            "tail": "甘微苦微温",
            "head_type": "drug",
            "tail_type": "flavor",
            "drug_name": "人参",
            "evidence": "甘、微苦，微温",
            "source": "llm",
        },
        {
            "head": "人参",
            "relation": "归经",
            "tail": "脾经",
            "head_type": "drug",
            "tail_type": "meridian",
            "drug_name": "人参",
            "source": "llm",
        },
    ])
    invalidate_graph_cache()
    graph = build_drug_graph(store, "人参")
    labels = {n["label"]: n for n in graph["nodes"]}
    assert labels["甘"]["kind"] == "flavor"
    assert labels["脾经"]["kind"] == "meridian"
    overview = query_graph(store, query="")
    assert overview["center"]["kind"] == "graph"
    assert overview["stats"]["edges"] >= 1
    assert any(n["label"] == "人参" for n in overview["nodes"])


def test_graph_drops_non_entity_noise(tmp_path):
    store = _store(tmp_path)
    store.upsert_kg_triples([
        {"head": "黄芪", "relation": "用法", "tail": "口服", "head_type": "drug", "tail_type": "other", "drug_name": "黄芪", "source": "llm"},
        {"head": "黄芪", "relation": "注意", "tail": "密封贮藏", "head_type": "drug", "tail_type": "other", "drug_name": "黄芪", "source": "llm"},
        {"head": "黄芪", "relation": "归经", "tail": "肺", "head_type": "drug", "tail_type": "meridian", "drug_name": "黄芪", "source": "llm"},
        {"head": "黄芪", "relation": "来源", "tail": "药材和饮片", "head_type": "drug", "tail_type": "other", "drug_name": "黄芪", "source": "rule"},
        {"head": "黄芪", "relation": "性味", "tail": "有小毒", "head_type": "drug", "tail_type": "flavor", "drug_name": "黄芪", "source": "llm"},
        {"head": "黄芪", "relation": "注意", "tail": "孕妇慎用", "head_type": "drug", "tail_type": "other", "drug_name": "黄芪", "source": "llm"},
    ])
    invalidate_graph_cache()
    labels = {n["label"] for n in build_drug_graph(store, "黄芪")["nodes"]}
    assert "口服" not in labels
    assert "密封贮藏" not in labels
    assert "药材和饮片" not in labels
    assert "有小毒" not in labels
    assert "肺经" in labels
    assert "孕妇慎用" in labels


def test_align_formula_alias_and_ocr():
    names = {
        "千金止带丸（大蜜丸）", "千金止带丸（水丸）", "老年咳端片",
        "一捻金", "人参", "黄连胶囊",
    }
    assert set(repair_entity_names("千金止带丸", names)) == {
        "千金止带丸（大蜜丸）", "千金止带丸（水丸）",
    }
    assert repair_entity_name("老年咳喘片", names) == "老年咳端片"


def test_sanitize_shortens_zhuzhi_and_merges_attention():
    rows = sanitize_extracted_triples([
        {"head": "乳疾灵颗粒", "relation": "主治", "tail": "肝郁气滞、痰瘀互结所致的乳癖", "source": "llm"},
        {"head": "香砂养胃丸", "relation": "主治", "tail": "胃阳不足、湿阻气滞所致的胃痛", "source": "llm"},
        {"head": "人参", "relation": "注意", "tail": "孕妇忌服", "source": "llm"},
        {"head": "人参", "relation": "注意", "tail": "忌食辛辣食物", "source": "llm"},
    ])
    tails = {(r["relation"], r["tail"]) for r in rows}
    assert ("主治", "乳癖") in tails
    assert ("主治", "胃痛") in tails
    assert ("注意", "孕妇禁用") in tails
    assert ("注意", "忌食辛辣") in tails
    assert ("注意", "孕妇忌服") not in tails


def test_sanitize_drops_specs_keeps_syndrome():
    rows = sanitize_extracted_triples([
        {"head": "元胡止痛片", "relation": "注意", "tail": "薄膜衣片每片重0.26g", "source": "llm"},
        {"head": "元胡止痛片", "relation": "主治", "tail": "痛经", "source": "llm"},
        {"head": "古汉养生精口服液", "relation": "性味", "tail": "气阴亏虚", "source": "llm"},
        {"head": "人参", "relation": "性味", "tail": "甘微苦微温", "source": "llm"},
        {"head": "川乌", "relation": "主治", "tail": "麻醉止痛", "source": "llm"},
    ])
    tails = {(r["relation"], r["tail"]) for r in rows}
    assert ("主治", "痛经") in tails
    assert ("性味", "甘") in tails
    assert ("性味", "微苦") in tails
    assert ("注意", "薄膜衣片每片重0.26g") not in tails
    assert ("性味", "气阴亏虚") not in tails
    assert ("主治", "麻醉止痛") not in tails


def test_repair_ocr_yinianjin_name():
    names = {"一捻金", "人参", "黄连胶囊"}
    assert repair_entity_name("—捻金胶囊", names) == "一捻金"
    assert repair_entity_name("捻金胶囊", names) == "一捻金"
    assert repair_entity_name("黄连胶囊", names) == "黄连胶囊"


def test_cleanup_renames_and_drops_noise(tmp_path):
    store = _store(tmp_path)
    store.add_chunks([_chunk("一捻金", "【功能与主治】消食导滞。用于积滞。")])
    store.upsert_kg_triples([
        {"head": "捻金胶囊", "relation": "组成", "tail": "人参", "head_type": "drug", "tail_type": "drug", "drug_name": "捻金胶囊", "source": "llm"},
        {"head": "人参", "relation": "用法", "tail": "口服", "head_type": "drug", "tail_type": "other", "drug_name": "人参", "source": "llm"},
        {"head": "人参", "relation": "来源", "tail": "药材和饮片", "head_type": "drug", "tail_type": "other", "drug_name": "人参", "source": "rule"},
    ])
    stats = cleanup_stored_triples(store)
    assert stats["dropped"] >= 2
    rows = store.load_all_kg_triples()
    pairs = {(r["head"], r["relation"], r["tail"]) for r in rows}
    assert ("一捻金", "组成", "人参") in pairs
    assert ("捻金胶囊", "组成", "人参") not in pairs
    assert not any(r["relation"] == "用法" for r in rows)


def test_composition_incoming_is_in_formula_not_composed_of(tmp_path):
    store = _store(tmp_path)
    store.upsert_kg_triples([
        {
            "head": "养心氏片",
            "relation": "组成",
            "tail": "黄连",
            "head_type": "drug",
            "tail_type": "drug",
            "drug_name": "养心氏片",
            "source": "llm",
        },
    ])
    invalidate_graph_cache()
    graph = build_drug_graph(store, "黄连")
    by_label = {e["target"]: e["label"] for e in graph["edges"]}
    assert by_label["drug:养心氏片"] == "入方"
    formula = build_drug_graph(store, "养心氏片")
    by_label = {e["target"]: e["label"] for e in formula["edges"]}
    assert by_label["drug:黄连"] == "组成"
