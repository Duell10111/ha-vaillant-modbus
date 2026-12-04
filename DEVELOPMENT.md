# Development

## Environment

Create a virtual environment with the Python version required by the target
Home Assistant release (Python 3.14.2 or newer for Home Assistant 2026.9+),
then install the `dev` dependency group from `pyproject.toml`. Dependency groups
need pip 25.1 or newer; the project itself is not installed as a package:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --group dev
```

With uv, `uv venv --python 3.14 .venv` followed by
`uv pip install --group dev` is equivalent.

Tests use `pytest-homeassistant`, the test package published from Home
Assistant core. Each release pins the matching Home Assistant release, so the
resolver installs both together. The plugin loads automatically, and its `hass`
fixture enables custom integrations by default. Do not install the deprecated
`pytest-homeassistant-custom-component` alongside it, because both provide the
same fixtures.

Pull requests run the same checks in CI (`.github/workflows/ci.yml`), together
with `hassfest` and the HACS validation.

Run verification:

```bash
pytest
ruff check .
ruff format --check .
python -m compileall custom_components/vaillant_modbus
```

## Test in Home Assistant

Either copy `custom_components/vaillant_modbus` into the Home Assistant config
directory or create a development-only symlink:

```bash
ln -s "$PWD/custom_components/vaillant_modbus" \
  /path/to/home-assistant-config/custom_components/vaillant_modbus
```

Do not commit the symlink. Restart Home Assistant, add the integration through
the UI with the gateway's host and port, and check the log for imports, setup,
and coordinator errors.

For live hardware verification:

1. Validate that config flow reads exactly registers `3000`–`3005`.
2. Confirm every poll request count is at most 16.
3. Compare signed negative temperatures to the controller display.
4. Compare 32/64-bit counters to the source values before enabling recorder
   statistics.
5. Test one low-risk writable parameter inside its documented range.
6. Reload and unload the config entry and ensure no entities or callbacks remain
   active.

Never point automated write tests at a production heating system. Unit tests use
an in-memory mock unit.
