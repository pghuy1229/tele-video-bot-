from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import sys
import uuid
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

_APP_DIR = str(Path(__file__).resolve().parent)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import httpx
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from clients import (
    DEFAULT_HEADERS,
    HeovlClient,
    LauXanhClient,
    QmhsexClient,
    SexTop1Client,
    Viet69Client,
    XemPhimSexVNClient,
    download_thumbnail,
    make_http_client,
)
from config import Settings, load_settings
from domain_watcher import DomainWatcher
from models import VideoItem
from player_server import LocalPlayerServer
from storage import StateStore

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("tele_video_bot")

SOURCE_ORDER = ["viet69", "qmhsex", "heovl", "cap3", "xemphimsexvn", "sextop1", "lauxanh"]
MAINTENANCE_SOURCES: set[str] = set()


def is_source_maintenance(source: str) -> bool:
    return source in MAINTENANCE_SOURCES


SOURCE_LABELS = {
    "viet69": "Viet69",
    "qmhsex": "QMHSEX",
    "heovl": "HeoVL",
    "cap3": "Cap3",
    "xemphimsexvn": "XemPhimSexVN",
    "sextop1": "SexTop1",
    "lauxanh": "LauXanh",
}


TEXTS: Dict[str, Dict[str, str]] = {
    "vi": {
        "welcome_title": "<b>Chọn trang web</b>",
        "welcome_body": "",
        "site_menu": "<b>{name}</b>",
        "site_maintenance": "🔧 <b>{name}</b> đang bảo trì, tạm thời ngừng lấy video.",
        "choose_source_page": "Chọn trang web (Trang {page})",
        "choose_source_hot": "Xem nhiều (Trang {page})",
        "choose_source_search": "Tìm: <b>{query}</b> (Trang {page})",
        "choose_source_cat": "Chọn trang xem Danh mục",
        "choose_source_tag": "Chọn trang xem Hashtag",
        "prompt_search": "Nhập từ khóa tìm trong <b>{source}</b>:",
        "prompt_page": "Chọn số trang ({source}):",
        "fetching": "Đang tải {source} (trang {page})...",
        "no_results": "Không có video ({source}).",
        "fetch_err": "Lỗi {source}: {err}",
        "need_search_kw": "Cú pháp: <code>/search từ khóa</code>",
        "need_link_url": "Cú pháp: <code>/link https://...</code>",
        "unsupported_link": "URL chưa hỗ trợ. Hiện hỗ trợ Viet69, QMHSEX, HeoVL.",
        "resolving_link": "Đang lấy link...",
        "link_failed": "Không lấy được link.",
        "auto_toggled": "Auto {source}: <b>{state}</b>",
        "auto_menu": "Auto cập nhật ({interval}s):",
        "lang_prompt": "Chọn ngôn ngữ:",
        "lang_saved": "Đã chọn: <b>Tiếng Việt</b>",
        "pick_cat": "<b>Danh mục {source}</b>",
        "pick_tag": "<b>Hashtag {source}</b>",
        "btn_watch_api": "Xem ngay",
        "btn_origin": "Trang gốc",
        "btn_menu": "Trang chính",
        "btn_back_site": "Menu {source}",
        "btn_prev": "Trang {p}",
        "btn_next": "Trang {p}",
        "btn_all": "Tất cả",
        "btn_stop": "Dừng",
        "stopped": "Đã dừng lấy video.",
    },
    "en": {
        "welcome_title": "<b>Select site</b>",
        "welcome_body": "",
        "site_menu": "<b>{name}</b>",
        "site_maintenance": "🔧 <b>{name}</b> is under maintenance and temporarily unavailable.",
        "choose_source_page": "Select site (Page {page})",
        "choose_source_hot": "Popular (Page {page})",
        "choose_source_search": "Search: <b>{query}</b> (Page {page})",
        "choose_source_cat": "Select site for Categories",
        "choose_source_tag": "Select site for Hashtags",
        "prompt_search": "Send search keyword for <b>{source}</b>:",
        "prompt_page": "Pick page ({source}):",
        "fetching": "Loading {source} (page {page})...",
        "no_results": "No videos found ({source}).",
        "fetch_err": "Error {source}: {err}",
        "need_search_kw": "Usage: <code>/search keyword</code>",
        "need_link_url": "Usage: <code>/link https://...</code>",
        "unsupported_link": "Unsupported URL. Supports Viet69, QMHSEX, HeoVL.",
        "resolving_link": "Resolving...",
        "link_failed": "Failed to resolve URL.",
        "auto_toggled": "Auto {source}: <b>{state}</b>",
        "auto_menu": "Auto updates ({interval}s):",
        "lang_prompt": "Select language:",
        "lang_saved": "Language: <b>English</b>",
        "pick_cat": "<b>{source} Categories</b>",
        "pick_tag": "<b>{source} Hashtags</b>",
        "btn_watch_api": "Watch now",
        "btn_origin": "Source",
        "btn_menu": "Main menu",
        "btn_back_site": "{source}",
        "btn_prev": "Page {p}",
        "btn_next": "Page {p}",
        "btn_all": "All",
        "btn_stop": "Stop",
        "stopped": "Stopped.",
    },
}


def tr(store: StateStore, chat_id: int, key: str, **kwargs: object) -> str:
    lang = store.get_language(chat_id)
    tpl = TEXTS[lang].get(key, TEXTS["vi"][key])
    return tpl.format(**kwargs)


def parse_positive_int(arg: Optional[str], default: int = 1) -> int:
    if not arg:
        return default
    try:
        return max(1, int(arg.strip()))
    except ValueError:
        return default


def get_client_referer(clients: Dict[str, object], source: str) -> str:
    client = clients.get(source)
    if client:
        return client.base_url.rstrip("/") + "/"
    return ""


def build_main_sites_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Viet69", callback_data="site:viet69"),
                InlineKeyboardButton("QMHSEX", callback_data="site:qmhsex"),
                InlineKeyboardButton(
                    "HeoVL (Bảo trì)" if is_source_maintenance("heovl") else "HeoVL",
                    callback_data="site:heovl",
                ),
                InlineKeyboardButton("Cap3", callback_data="site:cap3"),
            ],
            [
                InlineKeyboardButton("XemPhimSexVN", callback_data="site:xemphimsexvn"),
                InlineKeyboardButton("SexTop1", callback_data="site:sextop1"),
                InlineKeyboardButton("LauXanh", callback_data="site:lauxanh"),
            ],
            [
                InlineKeyboardButton("🔄 Auto tên miền (3 web)", callback_data="domains:check"),
            ],
        ]
    )


async def build_site_submenu_keyboard(
    context: ContextTypes.DEFAULT_TYPE,
    source: str,
) -> InlineKeyboardMarkup:
    clients: Dict[str, object] = context.bot_data["clients"]
    client = clients[source]
    rows: List[List[InlineKeyboardButton]] = []

    if source == "viet69":
        base = client.base_url.rstrip("/")
        tok_sv = _store_token(context, f"{base}/sex-viet/")
        tok_st = _store_token(context, f"{base}/sinh-vien/")
        tok_bv = _store_token(context, f"{base}/bai-viet/")
        rows.extend(
            [
                [
                    InlineKeyboardButton("Mới nhất", callback_data="fetch:latest:viet69:1"),
                    InlineKeyboardButton("Sex Việt", callback_data=f"fetch:cat:viet69:1:{tok_sv}"),
                ],
                [
                    InlineKeyboardButton("Sinh viên", callback_data=f"fetch:cat:viet69:1:{tok_st}"),
                    InlineKeyboardButton("Video thành viên", callback_data=f"fetch:cat:viet69:1:{tok_bv}"),
                ],
            ]
        )
    elif source == "qmhsex":
        rows.append([InlineKeyboardButton("Mới nhất", callback_data="fetch:latest:qmhsex:1")])
        try:
            cats = await client.fetch_categories(limit=80)
        except Exception:
            cats = []
        row: List[InlineKeyboardButton] = []
        for label, url in cats:
            tok = _store_token(context, url)
            row.append(InlineKeyboardButton(label[:28], callback_data=f"fetch:cat:qmhsex:1:{tok}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    elif source == "cap3":
        rows.append(
            [
                InlineKeyboardButton("Mới nhất", callback_data="fetch:latest:cap3:1"),
                InlineKeyboardButton("Xem nhiều", callback_data="fetch:hot:cap3:1"),
            ]
        )
        try:
            cats = await client.fetch_categories(limit=80)
        except Exception:
            cats = []
        row: List[InlineKeyboardButton] = []
        for label, url in cats:
            tok = _store_token(context, url)
            row.append(InlineKeyboardButton(label[:28], callback_data=f"fetch:cat:cap3:1:{tok}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    elif source in ("xemphimsexvn", "lauxanh"):
        rows.append([InlineKeyboardButton("Mới nhất", callback_data=f"fetch:latest:{source}:1")])
    elif source == "sextop1":
        rows.append(
            [
                InlineKeyboardButton("Mới nhất", callback_data="fetch:latest:sextop1:1"),
                InlineKeyboardButton("Xem nhiều", callback_data="fetch:hot:sextop1:1"),
            ]
        )
    elif source == "heovl":
        base = client.base_url.rstrip("/")
        tok_vn = _store_token(context, f"{base}/categories/viet-nam")
        rows.extend(
            [
                [
                    InlineKeyboardButton("Đang HOT", callback_data="fetch:top1h:heovl:1"),
                    InlineKeyboardButton("Top ngày", callback_data="fetch:topday:heovl:1"),
                    InlineKeyboardButton("Top tuần", callback_data="fetch:topweek:heovl:1"),
                ],
                [
                    InlineKeyboardButton("Việt Nam", callback_data=f"fetch:cat:heovl:1:{tok_vn}"),
                ],
            ]
        )

    rows.append([InlineKeyboardButton("Quay lại", callback_data="menu:start")])
    return InlineKeyboardMarkup(rows)


def build_auto_keyboard(store: StateStore, chat_id: int) -> InlineKeyboardMarkup:
    subs = set(store.get_chat_subscriptions(chat_id))
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"Viet69: {'ON' if 'viet69' in subs else 'OFF'}",
                    callback_data="auto_panel:viet69",
                ),
                InlineKeyboardButton(
                    f"QMHSEX: {'ON' if 'qmhsex' in subs else 'OFF'}",
                    callback_data="auto_panel:qmhsex",
                ),
                InlineKeyboardButton(
                    f"HeoVL: {'ON' if 'heovl' in subs else 'OFF'}",
                    callback_data="auto_panel:heovl",
                ),
                InlineKeyboardButton(
                    f"Cap3: {'ON' if 'cap3' in subs else 'OFF'}",
                    callback_data="auto_panel:cap3",
                ),
            ],
            [InlineKeyboardButton("Quay lại", callback_data="menu:start")],
        ]
    )


def build_source_picker(
    store: StateStore,
    chat_id: int,
    action: str,
    page: int = 1,
    token: str = "",
    include_all: bool = True,
) -> InlineKeyboardMarkup:
    suffix = f":{token}" if token else ""
    rows = [
        [
            InlineKeyboardButton("Viet69", callback_data=f"fetch:{action}:viet69:{page}{suffix}"),
            InlineKeyboardButton("QMHSEX", callback_data=f"fetch:{action}:qmhsex:{page}{suffix}"),
            InlineKeyboardButton("HeoVL", callback_data=f"fetch:{action}:heovl:{page}{suffix}"),
        ]
    ]
    if include_all:
        rows.append(
            [InlineKeyboardButton(tr(store, chat_id, "btn_all"), callback_data=f"fetch:{action}:all:{page}{suffix}")]
        )
    return InlineKeyboardMarkup(rows)


def build_item_keyboard(
    context: ContextTypes.DEFAULT_TYPE,
    store: StateStore,
    chat_id: int,
    item: VideoItem,
) -> InlineKeyboardMarkup:
    label = tr(store, chat_id, "btn_watch_api")
    if item.player_payload:
        server: LocalPlayerServer = context.bot_data["player_server"]
        if server.is_public:
            watch_url = server.register_stateless(item.player_payload)
            return InlineKeyboardMarkup([[InlineKeyboardButton(label, url=watch_url)]])
        tok = uuid.uuid4().hex[:8]
        watch_url = server.register(tok, item.player_payload)
        play_urls: Dict[str, str] = context.bot_data.setdefault("play_urls", {})
        if len(play_urls) > 1000:
            for old_k in list(play_urls.keys())[:400]:
                play_urls.pop(old_k, None)
        play_urls[tok] = watch_url
        return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=f"play:{tok}")]])

    watch_url = item.api_watch_url or item.page_url
    if not watch_url:
        return InlineKeyboardMarkup([])
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, url=watch_url)]])


def build_pagination_keyboard(
    store: StateStore,
    chat_id: int,
    action: str,
    source: str,
    page: int,
    token: str = "",
) -> InlineKeyboardMarkup:
    suffix = f":{token}" if token else ""
    nav_row: List[InlineKeyboardButton] = []
    if page > 1:
        nav_row.append(
            InlineKeyboardButton(
                tr(store, chat_id, "btn_prev", p=page - 1),
                callback_data=f"fetch:{action}:{source}:{page - 1}{suffix}",
            )
        )
    nav_row.append(
        InlineKeyboardButton(
            tr(store, chat_id, "btn_next", p=page + 1),
            callback_data=f"fetch:{action}:{source}:{page + 1}{suffix}",
        )
    )
    bottom_row: List[InlineKeyboardButton] = []
    if source in SOURCE_LABELS:
        bottom_row.append(
            InlineKeyboardButton(
                tr(store, chat_id, "btn_back_site", source=SOURCE_LABELS[source]),
                callback_data=f"site:{source}",
            )
        )
    bottom_row.append(InlineKeyboardButton(tr(store, chat_id, "btn_menu"), callback_data="menu:start"))
    return InlineKeyboardMarkup([nav_row, bottom_row])


def format_caption(item: VideoItem, label: str, is_auto: bool = False) -> str:
    safe_title = html.escape(item.title.strip())
    if item.duration:
        safe_title = f"{safe_title} ({html.escape(item.duration)})"
    return safe_title[:1020] + "..." if len(safe_title) > 1024 else safe_title


async def _send_with_retry(coro_factory) -> None:
    while True:
        try:
            await coro_factory()
            return
        except RetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 0.5)


async def send_video_items(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    items: List[VideoItem],
    label: str,
    referer: str,
    is_auto: bool = False,
    cancel_event: Optional[asyncio.Event] = None,
) -> bool:
    settings: Settings = context.bot_data["settings"]
    store: StateStore = context.bot_data["store"]

    is_heovl = bool(items and items[0].source == "heovl")
    relay_url = os.getenv("HEOVL_RELAY_URL", "").strip() if is_heovl else ""
    use_proxy = bool(is_heovl and not relay_url)
    img_timeout = min(12.0, float(settings.request_timeout))
    async with make_http_client(timeout=img_timeout, use_proxy=use_proxy, relay_url=relay_url) as img_client:
        sem = asyncio.Semaphore(16)

        async def grab(it: VideoItem):
            if cancel_event and cancel_event.is_set():
                return None
            async with sem:
                if cancel_event and cancel_event.is_set():
                    return None
                return await download_thumbnail(img_client, it.thumb_url, referer)

        thumb_tasks = [asyncio.create_task(grab(it)) for it in items]
        try:
            for item, thumb_task in zip(items, thumb_tasks):
                if cancel_event and cancel_event.is_set():
                    return False
                thumb_data = await thumb_task
                if cancel_event and cancel_event.is_set():
                    return False
                caption = format_caption(item, label, is_auto=is_auto)
                kb = build_item_keyboard(context, store, chat_id, item)
                if thumb_data:
                    img_bytes, filename = thumb_data
                    try:
                        await _send_with_retry(
                            lambda b=img_bytes, fn=filename, cap=caption, markup=kb: context.bot.send_photo(
                                chat_id=chat_id,
                                photo=InputFile(b, filename=fn),
                                caption=cap,
                                parse_mode=ParseMode.HTML,
                                reply_markup=markup,
                            )
                        )
                        await asyncio.sleep(0.05)
                        continue
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("send_photo failed for %s: %s", item.page_url, exc)

                await _send_with_retry(
                    lambda cap=caption, markup=kb: context.bot.send_message(
                        chat_id=chat_id,
                        text=cap,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                        disable_web_page_preview=False,
                    )
                )
                await asyncio.sleep(0.05)
        finally:
            for t in thumb_tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*thumb_tasks, return_exceptions=True)
    return True


def _store_token(context: ContextTypes.DEFAULT_TYPE, payload: object) -> str:
    tokens: Dict[str, object] = context.bot_data.setdefault("tokens", {})
    if len(tokens) > 500:
        for old_k in list(tokens.keys())[:250]:
            tokens.pop(old_k, None)
    tok = uuid.uuid4().hex[:8]
    tokens[tok] = payload
    return tok


async def _run_client_fetch(
    client: object,
    action: str,
    page: int,
    extra: object,
    limit: Optional[int],
) -> List[VideoItem]:
    if action == "latest":
        return await client.fetch_latest(page=page, limit=limit)
    if action == "hot":
        return await client.fetch_hot(page=page, limit=limit)
    if action == "top1h":
        return await client.fetch_top("1h", page=page, limit=limit)
    if action == "topday":
        return await client.fetch_top("day", page=page, limit=limit)
    if action == "topweek":
        return await client.fetch_top("week", page=page, limit=limit)
    if action == "search":
        return await client.search(query=str(extra or ""), page=page, limit=limit)
    if action == "cat":
        return await client.fetch_category(cat_url=str(extra or ""), page=page, limit=limit)
    return await client.fetch_latest(page=page, limit=limit)


async def stop_chat_tasks(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    cancel_flags: Dict[int, asyncio.Event] = context.bot_data.setdefault("cancel_flags", {})
    active_fetches: Dict[int, asyncio.Task] = context.bot_data.setdefault("active_fetches", {})
    pending: Dict[int, tuple[str, str]] = context.bot_data.setdefault("pending_input", {})

    had_work = False
    ev = cancel_flags.get(chat_id)
    if ev:
        ev.set()
    task = active_fetches.pop(chat_id, None)
    if task and not task.done():
        task.cancel()
        had_work = True
    if chat_id in pending:
        pending.pop(chat_id, None)
        had_work = True
    return had_work


def launch_fetch(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    action: str,
    source: str,
    page: int,
    token: str = "",
) -> asyncio.Task:
    cancel_flags: Dict[int, asyncio.Event] = context.bot_data.setdefault("cancel_flags", {})
    active_fetches: Dict[int, asyncio.Task] = context.bot_data.setdefault("active_fetches", {})

    old_ev = cancel_flags.get(chat_id)
    if old_ev:
        old_ev.set()
    old_task = active_fetches.pop(chat_id, None)
    if old_task and not old_task.done():
        old_task.cancel()

    ev = asyncio.Event()
    cancel_flags[chat_id] = ev
    task = asyncio.create_task(execute_fetch(context, chat_id, action, source, page, token, ev))
    active_fetches[chat_id] = task

    def _cleanup(_t: asyncio.Task) -> None:
        if active_fetches.get(chat_id) is _t:
            active_fetches.pop(chat_id, None)

    task.add_done_callback(_cleanup)
    return task


async def execute_fetch(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    action: str,
    source: str,
    page: int,
    token: str = "",
    cancel_event: Optional[asyncio.Event] = None,
) -> None:
    settings: Settings = context.bot_data["settings"]
    store: StateStore = context.bot_data["store"]
    clients: Dict[str, object] = context.bot_data["clients"]
    watcher: DomainWatcher = context.bot_data["watcher"]
    tokens: Dict[str, object] = context.bot_data.get("tokens", {})

    target_sources = SOURCE_ORDER if source == "all" else [source]
    extra = tokens.get(token) if token else None
    stop_kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(tr(store, chat_id, "btn_stop"), callback_data="stop:now")]]
    )

    try:
        for src in target_sources:
            if cancel_event and cancel_event.is_set():
                return
            client = clients.get(src)
            if client is None:
                continue
            if is_source_maintenance(src):
                if source != "all":
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=tr(store, chat_id, "site_maintenance", name=client.display_name),
                        parse_mode=ParseMode.HTML,
                    )
                    return
                continue

            status_msg = await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, "fetching", mode=action, source=client.display_name, page=page),
                parse_mode=ParseMode.HTML,
                reply_markup=stop_kb,
            )

            items: List[VideoItem] = []
            try:
                items = await _run_client_fetch(client, action, page, extra, settings.max_items_per_fetch)
            except asyncio.CancelledError:
                try:
                    await status_msg.delete()
                except Exception:
                    pass
                return
            except Exception as exc:
                if cancel_event and cancel_event.is_set():
                    return
                logger.warning("Fetch failed for %s (%s), checking domain: %s", src, action, exc)
                chk = await watcher.check_one(src)
                if chk.status == "updated":
                    try:
                        items = await _run_client_fetch(client, action, page, extra, settings.max_items_per_fetch)
                    except asyncio.CancelledError:
                        try:
                            await status_msg.delete()
                        except Exception:
                            pass
                        return
                    except Exception as retry_exc:
                        await status_msg.edit_text(
                            tr(store, chat_id, "fetch_err", source=client.display_name, err=retry_exc)
                        )
                        continue
                else:
                    await status_msg.edit_text(tr(store, chat_id, "fetch_err", source=client.display_name, err=exc))
                    continue

            if cancel_event and cancel_event.is_set():
                try:
                    await status_msg.delete()
                except Exception:
                    pass
                return

            if not items:
                await status_msg.edit_text(
                    tr(store, chat_id, "no_results", source=client.display_name),
                    parse_mode=ParseMode.HTML,
                )
                continue

            if action == "latest" and page == 1:
                store.mark_seen(src, [i.page_url for i in items])

            try:
                await status_msg.delete()
            except Exception:
                pass

            completed = await send_video_items(
                context=context,
                chat_id=chat_id,
                items=items,
                label=client.display_name,
                referer=get_client_referer(clients, src),
                is_auto=False,
                cancel_event=cancel_event,
            )
            if not completed:
                return

        if cancel_event and cancel_event.is_set():
            return

        await context.bot.send_message(
            chat_id=chat_id,
            text=f"{SOURCE_LABELS.get(source, source)} · Trang {page}",
            reply_markup=build_pagination_keyboard(store, chat_id, action, source, page, token),
        )
    except asyncio.CancelledError:
        return


async def send_site_menu(context: ContextTypes.DEFAULT_TYPE, chat_id: int, source: str) -> None:
    store: StateStore = context.bot_data["store"]
    clients: Dict[str, object] = context.bot_data["clients"]
    client = clients.get(source)
    if not client:
        return
    if is_source_maintenance(source):
        await context.bot.send_message(
            chat_id=chat_id,
            text=tr(store, chat_id, "site_maintenance", name=client.display_name),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(tr(store, chat_id, "btn_menu"), callback_data="menu:start")]]
            ),
        )
        return
    kb = await build_site_submenu_keyboard(context, source)
    await context.bot.send_message(
        chat_id=chat_id,
        text=tr(store, chat_id, "site_menu", name=client.display_name),
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def send_main_menu(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    store: StateStore = context.bot_data["store"]
    await context.bot.send_message(
        chat_id=chat_id,
        text=tr(store, chat_id, "welcome_title"),
        parse_mode=ParseMode.HTML,
        reply_markup=build_main_sites_keyboard(),
    )


async def send_taxonomy_menu(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    source: str,
    kind: str,
) -> None:
    store: StateStore = context.bot_data["store"]
    clients: Dict[str, object] = context.bot_data["clients"]
    client = clients.get(source)
    if client is None:
        return

    try:
        entries = await (client.fetch_categories() if kind == "cats" else client.fetch_tags())
    except Exception as exc:
        await context.bot.send_message(
            chat_id=chat_id,
            text=tr(store, chat_id, "fetch_err", source=client.display_name, err=exc),
        )
        return

    if not entries:
        await context.bot.send_message(
            chat_id=chat_id,
            text=tr(store, chat_id, "no_results", source=client.display_name),
            parse_mode=ParseMode.HTML,
        )
        return

    rows: List[List[InlineKeyboardButton]] = []
    row: List[InlineKeyboardButton] = []
    for label, url in entries[:24]:
        tok = _store_token(context, url)
        row.append(InlineKeyboardButton(label[:28], callback_data=f"fetch:cat:{source}:1:{tok}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                tr(store, chat_id, "btn_back_site", source=client.display_name),
                callback_data=f"site:{source}",
            ),
            InlineKeyboardButton(tr(store, chat_id, "btn_menu"), callback_data="menu:start"),
        ]
    )

    msg_key = "pick_cat" if kind == "cats" else "pick_tag"
    await context.bot.send_message(
        chat_id=chat_id,
        text=tr(store, chat_id, msg_key, source=client.display_name),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


def _tax_source_keyboard(kind: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Viet69", callback_data=f"tax:{kind}:viet69"),
                InlineKeyboardButton("QMHSEX", callback_data=f"tax:{kind}:qmhsex"),
                InlineKeyboardButton("HeoVL", callback_data=f"tax:{kind}:heovl"),
                InlineKeyboardButton("Cap3", callback_data=f"tax:{kind}:cap3"),
            ]
        ]
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat:
        await send_main_menu(context, update.effective_chat.id)


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    await stop_chat_tasks(context, chat_id)
    await update.effective_message.reply_text(tr(store, chat_id, "stopped"))


async def cmd_page(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    page = parse_positive_int(context.args[0] if context.args else None, 1)
    await update.effective_message.reply_text(
        tr(store, chat_id, "choose_source_page", page=page),
        reply_markup=build_source_picker(store, chat_id, "latest", page=page),
    )


async def cmd_latest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    args = context.args or []
    if args and args[0].lower() in (*SOURCE_ORDER, "all"):
        src = args[0].lower()
        page = parse_positive_int(args[1] if len(args) > 1 else None, 1)
        launch_fetch(context, chat_id, "latest", src, page)
        return
    page = parse_positive_int(args[0] if args else None, 1)
    await update.effective_message.reply_text(
        tr(store, chat_id, "choose_source_page", page=page),
        reply_markup=build_source_picker(store, chat_id, "latest", page=page),
    )


async def cmd_hot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    page = parse_positive_int(context.args[0] if context.args else None, 1)
    await update.effective_message.reply_text(
        tr(store, chat_id, "choose_source_hot", page=page),
        reply_markup=build_source_picker(store, chat_id, "hot", page=page),
    )


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    query = " ".join(context.args or []).strip()
    if not query:
        await update.effective_message.reply_text(
            tr(store, chat_id, "need_search_kw"),
            parse_mode=ParseMode.HTML,
        )
        return
    tok = _store_token(context, query)
    await update.effective_message.reply_text(
        tr(store, chat_id, "choose_source_search", query=html.escape(query), page=1),
        parse_mode=ParseMode.HTML,
        reply_markup=build_source_picker(store, chat_id, "search", page=1, token=tok),
    )


async def cmd_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    await update.effective_message.reply_text(
        tr(store, chat_id, "choose_source_cat"),
        reply_markup=_tax_source_keyboard("cats"),
    )


async def cmd_tags(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    await update.effective_message.reply_text(
        tr(store, chat_id, "choose_source_tag"),
        reply_markup=_tax_source_keyboard("tags"),
    )


async def cmd_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    clients: Dict[str, object] = context.bot_data["clients"]
    chat_id = update.effective_chat.id

    url = (context.args[0] if context.args else "").strip()
    if not url or not url.startswith(("http://", "https://")):
        await update.effective_message.reply_text(
            tr(store, chat_id, "need_link_url"),
            parse_mode=ParseMode.HTML,
        )
        return

    host = urlparse(url).netloc.lower()
    source: Optional[str] = None
    for src, client in clients.items():
        active_host = urlparse(client.base_url).netloc.lower()
        if host == active_host or src in host:
            source = src
            break
    if not source:
        await update.effective_message.reply_text(
            tr(store, chat_id, "unsupported_link"),
            parse_mode=ParseMode.HTML,
        )
        return

    client = clients[source]
    if is_source_maintenance(source):
        await update.effective_message.reply_text(
            tr(store, chat_id, "site_maintenance", name=client.display_name),
            parse_mode=ParseMode.HTML,
        )
        return

    status = await update.effective_message.reply_text(tr(store, chat_id, "resolving_link"))
    item = await client.resolve_single_link(url)
    if not item:
        await status.edit_text(tr(store, chat_id, "link_failed"))
        return

    await status.delete()
    await send_video_items(
        context=context,
        chat_id=chat_id,
        items=[item],
        label=client.display_name,
        referer=get_client_referer(clients, source),
        is_auto=False,
    )


async def cmd_auto(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    settings: Settings = context.bot_data["settings"]
    chat_id = update.effective_chat.id
    await update.effective_message.reply_text(
        tr(store, chat_id, "auto_menu", interval=settings.poll_interval_seconds),
        parse_mode=ParseMode.HTML,
        reply_markup=build_auto_keyboard(store, chat_id),
    )


async def cmd_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🇻🇳 Tiếng Việt", callback_data="lang:vi"),
                InlineKeyboardButton("🇬🇧 English", callback_data="lang:en"),
            ]
        ]
    )
    await update.effective_message.reply_text(
        tr(store, chat_id, "lang_prompt"),
        reply_markup=kb,
    )


async def cmd_source_menu(source: str, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat:
        return
    args = context.args or []
    if args:
        page = parse_positive_int(args[0], 1)
        launch_fetch(context, update.effective_chat.id, "latest", source, page)
    else:
        await send_site_menu(context, update.effective_chat.id, source)


async def cmd_viet69(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_source_menu("viet69", update, context)


async def cmd_qmhsex(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_source_menu("qmhsex", update, context)


async def cmd_heovl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_source_menu("heovl", update, context)


async def cmd_cap3(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_source_menu("cap3", update, context)


async def track_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat:
        store: StateStore = context.bot_data["store"]
        user = update.effective_user
        chat = update.effective_chat
        name = (user.full_name if user else "") or (chat.full_name if hasattr(chat, "full_name") else "") or (chat.title or "")
        username = (user.username if user else "") or (chat.username or "")
        store.register_user(chat.id, name=name, username=username)


async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    settings: Settings = context.bot_data["settings"]
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id if update.effective_user else None

    admin_id = settings.admin_chat_id
    if admin_id is None or (chat_id != admin_id and user_id != admin_id):
        await update.effective_message.reply_text("⛔ Lệnh này chỉ dành cho admin.")
        return

    profiles = store.get_user_profiles()
    if not profiles:
        await update.effective_message.reply_text("Chưa có người dùng nào được ghi nhận.")
        return

    header = f"👥 <b>Tổng người dùng bot: {len(profiles)}</b>\n"
    lines: List[str] = [header]
    for idx, (cid, prof) in enumerate(profiles, start=1):
        name = html.escape(str(prof.get("name") or "Không tên"))
        uname = str(prof.get("username") or "").strip()
        uname_txt = f" (@{html.escape(uname)})" if uname else ""
        last_seen = html.escape(str(prof.get("last_seen") or ""))
        seen_txt = f" · {last_seen}" if last_seen else ""
        lines.append(f"{idx}. <b>{name}</b>{uname_txt} — <code>{cid}</code>{seen_txt}")

    chunk = ""
    for line in lines:
        if len(chunk) + len(line) + 1 > 3800:
            await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)
            chunk = line
        else:
            chunk = f"{chunk}\n{line}" if chunk else line
    if chunk:
        await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def cmd_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    settings: Settings = context.bot_data["settings"]
    store: StateStore = context.bot_data["store"]
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id if update.effective_user else None

    admin_id = settings.admin_chat_id
    if admin_id is None or (chat_id != admin_id and user_id != admin_id):
        await update.effective_message.reply_text("⛔ Lệnh này chỉ dành cho admin.")
        return

    raw_text = update.effective_message.text or ""
    body = re.sub(r"^/post(?:@\S+)?(?:[ \t]+|\r?\n)?", "", raw_text, count=1).strip()
    reply_msg = update.effective_message.reply_to_message

    if not body and reply_msg is None:
        await update.effective_message.reply_text(
            "Dùng: /post <nội dung thông báo>\nHoặc reply một tin nhắn bất kỳ rồi gõ /post"
        )
        return

    targets = store.get_all_users()
    if not targets:
        await update.effective_message.reply_text("Chưa có người dùng nào trong danh sách.")
        return

    status_msg = await update.effective_message.reply_text(
        f"⏳ Đang gửi thông báo tới {len(targets)} người dùng..."
    )

    sent = 0
    failed = 0
    for target_id in targets:
        try:
            if body:
                await _send_with_retry(
                    lambda tid=target_id, txt=body: context.bot.send_message(
                        chat_id=tid,
                        text=txt,
                        disable_web_page_preview=True,
                    )
                )
            else:
                await _send_with_retry(
                    lambda tid=target_id, rm=reply_msg: context.bot.copy_message(
                        chat_id=tid,
                        from_chat_id=rm.chat_id,
                        message_id=rm.message_id,
                    )
                )
            sent += 1
        except Forbidden:
            failed += 1
            store.remove_user(target_id)
        except (TelegramError, Exception) as exc:
            failed += 1
            logger.warning("Broadcast failed for %s: %s", target_id, exc)
        await asyncio.sleep(0.05)

    await status_msg.edit_text(
        f"✅ Đã gửi thông báo xong:\n"
        f"• Thành công: {sent}/{len(targets)}\n"
        f"• Thất bại / đã chặn bot: {failed}"
    )


async def handle_text_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.effective_message:
        return
    chat_id = update.effective_chat.id
    body = (update.effective_message.text or "").strip()
    pending: Dict[int, tuple[str, str]] = context.bot_data.setdefault("pending_input", {})

    if chat_id in pending:
        mode, source = pending.pop(chat_id)
        if mode == "search" and body:
            tok = _store_token(context, body)
            launch_fetch(context, chat_id, "search", source, 1, tok)
            return
        if mode == "page":
            page = parse_positive_int(body, 1)
            launch_fetch(context, chat_id, "latest", source, page)
            return

    mapping = {
        "1": "viet69",
        "viet69": "viet69",
        "2": "qmhsex",
        "qmhsex": "qmhsex",
        "3": "heovl",
        "heovl": "heovl",
        "4": "cap3",
        "cap3": "cap3",
    }
    src = mapping.get(body.lower())
    if src:
        await send_site_menu(context, chat_id, src)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    store: StateStore = context.bot_data["store"]
    parts = query.data.split(":")
    kind = parts[0]

    if kind == "play" and len(parts) >= 2:
        play_urls: Dict[str, str] = context.bot_data.get("play_urls", {})
        url = play_urls.get(parts[1])
        if not url:
            await query.answer("Link hết hạn, bấm tải lại trang.", show_alert=True)
            return
        opened = webbrowser.open(url)
        await query.answer("Đang mở trình phát..." if opened else url, show_alert=False)
        return

    if kind == "stop":
        await stop_chat_tasks(context, chat_id)
        await query.answer(tr(store, chat_id, "stopped"), show_alert=False)
        await context.bot.send_message(chat_id=chat_id, text=tr(store, chat_id, "stopped"))
        return

    await query.answer()

    if kind == "site" and len(parts) >= 2:
        await send_site_menu(context, chat_id, parts[1])
    elif kind == "domains":
        watcher: DomainWatcher = context.bot_data["watcher"]
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text="⏳ Đang kiểm tra & tự động cập nhật tên miền cả 3 web (Viet69, QMHSEX, HeoVL)...",
        )
        results = await watcher.check_all(skip_sources=MAINTENANCE_SOURCES)
        lines = ["🌐 <b>Trạng thái & Auto cập nhật tên miền:</b>", ""]
        for r in results:
            if r.status == "updated":
                lines.append(
                    f"🔄 <b>{r.display_name}</b>: Đã đổi <code>{r.old_url}</code> ➜ <code>{r.active_url}</code>"
                )
            elif r.status == "ok":
                lines.append(f"✅ <b>{r.display_name}</b>: <code>{r.active_url}</code>")
            else:
                lines.append(f"⚠️ <b>{r.display_name}</b>: <code>{r.active_url}</code> (chưa phản hồi)")
        for m_src in MAINTENANCE_SOURCES:
            lines.append(f"🔧 <b>{SOURCE_LABELS.get(m_src, m_src)}</b>: Đang bảo trì (tạm bỏ qua)")
        lines.append("\n<i>Hệ thống tự kiểm tra nền mỗi 12 giờ (và tự kiểm tra ngay khi web lỗi).</i>")
        await msg.edit_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=build_main_sites_keyboard(),
        )
    elif kind == "fetch" and len(parts) >= 4:
        action = parts[1]
        source = parts[2]
        page = parse_positive_int(parts[3], 1)
        token = parts[4] if len(parts) > 4 else ""
        launch_fetch(context, chat_id, action, source, page, token)
    elif kind == "tax" and len(parts) >= 3:
        tax_kind, source = parts[1], parts[2]
        await send_taxonomy_menu(context, chat_id, source, tax_kind)
    elif kind == "prompt" and len(parts) >= 3:
        mode, source = parts[1], parts[2]
        pending: Dict[int, tuple[str, str]] = context.bot_data.setdefault("pending_input", {})
        label = SOURCE_LABELS.get(source, source)
        if mode == "search":
            pending[chat_id] = ("search", source)
            await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, "prompt_search", source=label),
                parse_mode=ParseMode.HTML,
            )
        elif mode == "page":
            pending[chat_id] = ("page", source)
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Trang 1", callback_data=f"fetch:latest:{source}:1"),
                        InlineKeyboardButton("Trang 2", callback_data=f"fetch:latest:{source}:2"),
                        InlineKeyboardButton("Trang 3", callback_data=f"fetch:latest:{source}:3"),
                    ],
                    [
                        InlineKeyboardButton("Trang 4", callback_data=f"fetch:latest:{source}:4"),
                        InlineKeyboardButton("Trang 5", callback_data=f"fetch:latest:{source}:5"),
                    ],
                ]
            )
            await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, "prompt_page", source=label),
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
    elif kind in ("auto", "auto_panel") and len(parts) >= 2:
        source = parts[1]
        enabled = store.toggle_subscription(chat_id, source)
        state_txt = "ON" if enabled else "OFF"
        try:
            markup = (
                build_auto_keyboard(store, chat_id)
                if kind == "auto_panel"
                else await build_site_submenu_keyboard(context, source)
            )
            await query.edit_message_reply_markup(reply_markup=markup)
        except Exception:
            pass
        await context.bot.send_message(
            chat_id=chat_id,
            text=tr(
                store,
                chat_id,
                "auto_toggled",
                state=state_txt,
                source=SOURCE_LABELS.get(source, source.upper()),
            ),
            parse_mode=ParseMode.HTML,
        )
    elif kind == "lang" and len(parts) >= 2:
        store.set_language(chat_id, parts[1])
        await query.edit_message_text(
            tr(store, chat_id, "lang_saved"),
            parse_mode=ParseMode.HTML,
        )
    elif kind == "menu" and len(parts) >= 2:
        sub = parts[1]
        if sub == "start":
            await send_main_menu(context, chat_id)
        elif sub == "auto":
            settings: Settings = context.bot_data["settings"]
            await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, "auto_menu", interval=settings.poll_interval_seconds),
                parse_mode=ParseMode.HTML,
                reply_markup=build_auto_keyboard(store, chat_id),
            )
        elif sub == "lang":
            await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, "lang_prompt"),
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("🇻🇳 Tiếng Việt", callback_data="lang:vi"),
                            InlineKeyboardButton("🇬🇧 English", callback_data="lang:en"),
                        ]
                    ]
                ),
            )
        elif sub == "hot":
            page = parse_positive_int(parts[2] if len(parts) > 2 else None, 1)
            await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, "choose_source_hot", page=page),
                reply_markup=build_source_picker(store, chat_id, "hot", page=page),
            )
        elif sub in ("cats", "tags"):
            msg_key = "choose_source_cat" if sub == "cats" else "choose_source_tag"
            await context.bot.send_message(
                chat_id=chat_id,
                text=tr(store, chat_id, msg_key),
                reply_markup=_tax_source_keyboard(sub),
            )


async def poll_latest_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.bot_data["settings"]
    store: StateStore = context.bot_data["store"]
    clients: Dict[str, object] = context.bot_data["clients"]

    for source, client in clients.items():
        if is_source_maintenance(source):
            continue
        subscribers = store.get_subscribers_for(source)
        if not subscribers:
            continue
        try:
            items = await client.fetch_latest(page=1, limit=settings.max_items_per_fetch)
        except Exception as exc:
            logger.warning("Auto poll failed for %s: %s", source, exc)
            continue

        if not items:
            continue

        if not store.has_seen_source(source):
            store.mark_seen(source, [i.page_url for i in items])
            continue

        unseen_urls = set(store.filter_unseen(source, [i.page_url for i in items]))
        new_items = [i for i in items if i.page_url in unseen_urls]
        if not new_items:
            continue

        store.mark_seen(source, [i.page_url for i in new_items])
        referer = get_client_referer(clients, source)
        for chat_id in subscribers:
            try:
                await send_video_items(
                    context=context,
                    chat_id=chat_id,
                    items=list(reversed(new_items)),
                    label=client.display_name,
                    referer=referer,
                    is_auto=True,
                )
            except Exception as exc:
                logger.warning("Failed pushing auto update to %s: %s", chat_id, exc)


async def poll_domains_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.bot_data["settings"]
    watcher: DomainWatcher = context.bot_data["watcher"]
    results = await watcher.check_all(skip_sources=MAINTENANCE_SOURCES)

    alerts: List[str] = []
    for r in results:
        if r.status == "updated":
            logger.info("Domain updated [%s]: %s -> %s (%s)", r.source_key, r.old_url, r.active_url, r.detail)
            alerts.append(
                f"🔄 <b>{r.display_name}</b> tự động đổi tên miền ({r.detail}):\n"
                f"<code>{r.old_url}</code> ➜ <code>{r.active_url}</code>"
            )
        elif r.status == "down" and watcher.should_alert_down(r.source_key):
            alerts.append(
                f"⚠️ <b>{r.display_name}</b> (<code>{r.active_url}</code>) tạm thời không phản hồi, bot sẽ tiếp tục theo dõi tự động."
            )

    if alerts and settings.admin_chat_id:
        try:
            await context.bot.send_message(
                chat_id=settings.admin_chat_id,
                text="\n\n".join(alerts),
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            logger.warning("Failed sending domain alert to admin: %s", exc)


async def keep_alive_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.bot_data["settings"]
    if not settings.public_base_url:
        return
    url = f"{settings.public_base_url.rstrip('/')}/health"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.get(url)
    except Exception:
        pass


async def post_init(application: Application) -> None:
    player_server: LocalPlayerServer = application.bot_data["player_server"]
    await player_server.start()
    commands = [
        BotCommand("start", "Chọn trang web"),
        BotCommand("stop", "Dừng lấy video"),
        BotCommand("latest", "Video mới nhất"),
        BotCommand("page", "Duyệt theo trang"),
        BotCommand("search", "Tìm video"),
        BotCommand("hot", "Xem nhiều"),
        BotCommand("categories", "Danh mục"),
        BotCommand("tags", "Hashtag"),
        BotCommand("link", "Mở từ URL"),
        BotCommand("auto", "Auto video mới"),
        BotCommand("language", "Ngôn ngữ"),
    ]
    await application.bot.set_my_commands(commands)


async def post_shutdown(application: Application) -> None:
    player_server: Optional[LocalPlayerServer] = application.bot_data.get("player_server")
    if player_server:
        await player_server.stop()


def main() -> None:
    settings = load_settings()
    if not settings.bot_token:
        raise SystemExit(
            "Thiếu BOT_TOKEN. Tạo file .env từ .env.example và điền BOT_TOKEN của BotFather."
        )

    store = StateStore(settings.state_file)
    clients = {
        "viet69": Viet69Client(settings.viet69_base_url, timeout=settings.request_timeout),
        "qmhsex": QmhsexClient(settings.qmhsex_base_url, timeout=settings.request_timeout),
        "heovl": HeovlClient(settings.heovl_base_url, timeout=settings.request_timeout),
        "cap3": QmhsexClient(
            settings.cap3_base_url,
            timeout=settings.request_timeout,
            source_key="cap3",
            display_name="Cap3",
        ),
        "xemphimsexvn": XemPhimSexVNClient(settings.xemphimsexvn_base_url, timeout=settings.request_timeout),
        "sextop1": SexTop1Client(settings.sextop1_base_url, timeout=settings.request_timeout),
        "lauxanh": LauXanhClient(settings.lauxanh_base_url, timeout=settings.request_timeout),
    }
    watcher = DomainWatcher(
        domains_file=settings.domains_file,
        env_file=settings.env_file,
        clients=clients,
        timeout=settings.request_timeout,
    )

    player_server = LocalPlayerServer(
        host=settings.player_host,
        port=settings.player_port,
        public_base_url=settings.public_base_url,
    )

    app = (
        Application.builder()
        .token(settings.bot_token)
        .concurrent_updates(True)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.bot_data["settings"] = settings
    app.bot_data["store"] = store
    app.bot_data["clients"] = clients
    app.bot_data["watcher"] = watcher
    app.bot_data["player_server"] = player_server

    app.add_handler(TypeHandler(Update, track_user_handler), group=-1)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("post", cmd_post))
    app.add_handler(CommandHandler("users", cmd_users))
    app.add_handler(CommandHandler("latest", cmd_latest))
    app.add_handler(CommandHandler("page", cmd_page))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("hot", cmd_hot))
    app.add_handler(CommandHandler("categories", cmd_categories))
    app.add_handler(CommandHandler("tags", cmd_tags))
    app.add_handler(CommandHandler("link", cmd_link))
    app.add_handler(CommandHandler("auto", cmd_auto))
    app.add_handler(CommandHandler("language", cmd_language))
    app.add_handler(CommandHandler("viet69", cmd_viet69))
    app.add_handler(CommandHandler("qmhsex", cmd_qmhsex))
    app.add_handler(CommandHandler("heovl", cmd_heovl))
    app.add_handler(CommandHandler("cap3", cmd_cap3))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_choice))

    if app.job_queue:
        app.job_queue.run_repeating(
            poll_latest_job,
            interval=settings.poll_interval_seconds,
            first=settings.poll_interval_seconds,
        )
        app.job_queue.run_repeating(
            poll_domains_job,
            interval=settings.domain_check_interval_seconds,
            first=10,
        )
        if settings.public_base_url:
            app.job_queue.run_repeating(
                keep_alive_job,
                interval=240,
                first=240,
            )

    logger.info(
        "Bot started (poll=%ss, domain_check=%ss, max_items=%s, admin=%s)",
        settings.poll_interval_seconds,
        settings.domain_check_interval_seconds,
        settings.max_items_per_fetch,
        settings.admin_chat_id,
    )
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
