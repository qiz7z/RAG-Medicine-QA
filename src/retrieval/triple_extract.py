# -*- coding: utf-8 -*-
"""
用 Agnes（OpenAI 兼容 LLM）从药典原文抽知识图谱三元组。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

ALLOWED_RELATIONS = {
    "主治", "功效", "性味", "归经", "组成", "配伍禁忌", "注意", "炮制",
}
ALLOWED_TYPES = {"drug", "disease", "flavor", "meridian", "effect", "other"}

EXTRACT_PROMPT = """你是中药药典信息抽取助手。根据【药典原文】抽取三元组，只输出 JSON 数组，不要解释。

关系只能用这些：主治、功效、性味、归经、组成、配伍禁忌、注意、炮制。
类型只能用：drug / disease / flavor / meridian / effect / other。

字段：
{{
  "head": "主体（药品名优先用给定药名）",
  "head_type": "drug",
  "relation": "主治",
  "tail": "客体，短词，不要整句",
  "tail_type": "disease"
}}

规则：
1. 只写原文里有的，禁止编造；
2. 「用于……」后的证候/疾病用关系「主治」，tail_type=disease；
3. 性味拆开（甘 / 微苦 / 微温），归经按脏腑拆开；
4. 「不宜与××同用」用「配伍禁忌」，tail 是药名；
5. 成方【处方】里的药味用「组成」，方向是成方→药味，不要反过来；
6. 不要抽规格、片重、含量测定、色谱、贮藏、用法用量；
7. 「注意」只保留孕妇禁忌、饮食禁忌、毒性，不要检验指标；
8. 每味药最多 20 条，tail 用短词。

## 当前药品
{drug}

## 药典原文
{text}
"""

_REL_HINT = {
    "主治": ("disease", "主治病证"),
    "功效": ("effect", "功效"),
    "性味": ("flavor", "性味"),
    "归经": ("meridian", "归经"),
    "组成": ("drug", "处方组成"),
    "配伍禁忌": ("drug", "配伍禁忌"),
    "注意": ("other", "注意事项"),
    "用法": ("other", "用法"),
    "炮制": ("other", "炮制"),
    "来源": ("other", "来源"),
}


def parse_triples(raw: str, drug_name: str = "") -> List[Dict]:
    """从模型输出里抠 JSON 数组。"""
    if not raw:
        return []
    text = raw.strip()
    text = re.sub(r"^```(?:json)?", "", text).strip()
    text = re.sub(r"```$", "", text).strip()
    start, end = text.find("["), text.rfind("]")
    if start >= 0 and (end <= start):
        # 输出被截断时，尽量收到最后一个完整对象
        last = text.rfind("}")
        if last > start:
            try:
                data = json.loads(text[start:last + 1] + "]")
                return _normalize_triples(data, drug_name)
            except (ValueError, TypeError):
                pass
    if start < 0 or end <= start:
        obj_s, obj_e = text.find("{"), text.rfind("}")
        if obj_s >= 0 and obj_e > obj_s:
            try:
                data = json.loads(text[obj_s:obj_e + 1])
            except (ValueError, TypeError):
                return []
            if isinstance(data, dict):
                text_list = data.get("triples") or data.get("data") or []
                return _normalize_triples(text_list, drug_name)
        return []
    try:
        data = json.loads(text[start:end + 1])
    except (ValueError, TypeError):
        return []
    return _normalize_triples(data, drug_name)


def _normalize_triples(data, drug_name: str) -> List[Dict]:
    if not isinstance(data, list):
        return []
    out = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        head = re.sub(r"^[—–－\-\s]+", "", str(item.get("head") or drug_name or "").strip())[:40]
        rel = str(item.get("relation") or "").strip()[:20]
        tail = re.sub(r"^[—–－\-\s]+", "", str(item.get("tail") or "").strip())[:40]
        head = head.replace("糅酸", "鞣酸")
        tail = tail.replace("糅酸", "鞣酸")
        if head in ("捻金胶囊", "一捻金胶囊"):
            head = "一捻金"
        if tail in ("捻金胶囊", "一捻金胶囊"):
            tail = "一捻金"
        if not (head and rel and tail) or rel not in ALLOWED_RELATIONS:
            continue
        if tail in ("", "无", "未记载"):
            continue
        key = (head, rel, tail)
        if key in seen:
            continue
        seen.add(key)
        default_tail_type = _REL_HINT.get(rel, ("other", ""))[0]
        head_type = str(item.get("head_type") or "drug").strip()
        tail_type = str(item.get("tail_type") or default_tail_type).strip()
        if head_type not in ALLOWED_TYPES:
            head_type = "drug"
        if tail_type not in ALLOWED_TYPES:
            tail_type = default_tail_type
        out.append({
            "head": head,
            "relation": rel,
            "tail": tail,
            "head_type": head_type,
            "tail_type": tail_type,
            "drug_name": drug_name or head,
            "source": "llm",
        })
        if len(out) >= 20:
            break
    from retrieval.knowledge_graph import sanitize_extracted_triples
    return sanitize_extracted_triples(out)


_SKIP_SECTIONS = ("含量测定", "检查", "规格", "色谱", "浸出物", "鉴别", "指纹", "性状")


def collect_drug_text(store, drug_name: str, limit_chars: int = 1200) -> str:
    """只拼性味/主治/注意/处方/炮制，避开含量测定和规格，减少模型抽错。"""
    chunks = store.filter(drug_name=drug_name) or []
    prefer = ("性味", "功能", "主治", "注意", "处方", "炮制")
    ranked = []
    for c in chunks:
        sec = c.get("section") or ""
        content = c.get("content") or ""
        if any(k in sec for k in _SKIP_SECTIONS):
            continue
        score = 0
        for i, key in enumerate(prefer):
            if key in sec or key in content:
                score = 20 - i
                break
        if score <= 0:
            continue
        ranked.append((score, c))
    ranked.sort(key=lambda x: -x[0])
    parts = []
    total = 0
    assay_cut = re.compile(
        r"(?:照)?(?:高效液相|气相色谱|薄层色谱)|色谱条件|对照品溶液|含量测定|精密称定"
    )
    for score, c in ranked:
        body = (c.get("content") or "").strip()
        table = (c.get("table_markdown") or "").strip() if "处方" in (c.get("section") or "") else ""
        piece = body if not table else f"{body}\n{table}"
        cut = assay_cut.search(piece)
        if cut and cut.start() > 20:
            piece = piece[: cut.start()].rstrip()
        if not piece:
            continue
        if total + len(piece) > limit_chars:
            piece = piece[: max(0, limit_chars - total)]
        parts.append(piece)
        total += len(piece)
        if total >= limit_chars:
            break
    return "\n".join(parts).strip()


def extract_triples_for_drug(llm_client, store, drug_name: str) -> List[Dict]:
    text = collect_drug_text(store, drug_name)
    if not text:
        return []
    messages = [
        {"role": "system", "content": "你只输出 JSON 数组。"},
        {"role": "user", "content": EXTRACT_PROMPT.format(drug=drug_name, text=text)},
    ]
    raw = llm_client.chat(messages, temperature=0.0, max_tokens=2048, timeout=90)
    triples = parse_triples(raw, drug_name)
    for t in triples:
        t["evidence"] = text[:80]
    return triples


def seed_rule_triples(store) -> int:
    """不再把「分类」「饮片子条」写成来源/炮制，那些不是图谱关系。"""
    return 0
