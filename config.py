from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_chat_id: Optional[int]
    poll_interval_seconds: int
    domain_check_interval_seconds: int
    max_items_per_fetch: Optional[int]
    request_timeout: float
    player_host: str
    player_port: int
    public_base_url: str
    state_file: Path
    domains_file: Path
    env_file: Path
    viet69_base_url: str
    qmhsex_base_url: str
    heovl_base_url: str
    cap3_base_url: str
    xemphimsexvn_base_url: str
    sextop1_base_url: str
    lauxanh_base_url: str


def load_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    admin_raw = os.getenv("ADMIN_CHAT_ID", "").strip()
    admin_chat_id = int(admin_raw) if admin_raw.isdigit() else None
    poll_interval = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
    domain_interval = int(os.getenv("DOMAIN_CHECK_INTERVAL_SECONDS", "43200"))
    max_items_raw = int(os.getenv("MAX_ITEMS_PER_FETCH", "0"))
    max_items = None if max_items_raw <= 0 else max_items_raw
    timeout = float(os.getenv("REQUEST_TIMEOUT", "20"))

    port_env = os.getenv("PORT", "").strip()
    player_port = int(port_env) if port_env.isdigit() else int(os.getenv("PLAYER_PORT", "8765"))
    public_base_url = (
        os.getenv("PUBLIC_BASE_URL", "").strip()
        or os.getenv("RENDER_EXTERNAL_URL", "").strip()
    ).rstrip("/")
    default_host = "0.0.0.0" if (port_env or os.getenv("RENDER", "").strip() or public_base_url) else "127.0.0.1"
    player_host = os.getenv("PLAYER_HOST", default_host).strip() or default_host

    state_path = Path(os.getenv("STATE_FILE", str(BASE_DIR / "state.json")))
    domains_path = Path(os.getenv("DOMAINS_FILE", str(BASE_DIR / "domains.json")))
    return Settings(
        bot_token=token,
        admin_chat_id=admin_chat_id,
        poll_interval_seconds=max(30, poll_interval),
        domain_check_interval_seconds=max(60, domain_interval),
        max_items_per_fetch=max_items,
        request_timeout=max(5.0, timeout),
        player_host=player_host,
        player_port=player_port,
        public_base_url=public_base_url,
        state_file=state_path,
        domains_file=domains_path,
        env_file=ENV_PATH,
        viet69_base_url=os.getenv("VIET69_BASE_URL", "https://viet69.limo").strip().rstrip("/"),
        qmhsex_base_url=os.getenv("QMHSEX_BASE_URL", "https://qmhsex.men").strip().rstrip("/"),
        heovl_base_url=os.getenv("HEOVL_BASE_URL", "https://heovl.im").strip().rstrip("/"),
        cap3_base_url=os.getenv("CAP3_BASE_URL", "https://cap3.center").strip().rstrip("/"),
        xemphimsexvn_base_url=os.getenv("XEMPHIMSEXVN_BASE_URL", "https://xemphimsexvn.blog").strip().rstrip("/"),
        sextop1_base_url=os.getenv("SEXTOP1_BASE_URL", "https://sextop1.fail").strip().rstrip("/"),
        lauxanh_base_url=os.getenv("LAUXANH_BASE_URL", "https://lauxanh.cx").strip().rstrip("/"),
    )
