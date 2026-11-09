# -*- coding: utf-8 -*-
"""
药典知识图谱
============
用 kg_triples 全量三元组建图，并入【功能与主治】规则边：

  药 --主治--> 病证，以及组成 / 性味 / 归经 / 功效 / 禁忌 等。

空查询返回枢纽总览；有查询返回该节点邻域。
"""
from __future__ import annotations

import re
import threading
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

_CACHE_LOCK = threading.Lock()
_CACHE = {}

_FUNC_BLOCK = re.compile(r"【功能与主治】(.+?)(?:【|$)")
_SPLIT = re.compile(r"所致的|[，,、；;。]|症见")
_SKIP = re.compile(
    r"一次|一日|口服|规格|贮藏|遵医嘱|小儿酌减|另煎|研粉|兑服"
)
_NOISE = re.compile(r"^[的之及与和或]+$")
_ASSAY_CUT = re.compile(
    r"。?(?:[\u4e00-\u9fa5A-Za-z0-9]{2,24})?(?:照)?(?:高效液相|气相色谱|薄层色谱)|"
    r"色谱条件|对照品溶液|供试品溶液|含量测定|精密称定|流动相|检测波长|理论板"
)
_ASSAY_NOISE = re.compile(
    r"乙腈|乙腊|甲醇|甲酸|流动相|波长|色谱|称定|对照品|供试品|"
    r"填充剂|洗脱|按下表|理论板|梯度|硅胶|测定|葡萄糖苷|甲苷"
)
_STORAGE = re.compile(r"密封|密闭|贮藏|干燥处|阴凉|防蛀|防潮|防霉")
_CATEGORY_TAILS = {
    "药材和饮片", "成方制剂", "植物油脂和提取物", "成方制剂和单味制剂",
}
_ZANGFU = {
    "肝", "心", "脾", "肺", "肾", "胃", "胆", "大肠", "小肠", "膀胱", "心包", "三焦",
}
_EMPTY_TAILS = {"", "无", "未记载", "未提及", "未知", "空"}
_LATIN = re.compile(r"[A-Za-z]")
_BOTANY = re.compile(r"科植物|干燥|新鲜")
_FLAVORS = {
    "甘", "苦", "辛", "酸", "咸", "温", "寒", "凉", "平", "涩", "淡", "热",
    "微苦", "微甘", "微辛", "微酸", "微温", "微寒", "微咸", "微凉", "微涩",
    "大寒", "大热", "大苦",
}
_SPEC_NOISE = re.compile(
    r"每片|每粒|薄膜衣|糖衣|片心|ALT|AST|WBC|BUN|血流量|适应症"
)
_PROCESS_OK = {
    "醋制", "酒制", "盐炒", "盐炙", "蜜炙", "蜜炙法", "炒炭", "炒炭法",
    "麸炒", "砂炒", "煅", "蒸", "燀", "制",
}


def _index_key(store) -> str:
    return getattr(store, "db_path", "") or str(id(store))


def invalidate_graph_cache(db_path: str = None):
    with _CACHE_LOCK:
        if db_path is None:
            _CACHE.clear()
        else:
            _CACHE.pop(db_path, None)


def parse_indications(content: str) -> Tuple[str, List[str]]:
    """返回 (功效简述, 主治病证列表，保序去重)。"""
    text = re.sub(r"\s+", "", content or "")
    if not text:
        return "", []
    match = _FUNC_BLOCK.search(text)
    body = match.group(1) if match else text
    if "用于" in body:
        func, rest = body.split("用于", 1)
    else:
        func, rest = body, ""
    assay = _ASSAY_CUT.search(rest)
    if assay:
        rest = rest[: assay.start()]
    func = func.strip("。；;，,、 ")
    found: List[str] = []
    seen = set()
    for raw in _SPLIT.split(rest):
        item = raw.strip("。；;，,、 ")
        if not _ok_indication(item) or item in seen:
            continue
        seen.add(item)
        found.append(item)
    return func[:40], found


def _is_assay_noise(item: str) -> bool:
    text = (item or "").strip()
    if not text or text in ("即得", "测定", "检查", "备用"):
        return True
    return bool(_ASSAY_NOISE.search(text))


def _ok_indication(item: str) -> bool:
    if not item or _SKIP.search(item) or _NOISE.match(item) or _is_assay_noise(item):
        return False
    if not (2 <= len(item) <= 14):
        return False
    if not re.search(r"[\u4e00-\u9fa5]", item):
        return False
    return True


def _indication_rows(store):
    return store.conn.execute(
        "SELECT drug_name, content, IFNULL(parent_drug,'') AS parent_drug, "
        "IFNULL(is_yinpian,0) AS is_yinpian, IFNULL(pinyin_name,'') AS pinyin_name, "
        "IFNULL(latin_name,'') AS latin_name, IFNULL(category,'') AS category "
        "FROM chunks WHERE content LIKE '%功能与主治%'"
    ).fetchall()


def _build_index(store) -> Dict:
    names = list(store.get_all_drug_names() or [])
    names_sorted = sorted(names, key=len, reverse=True)
    name_set = set(names)

    drug_meta: Dict[str, Dict] = {}
    drug_to_diseases: Dict[str, List[str]] = {}
    disease_to_drugs: Dict[str, List[str]] = {}
    functions: Dict[str, str] = {}

    for row in _indication_rows(store):
        drug = row["drug_name"]
        func, indications = parse_indications(row["content"] or "")
        if not indications:
            continue
        targets = [drug]
        parent = row["parent_drug"]
        if row["is_yinpian"] and parent:
            targets.append(parent)
        for target in targets:
            if target not in drug_meta:
                drug_meta[target] = {
                    "pinyin": row["pinyin_name"] or "",
                    "latin": row["latin_name"] or "",
                    "category": row["category"] or "",
                    "is_yinpian": bool(row["is_yinpian"]) and target == drug,
                    "parent_drug": parent if target == drug else "",
                }
            if func and target not in functions:
                functions[target] = func
            bucket = drug_to_diseases.setdefault(target, [])
            for disease in indications:
                if disease not in bucket:
                    bucket.append(disease)
                d_bucket = disease_to_drugs.setdefault(disease, [])
                if target not in d_bucket:
                    d_bucket.append(target)

    disease_sorted = sorted(disease_to_drugs.keys(), key=len, reverse=True)
    return {
        "names": names,
        "names_sorted": names_sorted,
        "name_set": name_set,
        "drug_meta": drug_meta,
        "drug_to_diseases": drug_to_diseases,
        "disease_to_drugs": disease_to_drugs,
        "disease_set": set(disease_to_drugs),
        "disease_sorted": disease_sorted,
        "functions": functions,
    }


def _get_index(store) -> Dict:
    key = _index_key(store)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached:
            return cached
        built = _build_index(store)
        _CACHE[key] = built
        return built


def resolve_drug_name(query: str, store) -> Optional[str]:
    q = (query or "").strip()
    if not q:
        return None
    index = _get_index(store)
    if q in index["name_set"]:
        return q
    for name in index["names_sorted"]:
        if name and name in q:
            return name
    contains = [n for n in index["names"] if q in n]
    return contains[0] if contains else None


def resolve_disease_name(query: str, store) -> Optional[str]:
    q = re.sub(r"\s+", "", query or "")
    if not q:
        return None
    index = _get_index(store)
    if q in index["disease_set"]:
        return q
    for name in index["disease_sorted"]:
        if name and name in q:
            return name
    contains = [n for n in index["disease_sorted"] if q in n]
    return contains[0] if contains else None


_REL_NODE = {
    "主治": ("disease", "treats", "主治病证"),
    "功效": ("effect", "effect", "功效"),
    "性味": ("flavor", "flavor", "性味"),
    "归经": ("meridian", "meridian", "归经"),
    "组成": ("drug", "ingredient", "处方组成"),
    "配伍禁忌": ("drug", "contraindication", "配伍禁忌"),
    "注意": ("other", "attention", "注意"),
    "炮制": ("other", "process", "炮制"),
    "来源": ("other", "source", "分类"),
    "用法": ("other", "usage", "用法"),
}
_VALID_KINDS = {"drug", "disease", "flavor", "meridian", "effect", "other"}
_KIND_PRIORITY = {"drug": 0, "disease": 1, "effect": 2, "flavor": 3, "meridian": 4, "other": 5}
_REL_ORDER = (
    "主治", "组成", "配伍禁忌", "性味", "归经", "功效", "注意", "炮制", "来源", "用法"
)
_REL_CAP = {
    "主治": 8,
    "组成": 8,
    "in:组成": 10,
    "配伍禁忌": 3,
    "性味": 2,
    "归经": 3,
    "功效": 3,
    "注意": 2,
    "炮制": 1,
}
_CJK = re.compile(r"[\u4e00-\u9fa5]")
_EN_TO_CN = {spec[1]: name for name, spec in _REL_NODE.items()}
_EN_TO_CN["treated_by"] = "可由"
_EN_TO_CN["in_formula"] = "入方"
_EN_TO_CN["center"] = ""
# 站在尾实体上看时，箭头虽仍画出，标签要改成反向含义
_REL_REVERSE_CN = {
    "主治": "可由",
    "组成": "入方",
    "配伍禁忌": "禁忌于",
}
_REL_REVERSE_EN = {
    "主治": "treated_by",
    "组成": "in_formula",
    "配伍禁忌": "contraindicated_with",
}


def _edge(source: str, target: str, rel_en: str, zh: str = None) -> Dict:
    label = zh or _EN_TO_CN.get(rel_en, rel_en)
    return {
        "source": source,
        "target": target,
        "relation": rel_en,
        "label": label,
    }


_OCR_ALIAS = {
    "捻金胶囊": "一捻金",
    "一捻金胶囊": "一捻金",
}
_FORM_SUFFIX = ("胶囊", "片", "丸", "颗粒", "口服液", "软胶囊", "滴丸")


def _normalize_surface(name: str) -> str:
    n = re.sub(r"^[—–－\-\s]+", "", (name or "").strip())
    n = n.replace("糅酸", "鞣酸")
    n = re.sub(r"^附[:：]?", "", n)
    n = n.replace("质量标准", "")
    return _OCR_ALIAS.get(n, n)


def repair_entity_name(name: str, name_set: Optional[set] = None) -> str:
    """去掉 OCR 前缀、常见错名，能对上药典名则改成标准名。"""
    found = repair_entity_names(name, name_set)
    return found[0] if found else _normalize_surface(name)


def repair_entity_names(name: str, name_set: Optional[set] = None) -> List[str]:
    """可能对应多个药典名，如 千金止带丸 → 大蜜丸/水丸。"""
    n = _normalize_surface(name)
    if not n or "质量标准" in (name or ""):
        return []
    names = name_set or set()
    if not names:
        return [n] if n else []
    if n in names:
        return [n]
    swapped = n.replace("喘", "端") if "喘" in n else n.replace("端", "喘")
    if swapped != n and swapped in names:
        return [swapped]
    paren = sorted(
        x for x in names
        if x.startswith(n + "（") or x.startswith(n + "(")
    )
    if paren:
        return paren
    for suffix in _FORM_SUFFIX:
        if n.endswith(suffix):
            stem = n[: -len(suffix)]
            if stem in names:
                return [stem]
            if ("一" + stem) in names:
                return ["一" + stem]
            break
    return [n]


def _ok_label(text: str, limit: int = 18) -> bool:
    item = (text or "").strip()
    if not item or len(item) > limit or item in _EMPTY_TAILS:
        return False
    if item.endswith("-饮片") or item.startswith(("—", "–", "－")):
        return False
    if _LATIN.search(item) and not _CJK.search(item):
        return False
    return bool(_CJK.search(item))


def _prepare_triple(head: str, rel: str, tail: str, source: str = "") -> Optional[Tuple[str, str, str]]:
    """丢掉非实体噪声，并把归经等写成可展示的短名。"""
    head = (head or "").strip()
    tail = (tail or "").strip()
    rel = (rel or "").strip()
    if not (head and rel and tail) or rel not in _REL_NODE:
        return None
    if head in _EMPTY_TAILS or tail in _EMPTY_TAILS or head == tail:
        return None
    if _is_assay_noise(head) or _is_assay_noise(tail):
        return None
    if _SPEC_NOISE.search(head) or _SPEC_NOISE.search(tail):
        return None
    if _LATIN.search(tail) and rel != "配伍禁忌":
        return None
    if rel in ("用法", "来源"):
        return None
    if rel == "主治":
        if len(tail) > 14:
            return None
        if tail.startswith(("多用于", "不宜", "忌", "禁")):
            return None
        if re.match(r"[蜜炒盐酒醋姜].{0,8}(止咳|润肺|发汗|平喘)$", tail):
            return None
        if tail in _FLAVORS or tail in _ZANGFU:
            return None
        if re.match(r"^(清热|解毒|止痛|化瘀|补气|活血|祛风|麻醉)", tail) and len(tail) <= 6:
            return None
    if rel == "功效":
        if len(tail) > 8 or tail in _FLAVORS or tail.endswith("经"):
            return None
    if rel == "注意":
        tail = _norm_attention(tail)
        if not tail:
            return None
        if _STORAGE.search(tail) or "小儿酌减" in tail:
            return None
        if re.search(r"每片|每粒|薄膜|糖衣|片心|重\d|装\d", tail):
            return None
    if rel == "性味":
        tail = re.sub(r"^味", "", tail)
        tail = {"辛辣": "辛", "香": "辛", "甜": "甘", "微涩苦": "苦"}.get(tail, tail)
        if tail not in _FLAVORS:
            return None
    if rel == "归经":
        if tail in _ZANGFU:
            tail = tail + "经"
        elif tail.endswith("痛经") or tail in ("痛经", "闭经", "月经"):
            return None
        elif not (tail.endswith("经") or tail.endswith("络")):
            return None
    if rel == "炮制":
        if source == "rule" or head.endswith("-饮片") or tail in ("甘草", "生姜", "石灰"):
            return None
        if tail not in _PROCESS_OK and not re.match(r"^[醋酒盐蜜麸砂](炒|炙|蒸|煅|制)$", tail):
            return None
    if rel == "组成":
        if _LATIN.search(tail) or _BOTANY.search(tail):
            return None
        if tail.endswith(("胶囊", "颗粒", "口服液")):
            return None
        if "提取物" in head and tail.endswith(("片", "丸", "胶囊")):
            return None
    return head, rel, tail


def _split_flavors(text: str) -> List[str]:
    rest = re.sub(r"[，,、；;\\s]", "", text or "")
    found = []
    flavors = sorted(_FLAVORS, key=len, reverse=True)
    while rest:
        hit = next((f for f in flavors if rest.startswith(f)), None)
        if not hit:
            return [text] if text in _FLAVORS else ([] if found else [text])
        found.append(hit)
        rest = rest[len(hit):]
    return found or [text]


def _expand_indications(tail: str) -> List[str]:
    t = (tail or "").strip()
    if "所致的" in t:
        t = t.split("所致的")[-1]
    elif "所致" in t:
        t = t.split("所致")[-1]
    elif "之" in t and len(t) > 8:
        t = t.split("之", 1)[-1]
    if "属" in t:
        t = t.split("属")[0]
    t = t.strip("的者 ")
    parts = re.split(r"[，,、；;]", t)
    extra = []
    for p in list(parts):
        if "和" in p and len(p) > 6:
            extra.extend(p.split("和"))
            parts.remove(p)
    parts.extend(extra)
    out = []
    seen = set()
    for p in parts:
        p = p.strip("的之及与 ")
        if not p or p in seen:
            continue
        if 2 <= len(p) <= 14 and _CJK.search(p) and not _is_assay_noise(p) and not _SKIP.search(p):
            seen.add(p)
            out.append(p)
    return out


def _norm_attention(tail: str) -> str:
    t = (tail or "").strip()
    if t in ("恶心", "呕吐", "腹泻", "头痛"):
        return ""
    if re.fullmatch(r"孕妇(禁用|忌服|禁服|忌用)", t):
        return "孕妇禁用"
    if re.fullmatch(r"孕妇(慎用|慎服)|孕妇", t):
        return "孕妇慎用"
    if t in ("忌食辛辣食物", "忌辛辣", "忌食辛辣"):
        return "忌食辛辣"
    if t in ("忌食油腻", "忌油腻"):
        return "忌食油腻"
    if t in ("忌食生冷食物", "忌食生冷"):
        return "忌食生冷"
    if "辛辣" in t and "油腻" in t:
        return "忌食辛辣油腻"
    if t in ("高血压患者慎用", "高血压慎用"):
        return "高血压患者慎用"
    return t


def _split_tail(rel: str, tail: str) -> List[str]:
    if rel == "性味":
        return _split_flavors(tail)
    if rel == "功效" and re.search(r"[，,、；;]", tail or ""):
        return [p.strip() for p in re.split(r"[，,、；;]", tail) if p.strip()]
    if rel == "主治":
        expanded = _expand_indications(tail)
        return expanded or [tail]
    return [tail]


def sanitize_extracted_triples(rows: List[Dict], name_set: Optional[set] = None) -> List[Dict]:
    """抽取结果入库前的统一清洗。"""
    keep = []
    seen = set()
    for r in rows or []:
        rel = (r.get("relation") or "").strip()
        heads = repair_entity_names(r.get("head") or "", name_set)
        if not heads:
            continue
        raw_tail = r.get("tail") or ""
        for head in heads:
            for piece in _split_tail(rel, raw_tail):
                if rel in ("组成", "配伍禁忌"):
                    tails = repair_entity_names(piece, name_set) or [piece]
                else:
                    tails = [(piece or "").strip()]
                for tail in tails:
                    prepared = _prepare_triple(head, rel, tail, r.get("source") or "llm")
                    if not prepared:
                        continue
                    head2, rel2, tail2 = prepared
                    key = (head2, rel2, tail2)
                    if key in seen:
                        continue
                    seen.add(key)
                    item = dict(r)
                    item.update({
                        "head": head2, "relation": rel2, "tail": tail2,
                        "drug_name": repair_entity_name(r.get("drug_name") or head2, name_set),
                    })
                    keep.append(item)
    return keep


def _kind_of(raw: str, fallback: str) -> str:
    k = (raw or "").strip() or fallback
    return k if k in _VALID_KINDS else fallback


def _node(kind: str, label: str, relation: str, hint: str) -> Dict:
    return {
        "id": f"{kind}:{label}",
        "label": label,
        "kind": kind,
        "relation": relation,
        "hint": hint,
    }


def _get_full(store) -> Dict:
    key = _index_key(store)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and "full" in cached:
            return cached
        indication = cached or _build_index(store)
        full = _build_full_index(store, indication)
        packed = dict(indication)
        packed["full"] = full
        _CACHE[key] = packed
        return packed


def _build_full_index(store, indication: Dict) -> Dict:
    nodes: Dict[str, Dict] = {}
    outgoing = defaultdict(list)
    incoming = defaultdict(list)
    seen_edges = set()
    rel_counts: Counter = Counter()
    kind_counts: Counter = Counter()
    labels = defaultdict(list)

    def add_node(kind: str, label: str) -> Optional[str]:
        if not _ok_label(label):
            return None
        kind = _kind_of(kind, "other")
        nid = f"{kind}:{label}"
        if nid not in nodes:
            nodes[nid] = {"id": nid, "label": label, "kind": kind}
            kind_counts[kind] += 1
            if nid not in labels[label]:
                labels[label].append(nid)
        return nid

    def add_edge(hkind, head, rel_cn, tkind, tail, evidence="", source="llm"):
        name_set = indication.get("name_set") or set()
        head = repair_entity_name(head, name_set)
        for piece in _split_tail(rel_cn, tail):
            if rel_cn in ("组成", "配伍禁忌"):
                piece = repair_entity_name(piece, name_set)
            prepared = _prepare_triple(head, rel_cn, piece, source)
            if not prepared:
                continue
            head2, rel2, tail2 = prepared
            spec = _REL_NODE.get(rel2)
            if not spec:
                continue
            kind_tail = "meridian" if rel2 == "归经" else tkind
            sid = add_node(hkind, head2)
            tid = add_node(kind_tail, tail2)
            if not sid or not tid or sid == tid:
                continue
            key = (sid, rel2, tid)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            rel_counts[rel2] += 1
            item = {
                "rel": rel2,
                "rel_en": spec[1],
                "hint": spec[2],
                "other": tid,
                "evidence": evidence or "",
                "source": source or "",
            }
            outgoing[sid].append(item)
            incoming[tid].append({
                "rel": rel2,
                "rel_en": spec[1],
                "hint": spec[2],
                "other": sid,
                "evidence": evidence or "",
                "source": source or "",
            })

    rows = []
    if store is not None:
        try:
            rows = store.load_all_kg_triples()
        except Exception:
            rows = []
    for row in rows:
        rel = row.get("relation") or ""
        spec = _REL_NODE.get(rel)
        if not spec:
            continue
        add_edge(
            _kind_of(row.get("head_type"), "drug"),
            row.get("head") or "",
            rel,
            _kind_of(row.get("tail_type"), spec[0]),
            row.get("tail") or "",
            row.get("evidence") or "",
            row.get("source") or "llm",
        )

    for drug, diseases in indication.get("drug_to_diseases", {}).items():
        for disease in diseases:
            add_edge("drug", drug, "主治", "disease", disease, "", "rule")

    return {
        "nodes": nodes,
        "outgoing": outgoing,
        "incoming": incoming,
        "rel_counts": dict(rel_counts),
        "kind_counts": dict(kind_counts),
        "edge_count": len(seen_edges),
        "labels": dict(labels),
    }


def graph_stats(store) -> Dict:
    packed = _get_full(store)
    full = packed["full"]
    return {
        "nodes": len(full["nodes"]),
        "edges": full["edge_count"],
        "drugs": full["kind_counts"].get("drug", 0),
        "diseases": full["kind_counts"].get("disease", 0),
        "relations": dict(full["rel_counts"]),
    }


def query_graph(store, query: str = "", relation: str = None,
                max_neighbors: int = 32) -> Optional[Dict]:
    """空查询返回全图枢纽总览；有查询返回该实体邻域。"""
    q = (query or "").strip()
    rel = (relation or "").strip() or None
    if rel and rel not in _REL_NODE:
        rel = None
    stats = graph_stats(store)
    if not q:
        graph = _overview_graph(store, rel, max_neighbors)
    else:
        graph = _ego_graph(store, q, rel, max_neighbors)
    if graph:
        graph["stats"] = stats
    return graph


def build_drug_graph(store, query: str, max_neighbors: int = 32) -> Optional[Dict]:
    """兼容旧接口：按药名/病证取邻域图。"""
    return query_graph(store, query=query, max_neighbors=max_neighbors)


def _resolve_node(packed: Dict, query: str) -> Optional[str]:
    q = (query or "").strip()
    if not q:
        return None
    indication, full = packed, packed["full"]
    if q in indication.get("name_set", set()):
        nid = f"drug:{q}"
        if nid in full["nodes"]:
            return nid
    if q in indication.get("disease_set", set()):
        nid = f"disease:{q}"
        if nid in full["nodes"]:
            return nid
    ids = full["labels"].get(q) or []
    if ids:
        return sorted(ids, key=lambda i: _KIND_PRIORITY.get(full["nodes"][i]["kind"], 9))[0]
    drug = None
    for name in indication.get("names_sorted") or []:
        if name and name in q:
            drug = name
            break
    disease = None
    for name in indication.get("disease_sorted") or []:
        if name and name in q:
            disease = name
            break
    if drug and disease:
        if disease in q and (drug not in q or len(disease) >= len(drug)):
            return f"disease:{disease}" if f"disease:{disease}" in full["nodes"] else None
        return f"drug:{drug}" if f"drug:{drug}" in full["nodes"] else None
    if drug and f"drug:{drug}" in full["nodes"]:
        return f"drug:{drug}"
    if disease and f"disease:{disease}" in full["nodes"]:
        return f"disease:{disease}"
    contains = [
        nid for label, nids in full["labels"].items() if q in label for nid in nids
    ]
    if contains:
        return sorted(contains, key=lambda i: (
            _KIND_PRIORITY.get(full["nodes"][i]["kind"], 9),
            len(full["nodes"][i]["label"]),
        ))[0]
    return None


def _degree(full: Dict, nid: str) -> int:
    return len(full["outgoing"].get(nid, [])) + len(full["incoming"].get(nid, []))


def _overview_graph(store, relation: Optional[str], max_nodes: int) -> Dict:
    packed = _get_full(store)
    full = packed["full"]
    rel = relation or "主治"
    drugs = [
        nid for nid, node in full["nodes"].items()
        if node["kind"] == "drug"
    ]
    drugs.sort(
        key=lambda nid: (
            sum(1 for e in full["outgoing"].get(nid, []) if e["rel"] == rel),
            _degree(full, nid),
        ),
        reverse=True,
    )
    hubs = drugs[: max(8, max_nodes // 2)]
    chosen = set(hubs)
    diseases: List[str] = []
    disease_score: Counter = Counter()
    for hid in hubs:
        for edge in full["outgoing"].get(hid, []):
            if edge["rel"] != rel:
                continue
            other = full["nodes"].get(edge["other"])
            if other and other["kind"] == "disease":
                disease_score[edge["other"]] += 1
    for did, _ in disease_score.most_common(max_nodes):
        if did not in chosen:
            chosen.add(did)
            diseases.append(did)
        if len(chosen) >= max_nodes:
            break
    if len(chosen) < max_nodes:
        extra = [
            nid for nid, node in full["nodes"].items()
            if node["kind"] == "disease" and nid not in chosen
        ]
        extra.sort(key=lambda nid: _degree(full, nid), reverse=True)
        for nid in extra:
            chosen.add(nid)
            if len(chosen) >= max_nodes:
                break

    nodes = [_node("graph", "中国药典", "center", "全库知识图谱")]
    edges = []
    used_labels = {"中国药典"}
    for nid in list(hubs) + diseases:
        if nid not in chosen:
            continue
        node = full["nodes"][nid]
        if node["label"] in used_labels:
            continue
        used_labels.add(node["label"])
        hint = "高频药品" if node["kind"] == "drug" else "高频病证"
        nodes.append(_node(node["kind"], node["label"], rel, hint))
    id_set = {n["id"] for n in nodes}
    for sid in list(id_set):
        if sid.startswith("graph:"):
            continue
        for edge in full["outgoing"].get(sid, []):
            if edge["rel"] != rel:
                continue
            if edge["other"] in id_set:
                edges.append(_edge(sid, edge["other"], edge["rel_en"], edge["rel"]))
    stats = graph_stats(store)
    rel_text = "、".join(
        f"{k} {v}" for k, v in sorted(
            stats["relations"].items(), key=lambda kv: -kv[1]
        )[:6]
    )
    sections = [
        {"name": k, "chunk_type": k, "preview": f"{v} 条"}
        for k, v in sorted(stats["relations"].items(), key=lambda kv: -kv[1])
    ]
    return {
        "query": "",
        "center": {
            "name": "中国药典",
            "kind": "graph",
            "pinyin": "",
            "latin": "",
            "category": "知识图谱总览",
            "is_yinpian": False,
            "is_sub_formulation": False,
            "parent_drug": "",
            "overview": (
                f"全库 {stats['nodes']} 个实体、{stats['edges']} 条关系"
                f"（药 {stats['drugs']} / 病证 {stats['diseases']}）。"
                f"{rel_text}。点节点进入该实体邻域。"
            ),
            "sections": sections,
        },
        "nodes": nodes,
        "edges": edges,
        "stats": stats,
    }


def _ego_graph(store, query: str, relation: Optional[str], max_neighbors: int) -> Optional[Dict]:
    packed = _get_full(store)
    full = packed["full"]
    nid = _resolve_node(packed, query)
    if not nid:
        return None
    center = full["nodes"][nid]
    kind, name = center["kind"], center["label"]
    meta = packed.get("drug_meta", {}).get(name) or {}
    func = packed.get("functions", {}).get(name, "")
    neighbors = []
    rel_used: Counter = Counter()
    used_labels = {name}

    def consider(edge, incoming: bool):
        other = full["nodes"].get(edge["other"])
        if not other:
            return
        if relation and edge["rel"] != relation:
            return
        cap_key = f"{'in' if incoming else 'out'}:{edge['rel']}"
        cap = _REL_CAP.get(cap_key, _REL_CAP.get(edge["rel"], 2))
        if rel_used[cap_key] >= cap:
            return
        if other["label"] in used_labels:
            return
        if len(neighbors) >= max_neighbors:
            return
        used_labels.add(other["label"])
        rel_used[cap_key] += 1
        if incoming:
            rel_en = _REL_REVERSE_EN.get(edge["rel"], edge["rel_en"])
            zh = _REL_REVERSE_CN.get(edge["rel"], edge["rel"])
        else:
            rel_en = edge["rel_en"]
            zh = edge["rel"]
        neighbors.append((other, rel_en, edge, zh))

    names = packed.get("name_set") or set()

    def _edge_sort(e):
        other = full["nodes"].get(e["other"], {})
        known = 0 if other.get("label") in names else 1
        rel_i = _REL_ORDER.index(e["rel"]) if e["rel"] in _REL_ORDER else 99
        return (rel_i, known)

    outgoing = sorted(full["outgoing"].get(nid, []), key=_edge_sort)
    incoming = sorted(full["incoming"].get(nid, []), key=_edge_sort)
    for edge in outgoing:
        consider(edge, False)
    for edge in incoming:
        consider(edge, True)

    nodes = [_node(kind, name, "center", meta.get("category") or _REL_NODE.get("主治", ("", "", "实体"))[2])]
    edges = []
    sections = []
    cid = f"{kind}:{name}"
    for other, rel_en, edge, zh in neighbors:
        hint = "含本药的成方" if zh == "入方" else edge["hint"]
        nodes.append(_node(other["kind"], other["label"], rel_en, hint))
        edges.append(_edge(cid, other["id"], rel_en, zh))
        sections.append({
            "name": other["label"],
            "chunk_type": zh,
            "preview": f"{zh} · {(edge.get('evidence') or hint)}",
        })
    if kind == "disease":
        overview = f"药典图谱中与「{name}」相连的药品与关系如下。"
        category = "病证"
    elif kind == "drug":
        overview = func or f"「{name}」在图谱中的性味、归经、主治与组成等关系。"
        category = meta.get("category") or "药品"
    else:
        overview = f"以「{name}」为中心的药典关系。"
        category = kind
    return {
        "query": query,
        "center": {
            "name": name,
            "kind": kind,
            "pinyin": meta.get("pinyin") or "",
            "latin": meta.get("latin") or "",
            "category": category,
            "is_yinpian": bool(meta.get("is_yinpian")),
            "is_sub_formulation": False,
            "parent_drug": meta.get("parent_drug") or "",
            "overview": overview,
            "sections": sections,
        },
        "nodes": nodes,
        "edges": edges,
    }


def cleanup_stored_triples(store) -> Dict:
    """按展示规则清洗库内三元组：改 OCR 名、丢掉非实体关系、合并重复。"""
    name_set = set(store.get_all_drug_names() or [])
    rows = store.load_all_kg_triples()
    keep = sanitize_extracted_triples(rows, name_set)
    before_keys = {(r.get("head"), r.get("relation"), r.get("tail")) for r in rows}
    after_keys = {(r.get("head"), r.get("relation"), r.get("tail")) for r in keep}
    store.replace_all_kg_triples(keep)
    invalidate_graph_cache(getattr(store, "db_path", None))
    return {
        "before": len(rows),
        "after": len(keep),
        "dropped": max(len(rows) - len(keep), 0),
        "merged": max(len(before_keys) - len(after_keys) - max(len(rows) - len(keep), 0), 0),
        "renamed": sum(
            1 for r in keep
            if (r.get("head"), r.get("relation"), r.get("tail")) not in before_keys
        ),
    }
