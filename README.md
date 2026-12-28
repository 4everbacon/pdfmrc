# pdfmrc

**English** · [Українська](README.uk.md)

Makes scanned PDFs several times smaller without making text harder to read, and scans straight from network
MFPs without drivers. Windows, free and open source.

pdfmrc uses MRC (mixed raster content): every page is split into layers that are each stored the best way:

- **text**: a sharp black 1-bit mask with no JPEG noise around the letters;
- **tables**: lines of even width and flat-colored cells drawn as vectors, so there is no staircase effect;
- **color**: stamps and signatures with clean edges;
- **background**: a strongly reduced JPEG, almost empty for clean paper.

A 37-page 200 dpi scan of 16.4 MB becomes 2.0 MB; a 4-page color table of 3 MB becomes 238 KB.
The original files are never changed.

## Screenshots

| Compressing | Scanning |
|---|---|
| ![Main window after compressing](docs/screenshots/en/main.png) | ![Scan window](docs/screenshots/en/scan.png) |

![Reordering pages: the others move apart while a page is dragged](docs/screenshots/en/preview_drag.png)

![Full-screen strip: large pages with thumbnails beside them](docs/screenshots/en/preview_strip.png)

![When the file is ready: copy it for an email or save it elsewhere](docs/screenshots/en/done.png)

The screenshots show a made-up demo document.

## Download

Get `pdfmrc-<version>-windows-x64.zip` from [Releases](https://github.com/4everbacon/pdfmrc/releases),
unpack it anywhere and run **pdfmrc-gui.exe**. `pdfmrc.exe` is the command-line version.
Nothing else needs to be installed.

`pdfmrc-<version>-windows-x64-full.zip` is the same program plus RapidOCR (about 30 MB more), a text
recognition engine that reads Ukrainian better than Windows without its language pack and needs no administrator
rights; see [Text recognition](#text-recognition).
Each build updates itself to the same build.

## Compressing files

Add files or a folder — with the buttons, by dropping them on the window, or with Ctrl+V after copying them in Explorer — and click **Compress**.

- The result is saved next to the original with `_mrc` added to the name, or into a folder you choose.
- **Straighten pages that were scanned crooked** (on by default) turns pages tilted by 0.3–10°. The angle comes from
  text rows and table lines, the page size stays the same, and straight pages are not touched. The file details say
  which pages were straightened.
- Click a row to see details and warnings; double-click opens the compressed file.
- **⚙** (top right) holds the language, the version, the update check and links to this page.
  pdfmrc checks for a new version once a day and shows a link next to ⚙. Click it, then **Update**: pdfmrc
  downloads the release from GitHub, checks its SHA-256, closes and reopens already updated. Your edited
  `presets.toml` and any files of yours in the program folder are kept. Nothing is downloaded until you click
  **Update**. Versions before 0.2.2 cannot update themselves: unpack 0.2.2 once by hand.
- When a scan or compression is done, a window offers **Copy file for email** (then Ctrl+V in an Outlook
  message attaches it, as if copied in Explorer) and **Save as…**. **Copy for email** in the main window does
  the same for the files selected in the list.

## Text recognition

In **⚙ → Text recognition** turn on *Add invisible text to compressed PDFs*: the compressed file then has an
invisible text layer, so you can search it (Ctrl+F) and copy text out of it. Choose the engine there:

- **Windows** — built into Windows 10/11, under a second per page. Ukrainian needs the Windows OCR language pack,
  which takes administrator rights once: ⚙ copies the command
  `Add-WindowsCapability -Online -Name "Language.OCR~~~uk-UA~0.0.1.0"` for PowerShell run as administrator.
  Without it pdfmrc uses Russian, which reads digits and most Cyrillic but confuses і/ї/є.
- **RapidOCR** — only in the full build. Reads Ukrainian better than Windows without the language pack
  (it still mixes up і/и and ї/й now and then), needs no administrator rights, but is slow: 5–20 seconds per page. ⚙ downloads its 8 MB model for Ukrainian (PaddleOCR `eslav_PP-OCRv5_rec_mobile`,
  checked by SHA-256) into `%USERPROFILE%\.pdfmrc\ocr`, or installs the same file you downloaded elsewhere.
- **Tesseract** — if you installed it yourself.
- **Automatic** picks Windows with Ukrainian, then Tesseract, then Windows without Ukrainian (a fast text layer
  matters more for long documents), then RapidOCR. Without Ukrainian, the Windows layer finds numbers and most
  words, but not words it misread.

Pages saved sideways with a rotation flag are recognized as they are shown on screen.

## Scanning

Click **Scan…**. pdfmrc talks to the device over eSCL (AirScan / Mopria), which most network MFPs from
2015 on support, or over WSD (Web Services on Devices, the protocol Windows itself uses) where eSCL is
turned off. With the **Automatic** protocol it tries eSCL first, then WSD. It reads what the device can do: feeder or glass, one or both sides, color, resolution,
paper size.

- **Several scanners.** *Find on network…* lists devices that answer over mDNS or WS-Discovery and scans
  address ranges (devices in other subnets are found this way). *Add…* takes an address manually. For each device you can set
  the protocol (auto, eSCL over HTTPS or HTTP, WSD), port, eSCL path, certificate check, legacy TLS ciphers and timeout.
  Scan settings are remembered per device.
- **Preview.** Before saving you see all pages. Drag one and the others move apart to make room; Ctrl+click,
  Shift+click and Ctrl+A select several to move, rotate (Ctrl+R / Ctrl+L) or delete at once.
  **Full-screen strip** shows the pages large one under another with the thumbnails beside them;
  double-click a thumbnail to open it there.
- **Adding a page.** Missed a sheet? **＋ Add pages** in the review window scans right away with the previous settings;
  *＋ Add with other settings…* lets you choose them first. New pages go to the end and stay selected, ready to be
  dragged where they belong.
- **Next scan.** In the "Done" window after a scan, **Scan another** repeats the settings, and *Scan with other
  settings…* shows them first.
- **Automatic rotation** turns portrait and landscape pages from one stack upright and turns pages that were
  fed upside down. The text direction is detected by a small neural network from PaddleOCR running on OpenCV.
- Leave the device sliders at their defaults (**Defaults** button): on a Xerox VersaLink C7020, contrast +1 and
  higher brings out the halftone of colored cells, and brightness and document type had no effect at all.
- If a device answers but network scanning is turned off, enable AirPrint, Mopria or WSD scanning in its web
  interface (administrator rights are usually needed). Over WSD the brightness and contrast sliders are hidden:
  the device defaults work best anyway.
- **VPN.** A full-tunnel VPN (OpenConnect and the like) takes the route to everything, so office devices in a
  neighbouring subnet stop answering. pdfmrc notices that and talks to them from the computer's own office
  address, with no route changes and no administrator rights. Other programs still need a route, for example
  `route -p add 10.11.0.0 mask 255.255.0.0 <office gateway>` in an administrator console.
- Most MFPs have a self-signed certificate, so it is not checked by default. Use this in your own network.

Settings are stored in `%USERPROFILE%\.pdfmrc\`.

## Command line

```powershell
pdfmrc act.pdf                              # result: act_mrc.pdf next to it
pdfmrc act.pdf -o small.pdf --report        # plus an HTML comparison of 3 random pages
pdfmrc --dir scans --out done               # every PDF in a folder
pdfmrc act.pdf --preset small               # smallest file
pdfmrc act.pdf --threshold 70               # bolder text for faint scans
pdfmrc act.pdf --lang en                    # messages and report in English
```

Existing results are not overwritten without `--overwrite`.

| Option | What it does |
|---|---|
| `--preset` | `balanced` (default), `small`, `quality` or your own preset |
| `--text-dpi` | text mask resolution, `0` = same as the original |
| `--bg-dpi`, `--bg-quality` | background resolution and JPEG quality |
| `--color-dpi`, `--color-quality` | resolution and JPEG quality of the stamp layer |
| `--threshold` | text weight, 5–95, default 65. Below 60 is risky: commas start to look like periods |
| `--sat-threshold` | from which saturation ink counts as colored, default 45 |
| `--jbig2` | lossless JBIG2 via jbig2enc; CCITT G4 if it is missing |
| `--ocr` | invisible text layer (search and copy text) |
| `--ocr-engine` | `auto`, `windows`, `rapid` or `tesseract`; default as chosen in ⚙ |
| `--ocr-lang` | Tesseract languages, default `ukr+eng` |
| `--deskew` | straighten pages that were scanned crooked |
| `--report` | HTML comparison next to the result (it contains page images) |
| `--lang` | `uk` or `en`; default: the system language |
| `--jobs` | number of processes, default: number of cores, fewer if free memory is short (about 0.8 GB each) |

## Presets

| Preset | 37 pages, 200 dpi, 16.4 MB | Lowest SSIM |
|---|---|---|
| `small` | 1.37 MB | 0.908 |
| `balanced` | 2.03 MB | 0.911 |
| `quality` | 3.12 MB | 0.910 |

Almost all of the size is the text mask. `small` stores it at 200 dpi (letter edges slightly jagged when zoomed in),
`balanced` at 300 dpi, `quality` at 400 dpi. Your own presets go into `presets.toml` in the current folder,
in `%USERPROFILE%\.pdfmrc\` or next to `pdfmrc.exe`; every parameter is described in `pdfmrc/presets.toml`.

## Checks

After every file pdfmrc checks the page count and sizes and that the result opens. If the result is not smaller
than the original, a copy of the original is saved. It also reports:

- **SSIM**: the lowest similarity to the original among the pages, with a warning below 0.95;
- **lost and extra marks**: how many visible details, down to single dots, disappeared or appeared.

SSIM does not notice a lost comma or a crossed-out number, so the second check matters more for documents with sums.

## Limitations

- Pages with real text, vector graphics or that are already black and white are left unchanged.
- A digital signature inside the PDF becomes invalid after compression (pdfmrc warns about it).
  Keep the originals of signed or legally important documents.
- Photos on a page get worse: the method is made for text, tables, stamps and signatures.
- Gray text becomes black, faint specks can become more visible.
- Digits that were already faded on the scan are not restored.
- Straightening turns the page as a whole. If the sheet was fed unevenly and the rows are curved, they stay curved.
  Pages that are left unchanged and pages with annotations, links or form fields are not straightened.

## Building from source

Python 3.11 or newer:

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest
.venv\Scripts\pdfmrc-gui
```

Executables: `pip install -e .[exe]`, then `powershell -ExecutionPolicy Bypass -File packaging\build.ps1`.
The full build with RapidOCR: `pip install -e .[exe,ocr]`, then the same script with `-Full`.

`pdfmrc/glyphless.ttf` (the empty font of the text layer) is made by `packaging/make_glyphless_font.py`.

## Plugins

Your own actions on finished files, kept outside the program: put a `*_plugin.py` file into `~/.pdfmrc/plugins`
or list its folder in `~/.pdfmrc/app.json` as `"plugin_dirs": ["C:\\path\\to\\folder"]`. A plugin defines
`result_actions(paths)` and returns `(label, hint, action)` tuples; each becomes a button in the "Done" window.
The action gets the file paths and the window and may return a line of text to show. Details are in
`pdfmrc/plugins.py`. A plugin runs with the program's rights, so use only code you trust. In the built program it
can import only what the build contains: the standard library modules the program itself uses, Tkinter,
PyMuPDF, NumPy, pikepdf, OpenCV, Pillow. Plugins that fail to load are named in the "Done" window.

## Translations

Texts in the code are Ukrainian and serve as keys; translations live in `pdfmrc/locale/<code>.json`.
To add a language, copy `en.json`, translate the values and add the language to `LANGUAGES` in `pdfmrc/i18n.py`.
A test checks that every text has a translation.

## Releases

Update `__version__` in `pdfmrc/__init__.py` and `CHANGELOG.md`, then push a tag:

```powershell
git tag v0.3.0
git push origin v0.3.0
```

GitHub Actions runs the tests, builds the executables and publishes the release with the notes from the changelog.
Installed copies update themselves from the asset named `pdfmrc-<version>-windows-x64.zip` (the full build from
`pdfmrc-<version>-windows-x64-full.zip`) with the top folder
`pdfmrc/` and start the new `pdfmrc-gui.exe --apply-update <folder> <pid>`: keep the name, the layout and that
option, or older versions will not be able to update.

## License

MIT, see [LICENSE](LICENSE). The executables bundle third-party components under their own licenses, including
PyMuPDF (AGPL-3.0) and the PaddleOCR text direction model (Apache-2.0): see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
