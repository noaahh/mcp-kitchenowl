"""Socket activation (ingress on fd 3) and KITCHENOWL_UDS (egress over a unix socket)."""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

from kitchenowl_mcp.auth import KitchenOwlOAuthProvider
from kitchenowl_mcp.client import KitchenOwlClient

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}


@pytest.fixture
def sock_dir():
    # AF_UNIX paths are capped near 104 bytes; pytest's tmp_path can be longer on macOS.
    path = Path(tempfile.mkdtemp(prefix="ko-", dir="/tmp" if os.path.isdir("/tmp") else None))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
async def fake_kitchenowl(sock_dir):
    """Plain-HTTP KitchenOwl stand-in on a unix socket; records each request head."""
    path = str(sock_dir / "egress.sock")
    heads: list[str] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        heads.append(head)
        body = json.dumps([{"id": 7, "name": "Home"}]).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_unix_server(handle, path)
    async with server:
        yield path, heads


async def test_client_and_login_use_uds(fake_kitchenowl):
    path, heads = fake_kitchenowl
    client = KitchenOwlClient("http://kitchenowl.example.com", "t", uds=path)
    try:
        assert await client.request("GET", "/household") == [{"id": 7, "name": "Home"}]
    finally:
        await client.aclose()

    provider = KitchenOwlOAuthProvider(
        base_url="https://kitchenowl-mcp.example.com",
        kitchenowl_url="http://kitchenowl.example.com",
        secret_key="s",
        data_dir=".",
        kitchenowl_uds=path,
    )
    assert await provider._kitchenowl_token("", "", "llt") == "llt"

    assert heads[0].startswith("GET /api/household HTTP/1.1")
    assert heads[1].startswith("GET /api/user HTTP/1.1")
    assert all("host: kitchenowl.example.com" in h.lower() for h in heads)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CHILD = """
import os
fd = os.environ.pop("TEST_LISTEN_FD", None)
if fd is not None:
    os.dup2(int(fd), 3)
    os.environ["LISTEN_PID"] = str(os.getpid())
from kitchenowl_mcp.server import main
main()
"""


@pytest.mark.parametrize("ingress", ["fd3", "uds", "tcp"])
async def test_server_behind_proxy(ingress, sock_dir, fake_kitchenowl):
    """End to end: token from a credential file, egress over KITCHENOWL_UDS, and a reverse
    proxy's public Host header, served from an inherited socket (fd3), a unix socket the server
    creates (MCP_UDS) or MCP_HOST/MCP_PORT."""
    egress, heads = fake_kitchenowl
    (sock_dir / "kitchenowl-token").write_text("ko-token\n")
    env = {
        **os.environ,
        "KITCHENOWL_URL": "http://kitchenowl.example.com",
        "KITCHENOWL_TOKEN_FILE": "kitchenowl-token",
        "CREDENTIALS_DIRECTORY": str(sock_dir),
        "KITCHENOWL_UDS": egress,
        "MCP_SERVER_TOKEN": "mcp-token",
        "FASTMCP_SHOW_SERVER_BANNER": "false",
    }
    env.pop("KITCHENOWL_TOKEN", None)
    pass_fds: tuple[int, ...] = ()
    listener = None
    if ingress == "fd3":
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(sock_dir / "ingress.sock"))
        listener.listen()
        env |= {"TEST_LISTEN_FD": str(listener.fileno()), "LISTEN_FDS": "1"}
        pass_fds = (listener.fileno(),)
        transport = httpx.AsyncHTTPTransport(uds=str(sock_dir / "ingress.sock"))
        base = "http://kitchenowl-mcp.example.com"
    elif ingress == "uds":
        env["MCP_UDS"] = str(sock_dir / "listen.sock")
        transport = httpx.AsyncHTTPTransport(uds=str(sock_dir / "listen.sock"))
        base = "http://kitchenowl-mcp.example.com"
    else:
        port = _free_port()
        env |= {"MCP_HOST": "127.0.0.1", "MCP_PORT": str(port)}
        transport = httpx.AsyncHTTPTransport(retries=50)
        base = f"http://127.0.0.1:{port}"

    proc = subprocess.Popen([sys.executable, "-c", CHILD], env=env, pass_fds=pass_fds)
    if listener:
        listener.close()
    headers = {
        "Host": "kitchenowl-mcp.example.com",
        "Authorization": "Bearer mcp-token",
        "Accept": "application/json, text/event-stream",
    }
    try:
        async with httpx.AsyncClient(transport=transport, base_url=base, timeout=20) as http:
            for _ in range(100):
                try:
                    init = await http.post("/mcp", headers=headers, json=INIT)
                    break
                except (httpx.ConnectError, FileNotFoundError):
                    await asyncio.sleep(0.1)
            assert init.status_code == 200, init.text
            headers["mcp-session-id"] = init.headers["mcp-session-id"]
            await http.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            call = await http.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_households", "arguments": {}},
                },
            )
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    assert "Home" in call.text
    assert "authorization: bearer ko-token" in heads[-1].lower()
