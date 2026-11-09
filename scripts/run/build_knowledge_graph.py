# -*- coding: utf-8 -*-
"""
用 kg_triples 构建完整知识图谱索引（内存 + 枢纽总览快照）。

三元组已在 metadata.db，本脚本负责建图、打印规模、写出总览。

  python scripts/run/build_knowledge_graph.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from config import SQLITE_DB_PATH  # noqa: E402
from indexing.metadata_store import MetadataStore  # noqa: E402
from retrieval.knowledge_graph import (  # noqa: E402
    invalidate_graph_cache,
    query_graph,
    graph_stats,
)


def main():
    store = MetadataStore(SQLITE_DB_PATH)
    invalidate_graph_cache(SQLITE_DB_PATH)
    stats = graph_stats(store)
    overview = query_graph(store, query="", max_neighbors=24)
    out = ROOT / "data" / "vectorstore" / "kg_overview.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "db": SQLITE_DB_PATH,
        "stats": stats,
        "hubs": [
            {"id": n["id"], "label": n["label"], "kind": n["kind"]}
            for n in (overview or {}).get("nodes") or []
            if n.get("relation") != "center"
        ],
        "overview": (overview or {}).get("center", {}).get("overview", ""),
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"完整图谱：实体 {stats['nodes']}  关系 {stats['edges']}  "
        f"药 {stats['drugs']}  病证 {stats['diseases']}"
    )
    for rel, n in sorted(stats["relations"].items(), key=lambda kv: -kv[1]):
        print(f"  {rel}: {n}")
    print(f"总览快照: {out}")


if __name__ == "__main__":
    main()
