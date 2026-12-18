"""FastMCP server exposing KitchenOwl tools over streamable HTTP."""

from __future__ import annotations

import os
import socket

from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.lifespan import lifespan

from kitchenowl_mcp.auth import KitchenOwlOAuthProvider
from kitchenowl_mcp.client import KitchenOwlClient
from kitchenowl_mcp.config import Settings
from kitchenowl_mcp.tools import close_user_clients, register_all, set_client, set_kitchenowl_url

INSTRUCTIONS = (
    "Tools for managing a KitchenOwl household: shopping lists, recipes, meal planning, "
    "and shared expenses. Removing a shopping list item means it was purchased — "
    "KitchenOwl has no separate check/uncheck state. Household-scoped tools accept an "
    "optional household_id; if the user has a single household it is picked automatically."
)

SD_LISTEN_FDS_START = 3


@lifespan
async def _kitchenowl_lifespan(server: FastMCP):
    settings = Settings.from_env()
    set_kitchenowl_url(settings.kitchenowl_url, settings.kitchenowl_uds)
    client = None
    if settings.kitchenowl_token:
        client = KitchenOwlClient(
            settings.kitchenowl_url,
            settings.kitchenowl_token,
            default_household_id=settings.household_id,
            uds=settings.kitchenowl_uds,
        )
    set_client(client)
    try:
        yield {}
    finally:
        set_client(None)
        await close_user_clients()
        if client:
            await client.aclose()


def create_server(*, with_lifespan: bool = True, auth: object | None = None) -> FastMCP:
    mcp = FastMCP(
        name="KitchenOwl",
        instructions=INSTRUCTIONS,
        lifespan=_kitchenowl_lifespan if with_lifespan else None,
        auth=auth,
    )
    register_all(mcp)
    return mcp


def systemd_socket() -> socket.socket | None:
    """The listening socket systemd passed as fd 3 when this process is socket-activated."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()):
        return None
    if int(os.environ.get("LISTEN_FDS", "0") or 0) < 1:
        return None
    # Like sd_listen_fds(unset_environment=1): children must not think the fd is theirs.
    for name in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(name, None)
    return socket.socket(fileno=SD_LISTEN_FDS_START)


def main() -> None:
    settings = Settings.from_env()
    auth = None
    if settings.mcp_base_url:
        auth = KitchenOwlOAuthProvider(
            base_url=settings.mcp_base_url,
            kitchenowl_url=settings.kitchenowl_url,
            secret_key=settings.mcp_secret_key,
            data_dir=settings.mcp_data_dir,
            allowed_redirect_uris=settings.mcp_allowed_redirect_uris,
            kitchenowl_uds=settings.kitchenowl_uds,
        )
    elif settings.mcp_server_token:
        auth = StaticTokenVerifier(
            tokens={settings.mcp_server_token: {"client_id": "kitchenowl-mcp", "scopes": []}}
        )
    mcp = create_server(auth=auth)
    sock = systemd_socket()
    if sock is not None:
        # Same app, lifespan and session manager as below; uvicorn serves the inherited
        # socket instead of binding MCP_HOST/MCP_PORT.
        mcp.run(
            transport="http", host=settings.mcp_host, path=settings.mcp_path, sockets=[sock]
        )
        return
    mcp.run(
        transport="http",
        host=settings.mcp_host,
        port=settings.mcp_port,
        path=settings.mcp_path,
    )


if __name__ == "__main__":
    main()
