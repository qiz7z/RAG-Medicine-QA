# -*- coding: utf-8 -*-
from retrieval.image_search import _parse_bing_async, pick_drug_name


def test_parse_bing_async_extracts_thumbs():
    html = '''
    <div m="{&quot;murl&quot;:&quot;https://example.com/a.jpg&quot;,&quot;turl&quot;:&quot;https://t.cn/a.jpg&quot;,&quot;t&quot;:&quot;黄芪药材&quot;}"></div>
    '''
    # after unescape in parser
    raw = html.replace("&quot;", '"')
    items = _parse_bing_async(raw, limit=3)
    assert items
    assert items[0]["thumb_url"].startswith("https://")


def test_pick_drug_name_from_sources():
    sources = [
        {"drug_name": "黄芪"},
        {"drug_name": "黄芪"},
        {"drug_name": "当归"},
    ]
    assert pick_drug_name("它的用法", sources=sources) == "黄芪"


def test_pick_drug_name_empty():
    assert pick_drug_name("今天天气怎么样") == ""
