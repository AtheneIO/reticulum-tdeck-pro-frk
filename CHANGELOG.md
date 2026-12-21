# Changelog

This file tracks AtheneIO fork releases. For inherited releases, see the
[upstream release history](https://github.com/varna9000/reticulum-tdeck/releases).

## [v1.17.0-athene.2-rc.1](https://github.com/AtheneIO/reticulum-tdeck-pro-frk/releases/tag/v1.17.0-athene.2-rc.1) — 2026-12-21 (pre-release)

- Announce the LXMF delivery destination after the initial TCP connection and each successful reconnect, independently of periodic Auto Announce. Wait for IFAC and interface setup, reuse cached stamps, and retry with bounded backoff. Discard retries for superseded sockets.
- Add host regressions for connection readiness, fast reconnects, missing stamps, transmission failures and duplicate prevention. Delivery-proof and sender-status handling are unchanged.
- Physical acceptance: two T-Deck Pros running the app-only image recovered routes across two transports without a manual announce. Two consecutive messages in each direction showed Delivered and appeared once, promptly. The clean-install image was not flashed.
- Earlier intermittent route loss remains unexplained. This run does not establish long-term reliability or resolve every historical delivery failure.
- Separate the [fork overview and installation instructions](README.md) from the [inherited documentation](docs/UPSTREAM.md).

## [v1.17.0-athene.1](https://github.com/AtheneIO/reticulum-tdeck-pro-frk/releases/tag/v1.17.0-athene.1) — 2026-12-17

Based on upstream `v1.17.0`. The CST3530 fix adapts
[varna9000's original patch](https://github.com/varna9000/reticulum-tdeck/commit/c413d68547690bedb0de6883d2778e0c22e6052b).

- Fix unresponsive touch on T-Deck Pro V1.1 boards fitted with CST3530. The driver detects CST3530 using the vendor wake and normal-mode sequence and retains the CST328 path for older units.
- Keep the existing touch event interface and asynchronous e-paper refresh. Add a RAM-only controller probe and host-side coverage for the detection and report paths.
- Publish the Pro app-only and clean-install images with SHA-256 checksums. Touch operation was confirmed on one CST3530 unit using the app-only image; the clean-install image was not flashed.
- Document the [M5Launcher-safe update procedure](PORT-TDECK-PRO.md#safe-update-with-m5launcher) and [validation scope](PORT-TDECK-PRO.md#hardware-validation).
