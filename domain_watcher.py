from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from clients import DEFAULT_HEADERS, make_http_client

logger = logging.getLogger("tele_video_bot.domains")
PROXY_SOURCES = {"heovl"}


@dataclass(frozen=True)
class SiteSignature:
    source_key: str
    display_name: str
    env_var: str
    prefixes: Tuple[str, ...]
    candidate_tlds: Tuple[str, ...]
    telegram_channels: Tuple[str, ...]
    markers: Tuple[str, ...]


SITE_SIGNATURES: Dict[str, SiteSignature] = {
    "viet69": SiteSignature(
        source_key="viet69",
        display_name="Viet69",
        env_var="VIET69_BASE_URL",
        prefixes=("viet69",),
        candidate_tlds=("limo", "ski", "vip", "top", "live", "club", "win", "lol", "cc", "tv", "net", "pro", "site", "xyz"),
        telegram_channels=(),
        markers=("item-video", "clip-link", "viet69"),
    ),
    "qmhsex": SiteSignature(
        source_key="qmhsex",
        display_name="QMHSEX",
        env_var="QMHSEX_BASE_URL",
        prefixes=("qmhsex", "qmh"),
        candidate_tlds=("men", "vip", "top", "live", "club", "win", "lol", "cc", "tv", "net", "pro", "site", "xyz"),
        telegram_channels=(),
        markers=("QMHSEX", "/moi-nhat", "/the-loai"),
    ),
    "heovl": SiteSignature(
        source_key="heovl",
        display_name="HeoVL",
        env_var="HEOVL_BASE_URL",
        prefixes=("heovl",),
        candidate_tlds=("im", "vip", "top", "live", "club", "win", "lol", "cc", "tv", "net", "pro", "site", "xyz"),
        telegram_channels=(),
        markers=("HeoVL", "/categories/", "/videos/"),
    ),
    "cap3": SiteSignature(
        source_key="cap3",
        display_name="Cap3",
        env_var="CAP3_BASE_URL",
        prefixes=("cap3",),
        candidate_tlds=("center", "vip", "top", "live", "club", "win", "lol", "cc", "tv", "net", "pro", "site", "xyz"),
        telegram_channels=(),
        markers=("/moi-nhat", "/xem-nhieu", "/the-loai"),
    ),
    "xemphimsexvn": SiteSignature(
        source_key="xemphimsexvn",
        display_name="XemPhimSexVN",
        env_var="XEMPHIMSEXVN_BASE_URL",
        prefixes=("xemphimsexvn",),
        candidate_tlds=("blog", "com", "net", "vip", "top", "live", "club", "cc", "tv", "site", "xyz"),
        telegram_channels=(),
        markers=("phim-sex-viet-nam", "/api/player", "xemphimsexvn"),
    ),
    "sextop1": SiteSignature(
        source_key="sextop1",
        display_name="SexTop1",
        env_var="SEXTOP1_BASE_URL",
        prefixes=("sextop1",),
        candidate_tlds=("fail", "net", "me", "vip", "top", "live", "club", "cc", "tv", "site", "xyz"),
        telegram_channels=(),
        markers=("sextop1", "tiktok-xxx", "phim-sex-viet"),
    ),
    "lauxanh": SiteSignature(
        source_key="lauxanh",
        display_name="LauXanh",
        env_var="LAUXANH_BASE_URL",
        prefixes=("lauxanh",),
        candidate_tlds=("cx", "org", "net", "vip", "top", "live", "club", "cc", "tv", "site", "xyz"),
        telegram_channels=(),
        markers=("lauxanh", "/video", "Lầu xanh"),
    ),
}


@dataclass
class DomainCheckResult:
    source_key: str
    display_name: str
    status: str  # "ok" | "updated" | "down"
    old_url: str
    active_url: str
    detail: str = ""


class DomainWatcher:
    def __init__(
        self,
        domains_file: Path,
        env_file: Path,
        clients: Dict[str, object],
        timeout: float = 15.0,
    ) -> None:
        self.domains_file = domains_file
        self.env_file = env_file
        self.clients = clients
        self.timeout = timeout
        self._down_alerted: set[str] = set()
        self._load_persisted_domains()

    def _load_persisted_domains(self) -> None:
        if not self.domains_file.exists():
            self.save_domains()
            return
        try:
            raw = json.loads(self.domains_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key, client in self.clients.items():
                    val = raw.get(key)
                    if isinstance(val, str) and val.startswith(("http://", "https://")):
                        client.base_url = val.rstrip("/")
        except Exception as exc:
            logger.warning("Failed reading %s: %s", self.domains_file, exc)

    def save_domains(self) -> None:
        data = {key: client.base_url for key, client in self.clients.items()}
        self.domains_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.domains_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.domains_file)

    def _sync_env_file(self, env_var: str, new_url: str) -> None:
        if not self.env_file.exists():
            return
        try:
            lines = self.env_file.read_text(encoding="utf-8").splitlines()
            updated = False
            out_lines: List[str] = []
            for line in lines:
                if line.startswith(f"{env_var}="):
                    out_lines.append(f"{env_var}={new_url}")
                    updated = True
                else:
                    out_lines.append(line)
            if not updated:
                out_lines.append(f"{env_var}={new_url}")
            self.env_file.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        except Exception as exc:
            logger.warning("Failed syncing %s to .env: %s", env_var, exc)

    def set_domain(self, source_key: str, new_url: str) -> Optional[str]:
        client = self.clients.get(source_key)
        sig = SITE_SIGNATURES.get(source_key)
        if not client or not sig:
            return None
        clean = new_url.strip().rstrip("/")
        if not clean.startswith(("http://", "https://")):
            clean = "https://" + clean
        old_url = client.base_url
        client.base_url = clean
        self.save_domains()
        self._sync_env_file(sig.env_var, clean)
        self._down_alerted.discard(source_key)
        return old_url

    def _matches_signature(self, html: str, sig: SiteSignature) -> bool:
        hits = sum(1 for m in sig.markers if m in html)
        return hits >= 2

    def _extract_canonical_origin(self, html: str, final_url: str, sig: SiteSignature) -> str:
        candidates: List[str] = []
        parsed_final = urlparse(final_url)
        if parsed_final.scheme in ("http", "https") and parsed_final.netloc:
            candidates.append(f"{parsed_final.scheme}://{parsed_final.netloc}")

        for pat in (
            r'rel=["\']canonical["\'][^>]+href=["\'](https?://[^"\']+)["\']',
            r'property=["\']og:url["\'][^>]+content=["\'](https?://[^"\']+)["\']',
        ):
            m = re.search(pat, html)
            if m:
                p = urlparse(m.group(1))
                if p.scheme in ("http", "https") and p.netloc:
                    candidates.append(f"{p.scheme}://{p.netloc}")

        for origin in candidates:
            host = urlparse(origin).netloc.lower()
            if any(pref in host for pref in sig.prefixes):
                return origin.rstrip("/")
        return candidates[0].rstrip("/") if candidates else ""

    async def _probe_url(
        self,
        http: httpx.AsyncClient,
        url: str,
        sig: SiteSignature,
    ) -> Optional[str]:
        try:
            resp = await http.get(url.rstrip("/") + "/")
            if resp.status_code != 200:
                return None
            if not self._matches_signature(resp.text, sig):
                return None
            canonical = self._extract_canonical_origin(
                resp.text,
                url if getattr(http, "relay_url", "") else str(resp.url),
                sig,
            )
            return canonical or url.rstrip("/")
        except Exception:
            return None

    async def _discover_from_telegram(
        self,
        http: httpx.AsyncClient,
        sig: SiteSignature,
    ) -> List[str]:
        found: List[str] = []
        for ch in sig.telegram_channels:
            try:
                resp = await http.get(f"https://t.me/s/{ch}")
                if resp.status_code != 200:
                    continue
                for pref in sig.prefixes:
                    for m in re.findall(rf"https?://(?:www\.)?{re.escape(pref)}\.[a-z0-9.-]+", resp.text, flags=re.IGNORECASE):
                        origin = m.rstrip("/")
                        if origin not in found:
                            found.append(origin)
            except Exception:
                continue
        return found

    async def check_one(self, source_key: str) -> DomainCheckResult:
        client = self.clients[source_key]
        sig = SITE_SIGNATURES[source_key]
        old_url = client.base_url

        heovl_relay = os.getenv("HEOVL_RELAY_URL", "").strip() if source_key == "heovl" else ""
        async with make_http_client(
            timeout=self.timeout,
            use_proxy=(source_key in PROXY_SOURCES and not heovl_relay),
            relay_url=heovl_relay,
        ) as http:
            # 1. Check current active domain (handles direct 301/302 or canonical shift too)
            live_origin = await self._probe_url(http, old_url, sig)
            if live_origin:
                self._down_alerted.discard(source_key)
                if live_origin != old_url:
                    self.set_domain(source_key, live_origin)
                    return DomainCheckResult(
                        source_key=source_key,
                        display_name=sig.display_name,
                        status="updated",
                        old_url=old_url,
                        active_url=live_origin,
                        detail="redirect/canonical",
                    )
                return DomainCheckResult(
                    source_key=source_key,
                    display_name=sig.display_name,
                    status="ok",
                    old_url=old_url,
                    active_url=old_url,
                )

            # 2. Current domain is down/blocked: gather candidate mirrors
            candidates: List[str] = []
            tg_urls = await self._discover_from_telegram(http, sig)
            candidates.extend(tg_urls)
            for pref in sig.prefixes:
                for tld in sig.candidate_tlds:
                    cand = f"https://{pref}.{tld}"
                    if cand != old_url and cand not in candidates:
                        candidates.append(cand)

            sem = asyncio.Semaphore(6)

            async def test_cand(u: str) -> Optional[str]:
                async with sem:
                    return await self._probe_url(http, u, sig)

            results = await asyncio.gather(*(test_cand(c) for c in candidates))
            for resolved in results:
                if resolved:
                    self.set_domain(source_key, resolved)
                    return DomainCheckResult(
                        source_key=source_key,
                        display_name=sig.display_name,
                        status="updated",
                        old_url=old_url,
                        active_url=resolved,
                        detail="mirror-probe",
                    )

        return DomainCheckResult(
            source_key=source_key,
            display_name=sig.display_name,
            status="down",
            old_url=old_url,
            active_url=old_url,
            detail="unreachable",
        )

    async def check_all(self, skip_sources: Optional[set[str]] = None) -> List[DomainCheckResult]:
        keys = [k for k in self.clients.keys() if not skip_sources or k not in skip_sources]
        return await asyncio.gather(*(self.check_one(k) for k in keys))

    def should_alert_down(self, source_key: str) -> bool:
        if source_key in self._down_alerted:
            return False
        self._down_alerted.add(source_key)
        return True
