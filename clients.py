from __future__ import annotations

import asyncio
import base64
import io
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple
from urllib.parse import quote_plus, urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from PIL import Image

try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:  # pragma: no cover
    CurlAsyncSession = None  # type: ignore[assignment]

from models import VideoItem

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
}


class BrowserAsyncClient:
    """Async HTTP client preferring Chrome TLS impersonation via curl_cffi."""

    def __init__(
        self,
        timeout: float = 20.0,
        headers: Optional[dict] = None,
        follow_redirects: bool = True,
        use_proxy: bool = False,
        relay_url: str = "",
    ) -> None:
        self.timeout = timeout
        self.headers = dict(headers or DEFAULT_HEADERS)
        self.follow_redirects = follow_redirects
        self.relay_url = relay_url.strip()
        proxy = None
        if use_proxy and not self.relay_url:
            proxy = (
                os.getenv("PROXY_URL")
                or os.getenv("HTTPS_PROXY")
                or os.getenv("HTTP_PROXY")
                or ""
            ).strip() or None
        if CurlAsyncSession is not None:
            self._curl = CurlAsyncSession(
                impersonate="chrome",
                headers=self.headers,
                timeout=timeout,
                allow_redirects=follow_redirects,
                proxy=proxy,
            )
            self._httpx: Optional[httpx.AsyncClient] = None
        else:
            self._curl = None
            self._httpx = httpx.AsyncClient(
                headers=self.headers,
                timeout=timeout,
                follow_redirects=follow_redirects,
                proxy=proxy,
            )

    async def __aenter__(self) -> "BrowserAsyncClient":
        if self._curl is not None:
            await self._curl.__aenter__()
        elif self._httpx is not None:
            await self._httpx.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._curl is not None:
            await self._curl.__aexit__(exc_type, exc, tb)
        elif self._httpx is not None:
            await self._httpx.__aexit__(exc_type, exc, tb)

    async def aclose(self) -> None:
        if self._curl is not None:
            await self._curl.close()
        elif self._httpx is not None:
            await self._httpx.aclose()

    async def get(self, url: str, **kwargs):
        if self.relay_url:
            params = kwargs.pop("params", None)
            target = url
            if params:
                sep = "&" if "?" in target else "?"
                target = f"{target}{sep}{urlencode(params)}"
            kwargs["params"] = {"url": target}
            url = self.relay_url
        if self._curl is not None:
            if "follow_redirects" in kwargs:
                kwargs["allow_redirects"] = kwargs.pop("follow_redirects")
            return await self._curl.get(url, **kwargs)
        assert self._httpx is not None
        return await self._httpx.get(url, **kwargs)

    async def post(self, url: str, **kwargs):
        if self._curl is not None:
            if "follow_redirects" in kwargs:
                kwargs["allow_redirects"] = kwargs.pop("follow_redirects")
            return await self._curl.post(url, **kwargs)
        assert self._httpx is not None
        return await self._httpx.post(url, **kwargs)


def make_http_client(
    timeout: float = 20.0,
    headers: Optional[dict] = None,
    follow_redirects: bool = True,
    use_proxy: bool = False,
    relay_url: str = "",
) -> BrowserAsyncClient:
    return BrowserAsyncClient(
        timeout=timeout,
        headers=headers,
        follow_redirects=follow_redirects,
        use_proxy=use_proxy,
        relay_url=relay_url,
    )

_BLOCKED_PATTERNS = (
    r"\bcap\s*[123]\b",
    r"\bcap[-_]?[123]\b",
    r"\bhoc\s*sinh\s*cap\b",
    r"\btieu\s*hoc\b",
    r"\btrung\s*hoc\s*co\s*so\b",
    r"\bthcs\b",
    r"\bchild\b",
    r"\bminor\b",
    r"\bunderage\b",
    r"\bloli\b",
    r"\bshota\b",
    r"\b2k(?:1[0-9]|2[0-9])\b",
    r"\btre\s*em\b",
)


def _normalize_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.replace("đ", "d").replace("Đ", "D").lower()


def is_allowed_text(*parts: str) -> bool:
    joined = " ".join(p for p in parts if p)
    cleaned = re.sub(r"https?://cap3\.[a-z0-9.-]+", " ", joined, flags=re.IGNORECASE)
    norm = _normalize_ascii(cleaned)
    return not any(re.search(pat, norm) for pat in _BLOCKED_PATTERNS)


def _format_duration_seconds(seconds: float) -> str:
    sec = int(round(seconds))
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _format_duration(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if ":" in val:
        parts = val.split(":")
        # Normalize HH:MM:SS.000 -> MM:SS or H:MM:SS
        try:
            if len(parts) == 3:
                h = int(parts[0])
                m = int(parts[1])
                s = int(float(parts[2]))
                return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"
            if len(parts) == 2:
                m = int(parts[0])
                s = int(float(parts[1]))
                return f"{m:02d}:{s:02d}"
        except ValueError:
            return val
        return val
    try:
        return _format_duration_seconds(float(val))
    except ValueError:
        return ""


def decode_qmhsex_data_png(buf: bytes) -> str:
    if len(buf) < 3 or buf[0] not in (0xFF, 0x89):
        return ""
    key = buf[1] ^ 0xA7
    out = bytes(buf[i] ^ key ^ ((((i - 2) * 31) + 17) & 255) for i in range(2, len(buf)))
    return out.decode("utf-8", "ignore")


def _sum_m3u8_duration(m3u8_text: str) -> str:
    exts = [float(x) for x in re.findall(r"#EXTINF:([\d.]+)", m3u8_text)]
    return _format_duration_seconds(sum(exts)) if exts else ""


def _extract_duration_from_soup(soup: BeautifulSoup) -> str:
    meta = soup.select_one('meta[property="video:duration"], meta[itemprop="duration"]')
    if meta and meta.get("content"):
        dur = _format_duration(str(meta["content"]))
        if dur:
            return dur
    el = soup.select_one(".xnvn-dur, .duration, .video-duration, span.time")
    if el:
        dur = _format_duration(el.get_text(strip=True))
        if dur:
            return dur
    return ""


def _convert_image_for_telegram(raw: bytes, content_type: str) -> bytes:
    """Ensure thumbnail bytes are JPEG/PNG so Telegram sendPhoto accepts WebP sources."""
    ct = content_type.lower()
    if "jpeg" in ct or "jpg" in ct or "png" in ct:
        return raw
    try:
        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGB")
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=88)
            return buf.getvalue()
    except Exception:
        return raw


async def download_thumbnail(
    client: httpx.AsyncClient,
    thumb_url: str,
    referer: str,
) -> Optional[Tuple[bytes, str]]:
    if not thumb_url or thumb_url.startswith("data:"):
        return None
    for attempt in range(2):
        try:
            resp = await client.get(
                thumb_url,
                headers={"Referer": referer, "Accept": "image/*,*/*;q=0.8"},
                follow_redirects=True,
            )
            if resp.status_code != 200 or not resp.content:
                if attempt == 0:
                    continue
                return None
            ct = resp.headers.get("Content-Type", "")
            converted = _convert_image_for_telegram(resp.content, ct)
            ext = "png" if "png" in ct.lower() else "jpg"
            return converted, f"thumb.{ext}"
        except Exception:
            if attempt == 0:
                continue
            return None
    return None


def _build_wp_page_url(base_path_url: str, page: int, query_params: Optional[dict] = None) -> str:
    parsed = urlparse(base_path_url)
    path = parsed.path.rstrip("/")
    path = re.sub(r"/page/\d+$", "", path)
    if page > 1:
        path = f"{path}/page/{page}/"
    else:
        path = f"{path}/" if path else "/"
    url = f"{parsed.scheme}://{parsed.netloc}{path}"
    if query_params:
        return f"{url}?{urlencode(query_params)}"
    if parsed.query:
        return f"{url}?{parsed.query}"
    return url


def _build_query_page_url(base_url: str, page: int) -> str:
    if page <= 1:
        return base_url
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}page={page}"


class Viet69Client:
    source_key = "viet69"
    display_name = "Viet69"

    def __init__(self, base_url: str, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _make_client(self) -> BrowserAsyncClient:
        relay = os.getenv("HEOVL_RELAY_URL", "").strip()
        return make_http_client(timeout=self.timeout, use_proxy=(not relay), relay_url=relay)

    async def fetch_latest(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        url = _build_wp_page_url(f"{self.base_url}/", page)
        return await self.fetch_from_listing(url, limit=limit)

    async def fetch_hot(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        url = _build_wp_page_url(f"{self.base_url}/", page, {"orderby": "views"})
        return await self.fetch_from_listing(url, limit=limit)

    async def search(self, query: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        if not is_allowed_text(query):
            return []
        url = _build_wp_page_url(f"{self.base_url}/", page, {"s": query})
        return await self.fetch_from_listing(url, limit=limit)

    async def fetch_category(self, cat_url: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        url = _build_wp_page_url(cat_url, page)
        return await self.fetch_from_listing(url, limit=limit)

    async def fetch_categories(self) -> List[Tuple[str, str]]:
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(f"{self.base_url}/")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            items: List[Tuple[str, str]] = []
            seen = set()
            for a in soup.select("#main-nav a, .menu a"):
                href = (a.get("href") or "").strip()
                label = a.get_text(strip=True)
                if not href or not label or "/lienhe" in href:
                    continue
                full_url = urljoin(self.base_url + "/", href)
                if not full_url.startswith(self.base_url) or full_url in seen:
                    continue
                if not is_allowed_text(label, full_url):
                    continue
                seen.add(full_url)
                items.append((label, full_url))
            return items

    async def fetch_tags(self, limit: int = 24) -> List[Tuple[str, str]]:
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(f"{self.base_url}/")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            items: List[Tuple[str, str]] = []
            seen = set()
            for a in soup.select("a[href*='/tag/']"):
                href = (a.get("href") or "").strip()
                label = a.get_text(strip=True)
                if not href or not label:
                    continue
                full_url = urljoin(self.base_url + "/", href)
                if full_url in seen or not is_allowed_text(label, full_url):
                    continue
                seen.add(full_url)
                items.append((f"#{label}", full_url))
                if len(items) >= limit:
                    break
            return items

    async def fetch_from_listing(self, listing_url: str, limit: Optional[int] = None) -> List[VideoItem]:
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(listing_url)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            cards = soup.select(".loop-content div.item-video") or soup.select("div.item-video")
            candidates: List[Tuple[str, str, str, str, str]] = []
            seen_urls = set()
            for card in cards:
                link_el = card.select_one("a.clip-link")
                if not link_el:
                    continue
                page_url = (link_el.get("href") or "").strip()
                if not page_url or page_url in seen_urls:
                    continue
                seen_urls.add(page_url)

                title = (link_el.get("title") or "").strip()
                if not title:
                    h2 = card.select_one("h2.entry-title")
                    title = h2.get_text(strip=True) if h2 else page_url
                if not is_allowed_text(title, page_url):
                    continue
                item_id = (link_el.get("data-id") or card.get("id") or page_url).strip()

                img_el = card.select_one("img")
                thumb_url = ""
                if img_el:
                    thumb_url = (
                        img_el.get("data-src")
                        or img_el.get("data-lazy-src")
                        or img_el.get("src")
                        or ""
                    ).strip()
                dur = _extract_duration_from_soup(card)
                candidates.append((item_id, title, page_url, thumb_url, dur))
                if limit and limit > 0 and len(candidates) >= limit:
                    break

            sem = asyncio.Semaphore(20)

            async def resolve_one(entry: Tuple[str, str, str, str, str]) -> VideoItem:
                item_id, title, page_url, thumb_url, dur = entry
                async with sem:
                    api_watch_url, _, _, page_dur, payload = await self._resolve_page_details(client, page_url)
                final_title = title or page_url
                if payload:
                    payload["title"] = final_title
                return VideoItem(
                    source=self.source_key,
                    item_id=item_id,
                    title=final_title,
                    page_url=page_url,
                    api_watch_url=api_watch_url or page_url,
                    thumb_url=thumb_url,
                    duration=dur or page_dur,
                    player_payload=payload,
                )

            return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def resolve_single_link(self, page_url: str) -> Optional[VideoItem]:
        if not is_allowed_text(page_url):
            return None
        async with make_http_client(timeout=self.timeout) as client:
            api_watch_url, title, thumb_url, dur, payload = await self._resolve_page_details(client, page_url)
            if (not title and not api_watch_url) or not is_allowed_text(title, page_url):
                return None
            final_title = title or page_url
            if payload:
                payload["title"] = final_title
            return VideoItem(
                source=self.source_key,
                item_id=page_url,
                title=final_title,
                page_url=page_url,
                api_watch_url=api_watch_url or page_url,
                thumb_url=thumb_url,
                duration=dur,
                player_payload=payload,
            )

    async def _resolve_emb_cd_vs(self, client: httpx.AsyncClient, embed_url: str, uuid_hint: str = "") -> Tuple[str, str]:
        vid_id = uuid_hint
        m = re.search(r"/embed/([a-f0-9-]+)", embed_url)
        if m:
            vid_id = m.group(1)
        if not vid_id:
            return "", ""
        host = urlparse(embed_url).netloc or "emb.cd-vs.com"
        scheme = urlparse(embed_url).scheme or "https"
        try:
            api_resp = await client.get(
                f"{scheme}://{host}/api/get-video",
                params={"id": vid_id, "counter": "0", "tried_ids": ""},
                headers={
                    "Referer": f"{scheme}://{host}/embed/{vid_id}",
                    "Origin": f"{scheme}://{host}",
                    "Accept": "application/json, text/plain, */*",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            if api_resp.status_code == 200:
                data = api_resp.json()
                if isinstance(data, dict):
                    direct_url = (data.get("url") or "").strip()
                    if not direct_url:
                        urls = data.get("urls")
                        if isinstance(urls, list) and urls:
                            direct_url = str(urls[0]).strip()
                    if direct_url:
                        dur = await self._extract_stream_duration(client, direct_url, f"{scheme}://{host}/")
                        return direct_url, dur
        except Exception:
            pass
        return "", ""

    async def _extract_stream_duration(self, client: httpx.AsyncClient, stream_url: str, referer: str) -> str:
        try:
            if "blogger.com/video.g" in stream_url:
                resp = await client.get(stream_url)
                if resp.status_code == 200:
                    m = re.search(r'dur(?:=|\\u003d|%3D)([\d.]+)', resp.text)
                    if m:
                        return _format_duration_seconds(float(m.group(1)))
            elif ".m3u8" in stream_url:
                resp = await client.get(stream_url, headers={"Referer": referer})
                if resp.status_code == 200:
                    text = resp.text
                    if "#EXT-X-STREAM-INF" in text:
                        variants = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
                        if variants:
                            sub_url = urljoin(stream_url, variants[0])
                            sub_resp = await client.get(sub_url, headers={"Referer": referer})
                            if sub_resp.status_code == 200:
                                text = sub_resp.text
                    dur = _sum_m3u8_duration(text)
                    if dur:
                        return dur
        except Exception:
            pass
        return ""

    async def _resolve_page_details(
        self,
        client: httpx.AsyncClient,
        page_url: str,
    ) -> Tuple[str, str, str, str, Optional[dict]]:
        try:
            page_resp = await client.get(page_url)
            if page_resp.status_code != 200:
                return "", "", "", "", None
            soup = BeautifulSoup(page_resp.text, "lxml")

            title = ""
            og_title = soup.select_one('meta[property="og:title"]')
            if og_title and og_title.get("content"):
                title = str(og_title["content"]).strip()
            if not title:
                h1 = soup.select_one("h1.entry-title, h1")
                if h1:
                    title = h1.get_text(strip=True)

            thumb_url = ""
            og_img = soup.select_one('meta[property="og:image"]')
            if og_img and og_img.get("content"):
                thumb_url = str(og_img["content"]).strip()

            dur = _extract_duration_from_soup(soup)

            loader = soup.select_one("div.movieLoader")
            movie_id = (loader.get("data-movie") if loader else None) or ""
            vtype = (loader.get("data-type") if loader else None) or ""

            if not movie_id:
                btn = soup.select_one("button.video2-btn")
                if btn:
                    movie_id = (btn.get("data-video") or "").strip()
                    vtype = (btn.get("data-type") or "").strip()

            if not movie_id:
                # Member uploads (/bai-viet/) use HTML5 video[data-src] HLS playlist
                v_el = soup.select_one("video[data-src], video source[src]")
                if v_el:
                    v_src = (v_el.get("data-src") or v_el.get("src") or "").strip()
                    if v_src:
                        stream_dur = await self._extract_stream_duration(client, v_src, self.base_url + "/")
                        payload = (
                            {"source": "hls", "m3u8_url": v_src, "referer": self.base_url + "/", "title": title}
                            if ".m3u8" in v_src
                            else None
                        )
                        return v_src, title, thumb_url, dur or stream_dur, payload
                return "", title, thumb_url, dur, None

            decoded_uuid = ""
            try:
                raw_dec = base64.b64decode(movie_id).decode("utf-8", "ignore").strip()
                if re.fullmatch(r"[a-f0-9-]{16,64}", raw_dec):
                    decoded_uuid = raw_dec
            except Exception:
                pass

            if str(vtype) != "10" and decoded_uuid:
                direct, stream_dur = await self._resolve_emb_cd_vs(
                    client, "https://emb.cd-vs.com/embed/" + decoded_uuid, decoded_uuid
                )
                if direct:
                    payload = (
                        {"source": "hls", "m3u8_url": direct, "referer": "https://emb.cd-vs.com/", "title": title}
                        if ".m3u8" in direct
                        else None
                    )
                    return direct, title, thumb_url, dur or stream_dur, payload

            endpoint = "/get.xvideo.php" if str(vtype) == "10" else "/get.video.php"
            api_resp = await client.post(
                f"{self.base_url}{endpoint}",
                data={"movie_id": movie_id, "type": vtype, "index": "1"},
                headers={
                    "Referer": page_url,
                    "Origin": self.base_url,
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            if api_resp.status_code != 200:
                return "", title, thumb_url, dur, None

            iframe_match = re.search(r'<iframe[^>]+src=["\']([^"\']+)["\']', api_resp.text)
            if iframe_match:
                embed_src = urljoin(self.base_url, iframe_match.group(1).strip())
                if "emb.cd-vs.com" in embed_src or "/embed/" in embed_src:
                    direct, stream_dur = await self._resolve_emb_cd_vs(client, embed_src, decoded_uuid)
                    if direct:
                        emb_origin = f"{urlparse(embed_src).scheme or 'https'}://{urlparse(embed_src).netloc or 'emb.cd-vs.com'}/"
                        payload = (
                            {"source": "hls", "m3u8_url": direct, "referer": emb_origin, "title": title}
                            if ".m3u8" in direct
                            else None
                        )
                        return direct, title, thumb_url, dur or stream_dur, payload
                return embed_src, title, thumb_url, dur, None

            media_match = re.search(
                r'https?://[^\s"\'<>]+(?:\.m3u8|\.mp4|/embed/[^\s"\'<>]+)',
                api_resp.text,
            )
            if media_match:
                return media_match.group(0).strip(), title, thumb_url, dur, None
            return "", title, thumb_url, dur, None
        except Exception:
            return "", "", "", "", None


class QmhsexClient:
    def __init__(
        self,
        base_url: str,
        timeout: float = 20.0,
        source_key: str = "qmhsex",
        display_name: str = "QMHSEX",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.source_key = source_key
        self.display_name = display_name

    def _make_client(self) -> BrowserAsyncClient:
        relay = os.getenv("HEOVL_RELAY_URL", "").strip()
        return make_http_client(timeout=self.timeout, use_proxy=(not relay), relay_url=relay)

    async def fetch_latest(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        url = _build_query_page_url(f"{self.base_url}/moi-nhat", page)
        items = await self.fetch_from_listing(url, limit=limit)
        if not items and page <= 1:
            return await self._fetch_rss_items(limit=limit)
        return items

    async def fetch_hot(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        url = _build_query_page_url(f"{self.base_url}/xem-nhieu", page)
        return await self.fetch_from_listing(url, limit=limit)

    async def search(self, query: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        if not is_allowed_text(query):
            return []
        url = _build_query_page_url(f"{self.base_url}/tim-kiem?q={quote_plus(query.strip())}", page)
        return await self.fetch_from_listing(url, limit=limit)

    async def fetch_category(self, cat_url: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_from_listing(_build_query_page_url(cat_url, page), limit=limit)

    async def fetch_categories(self, limit: int = 80) -> List[Tuple[str, str]]:
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(f"{self.base_url}/the-loai")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            items: List[Tuple[str, str]] = []
            seen = set()
            for a in soup.select("a[href*='/the-loai/']"):
                href = (a.get("href") or "").strip()
                if not href:
                    continue
                full_url = urljoin(self.base_url + "/", href)
                if full_url in seen:
                    continue
                span = a.select_one("span, h3, p")
                raw_label = span.get_text(" ", strip=True) if span else a.get_text(" ", strip=True)
                label = re.sub(r"\s*(HOT|\d[\d.,]*\s*video)\s*$", "", raw_label, flags=re.IGNORECASE).strip()
                if not label:
                    label = href.rstrip("/").rsplit("/", 1)[-1]
                if not is_allowed_text(label, full_url):
                    continue
                seen.add(full_url)
                items.append((label, full_url))
                if len(items) >= limit:
                    break
            return items

    async def fetch_tags(self, limit: int = 24) -> List[Tuple[str, str]]:
        cats = await self.fetch_categories(limit=limit)
        return [(f"#{label.lstrip('#')}", url) for label, url in cats]

    async def fetch_from_listing(self, listing_url: str, limit: Optional[int] = None) -> List[VideoItem]:
        async with make_http_client(timeout=self.timeout) as client:
            candidates = await self._parse_listing_page(client, listing_url, limit)
            return await self._hydrate_candidates(client, candidates)

    async def _fetch_rss_items(self, limit: Optional[int] = None) -> List[VideoItem]:
        async with make_http_client(timeout=self.timeout) as client:
            candidates = await self._fetch_from_rss(client, limit)
            return await self._hydrate_candidates(client, candidates)

    async def _hydrate_candidates(
        self,
        client: httpx.AsyncClient,
        candidates: List[Tuple[str, str, str, str, str]],
    ) -> List[VideoItem]:
        sem = asyncio.Semaphore(36)

        async def resolve_one(entry: Tuple[str, str, str, str, str]) -> VideoItem:
            item_id, title, page_url, thumb_url, published_at = entry
            async with sem:
                embed_url, m3u8_url, og_thumb, page_title, dur = await self._resolve_watch_api(client, page_url)
            final_title = title or page_title or page_url
            payload = {"source": "qmhsex", "embed_url": embed_url, "title": final_title} if embed_url else None
            return VideoItem(
                source=self.source_key,
                item_id=item_id,
                title=final_title,
                page_url=page_url,
                api_watch_url=embed_url or m3u8_url or page_url,
                stream_url=m3u8_url,
                thumb_url=thumb_url or og_thumb,
                duration=dur,
                published_at=published_at,
                player_payload=payload,
            )

        return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def resolve_single_link(self, page_url: str) -> Optional[VideoItem]:
        if not is_allowed_text(page_url):
            return None
        async with make_http_client(timeout=self.timeout) as client:
            embed_url, m3u8_url, og_thumb, page_title, dur = await self._resolve_watch_api(client, page_url)
            if (not page_title and not embed_url and not m3u8_url) or not is_allowed_text(page_title, page_url):
                return None
            item_id = page_url.rstrip("/").rsplit("/", 1)[-1]
            final_title = page_title or page_url
            payload = {"source": "qmhsex", "embed_url": embed_url, "title": final_title} if embed_url else None
            return VideoItem(
                source=self.source_key,
                item_id=item_id,
                title=final_title,
                page_url=page_url,
                api_watch_url=embed_url or m3u8_url or page_url,
                stream_url=m3u8_url,
                thumb_url=og_thumb,
                duration=dur,
                player_payload=payload,
            )

    async def _parse_listing_page(
        self,
        client: httpx.AsyncClient,
        listing_url: str,
        limit: Optional[int],
    ) -> List[Tuple[str, str, str, str, str]]:
        try:
            resp = await client.get(listing_url)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            results: List[Tuple[str, str, str, str, str]] = []
            seen_urls = set()
            articles = soup.select("article")
            if articles:
                for art in articles:
                    img = art.select_one("img")
                    anchor = (img.find_parent("a") if img else None) or art.select_one("a[href]")
                    if not anchor:
                        continue
                    href = (anchor.get("href") or "").strip()
                    if not href or href.startswith("/images/"):
                        continue
                    page_url = urljoin(self.base_url + "/", href)
                    if page_url in seen_urls:
                        continue
                    seen_urls.add(page_url)

                    src = ((img.get("src") or img.get("data-src") or "") if img else "").strip()
                    if "logo" in src.lower():
                        src = ""

                    h3 = art.select_one("h3 a, h3")
                    title = h3.get_text(strip=True) if h3 else ""
                    if not title and img:
                        alt = (img.get("alt") or "").strip()
                        title = re.sub(r"^Ảnh thumbnail video\s*", "", alt, flags=re.IGNORECASE).strip()
                    if not title:
                        title = page_url

                    if not is_allowed_text(title, page_url):
                        continue
                    thumb_url = urljoin(self.base_url + "/", src) if src else ""
                    item_id = href.strip("/")
                    results.append((item_id, title, page_url, thumb_url, ""))
                    if limit and limit > 0 and len(results) >= limit:
                        break
            else:
                for img in soup.select("img"):
                    src = (img.get("src") or "").strip()
                    if "/images/" not in src or "logo" in src.lower():
                        continue
                    anchor = img.find_parent("a")
                    if not anchor:
                        continue
                    href = (anchor.get("href") or "").strip()
                    if not href or href.startswith("/images/"):
                        continue
                    page_url = urljoin(self.base_url + "/", href)
                    if page_url in seen_urls:
                        continue
                    seen_urls.add(page_url)

                    alt = (img.get("alt") or "").strip()
                    title = re.sub(r"^Ảnh thumbnail video\s*", "", alt, flags=re.IGNORECASE).strip() or page_url
                    if not is_allowed_text(title, page_url):
                        continue
                    thumb_url = urljoin(self.base_url + "/", src)
                    item_id = href.strip("/")
                    results.append((item_id, title, page_url, thumb_url, ""))
                    if limit and limit > 0 and len(results) >= limit:
                        break
            return results
        except Exception:
            return []

    async def _fetch_from_rss(
        self,
        client: httpx.AsyncClient,
        limit: Optional[int],
    ) -> List[Tuple[str, str, str, str, str]]:
        try:
            resp = await client.get(f"{self.base_url}/rss.xml")
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            results: List[Tuple[str, str, str, str, str]] = []
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if not link or not is_allowed_text(title, link):
                    continue
                item_id = link.rstrip("/").rsplit("/", 1)[-1]
                results.append((item_id, title or link, link, "", pub))
                if limit and limit > 0 and len(results) >= limit:
                    break
            return results
        except Exception:
            return []

    async def _resolve_watch_api(
        self,
        client: httpx.AsyncClient,
        page_url: str,
    ) -> Tuple[str, str, str, str, str]:
        try:
            resp = await client.get(page_url)
            if resp.status_code != 200:
                return "", "", "", "", ""
            html_txt = resp.text
            embed_match = re.search(r'https?://[^"\'\s<>]+/embed/[a-f0-9]+', html_txt)
            m3u8_match = re.search(r'https?://[^"\'\s<>]+/m3u8/[a-f0-9]+/index\.m3u8', html_txt)
            og_img = re.search(
                r'property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                html_txt,
            )
            og_title = re.search(
                r'property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
                html_txt,
            )
            embed_url = embed_match.group(0) if embed_match else ""
            m3u8_url = m3u8_match.group(0) if m3u8_match else ""
            og_thumb = og_img.group(1) if og_img else ""
            title = og_title.group(1).strip() if og_title else ""
            dur = ""
            if embed_url:
                try:
                    e_resp = await client.get(embed_url, timeout=8.0)
                    if e_resp.status_code == 200:
                        tm = re.search(r'(/api/media/data\.png\?t=[^"\'\s\\]+)', e_resp.text)
                        if tm:
                            d_resp = await client.get(
                                self.base_url + tm.group(1),
                                headers={"Referer": embed_url},
                                timeout=8.0,
                            )
                            if d_resp.status_code == 200:
                                m3_txt = decode_qmhsex_data_png(d_resp.content)
                                dur = _sum_m3u8_duration(m3_txt)
                except Exception:
                    pass
            return embed_url, m3u8_url, og_thumb, title, dur
        except Exception:
            return "", "", "", "", ""


class HeovlClient:
    source_key = "heovl"
    display_name = "HeoVL"

    def __init__(self, base_url: str, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _make_client(self) -> BrowserAsyncClient:
        relay = os.getenv("HEOVL_RELAY_URL", "").strip()
        return make_http_client(timeout=self.timeout, use_proxy=(not relay), relay_url=relay)

    async def fetch_latest(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        if page <= 1:
            return await self.fetch_from_listing(f"{self.base_url}/", limit=limit)
        return await self.fetch_from_listing(f"{self.base_url}/categories/viet-nam?page={page}", limit=limit)

    async def fetch_hot(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_top("1h", page=page, limit=limit)

    async def fetch_top(self, period: str = "1h", page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        safe_period = period if period in ("1h", "day", "week") else "1h"
        per_page = limit if (limit and limit > 0) else 10
        async with self._make_client() as client:
            resp = await client.get(
                f"{self.base_url}/ajax/top/{safe_period}",
                params={"page": max(1, page), "limit": per_page},
            )
            resp.raise_for_status()
            rows = resp.json().get("data") or []
            candidates: List[Tuple[str, str, str, str]] = []
            seen_urls = set()
            for row in rows:
                page_url = (row.get("url") or "").strip()
                title = (row.get("title") or "").strip()
                if not page_url or page_url in seen_urls or not is_allowed_text(title, page_url):
                    continue
                seen_urls.add(page_url)
                thumb_url = (row.get("thumbnail_file_url") or "").strip()
                if thumb_url:
                    thumb_url = urljoin(self.base_url + "/", thumb_url)
                item_id = str(row.get("id") or page_url)
                candidates.append((item_id, title or page_url, page_url, thumb_url))
                if limit and limit > 0 and len(candidates) >= limit:
                    break

            sem = asyncio.Semaphore(20)

            async def resolve_one(entry: Tuple[str, str, str, str]) -> VideoItem:
                item_id, title, page_url, thumb_url = entry
                async with sem:
                    api_url, og_thumb, page_title, dur, payload = await self._resolve_detail(client, page_url)
                final_title = title or page_title or page_url
                if payload:
                    payload["title"] = final_title
                return VideoItem(
                    source=self.source_key,
                    item_id=item_id,
                    title=final_title,
                    page_url=page_url,
                    api_watch_url=api_url or page_url,
                    thumb_url=thumb_url or og_thumb,
                    duration=dur,
                    player_payload=payload,
                )

            return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def search(self, query: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        if not is_allowed_text(query):
            return []
        url = _build_query_page_url(f"{self.base_url}/search?q={quote_plus(query.strip())}", page)
        return await self.fetch_from_listing(url, limit=limit)

    async def fetch_category(self, cat_url: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_from_listing(_build_query_page_url(cat_url, page), limit=limit)

    async def fetch_categories(self, limit: int = 80) -> List[Tuple[str, str]]:
        async with self._make_client() as client:
            resp = await client.get(f"{self.base_url}/trang/the-loai")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            items: List[Tuple[str, str]] = []
            seen = set()
            for a in soup.select("a[href*='/categories/']"):
                href = (a.get("href") or "").strip()
                raw_label = a.get_text(" ", strip=True)
                label = re.sub(r"\s+\d[\d.,]*\s*videos?$", "", raw_label, flags=re.IGNORECASE).strip()
                if not href or not label:
                    continue
                full_url = urljoin(self.base_url + "/", href)
                if full_url in seen or not is_allowed_text(label, full_url):
                    continue
                seen.add(full_url)
                items.append((label, full_url))
                if len(items) >= limit:
                    break
            return items

    async def fetch_tags(self, limit: int = 24) -> List[Tuple[str, str]]:
        async with self._make_client() as client:
            resp = await client.get(f"{self.base_url}/")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            items: List[Tuple[str, str]] = []
            seen = set()
            for a in soup.select("a[href*='/tag/'], a[href*='/search/']"):
                href = (a.get("href") or "").strip()
                label = a.get_text(" ", strip=True)
                if not href or not label or href.rstrip("/").endswith("/search"):
                    continue
                full_url = urljoin(self.base_url + "/", href)
                if full_url in seen or not is_allowed_text(label, full_url):
                    continue
                seen.add(full_url)
                items.append((f"#{label.lstrip('#')}", full_url))
                if len(items) >= limit:
                    break
            return items

    async def fetch_from_listing(self, listing_url: str, limit: Optional[int] = None) -> List[VideoItem]:
        async with self._make_client() as client:
            resp = await client.get(listing_url)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            candidates: List[Tuple[str, str, str, str]] = []
            seen_urls = set()
            for a in soup.select("a[href*='/videos/']"):
                href = (a.get("href") or "").strip()
                if not href:
                    continue
                page_url = urljoin(self.base_url + "/", href)
                if page_url in seen_urls:
                    continue
                seen_urls.add(page_url)

                img = a.find("img")
                title = (a.get("title") or "").strip()
                if not title and img:
                    title = (img.get("alt") or "").strip()
                if not title:
                    title = a.get_text(" ", strip=True) or page_url
                if not is_allowed_text(title, page_url):
                    continue

                thumb_url = ""
                if img:
                    thumb_url = (img.get("data-src") or img.get("src") or "").strip()
                    if thumb_url:
                        thumb_url = urljoin(self.base_url + "/", thumb_url)

                item_id = page_url.rstrip("/").rsplit("/", 1)[-1]
                candidates.append((item_id, title, page_url, thumb_url))
                if limit and limit > 0 and len(candidates) >= limit:
                    break

            sem = asyncio.Semaphore(20)

            async def resolve_one(entry: Tuple[str, str, str, str]) -> VideoItem:
                item_id, title, page_url, thumb_url = entry
                async with sem:
                    api_url, og_thumb, page_title, dur, payload = await self._resolve_detail(client, page_url)
                final_title = title or page_title or page_url
                if payload:
                    payload["title"] = final_title
                return VideoItem(
                    source=self.source_key,
                    item_id=item_id,
                    title=final_title,
                    page_url=page_url,
                    api_watch_url=api_url or page_url,
                    thumb_url=thumb_url or og_thumb,
                    duration=dur,
                    player_payload=payload,
                )

            return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def resolve_single_link(self, page_url: str) -> Optional[VideoItem]:
        if not is_allowed_text(page_url):
            return None
        async with self._make_client() as client:
            api_url, og_thumb, page_title, dur, payload = await self._resolve_detail(client, page_url)
            if (not page_title and not api_url) or not is_allowed_text(page_title, page_url):
                return None
            item_id = page_url.rstrip("/").rsplit("/", 1)[-1]
            final_title = page_title or page_url
            if payload:
                payload["title"] = final_title
            return VideoItem(
                source=self.source_key,
                item_id=item_id,
                title=final_title,
                page_url=page_url,
                api_watch_url=api_url or page_url,
                thumb_url=og_thumb,
                duration=dur,
                player_payload=payload,
            )

    async def _resolve_detail(
        self,
        client: httpx.AsyncClient,
        page_url: str,
    ) -> Tuple[str, str, str, str, Optional[dict]]:
        try:
            resp = await client.get(page_url)
            if resp.status_code != 200:
                return "", "", "", "", None
            soup = BeautifulSoup(resp.text, "lxml")

            btn = soup.select_one("button.set-player-source[data-source]")
            api_url = (btn.get("data-source") or "").strip() if btn else ""
            if not api_url:
                iframe = soup.select_one("#player-wrapper iframe[src]")
                api_url = (iframe.get("src") or "").strip() if iframe else ""

            og_img = soup.select_one('meta[property="og:image"]')
            og_thumb = str(og_img["content"]).strip() if og_img and og_img.get("content") else ""

            title = ""
            og_title = soup.select_one('meta[property="og:title"]')
            if og_title and og_title.get("content"):
                title = str(og_title["content"]).strip()
            if not title:
                h1 = soup.select_one("h1")
                title = h1.get_text(strip=True) if h1 else ""

            dur = ""
            payload: Optional[dict] = None
            vid_m = re.search(r"/videos/([a-f0-9]+)/", api_url)
            if vid_m:
                vid_id = vid_m.group(1)
                site_domain = urlparse(self.base_url).netloc or "heovl.im"
                player_host = "wogplayer.top"
                payload = {
                    "source": "heovl",
                    "video_id": vid_id,
                    "domain": site_domain,
                    "player_host": player_host,
                    "title": title,
                }
                try:
                    play_ref = f"https://{player_host}/videos/{vid_id}/play?event_id=player-wrapper"
                    async with make_http_client(timeout=self.timeout, use_proxy=False) as direct_client:
                        cfg_resp = await direct_client.post(
                            f"https://{player_host}/videos/{vid_id}/config",
                            params={"d": site_domain},
                            json={},
                            headers={"Referer": play_ref, "Content-Type": "application/json"},
                        )
                        if cfg_resp.status_code != 200:
                            cfg_resp = await client.post(
                                f"https://{player_host}/videos/{vid_id}/config",
                                params={"d": site_domain},
                                json={},
                                headers={"Referer": play_ref, "Content-Type": "application/json"},
                            )
                        if cfg_resp.status_code == 200:
                            cfg = cfg_resp.json()
                            tracks = cfg.get("tracks") or []
                            vtt_url = tracks[0].get("file", "") if tracks else ""
                            if vtt_url:
                                vtt_resp = await direct_client.get(
                                    vtt_url, headers={"Referer": f"https://{player_host}/"}
                                )
                                if vtt_resp.status_code == 200:
                                    times = re.findall(r"-->\s*([\d:.]+)", vtt_resp.text)
                                    if times:
                                        dur = _format_duration(times[-1])
                except Exception:
                    pass

            return api_url, og_thumb, title, dur, payload
        except Exception:
            return "", "", "", "", None


class XemPhimSexVNClient:
    source_key = "xemphimsexvn"
    display_name = "XemPhimSexVN"

    def __init__(self, base_url: str, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def fetch_latest(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_from_listing(_build_wp_page_url(f"{self.base_url}/phim-sex-viet-nam/", page), limit=limit)

    async def fetch_hot(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_latest(page=page, limit=limit)

    async def search(self, query: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        if not is_allowed_text(query):
            return []
        return await self.fetch_from_listing(_build_wp_page_url(f"{self.base_url}/", page, {"s": query}), limit=limit)

    async def fetch_category(self, cat_url: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_from_listing(_build_wp_page_url(cat_url, page), limit=limit)

    async def fetch_categories(self, limit: int = 40) -> List[Tuple[str, str]]:
        return [("Phim Sex Việt Nam", f"{self.base_url}/phim-sex-viet-nam/")]

    async def fetch_tags(self, limit: int = 24) -> List[Tuple[str, str]]:
        return []

    async def fetch_from_listing(self, listing_url: str, limit: Optional[int] = None) -> List[VideoItem]:
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(listing_url)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            candidates: List[Tuple[str, str, str, str]] = []
            seen_urls = set()
            host = urlparse(self.base_url).netloc
            for a in soup.select("a[href$='.html']"):
                href = (a.get("href") or "").strip()
                page_url = urljoin(self.base_url + "/", href)
                if host not in page_url or page_url in seen_urls:
                    continue
                img = a.find("img")
                title = (a.get("title") or (img.get("alt") if img else "") or a.get_text(" ", strip=True) or "").strip()
                if len(title) < 6 or not is_allowed_text(title, page_url):
                    continue
                seen_urls.add(page_url)
                thumb_url = ""
                if img:
                    thumb_url = (img.get("data-original") or img.get("data-src") or img.get("src") or "").strip()
                    if thumb_url:
                        thumb_url = urljoin(self.base_url + "/", thumb_url)
                candidates.append((page_url, title, page_url, thumb_url))
                if limit and limit > 0 and len(candidates) >= limit:
                    break

            sem = asyncio.Semaphore(16)

            async def resolve_one(entry: Tuple[str, str, str, str]) -> VideoItem:
                item_id, title, page_url, thumb_url = entry
                async with sem:
                    m3u8_url, og_thumb, page_title, dur = await self._resolve_detail(client, page_url)
                final_title = title or page_title or page_url
                payload = (
                    {"source": "hls", "m3u8_url": m3u8_url, "referer": self.base_url + "/", "title": final_title}
                    if m3u8_url and ".m3u8" in m3u8_url
                    else None
                )
                return VideoItem(
                    source=self.source_key,
                    item_id=item_id,
                    title=final_title,
                    page_url=page_url,
                    api_watch_url=m3u8_url or page_url,
                    thumb_url=thumb_url or og_thumb,
                    duration=dur,
                    player_payload=payload,
                )

            return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def resolve_single_link(self, page_url: str) -> Optional[VideoItem]:
        if not is_allowed_text(page_url):
            return None
        async with make_http_client(timeout=self.timeout) as client:
            m3u8_url, og_thumb, page_title, dur = await self._resolve_detail(client, page_url)
            if not m3u8_url and not page_title:
                return None
            final_title = page_title or page_url
            payload = (
                {"source": "hls", "m3u8_url": m3u8_url, "referer": self.base_url + "/", "title": final_title}
                if m3u8_url and ".m3u8" in m3u8_url
                else None
            )
            return VideoItem(
                source=self.source_key,
                item_id=page_url,
                title=final_title,
                page_url=page_url,
                api_watch_url=m3u8_url or page_url,
                thumb_url=og_thumb,
                duration=dur,
                player_payload=payload,
            )

    async def _resolve_detail(self, client: BrowserAsyncClient, page_url: str) -> Tuple[str, str, str, str]:
        try:
            resp = await client.get(page_url)
            if resp.status_code != 200:
                return "", "", "", ""
            soup = BeautifulSoup(resp.text, "lxml")
            og_t = soup.select_one('meta[property="og:title"]')
            title = str(og_t["content"]).strip() if og_t and og_t.get("content") else ""
            og_i = soup.select_one('meta[property="og:image"]')
            thumb = str(og_i["content"]).strip() if og_i and og_i.get("content") else ""
            vid_el = soup.select_one("#video[data-video-id]")
            if not vid_el:
                return "", thumb, title, ""
            vid_id = (vid_el.get("data-video-id") or "").strip()
            srv_id = (vid_el.get("data-server-id") or "1").strip()
            pr = await client.post(
                f"{self.base_url}/api/player",
                data={"id": vid_id, "server": srv_id},
                headers={"Referer": page_url, "X-Requested-With": "XMLHttpRequest"},
            )
            m3u8_url = ""
            if pr.status_code == 200:
                data = pr.json().get("data") or {}
                sources = data.get("sources") or []
                if sources and isinstance(sources, list):
                    m3u8_url = str(sources[0].get("file") or "").strip()
            dur = ""
            if m3u8_url and ".m3u8" in m3u8_url:
                try:
                    m_resp = await client.get(m3u8_url, headers={"Referer": self.base_url + "/"})
                    if m_resp.status_code == 200:
                        dur = _sum_m3u8_duration(m_resp.text)
                except Exception:
                    pass
            return m3u8_url, thumb, title, dur
        except Exception:
            return "", "", "", ""


class SexTop1Client:
    source_key = "sextop1"
    display_name = "SexTop1"

    def __init__(self, base_url: str, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def fetch_latest(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self._fetch_api("grid", page=page, limit=limit)

    async def fetch_hot(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self._fetch_api("trending", page=page, limit=limit)

    async def search(self, query: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_latest(page=page, limit=limit)

    async def fetch_category(self, cat_url: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_latest(page=page, limit=limit)

    async def fetch_categories(self, limit: int = 20) -> List[Tuple[str, str]]:
        return [("Phim Sex Việt", f"{self.base_url}/phim-sex-viet/")]

    async def fetch_tags(self, limit: int = 20) -> List[Tuple[str, str]]:
        return []

    async def _fetch_api(self, endpoint: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        per_page = limit if (limit and limit > 0) else 12
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(
                f"{self.base_url}/wp-json/tiktok/v1/videos/{endpoint}",
                params={"page": max(1, page), "per_page": per_page},
            )
            resp.raise_for_status()
            rows = resp.json().get("videos") or []
            candidates = []
            for row in rows:
                vid = str(row.get("id") or "")
                title = (row.get("title") or "").strip()
                thumb = (row.get("thumbnail") or row.get("thumb_small") or "").strip()
                if not vid or not is_allowed_text(title):
                    continue
                candidates.append((vid, title, thumb))
                if limit and limit > 0 and len(candidates) >= limit:
                    break

            sem = asyncio.Semaphore(16)

            async def resolve_one(entry: Tuple[str, str, str]) -> VideoItem:
                vid, title, thumb = entry
                page_url = f"{self.base_url}/?p={vid}"
                video_url = ""
                dur = ""
                async with sem:
                    try:
                        dr = await client.get(f"{self.base_url}/wp-json/tiktok/v1/videos/{vid}")
                        if dr.status_code == 200:
                            vdata = dr.json().get("video") or {}
                            video_url = (vdata.get("video_url") or "").strip()
                            if video_url and ".m3u8" in video_url:
                                mr = await client.get(video_url, headers={"Referer": self.base_url + "/"})
                                if mr.status_code == 200:
                                    dur = _sum_m3u8_duration(mr.text)
                    except Exception:
                        pass
                payload = (
                    {"source": "hls", "m3u8_url": video_url, "referer": self.base_url + "/", "title": title}
                    if video_url and ".m3u8" in video_url
                    else None
                )
                return VideoItem(
                    source=self.source_key,
                    item_id=vid,
                    title=title,
                    page_url=page_url,
                    api_watch_url=video_url or page_url,
                    thumb_url=thumb,
                    duration=dur,
                    player_payload=payload,
                )

            return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def resolve_single_link(self, page_url: str) -> Optional[VideoItem]:
        return None


class LauXanhClient:
    source_key = "lauxanh"
    display_name = "LauXanh"

    def __init__(self, base_url: str, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def fetch_latest(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_from_listing(_build_query_page_url(f"{self.base_url}/video/category/viet-nam", page), limit=limit)

    async def fetch_hot(self, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_latest(page=page, limit=limit)

    async def search(self, query: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_latest(page=page, limit=limit)

    async def fetch_category(self, cat_url: str, page: int = 1, limit: Optional[int] = None) -> List[VideoItem]:
        return await self.fetch_from_listing(_build_query_page_url(cat_url, page), limit=limit)

    async def fetch_categories(self, limit: int = 20) -> List[Tuple[str, str]]:
        return [("Việt Nam", f"{self.base_url}/video/category/viet-nam")]

    async def fetch_tags(self, limit: int = 20) -> List[Tuple[str, str]]:
        return []

    async def fetch_from_listing(self, listing_url: str, limit: Optional[int] = None) -> List[VideoItem]:
        async with make_http_client(timeout=self.timeout) as client:
            resp = await client.get(listing_url)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")

            candidates: List[Tuple[str, str, str, str]] = []
            seen_urls = set()
            for a in soup.select("a[href*='/video/']"):
                href = (a.get("href") or "").strip()
                if not href or "/category/" in href or href.rstrip("/").endswith(("/video", "/upload")):
                    continue
                page_url = urljoin(self.base_url + "/", href)
                if page_url in seen_urls:
                    continue
                img = a.find("img")
                title = (a.get("title") or (img.get("alt") if img else "") or a.get_text(" ", strip=True) or "").strip()
                if len(title) < 4 or not is_allowed_text(title, page_url):
                    continue
                seen_urls.add(page_url)
                thumb_url = ""
                if img:
                    thumb_url = (img.get("data-src") or img.get("src") or "").strip()
                    if thumb_url:
                        thumb_url = urljoin(self.base_url + "/", thumb_url)
                candidates.append((page_url, title, page_url, thumb_url))
                if limit and limit > 0 and len(candidates) >= limit:
                    break

            sem = asyncio.Semaphore(16)

            async def resolve_one(entry: Tuple[str, str, str, str]) -> VideoItem:
                item_id, title, page_url, thumb_url = entry
                embed_url = ""
                og_thumb = ""
                async with sem:
                    try:
                        dr = await client.get(page_url)
                        if dr.status_code == 200:
                            ds = BeautifulSoup(dr.text, "lxml")
                            ifr = ds.select_one("iframe[src*='/video/embed/']")
                            if ifr:
                                embed_url = urljoin(self.base_url + "/", (ifr.get("src") or "").strip())
                            og_i = ds.select_one('meta[property="og:image"]')
                            if og_i and og_i.get("content"):
                                og_thumb = str(og_i["content"]).strip()
                    except Exception:
                        pass
                return VideoItem(
                    source=self.source_key,
                    item_id=item_id,
                    title=title,
                    page_url=page_url,
                    api_watch_url=embed_url or page_url,
                    thumb_url=thumb_url or og_thumb,
                )

            return await asyncio.gather(*(resolve_one(c) for c in candidates))

    async def resolve_single_link(self, page_url: str) -> Optional[VideoItem]:
        return None
