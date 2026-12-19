from __future__ import annotations

import base64
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple


MAX_SEEN_PER_SOURCE = 300
logger = logging.getLogger("tele_video_bot.storage")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.sync_repo = os.getenv("STATE_SYNC_REPO", "").strip()
        self.sync_token = os.getenv("STATE_SYNC_TOKEN", "").strip()
        self._sync_lock = threading.Lock()
        self._sync_dirty = False
        self._sync_running = False
        self.data: Dict[str, object] = {
            "subscriptions": {},
            "seen": {},
            "languages": {},
            "users": [],
            "user_profiles": {},
        }
        self._load()
        self._pull_from_remote()

    def _load_dict(self, raw: object) -> None:
        if not isinstance(raw, dict):
            return
        subs = raw.get("subscriptions", {})
        seen = raw.get("seen", {})
        langs = raw.get("languages", {})
        users = raw.get("users", [])
        profiles = raw.get("user_profiles", {})
        self.data["subscriptions"] = subs if isinstance(subs, dict) else {}
        self.data["seen"] = seen if isinstance(seen, dict) else {}
        self.data["languages"] = langs if isinstance(langs, dict) else {}
        self.data["users"] = users if isinstance(users, list) else []
        self.data["user_profiles"] = profiles if isinstance(profiles, dict) else {}

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._load_dict(raw)
        except Exception:
            pass

    def _pull_from_remote(self) -> None:
        if not self.sync_repo or not self.sync_token:
            return
        url = f"https://api.github.com/repos/{self.sync_repo}/contents/state.json?ref=main"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.sync_token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "tele-video-bot-state",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            raw_bytes = base64.b64decode(payload["content"])
            raw = json.loads(raw_bytes.decode("utf-8"))
            self._load_dict(raw)
            self._write_local()
            logger.info("Loaded remote state from %s (%d users)", self.sync_repo, len(self.get_all_users()))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                logger.warning("Remote state pull failed: HTTP %s", exc.code)
        except Exception as exc:
            logger.warning("Remote state pull failed: %s", exc)

    def _push_to_remote_worker(self) -> None:
        while True:
            with self._sync_lock:
                if not self._sync_dirty:
                    self._sync_running = False
                    return
                self._sync_dirty = False
                snapshot = json.dumps(self.data, ensure_ascii=False, indent=2).encode("utf-8")

            url = f"https://api.github.com/repos/{self.sync_repo}/contents/state.json"
            headers = {
                "Authorization": f"Bearer {self.sync_token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "tele-video-bot-state",
                "Content-Type": "application/json",
            }
            sha: Optional[str] = None
            try:
                get_req = urllib.request.Request(url + "?ref=main", headers=headers)
                with urllib.request.urlopen(get_req, timeout=15) as r:
                    sha = json.loads(r.read().decode("utf-8")).get("sha")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    logger.warning("Remote state check failed: HTTP %s", exc.code)
            except Exception as exc:
                logger.warning("Remote state check failed: %s", exc)

            body: Dict[str, object] = {
                "message": "Sync bot user state",
                "content": base64.b64encode(snapshot).decode("ascii"),
                "branch": "main",
            }
            if sha:
                body["sha"] = sha
            try:
                put_req = urllib.request.Request(
                    url,
                    data=json.dumps(body).encode("utf-8"),
                    method="PUT",
                    headers=headers,
                )
                with urllib.request.urlopen(put_req, timeout=15):
                    pass
            except Exception as exc:
                logger.warning("Remote state push failed: %s", exc)

    def _schedule_remote_sync(self) -> None:
        if not self.sync_repo or not self.sync_token:
            return
        with self._sync_lock:
            self._sync_dirty = True
            if self._sync_running:
                return
            self._sync_running = True
        t = threading.Thread(target=self._push_to_remote_worker, daemon=True)
        t.start()

    def _write_local(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def save(self, sync_remote: bool = False) -> None:
        self._write_local()
        if sync_remote:
            self._schedule_remote_sync()

    def register_user(self, chat_id: int, name: str = "", username: str = "") -> None:
        users: List[int] = self.data.setdefault("users", [])  # type: ignore[assignment]
        profiles: Dict[str, dict] = self.data.setdefault("user_profiles", {})  # type: ignore[assignment]
        key = str(chat_id)
        now = _now_iso()
        clean_name = name.strip()
        clean_user = username.strip().lstrip("@")

        is_new = chat_id not in users
        if is_new:
            users.append(chat_id)

        prof = profiles.get(key)
        if not isinstance(prof, dict):
            profiles[key] = {
                "name": clean_name,
                "username": clean_user,
                "first_seen": now,
                "last_seen": now,
            }
            self.save(sync_remote=True)
            return

        changed = is_new
        if clean_name and prof.get("name") != clean_name:
            prof["name"] = clean_name
            changed = True
        if clean_user and prof.get("username") != clean_user:
            prof["username"] = clean_user
            changed = True
        prof["last_seen"] = now
        if changed:
            self.save(sync_remote=True)
        else:
            self.save(sync_remote=False)

    def remove_user(self, chat_id: int) -> None:
        changed = False
        users: List[int] = self.data.setdefault("users", [])  # type: ignore[assignment]
        if chat_id in users:
            users.remove(chat_id)
            changed = True
        profiles: Dict[str, dict] = self.data.setdefault("user_profiles", {})  # type: ignore[assignment]
        if profiles.pop(str(chat_id), None) is not None:
            changed = True
        subs: Dict[str, List[str]] = self.data["subscriptions"]  # type: ignore[assignment]
        if subs.pop(str(chat_id), None) is not None:
            changed = True
        if changed:
            self.save(sync_remote=True)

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
        for mapping_key in ("user_profiles", "subscriptions", "languages"):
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

    def get_user_profiles(self) -> List[Tuple[int, dict]]:
        profiles: Dict[str, dict] = self.data.get("user_profiles", {})  # type: ignore[assignment]
        out: List[Tuple[int, dict]] = []
        for cid in self.get_all_users():
            prof = profiles.get(str(cid))
            out.append((cid, dict(prof) if isinstance(prof, dict) else {}))
        return out

    def get_language(self, chat_id: int) -> str:
        langs: Dict[str, str] = self.data["languages"]  # type: ignore[assignment]
        lang = langs.get(str(chat_id), "vi")
        return lang if lang in ("vi", "en") else "vi"

    def set_language(self, chat_id: int, lang: str) -> str:
        normalized = "en" if lang == "en" else "vi"
        langs: Dict[str, str] = self.data["languages"]  # type: ignore[assignment]
        langs[str(chat_id)] = normalized
        self.save(sync_remote=True)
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
            self.save(sync_remote=True)
            return False
        current.append(source)
        self.save(sync_remote=True)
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
