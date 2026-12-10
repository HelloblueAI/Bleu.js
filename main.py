#!/usr/bin/env python3
"""
Single entry point for the Bleu.js product app (bleujs.org).

  Run the product app (dashboard + API):   python main.py
  Or with uvicorn:                        python -m uvicorn src.main:app --reload

For the legacy ML/internal backend (src.python.backend), set:
  BLEUJS_LEGACY_BACKEND=1 python main.py

See docs/PRODUCT_ARCHITECTURE.md.
"""

import os
import sys


def resolve_bind_address() -> tuple[str, int]:
    """Host and port for ``python main.py``.

    ``.env.example`` sets ``HOST`` and ``PORT``. ``API_HOST`` and ``API_PORT``
    remain as fallbacks. The default is 127.0.0.1:8000.
    """
    try:
        from dotenv import load_dotenv

        # Documented self-host runs from the repo root, where .env lives.
        load_dotenv(dotenv_path=os.path.join(os.getcwd(), ".env"), override=False)
    except ImportError:
        pass
    host = os.getenv("HOST") or os.getenv("API_HOST") or "127.0.0.1"
    raw_port = os.getenv("PORT") or os.getenv("API_PORT") or "8000"
    return host, int(raw_port)


def _run_product_app() -> None:
    """Run the canonical Bleu.js product app (src.main:app)."""
    import uvicorn

    host, port = resolve_bind_address()
    reload = os.getenv("BLEUJS_RELOAD", "").lower() in ("1", "true", "yes")
    uvicorn.run(
        "src.main:app",
        host=host,
        port=port,
        reload=reload,
    )


def _run_legacy_backend() -> None:
    """Run the legacy ML/internal backend (src.python.backend.main:app)."""
    import uvicorn

    host, port = resolve_bind_address()
    try:
        uvicorn.run(
            "src.python.backend.main:app",
            host=host,
            port=port,
            reload=os.getenv("BLEUJS_RELOAD", "").lower() in ("1", "true", "yes"),
        )
    except ImportError as e:
        print(
            f"BLEUJS_LEGACY_BACKEND=1 but backend not available: {e}",
            file=sys.stderr,
        )
        sys.exit(1)


# Export for: uvicorn main:app (platforms that expect main:app)
try:
    from src.main import app  # noqa: E402
except ImportError:
    app = None  # Minimal installs may not have src.main

if __name__ == "__main__":
    if os.getenv("BLEUJS_LEGACY_BACKEND", "").strip() == "1":
        _run_legacy_backend()
    else:
        _run_product_app()
