from __future__ import annotations

import base64
import html
import json
import logging
import re
import zlib
from typing import Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

from aiohttp import web

from clients import BrowserAsyncClient, DEFAULT_HEADERS, decode_qmhsex_data_png, make_http_client

logger = logging.getLogger("tele_video_bot.player")


def _b64e(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _b64d(token: str) -> str:
    pad = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(token + pad).decode("utf-8")


def encode_payload_token(payload: dict) -> str:
    compact = dict(payload)
    if "title" in compact and isinstance(compact["title"], str):
        compact["title"] = compact["title"][:120]
    raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    return "z" + base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")


def decode_payload_token(token: str) -> Optional[dict]:
    if not token.startswith("z"):
        return None
    try:
        b64 = token[1:]
        pad = "=" * (-len(b64) % 4)
        raw = zlib.decompress(base64.urlsafe_b64decode(b64 + pad))
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _rewrite_m3u8(m3u8_text: str, base_url: str, referer: str, allow_proxy_fallback: bool = False) -> str:
    ref_b64 = _b64e(referer)
    px_q = "&px=1" if allow_proxy_fallback else ""
    out_lines = []
    for raw in m3u8_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            def _repl(m: re.Match[str]) -> str:
                abs_u = urljoin(base_url, m.group(1))
                return f'URI="/seg?u={_b64e(abs_u)}&ref={ref_b64}{px_q}"'

            line = re.sub(r'URI="([^"]+)"', _repl, line)
            out_lines.append(line)
        else:
            abs_u = urljoin(base_url, line)
            out_lines.append(f"/seg?u={_b64e(abs_u)}&ref={ref_b64}{px_q}")
    return "\n".join(out_lines) + "\n"


class LocalPlayerServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        public_base_url: str = "",
    ) -> None:
        self.host = host
        self.port = port
        self.public_base_url = public_base_url.rstrip("/")
        self._items: Dict[str, dict] = {}
        self._runner: Optional[web.AppRunner] = None
        self._http: Optional[BrowserAsyncClient] = None
        self._proxy_http: Optional[BrowserAsyncClient] = None

    @property
    def is_public(self) -> bool:
        return self.public_base_url.startswith(("http://", "https://"))

    @property
    def base_url(self) -> str:
        if self.is_public:
            return self.public_base_url
        return f"http://{self.host}:{self.port}"

    def register(self, key: str, payload: dict) -> str:
        if len(self._items) > 1000:
            for old_k in list(self._items.keys())[:400]:
                self._items.pop(old_k, None)
        self._items[key] = payload
        return f"{self.base_url}/watch/{key}"

    def register_stateless(self, payload: dict) -> str:
        token = encode_payload_token(payload)
        return f"{self.base_url}/watch/{token}"

    def _lookup_item(self, key: str) -> Optional[dict]:
        item = self._items.get(key)
        if item:
            return item
        return decode_payload_token(key)

    async def start(self) -> None:
        if self._runner is not None:
            return
        self._http = make_http_client(timeout=20.0, use_proxy=False)
        self._proxy_http = make_http_client(timeout=20.0, use_proxy=True)
        app = web.Application()
        app.router.add_get("/", self._handle_health)
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/watch/{key}", self._handle_watch)
        app.router.add_get("/playlist/{key}.m3u8", self._handle_playlist)
        app.router.add_get("/seg", self._handle_seg)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        try:
            site = web.TCPSite(self._runner, self.host, self.port)
            await site.start()
        except OSError:
            site = web.TCPSite(self._runner, self.host, 0)
            await site.start()
        sockets = site._server.sockets  # type: ignore[attr-defined]
        if sockets:
            self.port = sockets[0].getsockname()[1]
        logger.info("Player server listening on %s:%s (public=%s)", self.host, self.port, self.base_url)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        if self._proxy_http is not None:
            await self._proxy_http.aclose()
            self._proxy_http = None

    async def _handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def _handle_watch(self, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        item = self._lookup_item(key)
        if not item:
            return web.Response(status=404, text="Not found")
        title = html.escape(item.get("title", "Video"))
        playlist_url = f"/playlist/{key}.m3u8"
        page = f"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
  html,body{{margin:0;padding:0;width:100%;height:100%;background:#000;color:#fff;font-family:sans-serif;display:flex;flex-direction:column}}
  .bar{{display:flex;align-items:center;gap:8px;padding:8px 12px;font-size:14px;background:#111;border-bottom:1px solid #222}}
  .title{{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
  .seek-btn{{background:#222;color:#fff;border:1px solid #444;border-radius:6px;padding:5px 10px;font-size:13px;font-weight:600;cursor:pointer;flex-shrink:0;touch-action:manipulation}}
  .seek-btn:active{{background:#3a3a3a}}
  video{{width:100%;flex:1;min-height:0;background:#000}}
</style>
<script src="https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js"></script>
</head>
<body>
<div class="bar">
  <div class="title">{title}</div>
  <button class="seek-btn" type="button" onclick="seekBy(-5)">⏪ -5s</button>
  <button class="seek-btn" type="button" onclick="seekBy(5)">+5s ⏩</button>
</div>
<video id="v" controls autoplay playsinline></video>
<script>
const src = "{playlist_url}";
const v = document.getElementById("v");
function seekBy(sec) {{
  if (!isFinite(v.currentTime)) return;
  const dur = isFinite(v.duration) ? v.duration : Infinity;
  v.currentTime = Math.max(0, Math.min(dur, v.currentTime + sec));
}}
document.addEventListener("keydown", (e) => {{
  if (e.key === "ArrowLeft") {{ e.preventDefault(); seekBy(-5); }}
  else if (e.key === "ArrowRight") {{ e.preventDefault(); seekBy(5); }}
}});
if (Hls.isSupported()) {{
  const hls = new Hls();
  hls.loadSource(src);
  hls.attachMedia(v);
  hls.on(Hls.Events.MANIFEST_PARSED, () => v.play().catch(() => {{}}));
}} else if (v.canPlayType("application/vnd.apple.mpegurl")) {{
  v.src = src;
  v.play().catch(() => {{}});
}}
</script>
</body>
</html>"""
        return web.Response(text=page, content_type="text/html")

    async def _resolve_qmhsex_m3u8(self, item: dict) -> Tuple[str, str, str]:
        assert self._http is not None
        embed_url = item["embed_url"]
        resp = await self._http.get(embed_url)
        resp.raise_for_status()
        m = re.search(r'(/api/media/data\.png\?t=[^"\'\s\\]+)', resp.text)
        if not m:
            raise RuntimeError("Missing QMHSEX stream token")
        origin = f"{urlparse(embed_url).scheme}://{urlparse(embed_url).netloc}"
        data_url = origin + m.group(1)
        d_resp = await self._http.get(data_url, headers={"Referer": embed_url})
        d_resp.raise_for_status()
        m3u8_text = decode_qmhsex_data_png(d_resp.content)
        return m3u8_text, origin + "/", embed_url

    async def _fetch_heovl_m3u8_with_client(
        self,
        http: BrowserAsyncClient,
        item: dict,
    ) -> Tuple[str, str, str]:
        video_id = item["video_id"]
        site_domain = item.get("domain", "heovl.im")
        player_host = item.get("player_host", "wogplayer.top")
        play_ref = f"https://{player_host}/videos/{video_id}/play?event_id=player-wrapper"
        cfg_resp = await http.post(
            f"https://{player_host}/videos/{video_id}/config",
            params={"d": site_domain},
            json={},
            headers={"Referer": play_ref, "Content-Type": "application/json"},
        )
        cfg_resp.raise_for_status()
        cfg = cfg_resp.json()
        sources = cfg.get("sources") or []
        if not sources:
            raise RuntimeError("Missing HeoVL sources")
        master_url = sources[0].get("file", "")
        if master_url.startswith("//"):
            master_url = "https:" + master_url
        m_resp = await http.get(master_url, headers={"Referer": f"https://{player_host}/"})
        m_resp.raise_for_status()
        master_text = m_resp.text

        variants = [ln.strip() for ln in master_text.splitlines() if ln.strip() and not ln.startswith("#")]
        if "#EXT-X-STREAM-INF" in master_text and variants:
            sub_url = urljoin(master_url, variants[-1])
            s_resp = await http.get(sub_url, headers={"Referer": f"https://{player_host}/"})
            s_resp.raise_for_status()
            return s_resp.text, sub_url, f"https://{player_host}/"
        return master_text, master_url, f"https://{player_host}/"

    async def _resolve_heovl_m3u8(self, item: dict) -> Tuple[str, str, str, bool]:
        assert self._http is not None
        try:
            m3_text, base_u, ref = await self._fetch_heovl_m3u8_with_client(self._http, item)
            return m3_text, base_u, ref, False
        except Exception:
            if self._proxy_http is not None:
                m3_text, base_u, ref = await self._fetch_heovl_m3u8_with_client(self._proxy_http, item)
                return m3_text, base_u, ref, True
            raise

    async def _resolve_hls_m3u8(self, item: dict) -> Tuple[str, str, str]:
        assert self._http is not None
        master_url = item["m3u8_url"]
        ref = item.get("referer", "")
        headers = {"Referer": ref} if ref else {}
        m_resp = await self._http.get(master_url, headers=headers)
        m_resp.raise_for_status()
        master_text = m_resp.text
        variants = [ln.strip() for ln in master_text.splitlines() if ln.strip() and not ln.startswith("#")]
        if "#EXT-X-STREAM-INF" in master_text and variants:
            sub_url = urljoin(master_url, variants[-1])
            s_resp = await self._http.get(sub_url, headers=headers)
            s_resp.raise_for_status()
            return s_resp.text, sub_url, ref
        return master_text, master_url, ref

    async def _handle_playlist(self, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        item = self._lookup_item(key)
        if not item:
            return web.Response(status=404, text="Not found")
        try:
            allow_proxy_fallback = False
            if item["source"] == "qmhsex":
                m3_text, base_u, ref = await self._resolve_qmhsex_m3u8(item)
            elif item["source"] == "heovl":
                m3_text, base_u, ref, allow_proxy_fallback = await self._resolve_heovl_m3u8(item)
            elif item["source"] == "hls":
                m3_text, base_u, ref = await self._resolve_hls_m3u8(item)
            else:
                return web.Response(status=400, text="Unsupported source")
            rewritten = _rewrite_m3u8(
                m3_text,
                base_u,
                ref,
                allow_proxy_fallback=allow_proxy_fallback,
            )
            return web.Response(
                text=rewritten,
                content_type="application/vnd.apple.mpegurl",
                headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"},
            )
        except Exception as exc:
            logger.warning("Playlist error for %s: %s", key, exc)
            return web.Response(status=502, text=str(exc))

    async def _handle_seg(self, request: web.Request) -> web.Response:
        assert self._http is not None
        u_b64 = request.query.get("u", "")
        ref_b64 = request.query.get("ref", "")
        if not u_b64:
            return web.Response(status=400, text="Missing u")
        try:
            target_url = _b64d(u_b64)
            referer = _b64d(ref_b64) if ref_b64 else ""
            headers = {"Referer": referer} if referer else {}
            resp = await self._http.get(target_url, headers=headers)
            if (
                request.query.get("px") == "1"
                and resp.status_code in (403, 429, 502, 503)
                and self._proxy_http is not None
            ):
                resp = await self._proxy_http.get(target_url, headers=headers)
            return web.Response(
                status=resp.status_code,
                body=resp.content,
                content_type=resp.headers.get("Content-Type", "video/mp2t"),
                headers={"Access-Control-Allow-Origin": "*"},
            )
        except Exception as exc:
            return web.Response(status=502, text=str(exc))
