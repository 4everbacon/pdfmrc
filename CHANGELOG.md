# Changelog

## 0.2.1 — 2026-12-14

### Fixed
- Scanners in the office network are reachable while a full-tunnel VPN (OpenConnect and the like) is on:
  pdfmrc connects from the computer's own office address. Finding scanners works through the VPN too.
- A long stack is no longer cut off while the device is still scanning it before sending the first page
  (a VersaLink C7020 needs about 100 s for 94 sheets).
- Compression starts no more processes than fit into free memory (each takes up to about 0.8 GB).

## 0.2.0 — 2026-12-14

### Added
- Several scanners: a list of devices with a name, address, protocol (auto / HTTPS / HTTP), port,
  eSCL path, certificate check, legacy TLS ciphers and timeout. Scan settings are kept per device.
- Scanning over WSD (Web Services on Devices) for devices with eSCL turned off, such as Xerox VersaLink
  with factory settings. The automatic protocol tries eSCL first, then WSD.
- Finding scanners on the network: mDNS (Bonjour), WS-Discovery and scanning of address ranges, so devices
  in other subnets are found too.
- Scan preview before saving: reorder pages by dragging, rotate, delete, zoom.
- Pages fed upside down are turned automatically (PaddleOCR text direction model, runs on OpenCV).
- English interface, messages and HTML report; the language is chosen in ⚙ Settings or with `--lang`.
- ⚙ Settings: language, version, update check (once a day, optional) and links to the project page.
- A clear message when a device answers but its network scanning (eSCL) is turned off.
- Windows executables and automatic releases on GitHub.

## 0.1.0

- MRC compression of scanned PDFs: 1-bit text mask, vector table lines and cells, color layer, light background.
- Scanning from network MFPs over eSCL, automatic page rotation, Tkinter window.
