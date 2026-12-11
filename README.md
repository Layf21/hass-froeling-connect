# Home Assistant - Fröling Connect integration

Manage and control your Fröling devices in Home Assistant through the unofficial Fröling Connect API.
This integration is in beta. It works for me, but it may be unstable, and fixes can take a while as I am rather busy right now.

### Features

* Automatically discovers your facilities and components
* Monitor and set parameters
* Groups entities into devices
* Compatible with all Fröling components (in theory)
* Uses a persistent token and only reauthenticates when necessary
* Configuration via UI

### Limitations

* The API is unofficial. Changes by Fröling may break this integration.
* I can't test every Fröling setup, so there may be errors I have not anticipated.
* Not all parameter types are supported yet (e.g. dates, times and ignition). Skipped parameters are logged at debug level; please open an issue for any you need.

> [!WARNING]
> I am not responsible for any damage that may arise from using this software. Use at your own risk.

<!-- ha-marketplace:exclude-start -->
## Installation

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Layf21&repository=hass-froeling-connect&category=integration)

1. Click the button above, or go to **Settings → Marketplace** and search for _Fröling Connect_.
2. Select **Install**, check the version, and select **Install** again.

On Home Assistant 2026.10 or older, the button opens HACS instead.
<!-- ha-marketplace:exclude-end -->

## Setup

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=froeling_connect)

Go to **Settings → Devices & services → Add integration**, search for _Fröling Connect_ and enter your Fröling Connect email, password and language.

<!-- ha-marketplace:exclude-start -->
## Development

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync                                          # set up .venv
uv run pytest                                    # run the tests
uv run ruff check --fix && uv run ruff format    # lint and format
```

`tests/fixtures/api_responses.json` contains recorded (redacted) API responses. After changing entities, update the snapshots with `uv run pytest --snapshot-update` and review the diff.
<!-- ha-marketplace:exclude-end -->
