# -*- coding: utf-8 -*-
"""药材形态参考图检索。

药典无随文配图，用户往往不知道饮片/原植物长什么样。
这里用公开网页图片搜索（必应）取前几张作为「形态参考」，
必须带免责声明：非药典原图，不能用于鉴别或购药。
"""
from __future__ import annotations

import logging
import re
from html import unescape
from typing import Dict, List, Optional
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
BING_ASYNC = "https://cn.bing.com/images/async"
DISCLAIMER = "网络形态参考图，非《中国药典》原图，不能用于药材鉴别、真伪判断或购买依据。"

_CACHE: Dict[str, List[Dict]] = {}


def pick_drug_name(query: str, sources: Optional[List[Dict]] = None, parser=None) -> str:
    """从检索来源或查询解析里取出最可能的药典药名；识别不到则空串。"""
    if sources:
        names = [s.get("drug_name") for s in sources if s.get("drug_name")]
        if names:
            from collections import Counter
            return Counter(names).most_common(1)[0][0]
    if parser is not None and query:
        try:
            found = parser.parse(query).get("drug_names") or []
            if found:
                return found[0]
        except Exception:
            pass
    return ""


def search_reference_images(drug_name: str, limit: int = 3) -> List[Dict]:
    """按药名检索参考图，返回最多 limit 条。失败时返回空列表。"""
    drug_name = (drug_name or "").strip()
    if not drug_name:
        return []
    limit = max(1, min(int(limit), 6))
    cache_key = f"{drug_name}::{limit}"
    if cache_key in _CACHE:
        return _CACHE[cache_key]

    q = f"{drug_name} 药材"
    url = f"{BING_ASYNC}?q={quote(q)}&first=1&count=12&mmasync=1"
    try:
        r = requests.get(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
            timeout=8,
        )
        r.raise_for_status()
        items = _parse_bing_async(r.text, limit=limit)
    except Exception as e:
        logger.warning("参考图检索失败 (%s): %s", drug_name, e)
        items = []

    _CACHE[cache_key] = items
    if len(_CACHE) > 256:
        # 丢掉最早写入的一批，避免进程常驻时无限涨
        for old in list(_CACHE.keys())[:64]:
            _CACHE.pop(old, None)
    return items


def _parse_bing_async(html: str, limit: int) -> List[Dict]:
    text = unescape(html or "")
    thumbs = re.findall(r'"turl":"(https?://[^"]+)"', text)
    titles = re.findall(r'"t":"([^"]*)"', text)
    pages = re.findall(r'"purl":"(https?://[^"]+)"', text)
    seen = set()
    out: List[Dict] = []
    for i, thumb in enumerate(thumbs):
        thumb = thumb.replace("\\u0026", "&").replace("\\/", "/")
        if not thumb or thumb in seen:
            continue
        if any(x in thumb.lower() for x in (".svg", ".gif")):
            continue
        seen.add(thumb)
        title = unescape(titles[i]) if i < len(titles) else ""
        page = pages[i].replace("\\u0026", "&") if i < len(pages) else ""
        out.append({
            "title": title[:80],
            "thumb_url": thumb,
            "page_url": page,
        })
        if len(out) >= limit:
            break
    return out
