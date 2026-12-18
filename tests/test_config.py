import pytest

from kitchenowl_mcp.config import DEFAULT_REDIRECT_URIS, Settings


@pytest.fixture
def env(monkeypatch):
    for name in (
        "KITCHENOWL_TOKEN",
        "KITCHENOWL_TOKEN_FILE",
        "MCP_BASE_URL",
        "MCP_SECRET_KEY",
        "MCP_SECRET_KEY_FILE",
        "MCP_ALLOWED_REDIRECT_URIS",
        "KITCHENOWL_UDS",
        "CREDENTIALS_DIRECTORY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KITCHENOWL_URL", "https://kitchenowl.example.com")
    return monkeypatch


def test_defaults_are_unchanged(env):
    env.setenv("KITCHENOWL_TOKEN", " env-token \n")
    s = Settings.from_env()
    assert s.kitchenowl_token == "env-token"
    assert s.kitchenowl_uds is None
    assert s.mcp_allowed_redirect_uris == DEFAULT_REDIRECT_URIS


def test_token_file_absolute_path_wins_over_env(env, tmp_path):
    (tmp_path / "tok").write_text("file-token\n")
    env.setenv("KITCHENOWL_TOKEN", "env-token")
    env.setenv("KITCHENOWL_TOKEN_FILE", str(tmp_path / "tok"))
    assert Settings.from_env().kitchenowl_token == "file-token"


def test_secret_key_file_relative_to_credentials_directory(env, tmp_path):
    (tmp_path / "mcp-secret-key").write_text("  sekrit\n")
    env.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    env.setenv("MCP_BASE_URL", "https://kitchenowl-mcp.example.com")
    env.setenv("MCP_SECRET_KEY_FILE", "mcp-secret-key")
    assert Settings.from_env().mcp_secret_key == "sekrit"


def test_missing_secret_file_exits(env, tmp_path):
    env.setenv("KITCHENOWL_TOKEN_FILE", str(tmp_path / "nope"))
    with pytest.raises(SystemExit, match="KITCHENOWL_TOKEN_FILE"):
        Settings.from_env()


def test_allowed_redirect_uris_and_uds(env):
    env.setenv("KITCHENOWL_TOKEN", "t")
    env.setenv("MCP_ALLOWED_REDIRECT_URIS", " https://a.example.com/cb , https://b.example.com/cb,")
    env.setenv("KITCHENOWL_UDS", "/run/kitchenowl-mcp/egress.sock")
    s = Settings.from_env()
    assert s.mcp_allowed_redirect_uris == ("https://a.example.com/cb", "https://b.example.com/cb")
    assert s.kitchenowl_uds == "/run/kitchenowl-mcp/egress.sock"
