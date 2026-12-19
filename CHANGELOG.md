# Changelog

This file tracks AtheneIO fork releases. For inherited releases, see the
[upstream release history](https://github.com/varna9000/reticulum-tdeck/releases).

## Unreleased

- Separate the [fork overview and installation instructions](README.md) from
  the [inherited documentation](docs/UPSTREAM.md). No firmware changes.

## [v1.17.0-athene.1](https://github.com/AtheneIO/reticulum-tdeck-pro-frk/releases/tag/v1.17.0-athene.1) — 2026-12-17

Based on upstream `v1.17.0`. The CST3530 fix adapts
[varna9000's original patch](https://github.com/varna9000/reticulum-tdeck/commit/c413d68547690bedb0de6883d2778e0c22e6052b).

- Fix unresponsive touch on T-Deck Pro V1.1 boards fitted with CST3530. The driver detects CST3530 using the vendor wake and normal-mode sequence and retains the CST328 path for older units.
- Keep the existing touch event interface and asynchronous e-paper refresh. Add a RAM-only controller probe and host-side coverage for the detection and report paths.
- Publish the Pro app-only and clean-install images with SHA-256 checksums. Touch operation was confirmed on one CST3530 unit using the app-only image; the clean-install image was not flashed.
- Document the [M5Launcher-safe update procedure](PORT-TDECK-PRO.md#safe-update-with-m5launcher) and [validation scope](PORT-TDECK-PRO.md#hardware-validation).
