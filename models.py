from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class VideoItem:
    source: str
    item_id: str
    title: str
    page_url: str
    api_watch_url: str
    stream_url: str = ""
    thumb_url: str = ""
    duration: str = ""
    published_at: str = ""
    player_payload: Optional[dict] = None
