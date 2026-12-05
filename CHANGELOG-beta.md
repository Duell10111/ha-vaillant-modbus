# Changelog

## [1.0.0-beta.1](https://github.com/Duell10111/ha-vaillant-modbus/compare/v0.2.0...v1.0.0-beta.1) (2026-12-05)


### ⚠ BREAKING CHANGES

* Home Assistant 2026.9 or newer is required, and new entries support Modbus TCP only. Entries on a YAML modbus hub keep working until they are reconfigured.

### Features

* use Home Assistant's shared Modbus TCP connection ([70adf5d](https://github.com/Duell10111/ha-vaillant-modbus/commit/70adf5dd1299cd0e61830217ec8622700023be82))
* warn when two entries read the same gateway ([80e5edb](https://github.com/Duell10111/ha-vaillant-modbus/commit/80e5edb6a0621686e546a90dcdb7fae2ef332f42))


### Bug Fixes

* hold back implausible energy counter readings ([dfcf2a8](https://github.com/Duell10111/ha-vaillant-modbus/commit/dfcf2a85fd56a3c18eb549f61a1611d53654d912))
* point manifest links to Duell10111 repository ([96942ae](https://github.com/Duell10111/ha-vaillant-modbus/commit/96942ae973889c7f29f9cf5ad156dbb9ed740c53))
* replace deprecated device registry APIs and require HA 2026.8 ([fa039e3](https://github.com/Duell10111/ha-vaillant-modbus/commit/fa039e3f8c60ab37e0561fcfc2811615d18f7a0a))
* **vpn:** check the gateway through the tunnel and add optional NTP server ([fe9c316](https://github.com/Duell10111/ha-vaillant-modbus/commit/fe9c3167b0fc51447ff2f357b2010bbc6b47cc94))


### Documentation

* document gateway clock loss, local NTP and Gluetun log noise ([a2d0dec](https://github.com/Duell10111/ha-vaillant-modbus/commit/a2d0dec31f3877125df59d06459b9c42d11d618d))

## [0.2.0-beta.4](https://github.com/Duell10111/ha-vaillant-modbus/compare/v0.2.0-beta.3...v0.2.0-beta.4) (2026-09-21)


### Bug Fixes

* update scale of water pressure to match actual numbers ([ce30a7d](https://github.com/Duell10111/ha-vaillant-modbus/commit/ce30a7da2695bf31cb96ef306d128f2faaf49c8c))

## [0.2.0-beta.3](https://github.com/Duell10111/ha-vaillant-modbus/compare/v0.2.0-beta.2...v0.2.0-beta.3) (2026-09-15)


### Features

* add logo and trademark notice ([dd754a9](https://github.com/Duell10111/ha-vaillant-modbus/commit/dd754a9cd8c2e14e62bee8db3f7b52d792d2c882))

## [0.2.0-beta.2](https://github.com/Duell10111/ha-vaillant-modbus/compare/v0.2.0-beta.1...v0.2.0-beta.2) (2026-09-13)


### Features

* add optional heating circuit configuration for Vaillant Modbus Gateway ([ddf8ac6](https://github.com/Duell10111/ha-vaillant-modbus/commit/ddf8ac60074fcee0c9381dfafe8f9a8e1c251de8))

## [0.2.0-beta.1](https://github.com/Duell10111/ha-vaillant-modbus/compare/v0.1.0...v0.2.0-beta.1) (2026-09-13)


### Features

* add access mode configuration for Vaillant Modbus Gateway ([c22fb25](https://github.com/Duell10111/ha-vaillant-modbus/commit/c22fb25a6117ab4c22ffc660b158f9b9ca59a0dd))


### Bug Fixes

* add agents file and upgrade to release-please-action v5  ([#4](https://github.com/Duell10111/ha-vaillant-modbus/issues/4)) ([fe162d1](https://github.com/Duell10111/ha-vaillant-modbus/commit/fe162d13b40a158d055ba3b602211c476bdcbf33))
