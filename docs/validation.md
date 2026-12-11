# Development and verification

## Local checks

Use Python 3.14.2 or newer in a fresh Linux virtual environment.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --group dev
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python -m pytest -q --timeout=30
```

The `dev` group uses the official `pytest-homeassistant` package pinned to Core 2026.12.0. To run the same suite through `pytest-homeassistant-custom-component` 0.13.375 and its pinned Core 2026.10.4, install the `compat` group in a separate environment. The HACS minimum stays at 2026.12.0.

Run the live network smoke test from the project root with the Core 2026.12.0 environment. It requires Linux, `unshare`, `nsenter`, iproute2, iputils ping, and permission to create network namespaces and Ethernet interfaces. The command below uses two temporary namespaces containing only synthetic addresses and a disposable Home Assistant configuration directory.

```sh
sudo bash tests/smoke_linux.sh .venv/bin/python
```

For local Hassfest validation, use the Core 2026.12.0 source tree with its `script/hassfest` and `packages/hassfest` directories. Install `tqdm` alongside the development requirements and set `CORE_SOURCE` and `PROJECT` to the two checkout paths.

```sh
PYTHONPATH="$CORE_SOURCE:$CORE_SOURCE/packages/hassfest" \
  .venv/bin/python -m script.hassfest --core-path "$CORE_SOURCE" \
  --integration-path "$PROJECT/custom_components/lan_phone_presence"
```

| Check | Result for 0.1.3 |
| --- | --- |
| Pytest with Core 2026.12.0 | 59 passed, with dependency deprecation warnings from HA and backoff. |
| Pytest with `pytest-homeassistant-custom-component` | 59 passed on Core 2026.10.4. |
| Ruff lint and format | Passed. |
| Core 2026.12.0 Hassfest | One integration checked, zero invalid. |
| HACS GitHub Action | The workflow runs all checks. See GitHub Actions for hosted results. |
| Core 2026.12.0 smoke test | Added the phone offline and confirmed arrival after it came online. Restart restored the confirmed state and shared settings, then an active recheck confirmed departure. Reconfigure, reload, and removal passed. |
| BusyBox compatibility | Unit tests cover the fallback to text output and route and neighbor parsing. The full network smoke test also passed with the Alpine Linux 3.24.3 probes in 0.1.1. |
| Linux network smoke test | Fresh ICMP, a one-second unanswered echo, UDP payload `70696e67`, ARP replies during UDP and direct-ARP windows, and rejection of an unexpected MAC passed. The synthetic peer only received the UDP datagram. |
| Physical phones | Lock-screen and deep-sleep behavior remain to be measured. |

The suite covers shared settings, adaptive polling, independent phone scans, IPv4 routes, ARP filtering, and restoration. It checks that pending decisions add no Recorder rows and that a fresh reply, a valid unanswered check, and an error each produce the expected result during departure recheck.

## Files in this repository

| Area | Files |
| --- | --- |
| Integration | `__init__.py`, `config_flow.py`, `const.py`, `coordinator.py`, `decision.py`, `diagnostics.py`, `models.py`, `network.py`, `polling.py`, `scanner.py`, and `sensor.py` under `custom_components/lan_phone_presence` |
| Integration metadata and UI text | `manifest.json`, `strings.json`, `translations/en.json`, `translations/zh-Hans.json`, and `brand/icon.png` under the integration directory |
| Tests | `test_decision.py`, `test_network.py`, `test_integration.py`, `smoke_linux.py`, and `smoke_linux.sh` under `tests` |
| GitHub validation | `hassfest.yaml`, `hacs.yaml`, and `tests.yaml` under `.github/workflows` |
| Root metadata | `.gitignore`, `hacs.json`, `LICENSE`, and `pyproject.toml` |
| Documentation | `README.md`, `README.zh-CN.md`, and `docs/validation.md` |

## Physical device verification

On a test network with a physical phone, compare ICMP-only, UDP with ARP observation, and direct ARP during candidate states. Record known physical presence, lock state, SSID/AP aliases, echo results, UDP transmission time, matching ARP sender and receive time, the kernel neighbor state before and after the probe, and the HA decision time. Repeat with the screen active, locked or asleep, during AP roaming, after a restart, and after departure. For a public report, replace the addresses and network names with synthetic values.

## GitHub publication

The repository needs a description, topics, and enabled Issues. Publish the GitHub Release with the same version as the manifest after HACS validation and Hassfest pass. Test installation as a custom repository in Marketplace. To add it to the shared Marketplace and HACS catalog, open a pull request to `hacs/default` with the release and both successful action runs. [Marketplace catalog guide](https://contributors.home-assistant.io/marketplace/guides/catalog/)
