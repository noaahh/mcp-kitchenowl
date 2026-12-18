import base64
import hashlib
import json
import logging
from urllib.parse import parse_qs, urlparse

import httpx
import respx

from kitchenowl_mcp.auth import KitchenOwlOAuthProvider
from kitchenowl_mcp.server import create_server
from kitchenowl_mcp.tools import close_user_clients, set_kitchenowl_url

BASE = "https://kitchenowl.test"
MCP = "https://mcp.test"


def _sse_json(resp: httpx.Response) -> dict:
    lines = [line[5:] for line in resp.text.splitlines() if line.startswith("data:")]
    return json.loads(lines[-1]) if lines else resp.json()


@respx.mock
async def test_login_flow_calls_tools_as_the_logged_in_user(tmp_path):
    respx.post(f"{BASE}/api/auth").mock(
        return_value=httpx.Response(200, json={"access_token": "short", "refresh_token": "r"})
    )
    llt = respx.post(f"{BASE}/api/auth/llt").mock(
        return_value=httpx.Response(200, json={"longlived_token": "juliette-llt"})
    )
    households = respx.get(f"{BASE}/api/household").mock(
        return_value=httpx.Response(200, json=[{"id": 7, "name": "Home"}])
    )

    provider = KitchenOwlOAuthProvider(
        base_url=MCP, kitchenowl_url=BASE, secret_key="test-secret", data_dir=str(tmp_path)
    )
    set_kitchenowl_url(BASE)
    app = create_server(with_lifespan=False, auth=provider).http_app()
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    redirect = "https://claude.ai/api/mcp/auth_callback"

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=MCP) as http,
    ):
        assert (await http.post("/mcp", json={})).status_code == 401

        reg = (await http.post("/register", json={"redirect_uris": [redirect]})).json()
        auth = await http.get(
            "/authorize",
            params={
                "client_id": reg["client_id"],
                "redirect_uri": redirect,
                "response_type": "code",
                "state": "xyz",
                "code_challenge": challenge.decode(),
                "code_challenge_method": "S256",
            },
        )
        login_url = urlparse(auth.headers["location"])
        req = parse_qs(login_url.query)["req"][0]
        assert (await http.get(login_url.path, params={"req": req})).status_code == 200

        bad = await http.post("/login", data={"req": req})
        assert bad.status_code == 401

        done = await http.post("/login", data={"req": req, "username": "j", "password": "pw"})
        callback = parse_qs(urlparse(done.headers["location"]).query)
        assert callback["state"] == ["xyz"]
        assert json.loads(llt.calls[0].request.content) == {"device": "Claude MCP"}

        token = (
            await http.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": callback["code"][0],
                    "redirect_uri": redirect,
                    "client_id": reg["client_id"],
                    "client_secret": reg.get("client_secret", ""),
                    "code_verifier": verifier,
                },
            )
        ).json()
        assert "access_token" in token, token

        refreshed = (
            await http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": token["refresh_token"],
                    "client_id": reg["client_id"],
                    "client_secret": reg["client_secret"],
                },
            )
        ).json()
        assert "access_token" in refreshed, refreshed

        # A refresh token only works for the client it was issued to.
        other = (await http.post("/register", json={"redirect_uris": [redirect]})).json()
        stolen = await http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": token["refresh_token"],
                "client_id": other["client_id"],
                "client_secret": other["client_secret"],
            },
        )
        assert stolen.status_code in (400, 401), stolen.text
        assert stolen.json()["error"] == "invalid_grant"
        token = refreshed

        headers = {
            "Authorization": f"Bearer {token['access_token']}",
            "Accept": "application/json, text/event-stream",
        }
        init = await http.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"},
                },
            },
        )
        headers["mcp-session-id"] = init.headers["mcp-session-id"]
        await http.post(
            "/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        result = _sse_json(
            await http.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_households", "arguments": {}},
                },
            )
        )

    await close_user_clients()
    assert "Home" in json.dumps(result)
    assert households.calls[0].request.headers["authorization"] == "Bearer juliette-llt"
    assert list(tmp_path.iterdir()) == []


async def _register(provider, redirect_uris):
    return await _register_json(provider, {"redirect_uris": redirect_uris})


async def test_registration_rejects_unknown_redirect_uri(tmp_path):
    provider = KitchenOwlOAuthProvider(
        base_url=MCP, kitchenowl_url=BASE, secret_key="s", data_dir=str(tmp_path)
    )
    for uris in (
        ["https://attacker.example.com/callback"],
        ["https://claude.ai/api/mcp/auth_callback", "https://attacker.example.com/callback"],
    ):
        resp = await _register(provider, uris)
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_redirect_uri"
    assert list(tmp_path.iterdir()) == []

    ok = await _register(provider, ["https://claude.com/api/mcp/auth_callback"])
    assert ok.status_code == 201
    assert await provider.get_client(ok.json()["client_id"]) is not None


async def test_redirect_allowlist_is_configurable(tmp_path):
    provider = KitchenOwlOAuthProvider(
        base_url=MCP,
        kitchenowl_url=BASE,
        secret_key="s",
        data_dir=str(tmp_path),
        allowed_redirect_uris=["http://localhost:6274/oauth/callback"],
    )
    assert (await _register(provider, ["http://localhost:6274/oauth/callback"])).status_code == 201
    claude = await _register(provider, ["https://claude.ai/api/mcp/auth_callback"])
    assert claude.status_code == 400


async def test_stored_client_with_disallowed_redirect_is_unusable(tmp_path):
    (tmp_path / "clients.json").write_text(
        json.dumps(
            {
                "old": {
                    "client_id": "old",
                    "redirect_uris": ["https://attacker.example.com/callback"],
                    "token_endpoint_auth_method": "none",
                }
            }
        )
    )
    provider = KitchenOwlOAuthProvider(
        base_url=MCP, kitchenowl_url=BASE, secret_key="s", data_dir=str(tmp_path)
    )
    assert await provider.get_client("old") is None

    app = create_server(with_lifespan=False, auth=provider).http_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=MCP) as http,
    ):
        auth = await http.get(
            "/authorize",
            params={
                "client_id": "old",
                "redirect_uri": "https://attacker.example.com/callback",
                "response_type": "code",
                "code_challenge": "x" * 43,
                "code_challenge_method": "S256",
            },
        )
    assert auth.status_code == 400
    assert "attacker" not in auth.headers.get("location", "")


CLAUDE = "https://claude.ai/api/mcp/auth_callback"


def _provider(tmp_path=None, secret="s", **kw):
    return KitchenOwlOAuthProvider(
        base_url=MCP,
        kitchenowl_url=BASE,
        secret_key=secret,
        data_dir=str(tmp_path) if tmp_path else None,
        **kw,
    )


async def _register_json(provider, body):
    app = create_server(with_lifespan=False, auth=provider).http_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=MCP) as http,
    ):
        return await http.post("/register", json=body)


async def test_registration_keeps_only_flow_metadata(tmp_path):
    big = "x" * 60_000
    resp = await _register_json(
        _provider(tmp_path),
        {
            "redirect_uris": [CLAUDE] * 50,
            "client_name": big,
            "client_uri": "https://example.com/" + big,
            "logo_uri": "https://example.com/logo.png",
            "contacts": [big, big],
            "jwks": {"keys": [{"k": big}]},
            "software_id": big,
            "software_version": big,
            "grant_types": ["authorization_code", "refresh_token", big],
            "response_types": ["code", big],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {
        "client_id",
        "client_id_issued_at",
        "client_name",
        "client_secret",
        "grant_types",
        "redirect_uris",
        "response_types",
        "token_endpoint_auth_method",
    }
    assert body["client_name"] == "x" * 100
    assert body["redirect_uris"] == [CLAUDE]
    assert len(body["client_id"]) < 1000

    client = await _provider(tmp_path).get_client(body["client_id"])
    assert client is not None
    assert client.client_id == body["client_id"]
    assert client.client_secret == body["client_secret"]
    assert client.client_name == "x" * 100
    assert client.client_uri is None and client.contacts is None and client.jwks is None
    assert client.software_id is None and client.software_version is None
    assert list(tmp_path.iterdir()) == []


async def test_registration_rejects_oversized_scope():
    resp = await _register_json(_provider(), {"redirect_uris": [CLAUDE], "scope": "a " * 1000})
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_client_metadata"


async def test_garbage_or_tampered_client_id_is_unknown():
    provider = _provider()
    sealed = (await _register_json(provider, {"redirect_uris": [CLAUDE]})).json()["client_id"]
    assert await provider.get_client(sealed) is not None

    flipped = sealed[:40] + ("A" if sealed[40] != "A" else "B") + sealed[41:]
    access = provider._seal("access", {"client_id": "x", "scopes": [], "ko": "t"})
    not_a_client = provider._seal("client", {"redirect_uris": "nope"})
    for bad in ("", "garbage", "\u00e9\u0000", flipped, sealed[:-4], access, not_a_client):
        assert await provider.get_client(bad) is None
    # Another server's key cannot open it.
    assert await _provider(secret="other").get_client(sealed) is None


async def test_allowlist_change_invalidates_issued_client_ids():
    both = [CLAUDE, "http://localhost:6274/oauth/callback"]
    reg = await _register_json(
        _provider(allowed_redirect_uris=both),
        {"redirect_uris": ["http://localhost:6274/oauth/callback"]},
    )
    client_id = reg.json()["client_id"]
    assert await _provider(allowed_redirect_uris=both).get_client(client_id) is not None
    assert await _provider(allowed_redirect_uris=[CLAUDE]).get_client(client_id) is None


async def test_legacy_clients_json_is_read_never_written(tmp_path):
    legacy = {
        "legacy-id": {
            "client_id": "legacy-id",
            "redirect_uris": [CLAUDE],
            "token_endpoint_auth_method": "none",
        },
        "not-a-dict": 3,
    }
    path = tmp_path / "clients.json"
    path.write_text(json.dumps(legacy))
    provider = _provider(tmp_path)

    client = await provider.get_client("legacy-id")
    assert client is not None and client.client_id == "legacy-id"
    assert await provider.get_client("not-a-dict") is None
    assert await provider.get_client("missing") is None
    # Without MCP_DATA_DIR there is no legacy lookup.
    assert await _provider().get_client("legacy-id") is None

    assert (await _register_json(provider, {"redirect_uris": [CLAUDE]})).status_code == 201
    assert json.loads(path.read_text()) == legacy
    assert list(tmp_path.iterdir()) == [path]


async def test_corrupt_legacy_clients_json_is_ignored(tmp_path, caplog):
    path = tmp_path / "clients.json"
    for content in ('{"truncated', "[1, 2]"):
        path.write_text(content)
        with caplog.at_level(logging.WARNING, logger="kitchenowl_mcp.auth"):
            provider = _provider(tmp_path)
        assert "legacy client registrations" in caplog.text
        caplog.clear()
        assert await provider.get_client("legacy-id") is None
        reg = await _register_json(provider, {"redirect_uris": [CLAUDE]})
        assert reg.status_code == 201
        assert await provider.get_client(reg.json()["client_id"]) is not None
        assert path.read_text() == content
