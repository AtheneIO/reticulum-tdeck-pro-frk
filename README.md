# T-Deck LXMF Messenger — corepathians.org fork

[AtheneIO](https://github.com/AtheneIO) owns and maintains this fork for the
[corepathians.org](https://corepathians.org/) project. It packages and tests
T-Deck Pro builds for use on Reticulum, with a focus on touchscreen
compatibility and updates that preserve an existing M5Launcher installation.

## Upstream and fork changes

- **Upstream:** [varna9000](https://github.com/varna9000) created the original
  [T-Deck LXMF Messenger](https://github.com/varna9000/reticulum-tdeck).
  LXMF messaging over LoRa or Wi-Fi/TCP, the Pro e-paper interface, microSD
  chat and media storage, NomadNet, RRC and the rnsh client are inherited.
  The [upstream documentation archive](docs/UPSTREAM.md) covers these features.
- **AtheneIO:** The [CST3530 patch](https://github.com/AtheneIO/reticulum-tdeck-pro-frk/pull/1)
  adapts [varna9000's CST3530 work](https://github.com/varna9000/reticulum-tdeck/commit/c413d68547690bedb0de6883d2778e0c22e6052b).
  The fork uses the wake and normal-mode sequence before reading the controller
  signature, retains CST328 support, and includes an adapted RAM-only diagnostic
  probe and host regression tests. The patch keeps the existing touch event
  interface and asynchronous e-paper refresh. See the [fork changelog](CHANGELOG.md).

## Hardware and validation

- **LilyGO T-Deck Pro (ESP32-S3, 240 × 320 e-paper):** The fork publishes Pro
  images only. On one V1.1 unit with CST3530, the driver detected the controller
  across three controller reset/wake cycles when run in RAM. The owner confirmed
  touch in Reticulum after the app-only update; pre-boot readback matched the
  image and flash outside the app slot was unchanged.
- **Validation limits:** This release was not retested on physical CST328
  hardware. Individual gestures and whole-device sleep/wake were not separately
  recorded. The standalone image was checked as an artifact and was not flashed.
  See the [hardware validation record](PORT-TDECK-PRO.md#hardware-validation).
- **T-Deck v1 / Plus (color LCD):** Support is inherited. Use the images and
  instructions from [varna9000's releases](https://github.com/varna9000/reticulum-tdeck/releases)
  and the [archived installation guide](docs/UPSTREAM.md#setup); do not flash
  this fork's Pro images onto those boards. To install M5Launcher itself,
  follow [M5Launcher's instructions](https://github.com/bmorcelli/Launcher).
  Never assume a USB update offset on an M5Launcher layout.

## Download and install on T-Deck Pro

Download the image for your installation and `SHA256SUMS` from
[`v1.17.0-athene.1`](https://github.com/AtheneIO/reticulum-tdeck-pro-frk/releases/tag/v1.17.0-athene.1).
Compare each image's `shasum -a 256 <filename>` output with its entry in
`SHA256SUMS` before flashing. If you downloaded both images, run
`shasum -a 256 -c SHA256SUMS` in their directory.

- **Update an existing Reticulum installation:** Use `tdeck_pro_update.bin`.
  Follow the [app-slot update and rollback guide](PORT-TDECK-PRO.md#safe-update-with-m5launcher):
  back up flash, confirm the running Reticulum partition against the live
  partition table, check that the image fits, and verify the write before
  rebooting. The tested M5Launcher slot was `0x1A0000`; verify your own offset.
  On M5Launcher, never use the full image, erase flash, assume `0x10000` is
  Reticulum, or delete the original Launcher app entry. On a standalone
  install, use `0x10000` only if you have verified it is the Reticulum app slot.
- **Clean standalone installation:** Use `tdeck_pro_firmware.bin` only if you
  intend to replace the existing flash layout and filesystem. Back up flash and
  any microSD data first. Hold BOOT, press RESET, then release BOOT to enter
  download mode. With esptool 5 and `PORT` set to the device's serial port, run:

  ```sh
  esptool --chip esp32s3 --port "$PORT" erase-flash
  esptool --chip esp32s3 --port "$PORT" write-flash 0x0 tdeck_pro_firmware.bin
  ```

  Press RESET after flashing. Do not use this procedure to update M5Launcher.

For source builds, see the [Pro build guide](PORT-TDECK-PRO.md#firmware-image-2026-10-09).

## First connection

### Setup

On the Pro, open **Menu → Setup → Radio**. For LoRa, set a legal frequency for
your region and match the radio settings of your peers. For WiFi, check the
**Host** and **Port** under **Backbone**, then select a network under **WiFi**.
WiFi on requests the backbone connection. The status bar shows a plain WiFi
fan when the link carries traffic and a fan with a `!` badge while the link is
wanted but unavailable.

### TCP over WiFi

Only one interface carries traffic at a time. If an active backbone link loses
its server, the messenger gives it 30 s to recover before falling back to LoRa.
See the [upstream networking guide](docs/UPSTREAM.md#networking) for details.

## License and credits

The original [MIT license](LICENSE) retains `Copyright (c) 2026 varna9000`.
Third-party credits remain in the [upstream archive](docs/UPSTREAM.md), the
[Pro port notes](PORT-TDECK-PRO.md), the [vendored LoRa notes](lib/lora/UPSTREAM.md),
and the corresponding source notices.
