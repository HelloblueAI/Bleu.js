"""
Tests for Bleu.js CLI (bleu / bleujs).

Uses Click's CliRunner to invoke commands and assert exit codes and output.
When run under pytest, sys.argv contains pytest's options; we isolate the CLI
by patching sys.argv during invoke so the runner doesn't see them.
"""

import io
import json
import os
import stat
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PACKAGE_SRC = Path(__file__).resolve().parents[1] / "src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

try:
    import click
    from click.testing import CliRunner

    CLICK_AVAILABLE = True
except ImportError:
    CLICK_AVAILABLE = False

if CLICK_AVAILABLE:
    import bleujs.cli as cli_module

    cli = cli_module.cli


def _invoke_isolated(runner, cli_obj, args):
    """Invoke CLI with args only; isolate from pytest's sys.argv and force prog_name."""
    args = list(args)
    old_argv = sys.argv
    try:
        sys.argv = ["bleu"] + args
        return runner.invoke(cli_obj, args, prog_name="bleu")
    finally:
        sys.argv = old_argv


def _call_config_show(env_override=None):
    """Retained for backwards-compatibility; prefer in-process invoke in tests."""
    raise RuntimeError("Use _invoke_isolated with CliRunner in tests")


def _cp1252_stream():
    """Return a writable text stream that cannot encode emoji."""
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252")


@pytest.fixture
def runner():
    """Click CliRunner for invoking CLI."""
    if not CLICK_AVAILABLE:
        pytest.skip("click not installed")
    return CliRunner()


@pytest.fixture
def no_api_key(monkeypatch):
    """Ensure BLEUJS_API_KEY is unset for tests that expect no key."""
    monkeypatch.delenv("BLEUJS_API_KEY", raising=False)
    # Also clear config so get_api_key() returns None
    with patch("bleujs.cli.get_config", return_value={}):
        yield


def _cli_text(result) -> str:
    """Join CLI stdout and stderr without repeating a stream already included."""
    chunks = [result.output or ""]
    combined = chunks[0]
    for name in ("stdout", "stderr"):
        value = getattr(result, name, None) or ""
        if value and value not in combined:
            chunks.append(value)
            combined = f"{combined}\n{value}"
    return "\n".join(chunks)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """Point CLI config paths at a temporary home directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    config_dir = home / ".bleujs"
    config_file = config_dir / "config.json"
    monkeypatch.setattr(cli_module, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cli_module, "CONFIG_FILE", config_file)
    monkeypatch.delenv("BLEUJS_API_KEY", raising=False)
    return home, config_dir, config_file


class TestCLIVersion:
    """Test bleu version / bleujs version."""

    def test_version_exit_0(self, runner):
        """bleu version exits 0 and prints version."""
        result = runner.invoke(cli, ["version"])
        assert result.exit_code == 0
        assert "Bleu CLI v" in result.output or "bleu" in result.output.lower()

    def test_version_with_bleujs_name(self, runner):
        """bleujs version works (same as bleu)."""
        result = runner.invoke(cli, ["version"])
        assert result.exit_code == 0


class TestCLIConfig:
    """Test bleu config get/set/show."""

    def test_config_show_exit_0(self, runner):
        """bleu config show runs without error (no 'unexpected extra argument')."""
        with patch("bleujs.cli.get_config", return_value={}):
            result = _invoke_isolated(runner, cli, ["config", "show"])
            out = result.output
            assert result.exit_code == 0, out
        assert (
            "unexpected extra argument" not in out.lower()
        ), f"CLI still has config show bug: {out!r}"
        # Subprocess reads real config; accept empty message or key=value output
        assert (
            "configuration" in out.lower()
            or "config" in out.lower()
            or "No " in out
            or "api_key" in out
            or "base_url" in out
        )

    def test_config_show_with_data(self, runner):
        """bleu config show with mock config shows keys (masked api_key)."""
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            config_dir = os.path.join(tmp, ".bleujs")
            os.makedirs(config_dir, exist_ok=True)
            config_file = os.path.join(config_dir, "config.json")
            with open(os.path.join(config_dir, "config.json"), "w") as f:
                json.dump(
                    {
                        "api_key": "bleujs_sk_1234567890abcdef",
                        "base_url": "https://api.bleujs.org",
                    },
                    f,
                )
            with (
                patch("bleujs.cli.CONFIG_DIR", Path(config_dir)),
                patch("bleujs.cli.CONFIG_FILE", Path(config_file)),
            ):
                result = _invoke_isolated(runner, cli, ["config", "show"])
                out = result.output
                assert result.exit_code == 0, out
        assert (
            "unexpected extra argument" not in out.lower()
        ), f"CLI still has config show bug: {out!r}"
        assert "bleujs_sk_1234567890abcdef" not in out
        assert "bleujs_sk_12" in out or "..." in out

    def test_config_get_empty(self, runner):
        """bleu config get with no key shows all (same as show)."""
        with patch("bleujs.cli.get_config", return_value={}):
            result = runner.invoke(cli, ["config", "get"])
        assert result.exit_code == 0

    def test_config_help(self, runner):
        """bleu config lists subcommands including show."""
        result = runner.invoke(cli, ["config", "--help"])
        assert result.exit_code == 0
        assert "show" in result.output
        assert "get" in result.output
        assert "set" in result.output


_OWNER_ONLY_KEY = "bleujs_sk_supersecretvalue1234"


@pytest.mark.skipif(not CLICK_AVAILABLE, reason="click not installed")
@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX file modes are not available on Windows",
)
class TestCLIConfigPermissions:
    """Config writes are owner-only and never echo the API key."""

    def test_new_config_is_owner_only_despite_umask(self, runner, isolated_config):
        """A new file is 0600 and the directory is 0700 even with umask 0777."""
        _home, config_dir, config_file = isolated_config
        previous = os.umask(0o777)
        try:
            result = _invoke_isolated(
                runner, cli, ["config", "set", "api-key", _OWNER_ONLY_KEY]
            )
        finally:
            os.umask(previous)

        text = _cli_text(result)
        assert result.exit_code == 0, text
        assert _OWNER_ONLY_KEY not in text
        assert stat.S_IMODE(config_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
        loaded = json.loads(config_file.read_text(encoding="utf-8"))
        assert loaded["api_key"] == _OWNER_ONLY_KEY

    def test_existing_world_readable_config_tightened_on_set(
        self, runner, isolated_config
    ):
        """config set chmods a 0644 file to 0600 and its directory to 0700."""
        _home, config_dir, config_file = isolated_config
        config_dir.mkdir()
        os.chmod(config_dir, 0o755)
        old_key = "bleujs_sk_oldsecretvalue9999"
        config_file.write_text(
            json.dumps(
                {"api_key": old_key, "base_url": "https://example.test"},
                indent=2,
            ),
            encoding="utf-8",
        )
        os.chmod(config_file, 0o644)
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o644
        assert stat.S_IMODE(config_dir.stat().st_mode) == 0o755

        result = _invoke_isolated(
            runner, cli, ["config", "set", "api-key", _OWNER_ONLY_KEY]
        )
        text = _cli_text(result)
        assert result.exit_code == 0, text
        assert _OWNER_ONLY_KEY not in text
        assert old_key not in text
        assert "readable by group or others" not in text
        assert "Save the config again" not in text
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(config_dir.stat().st_mode) == 0o700
        loaded = json.loads(config_file.read_text(encoding="utf-8"))
        assert loaded["api_key"] == _OWNER_ONLY_KEY
        assert loaded["base_url"] == "https://example.test"

    def test_config_set_round_trip_hides_key(self, runner, isolated_config):
        """config get and key loading return the saved key, and the CLI masks it."""
        _home, _config_dir, config_file = isolated_config
        set_result = _invoke_isolated(
            runner, cli, ["config", "set", "api-key", _OWNER_ONLY_KEY]
        )
        set_text = _cli_text(set_result)
        assert set_result.exit_code == 0, set_text
        assert _OWNER_ONLY_KEY not in set_text

        get_result = _invoke_isolated(runner, cli, ["config", "get", "api-key"])
        get_text = _cli_text(get_result)
        assert get_result.exit_code == 0, get_text
        assert _OWNER_ONLY_KEY not in get_text
        assert get_result.output.strip() == (
            f"{_OWNER_ONLY_KEY[:8]}...{_OWNER_ONLY_KEY[-4:]}"
        )
        assert cli_module.get_api_key() == _OWNER_ONLY_KEY
        assert cli_module.get_config()["api_key"] == _OWNER_ONLY_KEY
        assert (
            json.loads(config_file.read_text(encoding="utf-8"))["api_key"]
            == _OWNER_ONLY_KEY
        )

    def test_reading_loose_config_warns_without_printing_key(
        self, runner, isolated_config
    ):
        """A group/world-readable key warns, still loads, and is not chmod'd on read."""
        _home, config_dir, config_file = isolated_config
        config_dir.mkdir()
        os.chmod(config_dir, 0o755)
        config_file.write_text(
            json.dumps({"api_key": _OWNER_ONLY_KEY}),
            encoding="utf-8",
        )
        os.chmod(config_file, 0o644)

        result = _invoke_isolated(runner, cli, ["config", "get", "api-key"])
        text = _cli_text(result)
        assert result.exit_code == 0, text
        assert _OWNER_ONLY_KEY not in text
        assert text.count("readable by group or others") == 1
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o644
        assert cli_module.get_api_key() == _OWNER_ONLY_KEY

    def test_repeated_load_warns_once(self, isolated_config, capsys):
        """get_client loads config twice; the loose-file warning is printed once."""
        _home, config_dir, config_file = isolated_config
        config_dir.mkdir()
        os.chmod(config_dir, 0o755)
        config_file.write_text(
            json.dumps(
                {"api_key": _OWNER_ONLY_KEY, "base_url": "https://example.test"}
            ),
            encoding="utf-8",
        )
        os.chmod(config_file, 0o644)

        assert cli_module.get_api_key() == _OWNER_ONLY_KEY
        assert cli_module.get_config()["base_url"] == "https://example.test"
        captured = capsys.readouterr()
        combined = f"{captured.out}\n{captured.err}"
        assert _OWNER_ONLY_KEY not in combined
        assert combined.count("readable by group or others") == 1


@pytest.mark.skipif(not CLICK_AVAILABLE, reason="click not installed")
class TestCLIEncoding:
    """Test Windows-style narrow console encodings."""

    def test_reconfigure_output_streams_sets_utf8_replace(self, monkeypatch):
        """Startup stream setup switches compatible streams to UTF-8."""
        stdout = _cp1252_stream()
        stderr = _cp1252_stream()

        monkeypatch.setattr(sys, "stdout", stdout)
        monkeypatch.setattr(sys, "stderr", stderr)

        cli_module.reconfigure_output_streams()

        assert stdout.encoding.lower().replace("_", "-") == "utf-8"
        assert stdout.errors == "replace"
        assert stderr.encoding.lower().replace("_", "-") == "utf-8"
        assert stderr.errors == "replace"

    def test_status_symbol_falls_back_for_cp1252_stream(self):
        """Emoji-like status symbols fall back before cp1252 can crash."""
        stream = _cp1252_stream()

        assert cli_module.status_symbol("ok", stream=stream) == "[OK]"
        assert cli_module.status_symbol("error", stream=stream) == "[x]"
        assert cli_module.status_text("ok", "done", stream=stream) == "[OK] done"

    def test_click_runner_prints_ascii_fallback_for_cp1252_stream(
        self, runner, monkeypatch
    ):
        """CliRunner uses fallback text when the target stream is cp1252."""
        stdout = _cp1252_stream()
        stderr = _cp1252_stream()

        def cp1252_output_stream(err=False):
            return stderr if err else stdout

        monkeypatch.setattr(cli_module, "_output_stream", cp1252_output_stream)

        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            config_dir = os.path.join(tmp, ".bleujs")
            os.makedirs(config_dir, exist_ok=True)
            config_file = os.path.join(config_dir, "config.json")
            with open(config_file, "w") as f:
                json.dump({}, f)
            with (
                patch("bleujs.cli.CONFIG_DIR", Path(config_dir)),
                patch("bleujs.cli.CONFIG_FILE", Path(config_file)),
            ):
                result = _invoke_isolated(
                    runner,
                    cli,
                    ["config", "set", "base-url", "https://api.example.test"],
                )

        assert result.exception is None
        assert result.exit_code == 0, result.output
        assert "[OK] Set base_url = https://api.example.test" in result.output
        assert "✅" not in result.output


def _healthy_response():
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"status": "healthy"}
    return response


class TestCLIHealth:
    """Public /health does not need a key, and a key is checked separately."""

    def test_health_without_key_uses_public_route(
        self, runner, no_api_key, monkeypatch
    ):
        """No key: public health succeeds and the output does not accept a key."""
        monkeypatch.delenv("BLEUJS_BASE_URL", raising=False)
        with (
            patch("httpx.get", return_value=_healthy_response()) as mock_get,
            patch("bleujs.cli.BleuAPIClient") as mock_client,
        ):
            result = runner.invoke(cli, ["health"])
        assert result.exit_code == 0, result.output
        assert "Public API health check passed" in result.output
        assert "API key: not set" in result.output
        assert "API key: accepted" not in result.output
        assert "API connection healthy" not in result.output
        mock_client.assert_not_called()
        called_url = mock_get.call_args.args[0]
        assert called_url == "https://api.bleujs.org/health"

    def test_health_rejects_invalid_key(self, runner, no_api_key, monkeypatch):
        """A fake key must not be reported as accepted."""
        monkeypatch.setenv("BLEUJS_API_KEY", "not-a-real-key")
        monkeypatch.delenv("BLEUJS_BASE_URL", raising=False)
        from bleujs.api_client import AuthenticationError

        instance = MagicMock()
        instance.list_models.side_effect = AuthenticationError("Invalid API key")
        with (
            patch("httpx.get", return_value=_healthy_response()),
            patch("bleujs.cli.BleuAPIClient", return_value=instance),
        ):
            result = runner.invoke(cli, ["health"])
        assert result.exit_code != 0
        assert "API key was rejected" in result.output
        assert "API key: accepted" not in result.output
        assert "API connection healthy" not in result.output
        instance.list_models.assert_called_once()

    def test_health_accepts_validated_key(self, runner, no_api_key, monkeypatch):
        """A key is reported as accepted only after an authenticated call succeeds."""
        monkeypatch.setenv("BLEUJS_API_KEY", "bleujs_sk_test")
        instance = MagicMock()
        instance.list_models.return_value = []
        with (
            patch("httpx.get", return_value=_healthy_response()),
            patch("bleujs.cli.BleuAPIClient", return_value=instance),
        ):
            result = runner.invoke(cli, ["health"])
        assert result.exit_code == 0, result.output
        assert "Public API health check passed" in result.output
        assert "API key: accepted" in result.output
        instance.close.assert_called_once()

    def test_health_public_failure_does_not_accept_key(
        self, runner, no_api_key, monkeypatch
    ):
        """A failed public check exits nonzero and does not validate a key."""
        monkeypatch.setenv("BLEUJS_API_KEY", "bleujs_sk_test")
        failed = MagicMock()
        failed.status_code = 503
        failed.json.return_value = {"status": "down"}
        with (
            patch("httpx.get", return_value=failed),
            patch("bleujs.cli.BleuAPIClient") as mock_client,
        ):
            result = runner.invoke(cli, ["health"])
        assert result.exit_code != 0
        assert "Public API health check failed" in result.output
        assert "API key: accepted" not in result.output
        mock_client.assert_not_called()

    def test_chat_without_key_exit_nonzero(self, runner, no_api_key):
        """Without API key, bleu chat exits non-zero and mentions API key."""
        result = runner.invoke(cli, ["chat", "Hello"])
        assert result.exit_code != 0
        assert "API key" in result.output or "key" in result.output.lower()


class TestCLIOptionalDependencies:
    """Optional extras must fail with an install hint, not a traceback."""

    def test_quantum_teleport_blocks_real_qiskit_import(self, runner, monkeypatch):
        """The circuit call itself, not only the module import, is guarded."""
        import builtins
        import sys

        real_import = builtins.__import__

        def guarded(name, globals=None, locals=None, fromlist=(), level=0):
            root = name.split(".", 1)[0]
            if root in {"qiskit", "qiskit_aer"}:
                raise ModuleNotFoundError(f"No module named {name!r}")
            return real_import(name, globals, locals, fromlist, level)

        monkeypatch.setattr(builtins, "__import__", guarded)
        for mod in list(sys.modules):
            if mod.split(".", 1)[0] in {"qiskit", "qiskit_aer"}:
                monkeypatch.delitem(sys.modules, mod, raising=False)

        result = runner.invoke(cli, ["quantum", "teleport", "--shots", "1"])
        assert result.exit_code != 0
        assert 'pip install "bleu-js[quantum]"' in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, ModuleNotFoundError)

    def test_quantum_teleport_without_qiskit(self, runner, monkeypatch):
        """Missing qiskit is reported as the quantum extra."""

        def _missing(*_args, **_kwargs):
            raise ModuleNotFoundError("No module named 'qiskit'")

        monkeypatch.setattr(
            "bleujs.teleportation.build_teleportation_circuit", _missing
        )
        monkeypatch.setattr(
            "bleujs.teleportation.run_teleportation_simulator", _missing
        )
        result = runner.invoke(cli, ["quantum", "teleport", "--shots", "8"])
        assert result.exit_code != 0
        assert 'pip install "bleu-js[quantum]"' in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, ModuleNotFoundError)

    def test_quantum_teleport_ibm_without_runtime(self, runner, monkeypatch):
        """Missing qiskit-ibm-runtime is reported as the ibm extra."""
        monkeypatch.setenv("QISKIT_IBM_TOKEN", "dummy-token")

        def _missing(*_args, **_kwargs):
            raise ModuleNotFoundError("No module named 'qiskit_ibm_runtime'")

        monkeypatch.setattr("bleujs.ibm_runtime.run_teleportation_on_ibm", _missing)
        result = runner.invoke(cli, ["quantum", "teleport", "--ibm", "--shots", "8"])
        assert result.exit_code != 0
        assert 'pip install "bleu-js[ibm]"' in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, ModuleNotFoundError)


class TestCLIHelp:
    """Test top-level help."""

    def test_help_exit_0(self, runner):
        """bleu --help exits 0."""
        result = runner.invoke(cli, ["--help"])
        assert result.exit_code == 0
        assert "chat" in result.output or "config" in result.output
