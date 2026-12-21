# MTG Art Picker

[![Latest release](https://img.shields.io/github/v/release/sk90y/mtg-art-picker?style=flat-square&color=14685e)](https://github.com/sk90y/mtg-art-picker/releases/latest)
[![Windows x64](https://img.shields.io/badge/Windows-x64-176cb4?style=flat-square)](https://github.com/sk90y/mtg-art-picker/releases/latest/download/MTG-Art-Picker-Windows-x64.exe)
[![Release asset downloads](https://img.shields.io/github/downloads/sk90y/mtg-art-picker/total?style=flat-square&label=asset%20downloads)](https://github.com/sk90y/mtg-art-picker/releases)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)](#run-from-source)

Pick a printing for every card in your Magic: The Gathering deck. Browse Scryfall artwork with the arrow keys, compare editions side by side, and download your picks with tokens in their own folder.

**[Download for Windows x64](https://github.com/sk90y/mtg-art-picker/releases/latest/download/MTG-Art-Picker-Windows-x64.exe)** · [Release notes](https://github.com/sk90y/mtg-art-picker/releases/latest) · [SHA-256 checksum](https://github.com/sk90y/mtg-art-picker/releases/latest/download/MTG-Art-Picker-Windows-x64.exe.sha256)

Double-click `MTG-Art-Picker-Windows-x64.exe` to start. Python and Qt are bundled. The first launch may take a few seconds.

![MTG Art Picker v3.0.0 showing six printings of Gandalf the White and a Middle-earth deck in the sidebar](docs/images/picker.webp)

[Quick start](#quick-start) · [Preferred sets](#preferred-sets) · [Tokens](#tokens-and-game-aids) · [Downloads](#downloads-and-print-sheets) · [Shortcuts](#keyboard-shortcuts) · [Run from source](#run-from-source)

## Quick start

I built MTG Art Picker so I could work through a whole deck with the arrow keys. In v3.0.0 you can rank your favorite sets once, then spend your time choosing between the prints you like.

1. Create a project in a new folder. Paste a decklist with one card per line or import a TXT or CSV file.
2. Press **S** to put your favorite sets first. The deck scan runs in the background, so you can start browsing while the counts fill in.
3. Use **←** and **→** to browse. Press **↓** to save a printing and move on, or **Shift + ↓** to skip. You choose every printing yourself.
4. Press **T** to review suggested tokens, then **V** to check the deck in a grid.
5. Press **D** to download your selections. You can return later to finish the rest.

<details>
<summary>Try a five-card example or check the CSV format</summary>

```text
1 Merry, Warden of Isengard
1 Pippin, Warden of Isengard
1 Frodo, Adventurous Hobbit
1 Sam, Loyal Attendant
1 Gandalf the White
```

For CSV files, use `Name`, `Card name` or `Card` for the card name. The optional quantity column can be `Quantity`, `Qty` or `Count`. Quote names containing commas, for example `"Merry, Warden of Isengard",1` under `Name,Quantity`.

</details>

## Preferred sets

Press **S** and turn on **2+ matches** to find sets that cover several entries in your deck. Each distinct card or token search counts once per set, even if you need ten copies. Search by [set name](https://scryfall.com/sets), tick the sets you like and drag them into order.

![Preferred sets with Middle-earth search results, deck coverage counts and artwork priorities](docs/images/sets.png)

With the order shown above, a printing from **The Lord of the Rings: Tales of Middle-earth** comes first, followed by **Tales of Middle-earth Commander**, then **Tales of Middle-earth Art Series**. All other sets remain available.

- **Newest first** — Drag **Latest release** to the top of the artwork preferences. Set priority still comes first.
- **Favorite frames first** — Move **Borderless**, **Full art**, **Extended art**, **Showcase** or **Traditional frame** above the date. Newer prints win ties.
- **Fewer repeats** — Enable **Hide repeated artwork after ranking** to keep the highest-ranked printing for each illustration. Press **0** to see every printing again.

If a filter hides every match, the picker warns you and shows unfiltered results for that entry. Check warnings for approximate names, digital-only prints and placeholder or low-resolution images before choosing. Press **O** to inspect a printing on Scryfall.

## Compare artwork and flip cards

Click **Pin** on the printings you want to keep in view. Press **C** to compare up to four side by side. Use **Toggle original resolution** to inspect details, then **View this printing** to return to the picker. Press **F** to see the reverse face of a double-faced card.

![Side-by-side comparison of Gandalf the White collector numbers 732 and 442, with release dates and image dimensions](docs/images/compare.webp)

## Tokens and game aids

Press **T** to see which cards create each token. In the sample deck, Merry creates a **1/1 white Soldier with lifelink**, while both Sam and Pippin create **Food**. Frodo adds **The Ring** as a game aid.

![Token manager showing suggested quantities, editable searches and the cards that create each token](docs/images/tokens.png)

- Tick **Use** to include a token. Tick **Own** to leave it out even if **Use** is checked.
- Edit the search or number of copies directly. Try `1/1 white Soldier with lifelink` for a specific token or `Aid: The Ring` for a game aid. If the app relaxes the search, check the stats and abilities.
- Click **Refresh suggestions** if you opened the manager before the scan finished. Quantities are estimates. When you use **Suggest pairings**, check whether you’ll need both sides in play at once.
- Click **Update token list**, then choose token artwork just as you would for a card. You can also favor matching token sets under **Preferred sets**.

## Downloads and print sheets

Press **D** to choose PNG or JPEG, set **1–8 download workers**, and customize filenames. The default is `{name} [{set} {number}]`. Enable the gallery or A4 sheets if you want them, then click **Download / resume**.

<details>
<summary>View download settings and filename options</summary>

![Download options for file format, workers, filename fields, gallery and duplex printing](docs/images/export.png)

</details>

Look inside `DOWNLOADED IMAGES HERE` in your project folder.

| File or folder | Contents |
| --- | --- |
| `Cards/` and `Tokens/` | Selected images, with reverse faces in each folder’s `Backs/` subfolder |
| `Decklist.txt` and `Tokens.txt` | Lists of your selections |
| `Gallery.html` | Optional local gallery. Keep it with the image folders. |
| `Print sheets.pdf` | Optional A4 sheets with cutting guides and mirrored backs for duplex printing |
| `Missing images.csv` | Unselected entries, failed downloads and image quality warnings |
| `verified.json` | Records the files already verified so you can resume |

**Interrupted download?** Keep the output folder and `verified.json` together. Reopen the project and run **Download / resume** with the same settings. The picker checks existing files and reuses verified copies.

**Printing double-faced cards?** Enable mirrored back pages, print at actual size on A4 and flip on the long edge. Test one sheet for alignment before printing the deck.

## Projects and offline use

| Goal | How to do it |
| --- | --- |
| Update a deck | Open **Edit deck** to add or remove cards, or import a revised list. Unchanged entries keep their selections. |
| Find unfinished cards | Press **Ctrl + F** to search, or choose **Unselected only** or **No preferred set match** in the sidebar. |
| Try a different theme | Use **Duplicate project** to copy the deck, choices, preferences and database into a new folder. Existing exports stay in the original project. |
| Rename a project | Change the display name from the **Project** menu. The folder stays in place. |
| Reopen an older project | Browse to the folder containing `project.json`. Opening a v2 project creates `.v2.bak` backups of the original project and selection files. |

Each project keeps its own image cache and SQLite database. Large decks may also download a compressed Scryfall catalog on the first scan. Open **Cache** to preload 0–20 upcoming cards, limit disk usage or reuse images from recent projects whose folders are still available.

**Going offline?** Let the scan finish and open the images you’ll need while connected. Offline mode can only show cached results and images. Reconnect and press **R** to retry a missing entry.

**Cleaning up after a download?** Keep `project.json` and `selections.json` to revisit your picks. Use **Cache** to clear images, the catalog or saved lookups. This preserves finished downloads but reduces what you can open offline.

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| ← / → | Previous / next printing |
| ↓ / ↑ | Choose and advance / return to the previous entry |
| Shift + ↓ | Skip without choosing |
| A / 0 | Preview the top-ranked print / toggle all printings |
| S / T | Preferred sets / token manager |
| Space / F | Fullscreen preview / flip the card |
| C / V | Compare printings / deck overview |
| Ctrl + F / Esc | Search the deck / clear the focused search box |
| G | Jump to an entry number |
| Ctrl + Z or U | Undo |
| Ctrl + Y | Redo |
| Backspace | Clear the current selection |
| R / O | Retry a lookup / open the printing on Scryfall |
| D / ? | Download or resume / show help |

## Verify the Windows download

Download the [checksum file](https://github.com/sk90y/mtg-art-picker/releases/latest/download/MTG-Art-Picker-Windows-x64.exe.sha256) for the same release as your executable. Run this command in PowerShell from the download folder.

```powershell
Get-FileHash .\MTG-Art-Picker-Windows-x64.exe -Algorithm SHA256
```

Compare the full hash with the value in the checksum file. If they differ, download both files again from the [same release](https://github.com/sk90y/mtg-art-picker/releases).

## Run from source

For macOS, Linux or development on Windows, install [Python 3.10 or newer](https://www.python.org/downloads/). Run these commands from the folder containing [mtg_art_picker.py](mtg_art_picker.py).

```bash
python -m pip install PySide6 requests
python mtg_art_picker.py
```

Use `python3` if that is how your system launches Python.

## Feedback and contributions

[Report a bug or suggest a feature](https://github.com/sk90y/mtg-art-picker/issues). For search problems, include the exact card or token query, your filters and the app version. Pull requests are welcome. I maintain this project in my spare time.

## Personal use and credits

MTG Art Picker is an unofficial hobby project for personal, non-commercial use, including playtesting, cube design and custom decks. Do not produce counterfeits for sale or trade, mass-print cards commercially or redistribute images in ways that infringe the rights of Wizards of the Coast or the artists.

Card data and images come from the [Scryfall API](https://scryfall.com/docs/api). Artwork belongs to its respective copyright holders. This project is unaffiliated with Wizards of the Coast and Scryfall.
