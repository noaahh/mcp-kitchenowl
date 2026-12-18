"""Environment-based configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# claude.ai / Claude Desktop connector callbacks (both hosts are in use).
DEFAULT_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)


def _secret(name: str) -> str:
    """NAME, or the contents of the file named by NAME_FILE when that is set.

    A relative NAME_FILE resolves against $CREDENTIALS_DIRECTORY (systemd LoadCredential=),
    so `MCP_SECRET_KEY_FILE=mcp-secret-key` reads the credential of that name.
    """
    path = os.environ.get(f"{name}_FILE", "").strip()
    if not path:
        return os.environ.get(name, "").strip()
    creds = os.environ.get("CREDENTIALS_DIRECTORY", "")
    resolved = Path(creds) / path if creds and not os.path.isabs(path) else Path(path)
    try:
        return resolved.read_text().strip()
    except OSError as exc:
        raise SystemExit(f"Cannot read {name}_FILE ({resolved}): {exc.strerror}") from exc


def _csv(name: str) -> tuple[str, ...] | None:
    raw = os.environ.get(name, "")
    values = tuple(v.strip() for v in raw.split(",") if v.strip())
    return values or None


@dataclass(frozen=True)
class Settings:
    kitchenowl_url: str
    kitchenowl_token: str | None
    household_id: int | None
    mcp_host: str
    mcp_port: int
    mcp_path: str
    mcp_server_token: str | None
    mcp_base_url: str | None = None
    mcp_secret_key: str = ""
    # Legacy only: where older versions stored clients.json; read, never written.
    mcp_data_dir: str | None = None
    mcp_allowed_redirect_uris: tuple[str, ...] = DEFAULT_REDIRECT_URIS
    kitchenowl_uds: str | None = None
    mcp_uds: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        url = os.environ.get("KITCHENOWL_URL", "").strip()
        token = _secret("KITCHENOWL_TOKEN")
        base_url = os.environ.get("MCP_BASE_URL", "").strip()
        secret_key = _secret("MCP_SECRET_KEY")
        # With MCP_BASE_URL set, users log in with their own KitchenOwl account instead.
        required = [("KITCHENOWL_URL", url)]
        required.append(("MCP_SECRET_KEY", secret_key) if base_url else ("KITCHENOWL_TOKEN", token))
        missing = [name for name, value in required if not value]
        if missing:
            raise SystemExit(
                f"Missing required environment variable(s): {', '.join(missing)}. "
                "Set KITCHENOWL_URL to your KitchenOwl instance "
                "(e.g. https://kitchenowl.example.com) and KITCHENOWL_TOKEN to a "
                "long-lived token (KitchenOwl app: Profile -> Sessions), or MCP_BASE_URL "
                "and MCP_SECRET_KEY for per-user login."
            )

        household_raw = os.environ.get("KITCHENOWL_HOUSEHOLD_ID", "").strip()
        return cls(
            kitchenowl_url=url,
            kitchenowl_token=token or None,
            household_id=int(household_raw) if household_raw else None,
            mcp_host=os.environ.get("MCP_HOST", "0.0.0.0"),
            mcp_port=int(os.environ.get("MCP_PORT", "8000")),
            mcp_path=os.environ.get("MCP_PATH", "/mcp"),
            mcp_server_token=os.environ.get("MCP_SERVER_TOKEN", "").strip() or None,
            mcp_base_url=base_url or None,
            mcp_secret_key=secret_key,
            mcp_data_dir=os.environ.get("MCP_DATA_DIR", "").strip() or None,
            mcp_allowed_redirect_uris=_csv("MCP_ALLOWED_REDIRECT_URIS") or DEFAULT_REDIRECT_URIS,
            kitchenowl_uds=os.environ.get("KITCHENOWL_UDS", "").strip() or None,
            mcp_uds=os.environ.get("MCP_UDS", "").strip() or None,
        )
