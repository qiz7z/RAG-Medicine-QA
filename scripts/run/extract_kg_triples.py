# -*- coding: utf-8 -*-
"""
调用 Agnes 从药典原文抽取知识图谱三元组，写入 metadata.db 的 kg_triples。

用法:
  python scripts/run/extract_kg_triples.py
  python scripts/run/extract_kg_triples.py --limit 20
  python scripts/run/extract_kg_triples.py --resume   # 跳过已抽过的药
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from config import SQLITE_DB_PATH, LLM_MODEL  # noqa: E402
from generation.llm_client import LLMClient  # noqa: E402
from indexing.metadata_store import MetadataStore  # noqa: E402
from retrieval.knowledge_graph import invalidate_graph_cache  # noqa: E402
from retrieval.triple_extract import (  # noqa: E402
    extract_triples_for_drug,
    seed_rule_triples,
)


def _candidate_drugs(store) -> list:
    import re
    rows = store.conn.execute(
        "SELECT DISTINCT drug_name FROM chunks "
        "WHERE drug_name NOT LIKE '%-饮片' "
        "AND (content LIKE '%功能与主治%' OR content LIKE '%【注意】%' "
        "OR section LIKE '%处方%' OR section LIKE '%性味%')"
    ).fetchall()
    names = []
    for row in rows:
        name = row["drug_name"]
        if re.match(r"^[\u4e00-\u9fa5]", str(name)):
            names.append(name)
    return names


def main():
    parser = argparse.ArgumentParser(description="Agnes 抽取药典知识图谱三元组")
    parser.add_argument("--limit", type=int, default=0, help="最多抽几味药，0 表示全部")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--resume", action="store_true", help="跳过已有 llm 三元组的药")
    parser.add_argument("--no-seed", action="store_true", help="不写入规则边")
    args = parser.parse_args()

    store = MetadataStore(SQLITE_DB_PATH)
    if not args.no_seed:
        n_seed = seed_rule_triples(store)
        print(f"规则边写入 {n_seed} 条", flush=True)

    drugs = _candidate_drugs(store)
    if args.resume:
        done = store.kg_extracted_drugs()
        drugs = [d for d in drugs if d not in done]
        print(f"断点续跑：剩余 {len(drugs)} 味", flush=True)
    drugs = drugs[args.offset:]
    if args.limit and args.limit > 0:
        drugs = drugs[: args.limit]

    print(f"模型 {LLM_MODEL}  · 待抽取 {len(drugs)} 味药", flush=True)
    if not drugs:
        print(f"当前三元组总数 {store.kg_triple_count()}")
        return

    llm = LLMClient()
    ok = fail = added = 0
    t0 = time.time()
    for i, name in enumerate(drugs, 1):
        try:
            triples = extract_triples_for_drug(llm, store, name)
            n = store.upsert_kg_triples(triples)
            added += n
            ok += 1
            print(f"[{i}/{len(drugs)}] {name}: +{n} 条", flush=True)
        except Exception as e:
            fail += 1
            print(f"[{i}/{len(drugs)}] {name}: 失败 {e}", flush=True)
        if i % 20 == 0:
            elapsed = time.time() - t0
            print(f"  进度 {i}/{len(drugs)} 成功{ok} 失败{fail} 新增{added} 用时{elapsed:.0f}s")

    invalidate_graph_cache()
    print(
        f"完成：成功 {ok} 失败 {fail} 新增 {added} 条；库中共 {store.kg_triple_count()} 条"
    )
    store.close()


if __name__ == "__main__":
    main()
