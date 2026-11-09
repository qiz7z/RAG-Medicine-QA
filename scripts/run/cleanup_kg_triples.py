# -*- coding: utf-8 -*-
"""清洗 kg_triples：OCR 药名、贮藏当注意、分类当来源、用法剂量等。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from config import SQLITE_DB_PATH  # noqa: E402
from indexing.metadata_store import MetadataStore  # noqa: E402
from retrieval.knowledge_graph import cleanup_stored_triples  # noqa: E402


def main():
    store = MetadataStore(SQLITE_DB_PATH)
    stats = cleanup_stored_triples(store)
    print(
        f"清洗完成：{stats['before']} → {stats['after']} 条；"
        f"删除 {stats['dropped']}，合并 {stats['merged']}，改名 {stats['renamed']}"
    )


if __name__ == "__main__":
    main()
