import pytest

from proxmox_bot.config import ConfigError, Settings, parse_servers, load_settings

GOOD = """
[[server]]
id = "alpha"
name = "Alpha"
host = "192.0.2.10"
node = "pve"
user = "bot@pve"
token_name = "tg"
token_value_env = "TOK"
vmid_start = 1001
rdp_port_start = 50001
"""


def test_token_server_reads_the_secret_from_env():
    [s] = parse_servers(GOOD, {"TOK": "secret"})
    assert s.token_value == "secret" and s.port == 8006 and s.password is None
    assert "secret" not in repr(s)


def test_missing_env_variable_is_a_clear_error():
    with pytest.raises(ConfigError, match="TOK"):
        parse_servers(GOOD, {})


def test_password_server():
    text = GOOD.replace('token_name = "tg"\ntoken_value_env = "TOK"', 'password_env = "PW"')
    [s] = parse_servers(text, {"PW": "pw"})
    assert s.password == "pw" and s.token_name is None


def test_needs_a_credential():
    text = GOOD.replace('token_name = "tg"\ntoken_value_env = "TOK"', "")
    with pytest.raises(ConfigError):
        parse_servers(text, {})


def test_bad_id_and_duplicates_are_rejected():
    with pytest.raises(ConfigError):
        parse_servers(GOOD.replace('id = "alpha"', 'id = "a b:c"'), {"TOK": "x"})
    with pytest.raises(ConfigError):
        parse_servers(GOOD + GOOD, {"TOK": "x"})


def test_rdp_mapping_needs_both_values():
    with pytest.raises(ConfigError):
        parse_servers(GOOD.replace("rdp_port_start = 50001", ""), {"TOK": "x"})


def test_endpoint_mapping(alpha):
    assert alpha.endpoint(1001) == "192.0.2.10:50001"
    assert alpha.endpoint(1003) == "192.0.2.10:50003"
    assert alpha.endpoint(1004) is None and alpha.endpoint(5) is None


def test_no_servers_is_an_error():
    with pytest.raises(ConfigError):
        parse_servers("", {})


def test_settings_defaults_and_admins_can_operate():
    s = load_settings({"BOT_TOKEN": "t", "ALLOWED_USER_IDS": "1, 2", "ADMIN_USER_IDS": "9"})
    assert s.allowed_user_ids == {1, 2, 9} and s.admin_user_ids == {9}
    assert s.auto_update_enabled is False and s.uptime_alert_days == 7


def test_settings_validation():
    with pytest.raises(ConfigError):
        load_settings({})
    for bad in ({"AUTO_UPDATE_WEEKDAY": "funday"}, {"AUTO_UPDATE_TIME": "3pm"},
                {"TIMEZONE": "Mars/Base"}, {"LABELS_SOURCE": "sheets"}, {"UPTIME_ALERT_DAYS": "x"}):
        with pytest.raises(ConfigError):
            load_settings({"BOT_TOKEN": "t", **bad})


def test_non_numeric_user_id_is_rejected():
    with pytest.raises(ConfigError):
        load_settings({"BOT_TOKEN": "t", "ALLOWED_USER_IDS": "12,abc"})
