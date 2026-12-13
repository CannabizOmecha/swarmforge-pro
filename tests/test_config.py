import pytest

from swarmforge.config import ConfigError, load_settings, unknown_settings


def test_defaults_are_safe():
    s = load_settings({})
    assert s.environment == "production"
    assert s.api_key is None and not s.writes_enabled
    assert s.allowed_origins == ()


def test_short_api_key_is_rejected():
    with pytest.raises(ConfigError, match="SWARMFORGE_API_KEY"):
        load_settings({"SWARMFORGE_API_KEY": "short"})


def test_empty_api_key_means_disabled():
    assert load_settings({"SWARMFORGE_API_KEY": ""}).api_key is None


def test_api_key_is_not_in_repr():
    s = load_settings({"SWARMFORGE_API_KEY": "x" * 40})
    assert "x" * 40 not in repr(s)


@pytest.mark.parametrize("value", ["0", "-5", "abc", "999999"])
def test_bad_rate_limit_fails_closed(value):
    with pytest.raises(ConfigError, match="RATE_LIMIT_PER_MINUTE"):
        load_settings({"SWARMFORGE_RATE_LIMIT_PER_MINUTE": value})


@pytest.mark.parametrize("origin", ["*", "http://evil.example", "http://localhost.evil", "https://example.com/path", "https://user:pass@example.com"])
def test_unsafe_origins_rejected(origin):
    with pytest.raises(ConfigError, match="ALLOWED_ORIGINS"):
        load_settings({"SWARMFORGE_ALLOWED_ORIGINS": origin})


def test_origins_parsed_from_comma_list():
    s = load_settings({"SWARMFORGE_ALLOWED_ORIGINS": "https://a.example, https://b.example"})
    assert s.allowed_origins == ("https://a.example", "https://b.example")


def test_bad_bool_rejected():
    with pytest.raises(ConfigError):
        load_settings({"SWARMFORGE_ENABLE_DOCS": "maybe"})


def test_unknown_settings_are_reported_not_fatal():
    env = {"SWARMFORGE_RATE_LIMT_PER_MINUTE": "5"}
    assert unknown_settings(env) == ["SWARMFORGE_RATE_LIMT_PER_MINUTE"]
    load_settings(env)  # does not raise



def test_trusted_proxy_hops_default_to_zero():
    assert load_settings({}).trusted_proxy_hops == 0


@pytest.mark.parametrize("value", ["-1", "6", "999"])
def test_invalid_trusted_proxy_hops_are_rejected(value):
    with pytest.raises(ConfigError, match="TRUSTED_PROXY_HOPS"):
        load_settings({"SWARMFORGE_TRUSTED_PROXY_HOPS": value})
