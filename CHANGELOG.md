# Changelog

## 0.6.0 — 2026-12-29

### Added
- **Add pages** in the review window scans more pages into the same document, right away with the settings used last
  time or after choosing other ones.
- The "Done" window after a scan can start the next one: **Scan another** repeats the settings, **Scan with other
  settings…** opens them first.
- Plugins can add checkboxes to ⚙ (`settings()`, see `pdfmrc/plugins.py`).

### Changed
- Pages are compressed as the scanner delivers them, while the rest of the stack is still being scanned and while you
  review the pages. Reordering, deleting and turning pages does not start it over.
- The version in ⚙ and `--version` says `rel` for the released program and `dev` when run from source.

### Fixed
- Grey table rows printed as an uneven halftone keep their fill under bold text, and the halftone no longer turns into
  black specks around the letters.
- The scan window opens on Python 3.11 when the Windows language does not use Cyrillic.

## 0.5.0 — 2026-12-15

### Added
- Drop PDF files or folders on the main window, or copy them in Explorer and press Ctrl+V (works with any
  keyboard layout).
- Pages that were scanned crooked are straightened during compression (a checkbox in the main window, on by default;
  `--deskew` on the command line).

### Fixed
- Compression failed with "The truth value of an array…" on pages with a group of pale table rows.
- Pale coloured table rows no longer break into patches with black specks around the text, and pale green cells no
  longer turn blue.

## 0.4.0 — 2026-12-15

### Added
- Plugins: a `*_plugin.py` file in `~/.pdfmrc/plugins` (or in a folder listed under `"plugin_dirs"` in
  `~/.pdfmrc/app.json`) can add buttons to the "Done" window. See `pdfmrc/plugins.py`.

## 0.3.0 — 2026-12-14

### Added
- Text recognition: an invisible text layer in compressed PDFs, so they can be searched and copied from.
  Turn it on in ⚙. Engines: the one built into Windows (fast; Ukrainian needs the Windows OCR language pack),
  RapidOCR (reads Ukrainian better than Windows without the language pack, no administrator rights, slow; full build only, its model downloads from ⚙
  or installs from a file) and Tesseract. `--ocr-engine` on the command line.
- The full build `pdfmrc-<version>-windows-x64-full.zip` with RapidOCR. It updates itself to the full build.
  To switch from the regular build, download the full one once by hand and unpack it over the old folder.

### Changed
- `--ocr` no longer needs Tesseract: by default it uses the engine chosen in ⚙ (automatic: Windows with Ukrainian,
  then Tesseract, then Windows without Ukrainian, then RapidOCR). `--ocr-engine tesseract` keeps the old behaviour.
- The text layer takes about 2 KB per page: its font has no glyphs.
- Page preview: the strip no longer hides the Save button under the taskbar. "Keep as is" is gone; closing the
  window after changing pages asks whether to save.

## 0.2.2 — 2026-12-14

### Added
- Self-update: click the "new version" link, then Update. pdfmrc downloads the release archive from GitHub,
  checks its SHA-256, closes, replaces its folder and reopens. Your edited `presets.toml` and other files of yours
  in the program folder are kept; if the folder is in use, the old version stays untouched.
  Versions up to 0.2.1 cannot update themselves: unpack this one by hand once, later updates are automatic.
- After scanning or compressing, a window offers to copy the file for an email (Ctrl+V in Outlook attaches it)
  or to save it elsewhere. Also a "Copy for email" button in the main window; the window can be turned off in ⚙.
- Page preview: the other pages move apart while you drag one; several selected pages move together;
  a full-screen strip with large pages and thumbnails beside them.

### Changed
- Ctrl+A, Ctrl+R and Ctrl+L in the preview work with any keyboard layout. Arrow keys move between pages,
  Shift+arrows extend the selection, Ctrl+arrows move the selected pages.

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
