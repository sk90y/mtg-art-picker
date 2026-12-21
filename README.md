# MTG Art Picker — Magic: The Gathering Art Downloader

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Release](https://img.shields.io/github/v/release/sk90y/mtg-art-picker)](https://github.com/sk90y/mtg-art-picker/releases)
[![Downloads](https://img.shields.io/github/downloads/sk90y/mtg-art-picker/total)](https://github.com/sk90y/mtg-art-picker/releases)

MTG Art Picker is a fast desktop tool for Magic: The Gathering players to browse, compare, and download card artwork using the **Scryfall API**.  
Perfect for proxy printing, deck customization, cube design, or just collecting your favorite art.

Built with PySide6 and powered by Scryfall.

## Download for Windows

[Get the latest Windows x64 executable](https://github.com/sk90y/mtg-art-picker/releases/latest/download/MTG-Art-Picker-Windows-x64.exe) · [Release notes and checksums](https://github.com/sk90y/mtg-art-picker/releases/latest)

Download **MTG-Art-Picker-Windows-x64.exe** from the release assets and double-click it. Python and Qt are bundled. The first launch may take a few seconds. The source archives are for developers.

To verify the download, run `Get-FileHash .\MTG-Art-Picker-Windows-x64.exe -Algorithm SHA256` in PowerShell and compare the result with the release's `.sha256` file.

## What's new in v3.0.0

- Rank preferred sets by dragging them into order. Rank borderless, full art, extended art, showcase, traditional frames and release date within each group.
- Hide repeated artwork, pin up to four printings for comparison, flip double-faced cards, and review the deck in a grid.
- Detect tokens and game aids, see which cards generate them, edit quantities and searches, and mark tokens you already own.
- Search and update a deck without losing unchanged selections. Duplicate projects or rename their display titles.
- Preload upcoming cards, keep a local database in each project and reuse cached images from available recent projects.
- Resume interrupted downloads, verify files and export a gallery, decklists and optional A4 print sheets.

## 🤔 Why I Built This

All the existing tools (Moxfield, MPCFill.com, etc.) were **clunky and slow** – too many mouse clicks to select one image.  
I wanted a tool that lets you fly through a decklist with just the keyboard.  
(MPCFill has higher‑quality pictures, but it takes forever to finish a full deck.)

So I made MTG Art Picker: **fast navigation, minimal clicks, all in one place.**

---

## Quick start

1. Create a project in a new folder or browse to a folder containing `project.json`. Opening a v2 project makes backup copies of its original project and selection files.
2. Paste one entry per line, such as `2x Arcane Signet`, or import a TXT or CSV decklist. The background scan counts each distinct card or token query once per set.
3. Press **S** to choose sets and arrange priorities. Other sets remain available. If a filter removes every match, the app shows a warning and displays unfiltered results. Check any approximate name matches before choosing.
4. Press **T** to review suggested tokens, such as `1/1 white Soldier with lifelink`. Quantities and pairings are suggestions. Check which tokens need to be in play together.
5. Browse with the arrow keys and press **↓** to choose a printing. Selections are manual. Press **D** to export selected entries.

## Keyboard shortcuts

| Keys | Action |
| --- | --- |
| ← / → | Browse printings |
| ↑ / ↓ | Previous entry / choose and advance |
| Shift + ↓ | Skip this entry |
| A / 0 | Preview the top-ranked printing / toggle all printings |
| S / T | Preferred sets / token manager |
| Space / F | Fullscreen preview / flip |
| C / V | Compare pinned printings / deck overview |
| Ctrl + F / G | Find an entry / go to its number |
| Ctrl + Z or U / Ctrl + Y | Undo / redo |
| Backspace | Clear selection |
| R / O | Retry / open on Scryfall |
| D / ? | Download / help |

## Projects and exports

Keep `project.json` and `selections.json` with your deck. The **Cache** panel controls offline mode, preloading and image reuse. Uncached cards require an internet connection. Large decks may download Scryfall's compressed catalogue into the project cache. Clearing the cache reduces offline coverage.

**Download** saves to `DOWNLOADED IMAGES HERE` in the project. Cards and tokens go into separate folders with their reverse faces in `Backs`. Keep `verified.json` to resume exports. Check `Missing images.csv` for unresolved entries or reduced image quality. For duplex sheets, print at actual size and flip on the long edge.

## Earlier interface screenshots (v2)

<img width="392" height="263" alt="image" src="https://github.com/user-attachments/assets/25164f8d-256a-4e42-a6e2-9c40a3c1ee2d" />
<img width="844" height="677" alt="image" src="https://github.com/user-attachments/assets/6129ee66-0433-4386-a15f-f0dbf89d8961" />
<img width="2298" height="1277" alt="image" src="https://github.com/user-attachments/assets/b9ceaaf4-0bde-46c2-9a4a-4f2e55ce682f" />
<img width="2298" height="1277" alt="Screenshot 2026-02-26 184915" src="https://github.com/user-attachments/assets/14e1989e-7b79-4e81-b803-5497cc6c0452" />
<img width="304" height="197" alt="Screenshot 2026-02-26 184945" src="https://github.com/user-attachments/assets/78227d1e-2f06-4c77-ba80-594ed978d1c5" />
<img width="1142" height="670" alt="Screenshot 2026-02-26 185118" src="https://github.com/user-attachments/assets/a4779367-c0fb-4c25-9e4a-461e42bc1e2b" />

---

# 🛠 Run From Source (Mac / Linux / Developers)

If you’re on **Mac or Linux**, or you just want to run the Python script directly:

Requirements:

- Python 3.10+
- PySide6
- requests

```bash
pip install PySide6 requests
```

Run:

```bash
python mtg_art_picker.py
```

---

## ⚠ Disclaimer

This tool is a **hobbyist project** created for **personal, non-commercial use only**. It is intended to help Magic: The Gathering enthusiasts create proxies for **personal playtesting, cube design, or custom decks** – not for profit, mass production, or any commercial activity.

**You may NOT use this tool to:**

- Produce counterfeit cards for sale or trade
- Mass‑print cards for commercial purposes
- Distribute downloaded images in a way that infringes on Wizards of the Coast’s or artists’ rights

All card data and images are provided by the [Scryfall API](https://scryfall.com/docs/api). This project is **unofficial** and **not affiliated with Wizards of the Coast** or Scryfall in any way. The artwork belongs to its respective copyright holders. By using this tool, you agree to respect intellectual property rights and use the downloaded images solely for personal, non‑commercial purposes.

---

## 🤝 Contributing / Contact

I’m not committed to long‑term support, but I’ll tinker with this project as time allows.
If you’d like to help out, report a bug, or suggest a feature, feel free to:

Open a GitHub Issue

Pull requests are welcome – let’s make this tool even better together!
