#!/usr/bin/env python3
"""
Bleu CLI - Comprehensive command-line interface for Bleu.js

This CLI provides easy access to all Bleu.js features including:
- Chat completions
- Text generation
- Embeddings
- Model management
- Configuration
"""

import json
import logging
import os
import secrets
import stat
import sys
import warnings
from pathlib import Path
from typing import NoReturn, Optional, TextIO

try:
    import click
except ImportError:
    click = None

AuthenticationError = None
BleuAPIClient = None
BleuAPIError = None
NetworkError = None
RateLimitError = None
try:
    from .api_client import (
        AuthenticationError,
        BleuAPIClient,
        BleuAPIError,
        NetworkError,
        RateLimitError,
    )
    from .api_client.constants import (
        DEFAULT_BASE_URL,
        DEFAULT_MODEL_CHAT,
        DEFAULT_MODEL_EMBED,
        DEFAULT_MODEL_GENERATE,
    )
except ImportError:
    DEFAULT_BASE_URL = "https://api.bleujs.org"  # pragma: no cover
    DEFAULT_MODEL_CHAT = "bleu-chat-v1"
    DEFAULT_MODEL_EMBED = "bleu-embed-v1"
    DEFAULT_MODEL_GENERATE = "bleu-gen-v1"

from . import __version__

# Configuration file path
CONFIG_DIR = Path.home() / ".bleujs"
CONFIG_FILE = CONFIG_DIR / "config.json"
# Owner-only. Applied with chmod because os.open/mkdir still honor umask.
_CONFIG_DIR_MODE = 0o700
_CONFIG_FILE_MODE = 0o600
_INSECURE_CONFIG_WARNING = (
    "Warning: ~/.bleujs/config.json is readable by group or others. "
    "Save the config again to restrict it to the owner (mode 0600)."
)
# One warning per path per process. Commands such as get_client load twice.
_warned_insecure_config_paths: set[str] = set()

_STATUS_SYMBOLS = {
    "ok": ("✅", "[OK]"),
    "error": ("❌", "[x]"),
    "auth": ("🔐", "[auth]"),
    "rate_limit": ("⏱️", "[rate limit]"),
    "network": ("🌐", "[network]"),
    "models": ("📋", "[models]"),
    "model": ("📊", "[model]"),
}


def reconfigure_output_streams() -> None:
    """Make the standard streams resilient to Unicode output on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            # Some test/capture streams expose reconfigure but do not allow changing
            # the encoding after construction. The symbol helper still handles them.
            continue


def _output_stream(err: bool = False) -> TextIO:
    return sys.stderr if err else sys.stdout


def _stream_can_encode(stream: TextIO, text: str) -> bool:
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return False
    try:
        text.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def status_symbol(
    name: str, *, err: bool = False, stream: Optional[TextIO] = None
) -> str:
    """Return a CLI status symbol, falling back to ASCII for narrow encodings."""
    symbol, fallback = _STATUS_SYMBOLS[name]
    target_stream = stream if stream is not None else _output_stream(err=err)
    return symbol if _stream_can_encode(target_stream, symbol) else fallback


def status_text(
    name: str,
    message: str,
    *,
    err: bool = False,
    stream: Optional[TextIO] = None,
) -> str:
    return f"{status_symbol(name, err=err, stream=stream)} {message}"


def _posix_permissions() -> bool:
    """True when permission bits can actually restrict other users."""
    return os.name == "posix"


def _chmod(path: Path, mode: int) -> None:
    """Set POSIX mode bits. No-op on Windows, where chmod is not a mode mask."""
    if not _posix_permissions():
        return
    os.chmod(path, mode)


def _fchmod(fd: int, mode: int) -> None:
    """chmod an open descriptor so a path swap cannot widen the mode."""
    if not _posix_permissions():
        return
    fchmod = getattr(os, "fchmod", None)
    if not callable(fchmod):
        return
    fchmod(fd, mode)


def ensure_config_dir() -> None:
    """Ensure the config directory exists. New directories are mode 0700."""
    created = not CONFIG_DIR.exists()
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if created:
        _chmod(CONFIG_DIR, _CONFIG_DIR_MODE)


def _emit_config_permission_warning() -> None:
    """Surface a permission warning. Never raise and never include config values."""
    emitted = False
    if click is not None:
        try:
            click.echo(_INSECURE_CONFIG_WARNING, err=True)
            emitted = True
        except Exception:
            emitted = False
    if emitted:
        return
    try:
        warnings.warn(_INSECURE_CONFIG_WARNING, UserWarning, stacklevel=3)
    except Exception:
        return


def _warn_if_api_key_file_is_readable_by_others(config: dict) -> None:
    """Warn once when an API key is loaded from a group- or world-readable file."""
    if not _posix_permissions():
        return
    api_key = config.get("api_key") if isinstance(config, dict) else None
    if not isinstance(api_key, str) or not api_key:
        return
    try:
        path_key = str(CONFIG_FILE.resolve())
        mode = CONFIG_FILE.stat().st_mode
    except OSError:
        return
    if mode & (stat.S_IRGRP | stat.S_IROTH) == 0:
        return
    if path_key in _warned_insecure_config_paths:
        return
    _warned_insecure_config_paths.add(path_key)
    _emit_config_permission_warning()


def get_config(warn: bool = True) -> dict:
    """Load configuration from file.

    ``warn`` is false for the read that immediately precedes ``save_config``.
    That save tightens permissions, so a "save again" warning would be wrong.
    """
    ensure_config_dir()
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (json.JSONDecodeError, OSError):
            return {}
        if warn and isinstance(loaded, dict):
            _warn_if_api_key_file_is_readable_by_others(loaded)
        return loaded
    return {}


def _private_open_flags() -> int:
    """Create-only write flags. O_TRUNC matches a fresh file; O_EXCL avoids reuse."""
    flags = os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_EXCL
    if _posix_permissions():
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if isinstance(nofollow, int) and nofollow:
            flags |= nofollow
    return flags


def _open_private_temp(directory: Path) -> tuple[int, Path]:
    """Open a new temp file in ``directory`` with mode 0600 (umask applied)."""
    flags = _private_open_flags()
    error: Optional[OSError] = None
    for _ in range(8):
        candidate = directory / (
            f".config.json.{os.getpid()}.{secrets.token_hex(8)}.tmp"
        )
        try:
            fd = os.open(str(candidate), flags, _CONFIG_FILE_MODE)
        except FileExistsError as exc:
            error = exc
            fd = -1
        if fd >= 0:
            return fd, candidate
    if error is not None:
        raise error
    raise OSError("failed to create config temp file")


def _write_all(fd: int, payload: bytes) -> None:
    offset = 0
    while offset < len(payload):
        written = os.write(fd, payload[offset:])
        if written <= 0:
            raise OSError("failed to write config file")
        offset += written


def _unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        return


def _atomic_write_private(path: Path, payload: bytes) -> None:
    """Atomically replace ``path`` with owner-only contents.

    The temp file is created in the same directory via ``os.open``
    (``O_CREAT|O_WRONLY|O_TRUNC``, mode ``0o600``) and moved with ``os.replace``.
    POSIX chmods the descriptor and the final path so umask cannot widen it.
    Windows cannot represent these modes; the replace still happens.
    """
    fd, tmp_path = _open_private_temp(path.parent)
    try:
        try:
            _fchmod(fd, _CONFIG_FILE_MODE)
            _chmod(tmp_path, _CONFIG_FILE_MODE)
            _write_all(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except OSError:
        _unlink(tmp_path)
        raise
    _chmod(path, _CONFIG_FILE_MODE)


def save_config(config: dict) -> None:
    """Save configuration to an owner-only file and directory."""
    ensure_config_dir()
    _chmod(CONFIG_DIR, _CONFIG_DIR_MODE)
    payload = json.dumps(config, indent=2).encode("utf-8")
    _atomic_write_private(CONFIG_FILE, payload)


def get_api_key() -> Optional[str]:
    """Get API key from config or environment"""
    # Check environment variable first
    api_key = os.getenv("BLEUJS_API_KEY")
    if api_key:
        return api_key

    # Check config file
    config = get_config()
    return config.get("api_key")


def get_client() -> Optional[BleuAPIClient]:
    """Get API client instance"""
    if BleuAPIClient is None:
        click.echo(
            status_text(
                "error",
                "API client not available. Install with: pip install bleu-js",
                err=True,
            ),
            err=True,
        )
        sys.exit(1)

    api_key = get_api_key()
    if not api_key:
        click.echo(
            status_text(
                "error",
                "API key not found. Set it with: bleu config set api-key <key>",
                err=True,
            ),
            err=True,
        )
        click.echo(
            "   Or set BLEUJS_API_KEY environment variable.",
            err=True,
        )
        click.echo(
            f"   Get your key: {DEFAULT_BASE_URL}",
            err=True,
        )
        sys.exit(1)

    config = get_config()
    base_url = os.getenv("BLEUJS_BASE_URL") or config.get("base_url")

    try:
        return BleuAPIClient(api_key=api_key, base_url=base_url or None)
    except Exception as e:
        click.echo(
            status_text("error", f"Failed to initialize client: {e}", err=True),
            err=True,
        )
        sys.exit(1)


def format_error(
    error: Exception, *, err: bool = True, stream: Optional[TextIO] = None
) -> str:
    """Format error message for display"""
    if isinstance(error, AuthenticationError):
        hint = getattr(error, "user_hint", None) or "Check your API key."
        return (
            f"{status_symbol('auth', err=err, stream=stream)} "
            f"Authentication failed. {hint}"
        )
    elif isinstance(error, RateLimitError):
        hint = getattr(error, "user_hint", None) or "Please wait and try again."
        return (
            f"{status_symbol('rate_limit', err=err, stream=stream)} "
            f"Rate limit exceeded. {hint}"
        )
    elif isinstance(error, NetworkError):
        return (
            f"{status_symbol('network', err=err, stream=stream)} "
            "Network error. Check your connection."
        )
    elif isinstance(error, BleuAPIError):
        return status_text(
            "error", f"API Error: {error.message}", err=err, stream=stream
        )
    else:
        return status_text("error", f"Error: {str(error)}", err=err, stream=stream)


# Main CLI group
@click.group()
@click.option(
    "--debug",
    is_flag=True,
    help="Enable debug logging (e.g. API response shape when parsing fails).",
)
@click.version_option(version=__version__, prog_name="bleu")
@click.pass_context
def cli(ctx, debug: bool):
    """
    Bleu.js developer CLI for the Bleu.js API and SDK.

    Get your first response in under two minutes:
      pip install bleu-js
      Get API key at https://bleujs.org
      bleu config set api-key <your-key>
      bleu chat "Hello, world!"

    Commands: chat, generate, embed, models, config, health, version.
    Use 'bleu' or 'bleujs' (both work). Docs: https://bleujs.org
    """
    reconfigure_output_streams()
    ctx.ensure_object(dict)
    if debug:
        logging.getLogger("bleujs.api_client").setLevel(logging.DEBUG)
        if not logging.getLogger("bleujs.api_client").handlers:
            h = logging.StreamHandler(sys.stderr)
            h.setFormatter(logging.Formatter("%(name)s %(levelname)s: %(message)s"))
            logging.getLogger("bleujs.api_client").addHandler(h)


# Config commands: group can be invoked without subcommand (bleu config → show all)
@cli.group(invoke_without_command=True)
@click.pass_context
def config(ctx):
    """Manage Bleu.js configuration."""
    if ctx.invoked_subcommand is None:
        _show_all_config()


@config.command("set")
@click.argument("key")
@click.argument("value")
def config_set(key: str, value: str):
    """Set a configuration value"""
    if key not in ["api-key", "api_key", "base-url", "base_url"]:
        click.echo(
            status_text("error", f"Unknown config key: {key}", err=True), err=True
        )
        click.echo("   Valid keys: api-key, base-url")
        sys.exit(1)

    # This read is about to be rewritten with owner-only permissions.
    config = get_config(warn=False)

    # Normalize key names
    if key == "api-key":
        key = "api_key"
    elif key == "base-url":
        key = "base_url"

    config[key] = value
    save_config(config)

    # Mask API key in output
    display_value = value if key != "api_key" else f"{value[:8]}...{value[-4:]}"
    click.echo(status_text("ok", f"Set {key} = {display_value}"))


def _show_all_config():
    """Display all config (used by config get with no key and config show)."""
    config = get_config()
    if not config:
        click.echo("No configuration set.")
        click.echo("Set API key with: bleu config set api-key <key>")
    else:
        for k, v in config.items():
            if k == "api_key":
                v = f"{v[:8]}...{v[-4:]}"
            click.echo(f"{k} = {v}")


@config.command("get")
@click.argument("key", required=False)
def config_get(key: Optional[str]):
    """Get configuration value(s)"""
    config = get_config()

    if key:
        if key not in ["api-key", "api_key", "base-url", "base_url"]:
            click.echo(
                status_text("error", f"Unknown config key: {key}", err=True),
                err=True,
            )
            sys.exit(1)

        # Normalize key
        if key == "api-key":
            key = "api_key"
        elif key == "base-url":
            key = "base_url"

        value = config.get(key)
        if value:
            # Mask API key
            if key == "api_key":
                value = f"{value[:8]}...{value[-4:]}"
            click.echo(value)
        else:
            click.echo("(not set)")
    else:
        _show_all_config()


@config.command("show")
@click.argument("_rest", nargs=-1, required=False)
def config_show(_rest: tuple):
    """Show all configuration (same as: bleu config or bleu config get with no key)."""
    _show_all_config()


@config.command("reset")
@click.confirmation_option(prompt="Are you sure you want to reset configuration?")
def config_reset():
    """Reset all configuration"""
    if CONFIG_FILE.exists():
        CONFIG_FILE.unlink()
        click.echo(status_text("ok", "Configuration reset"))
    else:
        click.echo("No configuration to reset")


# Chat command
@cli.command()
@click.argument("message", required=False)
@click.option(
    "--model",
    "-m",
    default=DEFAULT_MODEL_CHAT,
    help=f"Model to use (default: {DEFAULT_MODEL_CHAT})",
)
@click.option(
    "--temperature",
    "-t",
    type=float,
    default=0.7,
    help="Sampling temperature 0-2 (default: 0.7)",
)
@click.option("--max-tokens", "-n", type=int, help="Maximum tokens to generate")
@click.option(
    "--session-seed-goal",
    type=str,
    default=None,
    help="Optional first-turn session hint (max 500 chars); seeds guided onboarding",
)
@click.option("--system", "-s", help="System message to set context")
@click.option("--json", "output_json", is_flag=True, help="Output as JSON")
@click.option(
    "--file", "-f", type=click.Path(exists=True), help="Read message from file"
)
def chat(
    message: Optional[str],
    model: str,
    temperature: float,
    max_tokens: Optional[int],
    session_seed_goal: Optional[str],
    system: Optional[str],
    output_json: bool,
    file: Optional[str],
):
    """
    Chat with Bleu.js AI models

    Examples:
      bleu chat "What is quantum computing?"
      bleu chat "Explain AI" --temperature 0.9
      bleu chat --file prompt.txt
    """
    # Get message
    if file:
        with open(file, "r") as f:
            message = f.read().strip()
    elif not message:
        # Read from stdin
        message = sys.stdin.read().strip()

    if not message:
        click.echo(status_text("error", "No message provided", err=True), err=True)
        click.echo("   Usage: bleu chat <message> or bleu chat --file <file>")
        sys.exit(1)

    if session_seed_goal is not None and len(session_seed_goal) > 500:
        click.echo(
            status_text(
                "error",
                "--session-seed-goal must be at most 500 characters",
                err=True,
            ),
            err=True,
        )
        sys.exit(1)

    # Build messages
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": message})

    # Make request
    try:
        client = get_client()
        response = client.chat(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            session_seed_goal=session_seed_goal,
        )

        if output_json:
            click.echo(
                json.dumps(
                    {
                        "id": response.id,
                        "model": response.model,
                        "content": response.content,
                        "usage": response.usage,
                    },
                    indent=2,
                )
            )
        else:
            click.echo(response.content)

    except Exception as e:
        click.echo(format_error(e), err=True)
        sys.exit(1)


# Generate command
@cli.command()
@click.argument("prompt", required=False)
@click.option(
    "--model",
    "-m",
    default=DEFAULT_MODEL_GENERATE,
    help=f"Model to use (default: {DEFAULT_MODEL_GENERATE})",
)
@click.option(
    "--temperature",
    "-t",
    type=float,
    default=0.7,
    help="Sampling temperature 0-2 (default: 0.7)",
)
@click.option(
    "--max-tokens",
    "-n",
    type=int,
    default=256,
    help="Maximum tokens to generate (default: 256)",
)
@click.option("--json", "output_json", is_flag=True, help="Output as JSON")
@click.option(
    "--file", "-f", type=click.Path(exists=True), help="Read prompt from file"
)
def generate(
    prompt: Optional[str],
    model: str,
    temperature: float,
    max_tokens: int,
    output_json: bool,
    file: Optional[str],
):
    """
    Generate text from a prompt

    Examples:
      bleu generate "Once upon a time"
      bleu generate "Write a story" --max-tokens 500
      bleu generate --file prompt.txt
    """
    # Get prompt
    if file:
        with open(file, "r") as f:
            prompt = f.read().strip()
    elif not prompt:
        # Read from stdin
        prompt = sys.stdin.read().strip()

    if not prompt:
        click.echo(status_text("error", "No prompt provided", err=True), err=True)
        click.echo("   Usage: bleu generate <prompt> or bleu generate --file <file>")
        sys.exit(1)

    # Make request
    try:
        client = get_client()
        response = client.generate(
            prompt=prompt,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        if output_json:
            click.echo(
                json.dumps(
                    {
                        "id": response.id,
                        "model": response.model,
                        "text": response.text,
                        "usage": response.usage,
                    },
                    indent=2,
                )
            )
        else:
            click.echo(response.text)

    except Exception as e:
        click.echo(format_error(e), err=True)
        sys.exit(1)


# Embed command
@cli.command()
@click.argument("texts", nargs=-1, required=False)
@click.option(
    "--model",
    "-m",
    default=DEFAULT_MODEL_EMBED,
    help=f"Model to use (default: {DEFAULT_MODEL_EMBED})",
)
@click.option(
    "--file",
    "-f",
    type=click.Path(exists=True),
    multiple=True,
    help="Read text from file(s)",
)
@click.option("--json", "output_json", is_flag=True, help="Output as JSON")
def embed(texts: tuple, model: str, file: tuple, output_json: bool):
    """
    Create embeddings for text(s)

    Examples:
      bleu embed "Hello world" "Goodbye world"
      bleu embed --file text1.txt --file text2.txt
      bleu embed "Single text" --json
    """
    # Collect texts
    text_list = list(texts) if texts else []

    # Read from files
    for fpath in file:
        with open(fpath, "r") as f:
            text_list.append(f.read().strip())

    # Read from stdin if no inputs
    if not text_list:
        text_list = [sys.stdin.read().strip()]

    if not text_list or not any(text_list):
        click.echo(status_text("error", "No texts provided", err=True), err=True)
        click.echo(
            "   Usage: bleu embed <text1> <text2> ... or bleu embed --file <file>"
        )
        sys.exit(1)

    # Make request
    try:
        client = get_client()
        response = client.embed(texts=text_list, model=model)

        if output_json:
            click.echo(
                json.dumps(
                    {
                        "model": response.model,
                        "embeddings": response.embeddings,
                        "data": response.data,
                        "usage": response.usage,
                    },
                    indent=2,
                )
            )
        else:
            click.echo(
                status_text("ok", f"Generated {len(response.embeddings)} embeddings")
            )
            for i, emb in enumerate(response.embeddings):
                dim = len(emb)
                click.echo(f"  [{i}] Dimension: {dim}")

    except Exception as e:
        click.echo(format_error(e), err=True)
        sys.exit(1)


# Models command
@cli.group()
def models():
    """Manage and list available models"""
    pass


@models.command("list")
@click.option("--json", "output_json", is_flag=True, help="Output as JSON")
def models_list(output_json: bool):
    """List all available models"""
    try:
        client = get_client()
        model_list = client.list_models()

        if output_json:
            click.echo(
                json.dumps(
                    [
                        {
                            "id": m.id,
                            "name": getattr(m, "name", m.id),
                            "description": getattr(m, "description", ""),
                            "capabilities": getattr(m, "capabilities", []),
                        }
                        for m in model_list
                    ],
                    indent=2,
                )
            )
        else:
            click.echo(status_text("models", "Available Models:\n"))
            for model in model_list:
                name = getattr(model, "name", model.id)
                desc = getattr(model, "description", "No description")
                click.echo(f"  • {model.id}")
                click.echo(f"    Name: {name}")
                click.echo(f"    Description: {desc}")
                if hasattr(model, "capabilities") and model.capabilities:
                    click.echo(f"    Capabilities: {', '.join(model.capabilities)}")
                click.echo()

    except Exception as e:
        click.echo(format_error(e), err=True)
        sys.exit(1)


def _exit_missing_optional(extra: str) -> NoReturn:
    """Exit with a short install hint. Does not print a traceback."""
    click.echo(
        status_text(
            "error",
            f'Optional dependency is not installed. Install with: pip install "bleu-js[{extra}]"',
            err=True,
        ),
        err=True,
    )
    sys.exit(1)


def _optional_extra_for_import_error(exc: BaseException) -> str:
    missing = f"{getattr(exc, 'name', '')} {exc}"
    if "qiskit_ibm" in missing or "qiskit-ibm" in missing:
        return "ibm"
    return "quantum"


# Quantum commands (require bleu-js[quantum])
@cli.group()
def quantum():
    """Quantum computing: teleportation, simulators, IBM hardware"""
    pass


@quantum.command("teleport")
@click.option(
    "--theta",
    "-t",
    type=float,
    default=1.234,
    help="Source state angle Ry(theta)|0> (default: 1.234)",
)
@click.option(
    "--shots",
    "-n",
    type=int,
    default=2048,
    help="Number of shots (default: 2048)",
)
@click.option(
    "--ibm",
    "use_ibm",
    is_flag=True,
    default=False,
    help="Run on IBM Quantum hardware (default: local simulator)",
)
@click.option("--draw", is_flag=True, help="Print circuit diagram")
@click.option("--json", "output_json", is_flag=True, help="Output as JSON")
def quantum_teleport(
    theta: float,
    shots: int,
    use_ibm: bool,
    draw: bool,
    output_json: bool,
):
    """
    Run quantum teleportation (simulator or IBM Quantum).

    Teleports the state Ry(theta)|0> from q0 to q2 using entanglement and
    classical feed-forward. Runs on local simulator by default; use --ibm to
    run on real hardware (set QISKIT_IBM_TOKEN and optional QISKIT_IBM_INSTANCE).

    Examples:
      bleu quantum teleport
      bleu quantum teleport --theta 0.9 --shots 1024
      bleu quantum teleport --ibm --shots 1024
      bleu quantum teleport --draw
    """
    try:
        from .teleportation import (
            build_teleportation_circuit,
            run_teleportation_simulator,
        )
    except ImportError as exc:
        _exit_missing_optional(_optional_extra_for_import_error(exc))

    if use_ibm:
        try:
            from .ibm_runtime import ibm_token_from_env, run_teleportation_on_ibm
        except ImportError as exc:
            _exit_missing_optional(_optional_extra_for_import_error(exc))

        if not ibm_token_from_env():
            click.echo(
                status_text(
                    "error",
                    (
                        "QISKIT_IBM_TOKEN or IBM_QUANTUM_API_TOKEN is not set. "
                        "Get a token at https://quantum.ibm.com"
                    ),
                    err=True,
                ),
                err=True,
            )
            sys.exit(1)
        try:
            out = run_teleportation_on_ibm(theta=theta, shots=shots)
        except ImportError as exc:
            _exit_missing_optional(_optional_extra_for_import_error(exc))
        except Exception as e:
            click.echo(status_text("error", f"IBM run failed: {e}", err=True), err=True)
            sys.exit(1)
        if output_json:
            click.echo(
                json.dumps(
                    {
                        "backend": out["backend"],
                        "job_id": out["job_id"],
                        "counts": out.get("counts"),
                        "outcome": out.get("outcome"),
                    },
                    indent=2,
                )
            )
        else:
            click.echo(status_text("ok", f"Backend: {out['backend']}"))
            click.echo(f"   Job ID: {out['job_id']}")
            if out.get("counts"):
                click.echo(f"   Counts: {out['counts']}")
        return

    # Simulator. qiskit and qiskit-aer are imported inside these calls.
    try:
        qc = build_teleportation_circuit(theta=theta)
        if draw:
            click.echo(qc.draw())
        out = run_teleportation_simulator(theta=theta, shots=shots)
    except ImportError as exc:
        _exit_missing_optional(_optional_extra_for_import_error(exc))
    if output_json:
        click.echo(
            json.dumps(
                {"theta": theta, "shots": shots, "counts": out["counts"]}, indent=2
            )
        )
    else:
        click.echo(status_text("ok", f"Teleportation (theta={theta}, shots={shots})"))
        click.echo(f"   Counts: {out['counts']}")


@models.command("info")
@click.argument("model_id")
def models_info(model_id: str):
    """Get detailed information about a model"""
    try:
        client = get_client()
        model_list = client.list_models()

        model = next((m for m in model_list if m.id == model_id), None)
        if not model:
            click.echo(
                status_text("error", f"Model not found: {model_id}", err=True),
                err=True,
            )
            click.echo("   Use 'bleu models list' to see available models")
            sys.exit(1)

        click.echo(status_text("model", f"Model: {model.id}\n"))
        click.echo(
            json.dumps(
                {
                    "id": model.id,
                    "name": getattr(model, "name", model.id),
                    "description": getattr(model, "description", ""),
                    "capabilities": getattr(model, "capabilities", []),
                    "created": getattr(model, "created", None),
                    "owned_by": getattr(model, "owned_by", "bleujs"),
                },
                indent=2,
            )
        )

    except Exception as e:
        click.echo(format_error(e), err=True)
        sys.exit(1)


# Version command (already handled by @cli.version_option, but adding explicit command)
@cli.command()
def version():
    """Show version information"""
    click.echo(f"Bleu CLI v{__version__}")
    click.echo(f"Visit {DEFAULT_BASE_URL} for more information")


def public_base_url() -> str:
    """Base URL for the hosted API, from the environment or CLI config."""
    config = get_config()
    return os.getenv("BLEUJS_BASE_URL") or config.get("base_url") or DEFAULT_BASE_URL


def fetch_public_health(base_url: str) -> dict:
    """GET the public /health route. This route does not check an API key."""
    import httpx

    url = base_url.rstrip("/") + "/health"
    try:
        response = httpx.get(url, timeout=httpx.Timeout(30.0, connect=5.0))
    except httpx.HTTPError as exc:
        raise NetworkError(f"Network error: {exc}") from exc
    if response.status_code >= 400:
        raise BleuAPIError(
            f"Health check returned HTTP {response.status_code}",
            status_code=response.status_code,
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise BleuAPIError("Health check did not return JSON") from exc
    if not isinstance(payload, dict):
        return {"status": payload}
    return payload


def _echo_public_health(base_url: str, result: dict) -> None:
    click.echo(status_text("ok", "Public API health check passed"))
    click.echo(f"   Base URL: {base_url}")
    status = result.get("status")
    if status is None:
        status = result.get("ok")
    if status is not None:
        click.echo(f"   Status: {status}")


# Health check command
@cli.command()
def health():
    """Check the public API health endpoint.

    GET /health does not require an API key and does not validate one.
    When a key is configured, this command also calls an authenticated
    route and reports whether that key was accepted or rejected.
    """
    if BleuAPIError is None or NetworkError is None:
        click.echo(
            status_text(
                "error",
                "API client not available. Install with: pip install bleu-js",
                err=True,
            ),
            err=True,
        )
        sys.exit(1)

    base_url = public_base_url()
    try:
        result = fetch_public_health(base_url)
    except Exception as exc:
        click.echo(
            status_text("error", "Public API health check failed", err=True),
            err=True,
        )
        click.echo(f"   {format_error(exc, err=True)}", err=True)
        sys.exit(1)

    _echo_public_health(base_url, result)

    api_key = get_api_key()
    if not api_key:
        click.echo("   API key: not set (public /health does not validate a key)")
        return

    client = None
    try:
        client = BleuAPIClient(api_key=api_key, base_url=base_url)
        client.list_models()
    except AuthenticationError as exc:
        click.echo(
            status_text(
                "error",
                "API key was rejected. Public /health does not check keys.",
                err=True,
            ),
            err=True,
        )
        click.echo(f"   {format_error(exc, err=True)}", err=True)
        sys.exit(1)
    except Exception as exc:
        click.echo(
            status_text(
                "error",
                "API key could not be validated. Public /health does not check keys.",
                err=True,
            ),
            err=True,
        )
        click.echo(f"   {format_error(exc, err=True)}", err=True)
        sys.exit(1)
    finally:
        if client is not None:
            client.close()

    click.echo("   API key: accepted")


# Main entry point
def main():
    """Main entry point for CLI"""
    reconfigure_output_streams()
    if click is None:
        print(
            status_text(
                "error",
                "Click is required. Install with: pip install click",
                err=True,
            ),
            file=sys.stderr,
        )
        sys.exit(1)
    # Pass args and prog_name explicitly so `bleu config show` and tests work
    # (avoids sys.argv / _detect_program_name() issues under pytest or -m)
    args = sys.argv[1:] if len(sys.argv) > 1 else None
    if args:
        cli.main(args=args, prog_name="bleu")
    else:
        cli.main(prog_name="bleu")  # no args: show help


if __name__ == "__main__":
    main()
