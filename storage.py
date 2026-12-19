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
            "users": [],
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
                users = raw.get("users", [])
                self.data["subscriptions"] = subs if isinstance(subs, dict) else {}
                self.data["seen"] = seen if isinstance(seen, dict) else {}
                self.data["languages"] = langs if isinstance(langs, dict) else {}
                self.data["users"] = users if isinstance(users, list) else []
        except Exception:
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def register_user(self, chat_id: int) -> None:
        users: List[int] = self.data.setdefault("users", [])  # type: ignore[assignment]
        if chat_id not in users:
            users.append(chat_id)
            self.save()

    def remove_user(self, chat_id: int) -> None:
        changed = False
        users: List[int] = self.data.setdefault("users", [])  # type: ignore[assignment]
        if chat_id in users:
            users.remove(chat_id)
            changed = True
        subs: Dict[str, List[str]] = self.data["subscriptions"]  # type: ignore[assignment]
        if subs.pop(str(chat_id), None) is not None:
            changed = True
        if changed:
            self.save()

    def get_all_users(self) -> List[int]:
        result: List[int] = []
        seen_ids = set()
        users: List[int] = self.data.get("users", [])  # type: ignore[assignment]
        for cid in users:
            try:
                val = int(cid)
                if val not in seen_ids:
                    seen_ids.add(val)
                    result.append(val)
            except (TypeError, ValueError):
                continue
        for mapping_key in ("subscriptions", "languages"):
            mapping: Dict[str, object] = self.data.get(mapping_key, {})  # type: ignore[assignment]
            for raw_id in mapping.keys():
                try:
                    val = int(raw_id)
                    if val not in seen_ids:
                        seen_ids.add(val)
                        result.append(val)
                except (TypeError, ValueError):
                    continue
        return result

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
