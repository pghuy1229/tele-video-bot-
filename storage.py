from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List


MAX_SEEN_PER_SOURCE = 300


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: Dict[str, object] = {
            "subscriptions": {},
            "seen": {},
            "languages": {},
        }
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                subs = raw.get("subscriptions", {})
                seen = raw.get("seen", {})
                langs = raw.get("languages", {})
                self.data["subscriptions"] = subs if isinstance(subs, dict) else {}
                self.data["seen"] = seen if isinstance(seen, dict) else {}
                self.data["languages"] = langs if isinstance(langs, dict) else {}
        except Exception:
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get_language(self, chat_id: int) -> str:
        langs: Dict[str, str] = self.data["languages"]  # type: ignore[assignment]
        lang = langs.get(str(chat_id), "vi")
        return lang if lang in ("vi", "en") else "vi"

    def set_language(self, chat_id: int, lang: str) -> str:
        normalized = "en" if lang == "en" else "vi"
        langs: Dict[str, str] = self.data["languages"]  # type: ignore[assignment]
        langs[str(chat_id)] = normalized
        self.save()
        return normalized

    def get_chat_subscriptions(self, chat_id: int) -> List[str]:
        subs: Dict[str, List[str]] = self.data["subscriptions"]  # type: ignore[assignment]
        return list(subs.get(str(chat_id), []))

    def toggle_subscription(self, chat_id: int, source: str) -> bool:
        subs: Dict[str, List[str]] = self.data["subscriptions"]  # type: ignore[assignment]
        key = str(chat_id)
        current = subs.setdefault(key, [])
        if source in current:
            current.remove(source)
            if not current:
                subs.pop(key, None)
            self.save()
            return False
        current.append(source)
        self.save()
        return True

    def get_subscribers_for(self, source: str) -> List[int]:
        subs: Dict[str, List[str]] = self.data["subscriptions"]  # type: ignore[assignment]
        return [int(cid) for cid, sources in subs.items() if source in sources]

    def has_seen_source(self, source: str) -> bool:
        seen: Dict[str, List[str]] = self.data["seen"]  # type: ignore[assignment]
        return bool(seen.get(source))

    def filter_unseen(self, source: str, keys: List[str]) -> List[str]:
        seen: Dict[str, List[str]] = self.data["seen"]  # type: ignore[assignment]
        known = set(seen.get(source, []))
        return [k for k in keys if k not in known]

    def mark_seen(self, source: str, keys: List[str]) -> None:
        if not keys:
            return
        seen: Dict[str, List[str]] = self.data["seen"]  # type: ignore[assignment]
        current = seen.setdefault(source, [])
        known = set(current)
        for k in keys:
            if k not in known:
                current.append(k)
                known.add(k)
        if len(current) > MAX_SEEN_PER_SOURCE:
            seen[source] = current[-MAX_SEEN_PER_SOURCE:]
        self.save()
