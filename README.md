# Bleu.js

**UW students:** [UW Student Projects: Start Here](https://github.com/HelloblueAI/.github/blob/main/profile/UW-STUDENT-PROJECTS.md). Claim one listed issue. UW Bothell has confirmed access to shared NVIDIA GPUs with at least 8 GB of VRAM for the student projects. Access and scheduling will be coordinated with faculty.

**Open-source SDK, CLI, and API contract, with an optional self-hosted app.** [bleujs.org](https://bleujs.org) — *Get your first API call in under two minutes.*

[![Python 3.11–3.13](https://img.shields.io/badge/python-3.11%E2%80%933.13-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-brightgreen.svg)](LICENSE)
[![Status: Beta](https://img.shields.io/badge/Status-Beta-yellow.svg)](CHANGELOG.md)
[![CI/CD](https://img.shields.io/github/actions/workflow/status/HelloblueAI/Bleu.js/main.yml?logo=github-actions&label=CI)](https://github.com/HelloblueAI/Bleu.js/actions)

![Bleu.js Demo](https://github.com/HelloblueAI/Bleu.js/assets/81389644/ddfc34a4-a992-441c-9cf4-c5feeeb43568)

<div align="left">
  <a href="https://htmlpreview.github.io/?https://github.com/HelloblueAI/Bleu.js/blob/main/simple_animated_demo.html" target="_blank">
    <img src="https://img.shields.io/badge/Try%20Live%20Demo-blue?style=for-the-badge&logo=github" alt="Live Demo" />
  </a>
  <a href="https://htmlpreview.github.io/?https://github.com/HelloblueAI/Bleu.js/blob/main/api_playground.html" target="_blank">
    <img src="https://img.shields.io/badge/API%20Playground-green?style=for-the-badge&logo=github" alt="API Playground" />
  </a>
</div>

`pip install bleu-js` installs the Python SDK and CLI. They call the public hosted API at `https://api.bleujs.org`. Machine learning, quantum computing, and deep learning are optional extras (`[ml]`, `[quantum]`, `[deep]`), not the default install. The `[server]` extra installs the dependencies for the optional self-hosted app. That app is in this repository (`python main.py`); it is not shipped inside the PyPI wheel.

Bleu OS was removed from this project. Older PyPI release pages that describe Bleu OS, including “the world’s first OS” and speed claims, are historical.

| | |
|---|---|
| **Who it's for** | ML engineers, researchers, and developers building cloud APIs or CLI tools |
| **Status** | Beta — [Changelog](CHANGELOG.md) · [Roadmap](docs/ROADMAP.md) |
| **Security** | No secrets in repo — [SECURITY.md](SECURITY.md) |
| **API** | Hosted API at `https://api.bleujs.org` — [contract](docs/api/openapi.yaml) |

---

## Get started in 60 seconds

**1. Install** (Python 3.11, 3.12, or 3.13):

```bash
pip install bleu-js
```

**2. Get an API key** at [bleujs.org](https://bleujs.org), then set it:

```bash
export BLEUJS_API_KEY="bleujs_sk_your_key_here"
# for CLI-only use, you can also run:
# bleu config set api-key bleujs_sk_your_key_here
```

**3. Run:**

```bash
bleu chat "Say hello in one word."
```

Or in Python:

```python
from bleujs.api_client import BleuAPIClient
print(BleuAPIClient().chat([{"role": "user", "content": "Say hello."}]).content)
```

`BleuAPIClient()` reads `BLEUJS_API_KEY`; the `bleu config` file is used by the
CLI and is written owner-only (`0600`). To avoid an environment variable in Python, pass
`BleuAPIClient(api_key="bleujs_sk_...")`.

**4. Verify** (optional): `bleu version` or `bleujs version` · `bleu health` or `bleujs health` (public `/health`; no API key required)

**Walkthrough:** [Get started](docs/GET_STARTED.md) · [Quickstart](docs/QUICKSTART.md) · [API Client Guide](docs/API_CLIENT_GUIDE.md)

---

## For developers (clone & contribute)

```bash
git clone https://github.com/HelloblueAI/Bleu.js.git && cd Bleu.js
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
# Python 3.11, 3.12, or 3.13
pip install -e .
cp .env.example .env   # set BLEUJS_API_KEY
bleu chat "Hello"
```

| Need | Install |
|------|---------|
| SDK + CLI (daily dev) | `pip install -e .` |
| Tests / CI parity | `pip install -e ".[ci]"` |
| Self-host FastAPI app | `pip install -e ".[server]"` from a clone (`[server]` on PyPI is dependencies only) |
| Full ML + quantum + server | `pip install -e ".[all]"` |

**Setup:** [Contributing → Development setup](docs/CONTRIBUTING.md#-development-setup) · [Install from source](docs/INSTALLATION.md#using-pip-from-source)

---

## Optional extras

| Extra | Install | Use case |
|-------|---------|----------|
| Default | `pip install bleu-js` | API client + CLI |
| ML | `pip install "bleu-js[ml]"` | XGBoost, scikit-learn |
| Quantum | `pip install "bleu-js[quantum]"` | Qiskit, PennyLane |
| Deep | `pip install "bleu-js[deep]"` | PyTorch, TensorFlow |
| IBM | `pip install "bleu-js[ibm]"` | IBM Quantum runtime (use with `[quantum]`) |
| Server | `pip install -e ".[server]"` from a clone | Dependencies for the self-hosted app. The app code is not in the PyPI package. |
| Full | `pip install "bleu-js[all]"` | ML, quantum, deep, IBM, server, and GPU dependencies |
| CI | `pip install -e ".[ci]"` | Contributor tests. There is no `[dev]` extra. |

**Self-host:** clone this repo, `pip install -e ".[server]"`, copy [`.env.example`](.env.example) → `.env`, run `alembic upgrade head`, then `python main.py` (binds `127.0.0.1` from `HOST`/`PORT`). `pip install "bleu-js[server]"` from PyPI installs those dependencies and does not include the app. See [INSTALLATION.md](docs/INSTALLATION.md) and [SECURITY.md](SECURITY.md).

---

## SDK & CLI (quick reference)

Hosted API: `https://api.bleujs.org` — get a key at [bleujs.org](https://bleujs.org).

```python
from bleujs.api_client import BleuAPIClient

client = BleuAPIClient()  # reads BLEUJS_API_KEY
print(client.chat([{"role": "user", "content": "What is quantum computing?"}]).content)
print(client.generate("Write a haiku about AI:").text)
print(client.embed(["text1", "text2"]).embeddings)
```

```bash
export BLEUJS_API_KEY=bleujs_sk_...
bleu chat "Explain quantum computing"
bleu generate "Once upon a time" --max-tokens 500
bleu embed "hello" "world"
bleu models list
bleu health
```

Both `bleu` and `bleujs` command names work. **Full CLI/SDK docs:** [API Client Guide](docs/API_CLIENT_GUIDE.md) · [Examples](examples/README.md)

---

## Documentation map

| I want to… | Start here |
|------------|------------|
| Install or upgrade | [INSTALLATION.md](docs/INSTALLATION.md) |
| Which package to install | [PACKAGE_MAP.md](docs/PACKAGE_MAP.md) |
| First API call | [GET_STARTED.md](docs/GET_STARTED.md) |
| SDK, CLI, API contract | [API_CLIENT_GUIDE.md](docs/API_CLIENT_GUIDE.md) |
| API reference | [API_REFERENCE.md](docs/API_REFERENCE.md) |
| Architecture & features | [PRODUCT_ARCHITECTURE.md](docs/PRODUCT_ARCHITECTURE.md) · [Platform overview](docs/PLATFORM_OVERVIEW.md) |
| Quantum / ML examples | [examples/](examples/) · [Quantum teleportation](docs/QUANTUM_TELEPORTATION.md) |
| Older published claims | [ACHIEVEMENTS.md](docs/ACHIEVEMENTS.md) · [PERFORMANCE.md](docs/PERFORMANCE.md) — not current benchmarks |
| Change the API | [CHANGING_THE_API.md](docs/CHANGING_THE_API.md) |
| Contribute | [CONTRIBUTING.md](docs/CONTRIBUTING.md) · [Contributor guide](docs/CONTRIBUTOR_GUIDE.md) |
| Security & deployment | [SECURITY.md](SECURITY.md) · [DEPLOYMENT_PRACTICES.md](docs/DEPLOYMENT_PRACTICES.md) |
| FAQ | [USER_CONCERNS_AND_FAQ.md](docs/USER_CONCERNS_AND_FAQ.md) |
| Evaluation / awards | [EVALUATION_AND_AWARDS.md](docs/EVALUATION_AND_AWARDS.md) |

---

## Architecture (at a glance)

```mermaid
flowchart LR
    A["pip install bleu-js"] --> B{Use case?}
    B -->|Cloud API & CLI| C[API key → bleu chat / SDK]
    B -->|Quantum| D["bleu-js[quantum]"]
    B -->|ML| E["bleu-js[ml]"]
    C --> F[api.bleujs.org]
```

The SDK and CLI call the hosted API at `https://api.bleujs.org`. Contract: [openapi.yaml](docs/api/openapi.yaml) · [API client notes](docs/WHO_SERVES_THE_API.md) · [Product philosophy](docs/PRODUCT_PHILOSOPHY.md).

---

## Contributing

We welcome contributions — [good first issues](https://github.com/HelloblueAI/Bleu.js/issues?q=is%3Aopen+label%3A%22good+first+issue%22), docs, and tests.

[Contributing guide](docs/CONTRIBUTING.md) · [Maintainers](MAINTAINERS.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Discussions](https://github.com/HelloblueAI/Bleu.js/discussions)

**Support:** support@helloblue.ai · **Security:** security@helloblue.ai (use [SECURITY.md](SECURITY.md), not public issues)

---

## License

Bleu.js is licensed under the [MIT License](LICENSE). Maintained by [Helloblue Inc.](https://helloblue.ai) — see [MAINTAINERS.md](MAINTAINERS.md).
