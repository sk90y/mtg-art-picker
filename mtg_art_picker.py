"""MTG Art Picker 3.0. Python 3.10+ • pip install PySide6 requests
Open project.json folders from 2.x or create a new one. Cache files are disposable.
"""

from __future__ import annotations

import copy
import csv
import difflib
import gzip
import hashlib
import html
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import string
import sys
import tempfile
import threading
import time
import unicodedata
import webbrowser
import zlib
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from PySide6.QtCore import (
    QBuffer,
    QEvent,
    QIODevice,
    QObject,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QImage,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

__version__ = "3.0.0"


# ---------------------------- Config ----------------------------

SCRYFALL_SEARCH = "https://api.scryfall.com/cards/search"
UNDO_STACK_LIMIT = 50

IMAGE_WORKERS = 4
_image_executor = ThreadPoolExecutor(IMAGE_WORKERS, thread_name_prefix="img")
_disk_executor = ThreadPoolExecutor(3, thread_name_prefix="disk")
_meta_executor = ThreadPoolExecutor(2, thread_name_prefix="meta")
_scan_executor = ThreadPoolExecutor(2, thread_name_prefix="scan")
_download_executor = ThreadPoolExecutor(1, thread_name_prefix="download")
THUMB_LOAD_BUFFER = 2
THUMB_STEP = 116
PRELOAD_NEXT_THUMBS = 3
MEMORY_LIMIT = 64 * 1024 * 1024
WEEK = 7 * 86400
BULK_THRESHOLD = 20
_STOP = threading.Event()

# ---------------------------- Thread-local requests.Session ----------------------------

_thread_local = threading.local()


def get_session() -> requests.Session:
    """One Session per worker thread: avoids shared-session concurrency weirdness."""
    s = getattr(_thread_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": f"MTGArtPicker/{__version__}", "Accept": "application/json"})
        _thread_local.session = s
    return s


# ---------------------------- Logging (project-based) ----------------------------


def setup_project_logging(project_folder: Path) -> Path:
    logs_dir = project_folder / "SOFTWARE LOGS USE TO CHECK FOR ERRORS"
    logs_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_path = logs_dir / f"mtg_art_picker_{ts}.log"

    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)

    root.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(threadName)s - %(message)s")

    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    root.addHandler(fh)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    root.addHandler(ch)

    logging.info("========== MTG ART PICKER START ==========")
    logging.info(f"Version: {__version__}")
    logging.info(f"Project folder: {project_folder}")
    logging.info(f"Log file: {log_path}")

    def handle_exception(exc_type, exc, tb):
        logging.critical("UNHANDLED EXCEPTION", exc_info=(exc_type, exc, tb))
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            pass

    sys.excepthook = handle_exception

    if hasattr(threading, "excepthook"):

        def thread_excepthook(args):
            logging.critical(
                f"UNHANDLED THREAD EXCEPTION in {args.thread.name}",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

        threading.excepthook = thread_excepthook

    return log_path


# ---------------------------- Rate Limiter (API only) ----------------------------


class RateLimiter:
    """Space search starts across UI, pagination and background work."""

    def __init__(self):
        self._lock = threading.Lock()
        self._next = 0.0
        self._blocked = 0.0

    def wait(self):
        with self._lock:
            if self._blocked > time.monotonic():
                raise RuntimeError("Scryfall rate limit. Please wait before retrying.")
            if _STOP.wait(max(0.0, self._next - time.monotonic())):
                raise InterruptedError()
            self._next = time.monotonic() + 0.56

    def pause(self, value):
        with self._lock:
            self._blocked = time.monotonic() + max(32, int(value) if str(value).isdigit() else 32)


API_LIMITER = RateLimiter()


def api_json(url, params=None, search=False):
    for attempt in range(2):
        API_LIMITER.wait()
        try:
            r = get_session().get(url, params=params, timeout=(6, 35))
            if r.status_code == 429:
                API_LIMITER.pause(r.headers.get("Retry-After"))
                raise RuntimeError("Scryfall rate limit. Please wait before retrying.")
            if search and r.status_code == 404:
                return {"data": []}
            if attempt == 0 and r.status_code in (502, 503, 504):
                continue
            r.raise_for_status()
            return r.json()
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise


@contextmanager
def atomic_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(out.name)
    try:
        with out:
            yield out
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path, data):
    with atomic_file(path) as out:
        out.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def fresh(path, age=WEEK):
    try:
        return time.time() - path.stat().st_mtime < age
    except OSError:
        return False


# ---------------------------- Data Models ----------------------------


def safe_filename(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:180]


def cache_key(card: str) -> str:
    safe = safe_filename(card)
    h = hashlib.sha256(card.encode("utf-8")).hexdigest()[:10]
    return f"{safe}_{h}"


def tr(language: str, en: str, zh: str) -> str:
    return zh if language == "zh" else en


def parse_deck_quantities(text: str) -> List[Tuple[int, str]]:
    out: List[Tuple[int, str]] = []
    qty_re = re.compile(r"^\s*(\d+)\s*x?\s+(.+?)\s*$", re.IGNORECASE)
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        m = qty_re.match(line)
        qty = int(m.group(1)) if m else 1
        name = (m.group(2) if m else line).strip()
        name = re.sub(r"\s+\([A-Za-z0-9]{2,8}\)(?:\s+\S+)?\s*$", "", name).strip()
        if name:
            out.append((max(1, qty), name))
    return out


def token_entry(line):
    # Accept quantities on either side of x, without treating 1/1 as a count.
    line = re.sub(r"(?<=\d)\s*/\s*(?=\d)", "/", line)
    tail = re.search(r"\s+\(?[x×]\s*(\d+)\)?$", line, re.I)
    if tail:
        return max(1, int(tail[1])), line[: tail.start()].strip()
    match = re.match(r"^(?:[x×]\s*)?(\d+)\s*(?:[x×]\s*|\s+)(?=\S)", line, re.I)
    qty = max(1, int(match[1])) if match else 1
    line = line[match.end() :].strip() if match else line
    return qty, line


def token_query(text):
    """Normalise legacy queries too. Leave advanced Scryfall terms intact."""
    body = re.sub(r"^(?:(?:type|t|is):token\b\s*)+", "", text.strip(), flags=re.I)
    _, body = token_entry(body)
    body = re.sub(r"\s+\([A-Z0-9]{2,8}\)(?:\s+\d+\w*)?$", "", body)
    body = re.sub(r"\s*\((white|black|red|blue|green|colorless|colourless)\)$", r" \1", body, flags=re.I)
    body = re.sub(r"\b(\d+|\*)\s*/\s*(\d+|\*)(?!\w)", r" pow=\1 tou=\2 ", body)
    body = " ".join(body.split())
    stats = re.findall(r"\b(?:pow|tou)=[\d*]+", body, re.I)
    name = re.sub(r"\b(?:pow|tou)=[\d*]+", "", body, flags=re.I).strip(" ()-,")
    if re.search(r'[:=<>!"|()]|\b(?:or|and)\b', name, re.I):
        return (
            "is:token (" + body + ")"
            if not (body.startswith("(") and body.endswith(")"))
            else "is:token " + body
        )
    name = re.sub(r"\btokens?\b", "", name, flags=re.I).strip(" -–—,")
    ability = re.search(r"\s+with\s+(.+)$", name, re.I)
    if ability:
        stats.append(f'o:"{ability[1]}"')
        name = name[: ability.start()].strip()
    colors = {
        "white": "w",
        "blue": "u",
        "black": "b",
        "red": "r",
        "green": "g",
        "colorless": "c",
        "colourless": "c",
    }
    words = name.split()
    color = ""
    while words and words[0].lower() in colors:
        color += colors[words.pop(0).lower()]
    if len(words) > 1 and words[-1].lower() in colors:
        color += colors[words.pop().lower()]
    if color:
        stats.append("c=" + color)
    name = " ".join(words)
    if name:
        stats.insert(0, f'!"{name}"')
    return "is:token " + " ".join(stats)


def parse_tokens(text):
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//")):
            continue
        qty, label = token_entry(line)
        query = token_query(label)
        if query.strip() != "is:token":
            yield qty, label, query


def parse_token_queries(text):
    return [q for _, _, q in parse_tokens(text)]


def http_get_bytes(url, timeout=30):
    r = get_session().get(url, headers={"Accept": "image/*"}, timeout=(6, timeout))
    r.raise_for_status()
    return r.content


DEFAULT_FILTERS: Dict[str, Any] = {
    "prefer_borderless": False,
    "border": "any",
    "frame_edition": "any",
    "frame_effect": "any",
    "is_full": False,
    "is_hires": False,
    "is_default": False,
    "is_atypical": False,
    "exclude_ub": False,
    "stamp": "any",
}


def normal_name(name):
    return unicodedata.normalize("NFC", name).replace("’", "'").casefold()


class StartDialog(QDialog):
    def __init__(self, parent=None, recent: List[str] = None, ui_language: str = "en"):
        super().__init__(parent)
        self.lang = ui_language if ui_language in ("en", "zh") else "en"
        self.initial_lang = self.lang
        self.lang_explicitly_changed = False
        self.setModal(True)
        self.resize(520, 320)

        self.choice: Optional[Tuple[str, Optional[str]]] = None

        layout = QVBoxLayout(self)

        lang_row = QHBoxLayout()
        self.lang_label = QLabel()
        self.dd_lang = QComboBox()
        self.dd_lang.addItems(["English", "中文"])
        self.dd_lang.setCurrentIndex(1 if self.lang == "zh" else 0)
        lang_row.addWidget(self.lang_label)
        lang_row.addWidget(self.dd_lang)
        lang_row.addStretch(1)
        layout.addLayout(lang_row)

        self.title = QLabel()
        self.title.setFont(QFont("Arial", 12, QFont.Bold))
        layout.addWidget(self.title)

        row = QHBoxLayout()
        self.btn_new = QPushButton()
        self.btn_continue = QPushButton()
        self.btn_browse = QPushButton()
        row.addWidget(self.btn_new)
        row.addWidget(self.btn_continue)
        row.addWidget(self.btn_browse)
        layout.addLayout(row)

        self.recent_label = QLabel()
        layout.addWidget(self.recent_label)
        self.recent_list = QListWidget()
        layout.addWidget(self.recent_list)

        if recent:
            for p in recent[:12]:
                title = read_json(Path(p) / "project.json", {}).get("title", Path(p).name)
                item = QListWidgetItem(f"{title}    ·    {p}")
                item.setData(Qt.UserRole, p)
                self.recent_list.addItem(item)

        self.hint = QLabel()
        self.hint.setStyleSheet("color:#666;")
        layout.addWidget(self.hint)

        self.btn_new.clicked.connect(self.on_new)
        self.btn_continue.clicked.connect(self.on_continue)
        self.btn_browse.clicked.connect(self.on_browse)
        self.recent_list.itemDoubleClicked.connect(self.on_recent_double)
        self.dd_lang.currentIndexChanged.connect(self.on_language_changed)

        self.offline = QCheckBox("Open offline  ·  离线打开")
        layout.addWidget(self.offline)
        self.retranslate_ui()

    def retranslate_ui(self):
        self.setWindowTitle(tr(self.lang, "MTG Art Picker — Start", "万智牌选图器 — 开始"))
        self.lang_label.setText(tr(self.lang, "语言：", "Language:"))
        self.title.setText(tr(self.lang, "Choose an option:", "请选择一个选项："))
        self.btn_new.setText(tr(self.lang, "New Project", "新建项目"))
        self.btn_continue.setText(tr(self.lang, "Continue Project", "继续项目"))
        self.btn_browse.setText(tr(self.lang, "Browse…", "浏览…"))
        self.recent_label.setText(tr(self.lang, "Recent projects:", "最近项目："))
        self.hint.setText(
            tr(
                self.lang,
                "Tip: Project folder stores selections + cache so you can resume anytime.",
                "提示：项目文件夹会保存选择结果和缓存，可随时继续。",
            )
        )

    def on_language_changed(self):
        self.lang = "zh" if self.dd_lang.currentIndex() == 1 else "en"
        self.lang_explicitly_changed = self.lang != self.initial_lang
        self.retranslate_ui()

    def on_new(self):
        self.choice = ("new", None)
        self.accept()

    def on_continue(self):
        item = self.recent_list.currentItem()
        if item:
            self.choice = ("continue", item.data(Qt.UserRole))
            self.accept()
        else:
            QMessageBox.information(
                self,
                tr(self.lang, "Continue", "继续"),
                tr(
                    self.lang,
                    "Select a recent project or use Browse…",
                    "请选择一个最近项目，或点击“浏览…”。",
                ),
            )

    def on_recent_double(self, item: QListWidgetItem):
        self.choice = ("continue", item.data(Qt.UserRole))
        self.accept()

    def on_browse(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr(self.lang, "Select project folder", "选择项目文件夹")
        )
        if folder:
            self.choice = ("browse", folder)
            self.accept()


class NewProjectDialog(QDialog):
    def __init__(self, parent=None, ui_language: str = "en"):
        super().__init__(parent)
        self.lang = ui_language if ui_language in ("en", "zh") else "en"
        self.setWindowTitle(tr(self.lang, "New Project", "新建项目"))
        self.setModal(True)
        self.resize(760, 650)

        self.project_folder: Optional[str] = None
        self.deck_text: str = ""
        self.token_text: str = ""
        self.duplicate_mode: str = "same"

        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText(tr(self.lang, "Choose a project folder…", "选择项目文件夹…"))
        btn_folder = QPushButton(tr(self.lang, "Choose Folder…", "选择文件夹…"))
        row.addWidget(QLabel(tr(self.lang, "Project folder:", "项目文件夹：")))
        row.addWidget(self.folder_edit, 1)
        row.addWidget(btn_folder)
        layout.addLayout(row)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel(tr(self.lang, "Duplicate cards:", "重复卡牌：")))
        self.dd_dupes = QComboBox()
        self.dd_dupes.addItems(
            [
                tr(self.lang, "Use same selected printing for all copies", "所有张数使用同一印刷版本"),
                tr(self.lang, "Select each copy separately", "每一张单独选择印刷版本"),
            ]
        )
        mode_row.addWidget(self.dd_dupes, 1)
        layout.addLayout(mode_row)

        layout.addWidget(
            QLabel(tr(self.lang, "Decklist (paste) OR import from file:", "牌表（粘贴）或从文件导入："))
        )

        import_row = QHBoxLayout()
        self.btn_import = QPushButton(tr(self.lang, "Import Decklist File…", "导入牌表文件…"))
        import_row.addWidget(self.btn_import)
        import_row.addStretch(1)
        layout.addLayout(import_row)

        self.text = QTextEdit()
        self.text.setPlaceholderText(
            tr(
                self.lang,
                "Paste decklist here (one card per line; quantities ok)…",
                "在此粘贴牌表（每行一张，支持数量）…",
            )
        )
        layout.addWidget(self.text, 1)

        layout.addWidget(
            QLabel(
                tr(
                    self.lang,
                    "Token queries (optional, one query per line):",
                    "衍生物查询（可选，每行一个查询）：",
                )
            )
        )
        self.token_box = QTextEdit()
        self.token_box.setPlaceholderText(
            tr(
                self.lang,
                "Food • 2x Treasure • 1/1 white Human",
                "示例：Food、2x Treasure、1/1 white Human",
            )
        )
        self.token_box.setFixedHeight(120)
        layout.addWidget(self.token_box)

        token_help = QLabel(
            tr(
                self.lang,
                "One token per line. Add a count or power/toughness if needed. Advanced Scryfall searches also work.",
                "每行一种衍生物，可写数量、力量/防御力，也支持 Scryfall 高级搜索。",
            )
        )
        token_help.setWordWrap(True)
        token_help.setStyleSheet("color:#666;")
        layout.addWidget(token_help)

        btns = QHBoxLayout()
        btn_ok = QPushButton(tr(self.lang, "Create Project", "创建项目"))
        btn_cancel = QPushButton(tr(self.lang, "Cancel", "取消"))
        btns.addStretch(1)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)

        btn_folder.clicked.connect(self.choose_folder)
        self.btn_import.clicked.connect(self.import_file)
        btn_cancel.clicked.connect(self.reject)
        btn_ok.clicked.connect(self.on_ok)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr(self.lang, "Choose project folder", "选择项目文件夹")
        )
        if folder:
            self.folder_edit.setText(folder)

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr(self.lang, "Import decklist file", "导入牌表文件"),
            "",
            "Text files (*.txt *.csv);;All files (*.*)",
        )
        if not path:
            return
        txt = import_text(path)
        self.text.setPlainText(txt)

    def on_ok(self):
        folder = self.folder_edit.text().strip()
        if not folder:
            QMessageBox.warning(
                self,
                tr(self.lang, "Missing folder", "缺少文件夹"),
                tr(self.lang, "Please choose a project folder.", "请选择项目文件夹。"),
            )
            return

        deck_text = self.text.toPlainText().strip()
        token_text = self.token_box.toPlainText().strip()
        if not deck_text and not token_text:
            QMessageBox.warning(
                self,
                tr(self.lang, "Missing input", "缺少输入"),
                tr(
                    self.lang,
                    "Please paste a decklist and/or token queries.",
                    "请粘贴牌表和/或衍生物查询。",
                ),
            )
            return

        self.project_folder = folder
        self.deck_text = deck_text
        self.token_text = token_text
        self.duplicate_mode = "different" if self.dd_dupes.currentIndex() == 1 else "same"
        self.accept()


def update_recent_projects(settings: QSettings, folder: str):
    rec = settings.value("recent_projects", [])
    if not isinstance(rec, list):
        rec = []
    rec = [p for p in rec if p != folder]
    rec.insert(0, folder)
    settings.setValue("recent_projects", rec[:15])


STYLES = ["Borderless", "Full art", "Extended art", "Showcase", "Traditional frame", "Latest release"]
OUT = "DOWNLOADED IMAGES HERE"
DEFAULT_OPTIONS = dict(
    workers=4,
    format="PNG",
    pattern="{name} [{set} {number}]",
    margin=6.0,
    bleed=1.5,
    pdf=False,
    gallery=True,
    duplex=True,
    quality=95,
)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return default


def digest(data):
    return hashlib.sha256(data).hexdigest()


def import_text(path):
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    if path.lower().endswith(".csv"):
        rows = csv.DictReader(io.StringIO(text))
        fields = {f.strip().lower(): f for f in rows.fieldnames or []}
        name = fields.get("name") or fields.get("card name") or fields.get("card")
        qty = fields.get("quantity") or fields.get("qty") or fields.get("count")
        if name:
            return "\n".join(f"{r.get(qty) or 1} {r[name]}" for r in rows if r.get(name))
    return text


def queries_for_deck(text):
    entries = {}
    for count, name in parse_deck_quantities(text):
        name = re.sub(r"\s+\[[^\]]+]\s*$", "", name).strip()
        if not name or name.lower().rstrip(":") in {
            "deck",
            "sideboard",
            "commander",
            "commanders",
            "maybeboard",
            "mainboard",
            "tokens",
        }:
            continue
        key = normal_name(name)
        if key not in entries:
            entries[key] = [0, name]
        entries[key][0] += count
    return list(entries.values())


def token_search(label):
    label = label.strip()
    if label.lower().startswith("aid:"):
        return '!"' + label[4:].strip().replace('"', "") + '"'
    if label.lower().startswith("query:"):
        return label[6:].strip()
    if label.lower() in (
        "the ring",
        "the ring tempts you",
        "city's blessing",
        "the monarch",
        "the initiative",
        "day // night",
    ) or label.lower().endswith(" emblem"):
        return '!"' + label.replace('"', "") + '"'
    return token_query(label)


def row(label, qty=1, token=False, query=None):
    return dict(label=label, qty=qty, token=token, q=query or (token_search(label) if token else label))


def identity(p):
    return (p.get("set", "").upper(), str(p.get("collector", "")))


def same(a, b):
    return identity(a) == identity(b)


def selection_from_old(o, label):
    if "faces" in o:
        return o
    return dict(
        o, name=label, faces=[dict(name=label, png=o.get("png_url"), large=o.get("large_url"))], legacy=True
    )


def face_url(f, kind="normal"):
    return f.get(kind) or f.get("normal") or f.get("large") or f.get("png") or f.get("small") or ""


def printing(c):
    raw = [c] if c.get("image_uris") else c.get("card_faces") or [c]
    faces = []
    for f in raw:
        imgs = f.get("image_uris") or {}
        faces.append(
            dict(
                name=f.get("name", c["name"]),
                art=f.get("illustration_id"),
                **{k: imgs.get(k) for k in ("small", "normal", "large", "png")},
            )
        )
    effects = c.get("frame_effects") or []
    looks = []
    if c.get("border_color") == "borderless":
        looks.append(STYLES[0])
    if c.get("full_art"):
        looks.append(STYLES[1])
    if "extendedart" in effects:
        looks.append(STYLES[2])
    if "showcase" in effects:
        looks.append(STYLES[3])
    if (
        not looks
        and c.get("frame") in ("1993", "1997", "2003", "2015")
        and c.get("border_color") in ("white", "black")
    ):
        looks.append(STYLES[4])
    typ = c.get("layout", "normal")
    text = "\n".join(x.get("oracle_text", "") or "" for x in [c] + (c.get("card_faces") or []))
    parts = []
    if typ not in ("token", "double_faced_token", "emblem", "art_series"):
        for a in c.get("all_parts", []) or []:
            if a.get("component") == "token" or (a.get("type_line", "") or "").startswith(
                ("Emblem", "Dungeon")
            ):
                parts.append([a["name"], a.get("type_line", "") or ""])
    return dict(
        name=c["name"],
        set=c["set"].upper(),
        set_name=c.get("set_name") or c["set"].upper(),
        collector=str(c["collector_number"]),
        released_at=c.get("released_at", ""),
        scryfall_uri=c.get("scryfall_uri", ""),
        faces=faces,
        styles=looks,
        status=c.get("image_status", "unknown"),
        digital=c.get("digital", False),
        layout=typ,
        frame=c.get("frame"),
        effects=effects,
        stamp=c.get("security_stamp"),
        border=c.get("border_color"),
        hi=c.get("highres_image"),
        default=not c.get("promo")
        and not c.get("variation")
        and not c.get("boosterfun")
        and "boosterfun" not in (c.get("promo_types") or [])
        and typ != "art_series",
        ub=c.get("security_stamp") == "triangle"
        or "universesbeyond" in effects
        or "universesbeyond" in (c.get("promo_types") or []),
        text=text,
        parts=parts,
        png_url=faces[0].get("png"),
        large_url=faces[0].get("large"),
    )


def prefer(prints, sets, styles, hide):
    ranks = {c: i for i, c in enumerate(sets)}

    def key(p):
        date = -int((p.get("released_at") or "0000-00-00").replace("-", ""))
        return (
            ranks.get(p["set"], len(sets)),
            *(date if k == STYLES[-1] else int(k not in p.get("styles", [])) for k in styles),
            date,
            p["set"],
            p["collector"],
        )

    ranked = sorted(prints, key=key)
    if not hide:
        return ranked
    seen = set()
    result = []
    for p in ranked:
        ids = tuple(f.get("art") for f in p["faces"])
        if all(ids) and ids in seen:
            continue
        seen.add(ids)
        result.append(p)
    return result


def passes(p, f):
    for key, field in [("border", "border"), ("frame_edition", "frame"), ("stamp", "stamp")]:
        if f.get(key, "any") != "any" and f[key] != p.get(field):
            return False
    if f.get("frame_effect", "any") != "any" and f["frame_effect"] not in p.get("effects", []):
        return False
    return not any(
        [
            f.get("is_full") and "Full art" not in p.get("styles", []),
            f.get("is_hires") and not p.get("hi"),
            f.get("is_default") and not p.get("default"),
            f.get("is_atypical") and p.get("default"),
            f.get("exclude_ub") and p.get("ub"),
        ]
    )


def view_list(project, data, all_prints=False):
    prints = data.get("prints", [])
    warning = data.get("warning", "")
    visible = prints if all_prints else [p for p in prints if passes(p, project.filters)]
    if prints and not visible:
        warning += "  ⚠ Filters blocked every match. Showing unfiltered results for this entry."
        visible = prints
    ranks = project.sets
    if data.get("token") and project.match_tokens:
        # Explicit token-set choices take precedence over inferred companion sets.
        ranks = ranks + ["T" + code for code in project.sets if "T" + code not in project.sets]
    ranked = prefer(visible, ranks, project.styles, project.hide and not all_prints)
    return ranked, warning.strip(), len(visible) - len(ranked)


def detect(prints):
    # Use printing relationships first. Oracle text supplies stats, keywords and common aids.
    found = {}
    for p in prints:
        if p.get("layout") in ("art_series", "token", "double_faced_token", "emblem", "dungeon"):
            continue
        text = p.get("text", "")
        parts = {n: t for n, t in p.get("parts", [])}
        for n in (
            "Food",
            "Treasure",
            "Clue",
            "Blood",
            "Map",
            "Powerstone",
            "Gold",
            "Junk",
            "Shard",
            "Incubator",
        ):
            if re.search(r"\bcreate\b[^.\n]{0,90}\b" + n + r"\s+tokens?\b", text, re.I):
                parts.setdefault(n, "Token")
        if re.search(r"\binvestigate\b", text, re.I):
            parts.setdefault("Clue", "Token")
        if re.search(r"\bpopulate\b|(?:token.{0,40}copy|copy.{0,30}token)", text, re.I):
            parts.setdefault("Copy", "Token")
        for match in re.finditer(
            r"(\d+/\d+)\s+((?:(?:white|black|green|blue|red|colorless)\s+)?[A-Z][\w'-]*(?: [A-Z][\w'-]*)*) (?:artifact )?creature tokens?",
            text,
        ):
            n = match[2].split(" ", 1)[-1] if match[2][0].islower() else match[2]
            parts.setdefault(n, "Token")
        for n, typ in parts.items():
            if typ.startswith(("Emblem", "Dungeon")):
                aid = n.split(" // ")[0]
                found[aid] = "Aid: " + aid
                continue
            if n not in found:
                found[n] = n
            m = re.search(
                r"(\d+/\d+)\s+(?:(white|blue|black|red|green|colorless)\s+)?"
                + re.escape(n)
                + r"\s+(?:artifact )?creature tokens?(?: with (flying|lifelink|haste|deathtouch|vigilance|trample|menace|reach))?",
                text,
                re.I,
            )
            if m:
                found[n] = " ".join(x for x in (m[1], m[2], n, "with " + m[3] if m[3] else "") if x)
        for pattern, n in [
            ("the Ring tempts", "The Ring"),
            ("the monarch", "The Monarch"),
            ("the initiative", "The Initiative"),
            ("daybound|nightbound", "Day // Night"),
            ("ascend|city.s blessing", "City's Blessing"),
        ]:
            if re.search(pattern, text, re.I):
                found[n] = "Aid: " + n
    return set(found.values())


def pairings(items):
    # Balance quantities. Players still need to check whether both sides may be in play.
    todo = {k: qty for k, qty in items.items() if qty > 0}
    out = Counter()
    while len(todo) > 1:
        a, b = sorted(todo, key=lambda k: -todo[k])[:2]
        out[tuple(sorted((a, b)))] += 1
        for k in (a, b):
            todo[k] -= 1
            if not todo[k]:
                del todo[k]
    return [f"{n} × {a}  ↔  {b}" for (a, b), n in out.items()] + [
        f"{n} × {a}  ·  single" for a, n in todo.items()
    ]


def output_bytes(image, fmt, quality=95):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    if not image.save(buf, fmt, quality if fmt == "JPEG" else -1):
        raise ValueError("Cannot encode " + fmt)
    return bytes(buf.data())


def project_files(folder):
    return (folder / "project.json").exists() or (folder / "selections.json").exists()


class Project:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.title = self.folder.name
        self.lang = "en"
        self.rows = []
        self.index = 0
        self.styles = STYLES.copy()
        self.sets = []
        self.hide = True
        self.owned = []
        self.options = DEFAULT_OPTIONS.copy()
        self.filters = DEFAULT_FILTERS.copy()
        self.offline = False
        self.reuse = True
        self.preload = 4
        self.limit = 1500
        self.separate = False
        self.match_tokens = True
        self.alternates = {}
        self.history = {}
        self.recent = []
        self.cache = self.folder / "cache"
        self.dbpath = self.cache / "picker.sqlite3"
        self.lock = threading.RLock()
        self.locks = defaultdict(threading.Lock)
        self.legacy = {}
        self.generation = 0
        self.db_init()

    def db_init(self):
        self.cache.mkdir(exist_ok=True)
        with self.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY, stamp REAL, body BLOB)")

    @contextmanager
    def db(self):
        with self.lock:
            conn = sqlite3.connect(self.dbpath, timeout=10)
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def cached(self, key, stale=False):
        with self.db() as db:
            r = db.execute("SELECT stamp,body FROM results WHERE key=?", (key,)).fetchone()
        if r and (stale or self.offline or time.time() - r[0] < WEEK):
            try:
                return json.loads(zlib.decompress(r[1]))
            except (ValueError, zlib.error):
                pass
        return None

    def put(self, key, obj):
        compressed = zlib.compress(json.dumps(obj, ensure_ascii=False).encode(), 2)
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO results VALUES(?,?,?)", (key, time.time(), compressed))

    def save(self, folder=None, title=None):
        base = folder or self.folder
        keys = (
            "styles",
            "hide",
            "owned",
            "options",
            "filters",
            "offline",
            "reuse",
            "preload",
            "limit",
            "separate",
            "history",
            "match_tokens",
        )
        data = {k: getattr(self, k) for k in keys}
        data.update(
            version=3,
            title=title or self.title,
            preferred_sets=self.sets,
            ui_language=self.lang,
            current_index=self.index,
            rows=self.rows,
        )
        names = []
        sel = {}
        queries = {}
        qty = {}
        for i, r in enumerate(self.rows):
            label = ("Token " + str(i + 1) + ": " if r["token"] else "") + r["label"]
            if label in queries:
                label += f" [{i + 1}]"
            names.append(label)
            queries[label] = r["q"]
            qty[label] = r["qty"]
            if r.get("pick"):
                sel[label] = r["pick"]
        data.update(deck=names, card_query=queries, card_qty=qty)
        write_json(base / "project.json", data)
        write_json(base / "selections.json", sel)

    def load(self):
        obj = json.loads((self.folder / "project.json").read_text("utf-8-sig"))
        self.title = obj.get("title", self.title)
        self.lang = obj.get("ui_language", "en")
        self.sets = list(dict.fromkeys(x.upper() for x in obj.get("preferred_sets", [])))
        self.filters.update(obj.get("filters") or {})
        self.options.update(obj.get("options") or {})
        if "rows" in obj:
            self.rows = obj["rows"]
            for k in (
                "styles",
                "hide",
                "owned",
                "offline",
                "reuse",
                "preload",
                "limit",
                "separate",
                "history",
                "match_tokens",
            ):
                if k in obj:
                    setattr(self, k, obj[k])
        else:
            sel = (
                json.loads((self.folder / "selections.json").read_text("utf-8-sig"))
                if (self.folder / "selections.json").exists()
                else {}
            )
            for name in obj.get("deck", []):
                q = obj.get("card_query", {}).get(name, name)
                tok = q.lower().startswith(("type:token", "is:token", "t:token")) or name.startswith(
                    "Token Query "
                )
                if tok and not q.startswith("is:token"):
                    q = token_search(q)
                label = re.sub(r"^Token(?: Query)? \d+:\s*", "", name) if tok else q
                if re.search(r" \[\d+/\d+]$", name):
                    self.separate = True
                r = row(label, int(obj.get("card_qty", {}).get(name, 1)), tok, q)
                if tok and re.search(r" \[\d+/\d+\]$", label):
                    r["label"] = re.sub(r" \[\d+/\d+\]$", "", label)
                if name in sel:
                    r["pick"] = selection_from_old(sel[name], label)
                self.rows.append(r)
            # Preserve the original 2.x files once on migration.
            for name in ("project.json", "selections.json"):
                a = self.folder / name
                b = self.folder / (name + ".v2.bak")
                if a.exists() and not b.exists():
                    shutil.copyfile(a, b)
        self.index = max(0, min(len(self.rows) - 1, int(obj.get("current_index", 0))))

    def replace_cards(self, text, separate):
        entries = queries_for_deck(text)
        remaining = [r for r in self.rows if r["token"]]
        new = []
        aliases = {
            normal_name(r["pick"]["name"]): r["q"] for r in self.rows if not r["token"] and r.get("pick")
        }
        for qty, label in entries:
            label = aliases.get(normal_name(label), label)
            for i in range(qty if separate else 1):
                new.append(row(label, 1 if separate else qty))
        self.merge(new + remaining)
        self.separate = separate

    def merge(self, new):
        old = defaultdict(list)
        for r in self.rows:
            old[(r["token"], normal_name(r["q"]))].append(r)
        for key, group in old.items():
            for i, r in enumerate(group):
                if r.get("pick"):
                    self.history[json.dumps([*key, i])] = r["pick"]
        seen = Counter()
        for r in new:
            key = (r["token"], normal_name(r["q"]))
            i = seen[key]
            seen[key] += 1
            if i < len(old[key]):
                pick = old[key][i].get("pick")
            else:
                pick = self.history.get(json.dumps([*key, i]))
            if pick:
                r["pick"] = pick
        # Keep history only for entries no longer active. Clearing a pick is permanent.
        for key, count in seen.items():
            for i in range(count):
                self.history.pop(json.dumps([*key, i]), None)
        self.rows = new
        self.index = max(0, min(self.index, len(new) - 1))

    def read_older(self, q):
        meta = self.cache / "meta"
        out = []
        if not meta.exists():
            return
        for f in [
            meta / ("v21_" + digest((q + "|ALL").encode()) + ".json"),
            *meta.glob(cache_key(q) + "__*.json"),
        ]:
            for i, p in enumerate(read_json(f, [])):
                if not p.get("image_normal"):
                    continue
                if not f.name.startswith("v21"):
                    for kind in ("normal", "small"):
                        self.legacy[p.get("image_" + kind)] = self.cache / kind / f"{f.stem}__{i}.img"
                image = {k: p.get("image_" + k) for k in ["small", "normal", "png", "large"]}
                out.append(
                    dict(
                        name=p.get("name") or q,
                        set=p["set_code"],
                        set_name=p["set_name"],
                        collector=p["collector_number"],
                        released_at=p["released_at"],
                        scryfall_uri=p.get("scryfall_uri"),
                        faces=[dict(name=q, **image)],
                        legacy=True,
                        png_url=image["png"],
                        large_url=image["large"],
                    )
                )
            if out:
                return dict(
                    prints=out, warning="Older cache. Go online to load missing face, style and token data."
                )

    def image_path(self, url):
        return self.cache / "images" / (digest(url.encode()) + ".img")

    def candidates(self, url):
        path = self.image_path(url)
        yield path
        if url in self.legacy:
            yield self.legacy[url]
        if self.reuse:
            for root in self.recent:
                if root != self.folder and (root / "project.json").is_file():
                    yield root / "cache" / "images" / path.name

    def register_faces(self, prints):
        for p in prints:
            for face in p["faces"]:
                urls = [face[k] for k in ("png", "large", "normal", "small") if face.get(k)]
                for u in urls:
                    self.alternates[u] = [alt for alt in urls if alt != u]

    def load_image(self, url, network=False):
        if not url:
            raise ValueError("Scryfall has no image for this face.")
        current = self.image_path(url)
        if network:
            if self.offline:
                raise ValueError("Offline · image not cached")
            data = http_get_bytes(url, 22)
            img = QImage.fromData(data)
            if img.isNull():
                raise ValueError("Invalid image")
        else:
            for path in self.candidates(url):
                try:
                    data = path.read_bytes()
                    img = QImage.fromData(data)
                    if not img.isNull():
                        if path == current:
                            return img
                        break
                except OSError:
                    continue
            else:
                # Never write a low-resolution fallback to the path of a full-resolution file.
                if self.offline:
                    for alt in self.alternates.get(url, []):
                        for other in self.candidates(alt):
                            try:
                                img = QImage.fromData(other.read_bytes())
                                if not img.isNull():
                                    return img
                            except OSError:
                                pass
                return None
        try:
            with atomic_file(current) as f:
                f.write(data)
        except OSError:
            logging.warning("Could not cache image")
        return img

    def trim(self, clear=False):
        paths = []
        for d in ("images", "small", "normal"):
            for f in (self.cache / d).glob("*.img"):
                try:
                    if not f.is_symlink():
                        st = f.stat()
                        paths.append((st.st_mtime, st.st_size, f))
                except OSError:
                    pass
        total = sum(x[1] for x in paths)
        limit = 0 if clear else self.limit * 1024**2
        for _, size, path in sorted(paths):
            if total <= limit:
                break
            try:
                path.unlink()
                total -= size
            except OSError:
                pass
        return total

    def duplicate(self, path):
        if project_files(path):
            raise ValueError("Destination already contains a project.")
        path.mkdir(parents=True, exist_ok=True)
        self.save(path, path.name)
        (path / "cache").mkdir(exist_ok=True)
        with self.db() as src:
            dest = sqlite3.connect(path / "cache" / "picker.sqlite3")
            try:
                src.backup(dest)
            finally:
                dest.close()

    def lookup(self, q, tok, force=False):
        with self.locks[q]:
            old = self.cached(q, True)
            if not force and old:
                with self.db() as db:
                    stamp = db.execute("SELECT stamp FROM results WHERE key=?", (q,)).fetchone()
                if self.offline or (stamp and time.time() - stamp[0] < WEEK):
                    return old
            legacy = self.read_older(q) if not old else None
            if self.offline:
                return (
                    old
                    or legacy
                    or dict(prints=[], warning="Offline · no cached result. Reconnect and press R.")
                )
            try:
                data = live_lookup(q, tok)
                if data["prints"]:
                    self.put(q, data)
                return data
            except Exception:
                if old or legacy:
                    return dict(old or legacy, warning="Network unavailable. Showing cached results.")
                raise


def search(q):
    params = {"q": q, "unique": "prints", "order": "released", "dir": "desc", "include_extras": "true"}
    url = SCRYFALL_SEARCH
    out = []
    while url:
        data = api_json(url, params, search=True)
        out.extend(printing(c) for c in data["data"])
        url = data.get("next_page") if data.get("has_more") else None
        params = None
    return out


def live_lookup(q, tok):
    exact = lambda name: '!"' + name.replace('"', r"\"") + '"'
    if tok:
        if q.strip() in ("is:token", ""):
            return dict(prints=[], warning="Enter a token name or query in Token manager.")
        prints = search(q)
        if prints:
            return dict(prints=prints)
        m = re.match(r'^is:token !"([^"]+)"', q)
        if m:
            for alternative in dict.fromkeys(
                ["is:token " + exact(m[1]), 'is:token "' + m[1] + '"', exact(m[1])]
            ):
                if alternative == q:
                    continue
                hits = search(alternative)
                if hits:
                    return dict(
                        prints=hits,
                        warning="⚠ Token details relaxed. Verify the name, stats and abilities before choosing.",
                        approx=True,
                    )
        return dict(prints=[], warning="No token found. Press T to edit this search.")
    hits = search(exact(q))
    if hits:
        return dict(prints=hits)
    match = api_json("https://api.scryfall.com/cards/named", {"fuzzy": q}, search=True)
    name = match.get("name")
    if not name:
        try:
            choices = api_json(
                "https://api.scryfall.com/cards/autocomplete", {"q": q[: max(3, len(q) // 2)]}
            ).get("data", [])
            name = next(iter(difflib.get_close_matches(q, choices, 1, 0.55)), None)
        except requests.RequestException:
            pass
    if name:
        hits = search(exact(name))
        if hits:
            return dict(
                prints=hits, warning=f"⚠ No exact match for {q}. Closest result: {name}.", approx=True
            )
    return dict(prints=[], warning="No reliable match. Edit the name in Deck or press R to retry.")


def bulk(project, queries, valid):
    path = project.cache / "default-cards.jsonl.gz"
    if not fresh(path) and not project.offline:
        info = api_json("https://api.scryfall.com/bulk-data/default_cards")
        with get_session().get(
            info["jsonl_download_uri"],
            stream=True,
            headers={"Accept": "*/*", "Accept-Encoding": "identity"},
            timeout=(7, 45),
        ) as res:
            res.raise_for_status()
            with atomic_file(path) as f:
                for chunk in res.iter_content(262144):
                    if not valid():
                        raise InterruptedError()
                    f.write(chunk)
                if info.get("compressed_size") and f.tell() != info["compressed_size"]:
                    raise ValueError("Incomplete bulk catalogue")
    wanted = defaultdict(list)
    for q in queries:
        wanted[normal_name(q)].append(q)
    result = defaultdict(list)
    names = set()
    with gzip.open(path, "rb") as src:
        for line in src:
            if not valid():
                raise InterruptedError()
            if not line.strip():
                continue
            c = json.loads(line)
            name = c["name"]
            names.add(name)
            for k in {normal_name(x) for x in (name, *name.split(" // "))}:
                if k in wanted:
                    for q in wanted[k]:
                        result[q].append(printing(c))
    for q in queries:
        if not valid():
            raise InterruptedError()
        if result.get(q):
            with project.locks[q]:
                project.put(q, dict(prints=result[q]))
        elif project.offline:
            guesses = difflib.get_close_matches(q, names, 1, 0.70)
            if guesses and guesses[0] != q:
                match = project.cached(guesses[0], True)
                if match:
                    project.put(
                        q, dict(match, warning="⚠ Approximate offline match: " + guesses[0], approx=True)
                    )


# Export state survives deletion of the working cache. Hashes are verified on resume.
def safe_template(pattern, values):
    for _, key, spec, conv in string.Formatter().parse(pattern):
        if key is not None and (key not in values or spec or conv):
            raise ValueError("Unknown filename field: " + key)
    name = safe_filename(pattern.format(**values)).strip(" .")[:135]
    if not name:
        raise ValueError("A filename is required.")
    if name.split(".")[0].upper() in {
        "CON",
        "NUL",
        "PRN",
        "AUX",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = "_" + name
    return name


def source_image(data):
    if not (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        and data.endswith(b"IEND\xaeB\x60\x82")
        or data.startswith(b"\xff\xd8")
        and data.endswith(b"\xff\xd9")
    ):
        raise ValueError("Incomplete or non-image data")
    img = QImage.fromData(data)
    if img.isNull() or min(img.size().width(), img.size().height()) < 10:
        raise ValueError("Image failed verification")
    return img


def save_bytes(path, data):
    with atomic_file(path) as f:
        f.write(data)


def acquire(project, url, cancel):
    final = project.image_path(url)
    with project.locks["file:" + url]:
        for path in project.candidates(url):
            try:
                data = path.read_bytes()
                return data, source_image(data)
            except (OSError, ValueError):
                pass
        if project.offline:
            raise ValueError("Offline. No cached original.")
        partial = project.cache / "partial" / (digest(url.encode()) + ".part")
        partial.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(3):
            if cancel.is_set():
                raise InterruptedError()
            try:
                offset = partial.stat().st_size if partial.exists() else 0
                headers = {"Accept": "image/*", "Accept-Encoding": "identity"}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                with get_session().get(url, headers=headers, stream=True, timeout=(7, 35)) as res:
                    if res.status_code == 416:
                        partial.unlink(missing_ok=True)
                        continue
                    res.raise_for_status()
                    if res.status_code == 206:
                        if not res.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                            raise ValueError("Unexpected byte range")
                    else:
                        offset = 0
                    with partial.open("ab" if offset else "wb") as out:
                        for chunk in res.iter_content(65536):
                            if cancel.is_set():
                                raise InterruptedError()
                            out.write(chunk)
                    total = res.headers.get("Content-Length")
                    if (
                        total
                        and not res.headers.get("Content-Encoding")
                        and partial.stat().st_size != offset + int(total)
                    ):
                        raise ValueError("Short transfer")
                data = partial.read_bytes()
                img = source_image(data)
                final.parent.mkdir(exist_ok=True)
                os.replace(partial, final)
                return data, img
            except requests.HTTPError as e:
                if e.response.status_code < 500 or attempt == 2:
                    raise
            except ValueError:
                partial.unlink(missing_ok=True)
                if attempt == 2:
                    raise
            except requests.RequestException:
                if attempt == 2:
                    raise
            cancel.wait(0.5 * (attempt + 1))
        raise ValueError("Failed to resume")


def export_plan(rows, opts, root):
    jobs = []
    missing = []
    used = set()
    for index, r in enumerate(rows, 1):
        p = r.get("pick")
        if not p:
            missing.append([r["label"], "Not selected"])
            continue
        for n in range(1, r["qty"] + 1):
            for side, face in enumerate(p["faces"]):
                sub = Path("Tokens" if r["token"] else "Cards")
                if side:
                    sub /= "Backs"
                fmt = opts["format"]
                ext = ".png" if fmt == "PNG" else ".jpg"
                values = dict(
                    name=face.get("name") or r["label"],
                    set=p["set"],
                    set_name=p.get("set_name", ""),
                    number=p["collector"],
                    index=index,
                    copy=n,
                    face="Back" if side else "Front",
                )
                stem = safe_template(opts["pattern"], values)
                if r["qty"] > 1 and "{copy}" not in opts["pattern"]:
                    stem += f" ({n})"
                rel = sub / (stem + ext)
                i = 1
                while str(rel).casefold() in used:
                    i += 1
                    rel = sub / (stem + f" - {i}" + ext)
                used.add(str(rel).casefold())
                urls = list(
                    dict.fromkeys(
                        face.get(k)
                        for k in (
                            ["png", "large", "normal"] if fmt == "PNG" else ["large", "png", "normal"]
                        )
                        if face.get(k)
                    )
                )
                jobs.append(
                    dict(
                        key=(index, n),
                        side=side,
                        token=r["token"],
                        path=rel.as_posix(),
                        label=values["name"],
                        urls=urls,
                        fmt=fmt,
                        quality=opts["quality"],
                        set_name=p.get("set_name", ""),
                        status=p.get("status", "unknown"),
                    )
                )
    return jobs, missing


def export_one(pr, job, root, old, cancel):
    if cancel.is_set():
        raise InterruptedError()
    path = root / job["path"]
    if root.resolve() not in path.resolve().parents:
        raise ValueError("Unsafe export path")
    stamp = digest(json.dumps([job["urls"], job["fmt"], job["quality"]]).encode())
    if path.exists() and old.get("source") == stamp:
        try:
            data = path.read_bytes()
            if digest(data) == old["hash"]:
                source_image(data)
                return old
        except (KeyError, OSError, ValueError):
            pass
    if path.exists() and not old:
        raise ValueError("Untracked file already exists. Change your filename pattern.")
    if not job["urls"]:
        raise ValueError("No original available")
    error = ""
    for url in job["urls"]:
        try:
            raw, img = acquire(pr, url, cancel)
            break
        except InterruptedError:
            raise
        except Exception as e:
            error = str(e)
    else:
        raise ValueError(error)
    data = (
        raw
        if job["fmt"] == "PNG" and raw.startswith(b"\x89PNG")
        else output_bytes(img, job["fmt"], job["quality"])
    )
    source_image(data)
    save_bytes(path, data)
    if digest(path.read_bytes()) != digest(data):
        raise ValueError("Saved file failed verification")
    return dict(
        source=stamp,
        hash=digest(data),
        url=url,
        size=f"{img.width()}×{img.height()}",
        fallback=url != job["urls"][0],
    )


def make_pdf(root, jobs, options, cancel):
    # A4 at 300 dpi. Each cut box is 63 × 88 mm. Duplicate the edge around
    # the cut box to form bleed, keeping the artwork inside the trim size.
    margin = options["margin"]
    bleed = options["bleed"]
    sw, sh = 63 + 2 * bleed, 88 + 2 * bleed
    cols, rows = int((210 - 2 * margin) // sw), int((297 - 2 * margin) // sh)
    if min(cols, rows) < 1:
        raise ValueError("Margins leave no space for a card")
    groups = defaultdict(dict)
    for job in jobs:
        groups[job["key"]][job["side"]] = root / job["path"]
    entries = list(groups.values())
    if not entries:
        return
    temp = root / "sheets.partial.pdf"
    writer = QPdfWriter(str(temp))
    writer.setPageSize(QPageSize(QPageSize.A4))
    from PySide6.QtCore import QMarginsF

    writer.setPageMargins(QMarginsF(0, 0, 0, 0))
    writer.setResolution(300)
    painter = QPainter(writer)
    if not painter.isActive():
        raise ValueError("Cannot create PDF")
    scale = 300 / 25.4
    first = True
    try:
        if not options["duplex"]:
            entries = [{0: d[i]} for d in entries for i in sorted(d)]
        for start in range(0, len(entries), cols * rows):
            batch = entries[start : start + cols * rows]
            for side in [0, 1] if options["duplex"] and any(1 in d for d in entries) else [0]:
                if not first:
                    writer.newPage()
                first = False
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.setPen(QColor("#717171"))
                for i, both in enumerate(batch):
                    if cancel.is_set():
                        raise InterruptedError()
                    col = i % cols if side == 0 else cols - 1 - i % cols
                    x = (210 - cols * sw) / 2 + col * sw + bleed
                    y = (297 - rows * sh) / 2 + (i // cols) * sh + bleed
                    if side not in both:
                        continue
                    im = QImage(str(both[side]))
                    if im.isNull():
                        raise ValueError("Image unavailable for printing")

                    def draw(l, t, w, h, src):
                        painter.drawImage(QRectF(l * scale, t * scale, w * scale, h * scale), im, src)

                    if bleed:
                        xs = [
                            (x - bleed, bleed, 0, 1),
                            (x, 63, 0, im.width()),
                            (x + 63, bleed, im.width() - 1, 1),
                        ]
                        ys = [
                            (y - bleed, bleed, 0, 1),
                            (y, 88, 0, im.height()),
                            (y + 88, bleed, im.height() - 1, 1),
                        ]
                        for l, w, u, du in xs:
                            for t, h, v, dv in ys:
                                draw(l, t, w, h, QRectF(u, v, du, dv))
                    else:
                        draw(x, y, 63, 88, QRectF(im.rect()))
                    painter.drawRect(QRectF(x * scale, y * scale, 63 * scale, 88 * scale))
                    for a in (x, x + 63):
                        for b in (y, y + 88):
                            px, py = round(a * scale), round(b * scale)
                            painter.drawLine(px, py, px + (-10 if a == x else 10), py)
                            painter.drawLine(px, py, px, py + (-10 if b == y else 10))
    finally:
        painter.end()
        painter = None
        del writer
    os.replace(temp, root / "Print sheets.pdf")


def deck_files(root, rows):
    for tok, filename in [(False, "Decklist.txt"), (True, "Tokens.txt")]:
        lines = []
        for r in rows:
            if bool(r["token"]) != tok or not r.get("pick"):
                continue
            p = r["pick"]
            lines.append(f"{r['qty']} {p['name']} ({p['set']}) {p['collector']}")
        save_bytes(root / filename, ("\n".join(lines) + "\n").encode())


def export_project(pr, rows, opts, cancel, progress):
    root = pr.folder / OUT
    root.mkdir(exist_ok=True)
    jobs, missing = export_plan(rows, opts, root)
    manifest_file = root / "verified.json"
    manifest = read_json(manifest_file, {})
    success = set()
    deck_files(root, rows)
    with ThreadPoolExecutor(opts["workers"]) as pool:
        futures = {
            pool.submit(export_one, pr, j, root, manifest.get(j["path"], {}), cancel): j for j in jobs
        }
        for i, future in enumerate(as_completed(futures), 1):
            job = futures[future]
            key = job["path"]
            try:
                record = future.result()
                manifest[key] = record
                success.add(key)
                write_json(manifest_file, manifest)
            except InterruptedError:
                pass
            except Exception as e:
                missing.append([key, str(e)])
            progress(i, len(jobs))
    if cancel.is_set():
        return "Stopped. Run Download again to resume verified files and partial transfers."
    good = [j for j in jobs if j["path"] in success]
    if opts["gallery"]:
        from urllib.parse import quote

        gallery = [
            '<!doctype html><meta charset="utf-8"><title>Selected art</title><style>body{background:#101c27;color:white;font:15px system-ui;margin:3%}main{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:20px}figure{margin:0}img{width:100%;border-radius:10px}small{display:block;color:#bad3ec}</style><h1>'
            + html.escape(pr.title)
            + "</h1><main>"
        ]
        for j in good:
            url = quote(j["path"])
            caption = html.escape(j["label"])
            detail = html.escape(j["set_name"] + " · " + manifest[j["path"]]["size"])
            gallery.append(
                f'<figure><a href="{url}"><img loading="lazy" src="{url}" alt="{caption}"></a><figcaption>{caption}<small>{detail}</small></figcaption></figure>'
            )
        save_bytes(root / "Gallery.html", ("".join(gallery) + "</main>").encode())
    if opts["pdf"] and good:
        try:
            make_pdf(root, good, opts, cancel)
        except InterruptedError:
            return "PDF cancelled. Completed images are saved."
        except Exception as e:
            missing.append(["Print sheets.pdf", str(e)])
    report = io.StringIO()
    writer = csv.writer(report)
    writer.writerow(["Card or file", "Issue"])
    writer.writerows(missing)
    for j in good:
        if manifest[j["path"]].get("fallback"):
            writer.writerow([j["path"], "Used alternate image resolution"])
        if j["status"] in ("placeholder", "missing", "lowres"):
            writer.writerow([j["path"], j["status"]])
    save_bytes(root / "Missing images.csv", report.getvalue().encode("utf-8-sig"))
    pr.trim()
    return f"{len(good)} of {len(jobs)} image files verified. {len(missing)} missing or unselected entries.\nSee Missing images.csv for details.\n{root}"


def button(label, fn, primary=False):
    b = QPushButton(label)
    b.setAutoDefault(False)
    b.clicked.connect(lambda checked=False: fn())
    if primary:
        b.setObjectName("primary")
    return b


def line(*widgets):
    h = QHBoxLayout()
    for w in widgets:
        if w is None:
            h.addStretch(1)
        elif isinstance(w, str):
            h.addWidget(QLabel(w))
        else:
            h.addWidget(w)
    return h


def label(text):
    w = QLabel(text)
    w.setWordWrap(True)
    w.setTextFormat(Qt.PlainText)
    return w


def spin(value, low, high, dec=False):
    w = QDoubleSpinBox() if dec else QSpinBox()
    w.setRange(low, high)
    w.setValue(value)
    return w


def check(name, value):
    w = QCheckBox(name)
    w.setChecked(bool(value))
    return w


def combo(items, value):
    w = QComboBox()
    w.addItems(items)
    w.setCurrentText(value)
    return w


def data_item(title, value):
    item = QListWidgetItem(title)
    item.setData(Qt.UserRole, value)
    item.setToolTip(title)
    return item


def list_values(w):
    return [w.item(i).data(Qt.UserRole) for i in range(w.count())]


def reorder(w, delta):
    i = w.currentRow()
    new = i + delta
    if i >= 0 and 0 <= new < w.count():
        w.insertItem(new, w.takeItem(i))
        w.setCurrentRow(new)


def ask(parent, msg):
    return (
        QMessageBox.question(
            parent, "MTG Art Picker", msg, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        == QMessageBox.Yes
    )


def notify(parent, msg):
    QMessageBox.information(parent, "MTG Art Picker", str(msg))


class Panel(QDialog):
    def __init__(self, w, title, size=(660, 480)):
        super().__init__(w)
        self.w = w
        self.pr = w.pr
        self.setWindowTitle(title)
        self.resize(*size)
        self.v = QVBoxLayout(self)
        self.v.setSpacing(10)

    def finish(self, title="Apply"):
        self.v.addLayout(line(None, button("Cancel", self.reject), button(title, self.accept, True)))


class Priorities(Panel):
    def __init__(self, w):
        super().__init__(w, w.t("Preferred sets & artwork", "优先系列和画风"), (930, 620))
        self.v.addWidget(
            label(
                w.t(
                    "Tick sets on the left. Drag to rank them on the right. The highest set wins first, then checked artwork rules apply in order. Other sets remain available.",
                    "在左侧勾选系列，拖动右侧列表排序。优先匹配系列，然后依次考虑勾选的画风条件。其他系列仍可浏览。",
                )
            )
        )
        self.note = label("")
        self.v.addWidget(self.note)
        g = QGridLayout()
        self.v.addLayout(g, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a set by name or code")
        self.repeat = check("2+ matches", False)
        g.addLayout(line(self.search, self.repeat), 0, 0)
        self.found = QListWidget()
        self.found.setAlternatingRowColors(True)
        g.addWidget(self.found, 1, 0, 3, 1)
        self.order = QListWidget()
        self.styles = QListWidget()
        for widget in (self.order, self.styles):
            widget.setDragDropMode(QAbstractItemView.InternalMove)
            widget.setDefaultDropAction(Qt.MoveAction)
        for code in self.pr.sets:
            self.order.addItem(data_item(w.names.get(code, code), code))
        for style in self.pr.styles + [x for x in STYLES if x not in self.pr.styles]:
            item = data_item(style, style)
            item.setCheckState(Qt.Checked if style in self.pr.styles else Qt.Unchecked)
            self.styles.addItem(item)

        def controls(text, widget):
            return line(
                text,
                None,
                button("↑", lambda: reorder(widget, -1)),
                button("↓", lambda: reorder(widget, 1)),
            )

        g.addLayout(controls("1   Set priority", self.order), 0, 1)
        g.addWidget(self.order, 1, 1)
        g.addLayout(controls("2   Artwork preferences", self.styles), 2, 1)
        g.addWidget(self.styles, 3, 1)
        g.setColumnStretch(0, 6)
        g.setColumnStretch(1, 5)
        self.hide_art = check("Hide repeated artwork after ranking", self.pr.hide)
        self.v.addLayout(
            line(
                self.hide_art,
                None,
                button("Remove selected set", self.remove),
                button("Clear sets", self.clear),
            )
        )
        self.match_tokens = check(
            "Prefer matching token sets when available (for example, Commander and its tokens)",
            self.pr.match_tokens,
        )
        self.v.addWidget(self.match_tokens)
        self.search.textChanged.connect(self.refresh)
        self.repeat.toggled.connect(self.refresh)
        self.found.itemChanged.connect(self.toggle)
        self.refresh()
        self.finish()

    def refresh(self):
        codes = list_values(self.order)
        q = self.search.text().casefold().strip()
        counts = self.w.counts
        self.note.setText(
            self.w.scan_label.text() + "   ·   Each distinct card or token counts once per set."
        )
        old = self.found.verticalScrollBar().value()
        self.found.blockSignals(True)
        self.found.clear()
        for code in sorted(set(counts) | set(codes), key=lambda c: (-counts[c], self.w.names.get(c, c))):
            name = self.w.names.get(code, code)
            if self.repeat.isChecked() and counts[code] < 2 or q not in (name + " " + code).casefold():
                continue
            item = data_item(f"{counts[code]:>3}    {name}", code)
            item.setCheckState(Qt.Checked if code in codes else Qt.Unchecked)
            self.found.addItem(item)
        self.found.blockSignals(False)
        self.found.verticalScrollBar().setValue(old)

    def toggle(self, item):
        code = item.data(Qt.UserRole)
        codes = list_values(self.order)
        if item.checkState() == Qt.Checked and code not in codes:
            self.order.addItem(data_item(self.w.names.get(code, code), code))
        elif code in codes:
            self.order.takeItem(codes.index(code))

    def remove(self):
        if self.order.currentRow() >= 0:
            self.order.takeItem(self.order.currentRow())
            self.refresh()

    def clear(self):
        self.order.clear()
        self.refresh()

    def accept(self):
        self.pr.sets = list_values(self.order)
        self.pr.styles = [
            self.styles.item(i).data(Qt.UserRole)
            for i in range(self.styles.count())
            if self.styles.item(i).checkState() == Qt.Checked
        ]
        self.pr.hide = self.hide_art.isChecked()
        self.pr.match_tokens = self.match_tokens.isChecked()
        super().accept()


class Filters(Panel):
    def __init__(self, w):
        super().__init__(w, w.t("Printing filters", "印刷筛选"), (480, 410))
        self.v.addWidget(
            label(
                "If every result is blocked, a warning appears and this card shows all matches. Press 0 to see every printing, including repeated artwork."
            )
        )
        self.fields = {}
        form = QFormLayout()
        self.v.addLayout(form)
        for k, name, items in [
            ("border", "Border", "black white silver borderless gold"),
            ("frame_edition", "Frame", "1993 1997 2003 2015 future"),
            (
                "frame_effect",
                "Frame effect",
                "legendary colorshifted tombstone enchantment showcase extendedart",
            ),
            ("stamp", "Security stamp", "oval acorn triangle arena circle"),
        ]:
            self.fields[k] = combo(["any"] + items.split(), self.pr.filters.get(k, "any"))
            form.addRow(name, self.fields[k])
        for k, name in [
            ("is_full", "Full art only"),
            ("is_hires", "High resolution only"),
            ("is_default", "Standard printings only"),
            ("is_atypical", "Special printings only"),
            ("exclude_ub", "Exclude Universes Beyond"),
        ]:
            self.fields[k] = check(name, self.pr.filters.get(k))
            form.addRow(self.fields[k])
        self.v.addWidget(button("Reset filters", self.reset))
        self.finish()

    def reset(self):
        for b in self.fields.values():
            if isinstance(b, QCheckBox):
                b.setChecked(False)
            else:
                b.setCurrentIndex(0)

    def accept(self):
        self.pr.filters = {
            k: b.isChecked() if isinstance(b, QCheckBox) else b.currentText()
            for k, b in self.fields.items()
        }
        super().accept()


class DeckEditor(Panel):
    def __init__(self, w):
        super().__init__(w, w.t("Edit deck", "编辑牌表"), (690, 590))
        self.v.addWidget(
            label(
                "Add or remove lines, or import a complete replacement. Unchanged cards retain their chosen printings. Tokens are managed separately."
            )
        )
        self.text = QPlainTextEdit()
        self.text.setPlainText(
            "\n".join(f"{r['qty']} {r['label']}" for r in self.pr.rows if not r["token"])
        )
        self.v.addWidget(self.text)
        self.separate = check("Choose each copy separately", self.pr.separate)
        self.v.addLayout(line(button("Import TXT or CSV…", self.import_file), self.separate, None))
        self.finish("Update deck")

    def import_file(self):
        p, _ = QFileDialog.getOpenFileName(
            self, "Updated deck", "", "Decklists (*.txt *.csv);;All files (*)"
        )
        if p:
            try:
                self.text.setPlainText(import_text(p))
            except Exception as e:
                notify(self, e)

    def accept(self):
        text = self.text.toPlainText()
        entries = queries_for_deck(text)
        if text.strip() and not entries:
            return notify(self, "No card names found.")
        old = {normal_name(r["q"]) for r in self.pr.rows if not r["token"] and r.get("pick")}
        removed = old - {normal_name(n) for _, n in entries}
        if removed and not ask(
            self,
            f"Remove {len(removed)} selected card names from this list? Their choices will be kept in project history.",
        ):
            return
        self.pr.replace_cards(text, self.separate.isChecked())
        super().accept()


class Tokens(Panel):
    def __init__(self, w):
        super().__init__(w, w.t("Token manager", "衍生物管理"), (970, 620))
        self.v.addWidget(
            label(
                "Review suggestions before adding them. Edit a search or quantity directly. Owned items stay off the download list. Use “Aid: The Ring” for game aids."
            )
        )
        self.status = label("")
        self.v.addWidget(self.status)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Use", "Own", "Copies", "Token / search", "Created by"])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        for i, width in enumerate([68, 68, 90, 305]):
            self.table.setColumnWidth(i, width)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.v.addWidget(self.table, 1)
        self.pairs = label("")
        self.v.addWidget(self.pairs)
        self.v.addLayout(
            line(
                button("Add search", lambda: self.add("", 1, True)),
                button("Remove row", self.remove),
                button("Refresh suggestions", self.populate),
                button("Suggest pairings", self.show_pairs),
                None,
            )
        )
        for r in self.pr.rows:
            if r["token"]:
                self.add(r["label"], r["qty"], True, False, r["q"])
        for n in self.pr.owned:
            self.add(n, 1, False, True)
        self.populate()
        self.finish("Update token list")

    def add(self, name, count, use, owned=False, q=None):
        i = self.table.rowCount()
        self.table.insertRow(i)
        for col, value in enumerate((use, owned)):
            item = QTableWidgetItem()
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if value else Qt.Unchecked)
            self.table.setItem(i, col, item)
        self.table.setCellWidget(i, 2, spin(count, 1, 999))
        item = QTableWidgetItem(name)
        item.setData(Qt.UserRole, (name, q))
        self.table.setItem(i, 3, item)
        self.table.setItem(i, 4, QTableWidgetItem())
        if not name:
            self.table.setCurrentCell(i, 3)
            self.table.editItem(item)
        return i

    def remove(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())

    def populate(self):
        sources = self.w.sources()
        known = {
            normal_name(self.table.item(i, 3).text().removeprefix("Aid: ")): i
            for i in range(self.table.rowCount())
        }
        for n, cards in sorted(sources.items()):
            key = normal_name(n.removeprefix("Aid: "))
            i = known.get(key)
            if i is None:
                amount = 1 if n.startswith("Aid: ") else min(10, max(2, len(cards) * 2))
                i = self.add(n, amount, False)
            desc = ", ".join(sorted(cards))
            item = self.table.item(i, 4)
            item.setText(desc)
            item.setToolTip(desc)
            item.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
        self.status.setText(
            f"{len(sources)} suggestions  ·  {self.w.scan_label.text()}  ·  Counts are estimates. Refresh if the scan is still running."
        )

    def values(self):
        tokens = []
        owned = []
        for i in range(self.table.rowCount()):
            item = self.table.item(i, 3)
            name = item.text().strip()
            original, q = item.data(Qt.UserRole)
            if not name:
                continue
            if self.table.item(i, 1).checkState() == Qt.Checked:
                owned.append(name)
                continue
            if self.table.item(i, 0).checkState() != Qt.Checked:
                continue
            qty = self.table.cellWidget(i, 2).value()
            query = q if name == original and q else token_search(name)
            if self.pr.separate:
                tokens.extend(row(name, 1, True, query) for _ in range(qty))
            else:
                tokens.append(row(name, qty, True, query))
        return tokens, owned

    def show_pairs(self):
        amounts = Counter()
        for r in self.values()[0]:
            if not r["label"].startswith("Aid: "):
                amounts[r["label"]] += r["qty"]
        self.pairs.setText(
            "Pairing ideas only. Check which tokens need to coexist.\n" + "   •   ".join(pairings(amounts))
            if amounts
            else "Tick Use for the token types you want to pair."
        )

    def accept(self):
        tokens, owned = self.values()
        self.pr.owned = owned
        self.pr.merge([r for r in self.pr.rows if not r["token"]] + tokens)
        super().accept()


class Storage(Panel):
    def __init__(self, w):
        super().__init__(w, w.t("Project cache", "项目缓存"), (570, 470))
        self.v.addWidget(
            label(
                f"Working files live in {self.pr.cache}. Finished downloads and selections are separate. Offline mode uses only available files."
            )
        )
        self.size = label("")
        self.v.addWidget(self.size)
        self.report()
        self.offline = check("Work offline in this project", self.pr.offline)
        self.reuse = check("Reuse cached images from available recent projects", self.pr.reuse)
        self.v.addWidget(self.offline)
        self.v.addWidget(self.reuse)
        form = QFormLayout()
        self.v.addLayout(form)
        self.pre = spin(self.pr.preload, 0, 20)
        self.limit = spin(self.pr.limit, 25, 50000)
        form.addRow("Cards to preload", self.pre)
        form.addRow("Image cache limit (MB)", self.limit)
        self.v.addWidget(
            label(
                "Cache cleanup does not delete exported images. Removing the database or catalogue reduces offline coverage."
            )
        )
        self.v.addLayout(
            line(
                button("Clear images", lambda: self.clear("images")),
                button("Clear catalogue", lambda: self.clear("catalogue")),
                button("Clear lookups", lambda: self.clear("lookups")),
            )
        )
        self.finish()

    def report(self):
        stats = Counter()
        for p in self.pr.cache.rglob("*"):
            try:
                if p.is_file():
                    stats[p.relative_to(self.pr.cache).parts[0]] += p.stat().st_size
            except OSError:
                pass
        self.size.setText("   ·   ".join(f"{k}  {v / 1048576:.1f} MB" for k, v in sorted(stats.items())))

    def clear(self, kind):
        if self.w.downloading or not self.w.finished:
            return notify(self, "Wait for downloads and the deck scan to finish.")
        if not ask(self, "Remove cached " + kind + " for this project?"):
            return
        try:
            if kind == "images":
                self.pr.trim(True)
                self.w.images.clear()
                self.w.memsize = 0
            if kind == "catalogue":
                (self.pr.cache / "default-cards.jsonl.gz").unlink(missing_ok=True)
            if kind == "lookups":
                with self.pr.db() as db:
                    db.execute("DELETE FROM results")
                    db.commit()
                    db.execute("VACUUM")
                for f in (self.pr.cache / "meta").glob("*.json"):
                    if re.fullmatch(
                        r"(v21_[a-f0-9]{64}|.*_[a-f0-9]{10}__(?:ALL|[a-f0-9]{10}))\.json", f.name
                    ):
                        f.unlink(missing_ok=True)
            self.report()
        except Exception as e:
            notify(self, e)

    def accept(self):
        self.pr.offline = self.offline.isChecked()
        self.pr.reuse = self.reuse.isChecked()
        self.pr.preload = self.pre.value()
        self.pr.limit = self.limit.value()
        _disk_executor.submit(self.pr.trim)
        super().accept()


class DownloadPanel(Panel):
    def __init__(self, w):
        super().__init__(w, w.t("Download & export", "下载和导出"), (650, 515))
        o = self.pr.options
        n = sum(1 for r in self.pr.rows if r.get("pick"))
        self.v.addWidget(
            label(
                f"{n} of {len(self.pr.rows)} entries selected. Only your selections will be exported. Verified files are reused."
            )
        )
        form = QFormLayout()
        self.v.addLayout(form)
        self.fmt = combo(["PNG", "JPEG"], o["format"])
        self.pattern = QLineEdit(o["pattern"])
        self.workers = spin(o["workers"], 1, 8)
        self.quality = spin(o["quality"], 60, 100)
        form.addRow("Format", self.fmt)
        form.addRow("JPEG quality", self.quality)
        form.addRow("Download workers", self.workers)
        form.addRow("Filename", self.pattern)
        form.addRow(label("Fields    {name}   {set}   {set_name}   {number}   {copy}   {index}   {face}"))
        self.html = check("Local HTML gallery", o["gallery"])
        self.pdf = check("A4 print sheets with cutting guides", o["pdf"])
        self.duplex = check("Mirrored back pages for long-edge duplex", o["duplex"])
        for wgt in (self.html, self.pdf, self.duplex):
            form.addRow(wgt)
        self.margin = spin(o["margin"], 0, 35, True)
        self.bleed = spin(o["bleed"], 0, 6, True)
        form.addRow("Minimum page margin (mm)", self.margin)
        form.addRow("Edge bleed (mm)", self.bleed)
        self.v.addWidget(
            label(
                "Includes decklists and a missing-image report. Print at actual size. Enable duplex for double-faced cards."
            )
        )
        self.finish("Download / resume")

    def accept(self):
        o = dict(
            format=self.fmt.currentText(),
            pattern=self.pattern.text(),
            workers=self.workers.value(),
            quality=self.quality.value(),
            gallery=self.html.isChecked(),
            pdf=self.pdf.isChecked(),
            duplex=self.duplex.isChecked(),
            margin=self.margin.value(),
            bleed=self.bleed.value(),
        )
        try:
            export_plan(self.pr.rows, o, self.pr.folder / OUT)
        except Exception as e:
            return notify(self, e)
        self.pr.options = o
        super().accept()


class Events(QObject):
    result = Signal(int, str, object)
    status = Signal(int, str)
    names = Signal(int, object)
    done = Signal(int)
    image = Signal(str, object, str)
    progress = Signal(int, int)
    exported = Signal(str)


class Viewer(Panel):
    def __init__(self, w, prints, zoom=False):
        super().__init__(w, "Full-size preview" if zoom else "Compare artwork", (1250, 850))
        self.prints = prints
        self.zoom = zoom
        self.side = w.side
        self.chosen = None
        self.targets = {}
        self.original = False
        self.details = {}
        top = line(
            button("Flip (F)", self.flip),
            button("Toggle original resolution", self.resolution),
            None,
            button("Close", self.reject),
        )
        self.v.addLayout(top)
        self.grid = QGridLayout()
        self.v.addLayout(self.grid, 1)
        self.tiles = []
        for n, (idx, p) in enumerate(prints):
            box = QWidget()
            layout = QVBoxLayout(box)
            img = label("Loading…")
            img.setAlignment(Qt.AlignCenter)
            img.setStyleSheet("background:#101920;color:#e1ebf2;")
            img.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            layout.addWidget(img, 1)
            info = label("")
            layout.addWidget(info)
            if not zoom:
                layout.addWidget(button("View this printing", lambda i=idx: self.choose(i)))
            self.grid.addWidget(box, n // 2 if len(prints) == 4 else 0, n % 2 if len(prints) == 4 else n)
            self.tiles.append((img, info))
        self.refresh()

    def resolution(self):
        self.original = not self.original
        self.refresh()

    def refresh(self):
        self.targets = {}
        self.details = {}
        for (_, p), (img, info) in zip(self.prints, self.tiles):
            face = p["faces"][self.side % len(p["faces"])]
            url = (face.get("png") if self.original else None) or face_url(face, "large")
            img.setText("Loading…" if url else "No image")
            info.setText(f"{face['name']}  ·  {p['set_name']} #{p['collector']}  ·  {p['released_at']}")
            if url:
                self.targets.setdefault(url, []).append(img)
                self.details.setdefault(url, []).append((info, info.text()))
        self.w.pump()

    def flip(self):
        self.side = 1 - self.side
        self.refresh()

    def choose(self, i):
        self.chosen = i
        self.accept()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "targets"):
            self.w.pump()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_F:
            self.flip()
        elif e.key() == Qt.Key_Space:
            self.reject()
        else:
            super().keyPressEvent(e)


class MainWindow(QMainWindow):
    def __init__(self, pr, settings):
        super().__init__()
        self.pr = pr
        self.settings = settings
        self.events = Events()
        self.closed = False
        self.downloading = False
        self.cancel = threading.Event()
        self.generation = 0
        self.results = {}
        self.counts = Counter()
        self.names = {}
        self.finished = False
        self.state = ""
        self.set_dialog = None
        self.viewer = None
        self.overview = None
        self.prints = []
        self.pos = 0
        self.side = 0
        self.all_rows = set()
        self.pins = []
        self.undo_stack = []
        self.redo_stack = []
        self.images = OrderedDict()
        self.memsize = 0
        self.inflight = {}
        self.misses = set()
        self.errors = {}
        self.targets = {}
        self.preloads = []
        self.current_url = None
        self.thumb_jobs = {}
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self.save)
        self.later = QTimer(self)
        self.later.setSingleShot(True)
        self.later.timeout.connect(self.update_scan)
        self.redraw = QTimer(self)
        self.redraw.setSingleShot(True)
        self.redraw.timeout.connect(self.visible)
        for name, fn in [
            ("result", self.got),
            ("names", self.catalogued),
            ("status", self.status),
            ("done", self.complete),
            ("image", self.got_image),
            ("progress", self.progress),
            ("exported", self.exported),
        ]:
            getattr(self.events, name).connect(fn)
        self.resize(1340, 865)
        self.setStyleSheet(
            """QWidget {font-size:13px;} QPushButton,QToolButton {padding:6px 10px;border-radius:5px;border:1px solid #9aabba;} QPushButton:hover,QToolButton:hover{background:#cfe4f3;color:#123653;} QPushButton#primary{background:#14685e;color:white;border:none;font-weight:bold;padding:8px 13px} QPushButton#primary:hover{background:#218277} QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox{padding:5px;} QListWidget::item{padding:4px;} QListWidget::item:selected{background:#246b83;color:white;} QLabel#heading{font-size:20px;font-weight:bold;} """
        )
        center = QWidget()
        self.setCentralWidget(center)
        root = QVBoxLayout(center)
        root.setSpacing(9)
        t = self.t
        bar = QHBoxLayout()
        root.addLayout(bar)
        menu = QToolButton()
        menu.setText(t("Project", "项目"))
        menu.setPopupMode(QToolButton.InstantPopup)
        self.menu = QMenu(self)
        for title, fn in [
            (t("Edit / import deck", "编辑或导入牌表"), self.edit),
            (t("Rename project", "重命名项目"), self.rename),
            (t("Duplicate project", "复制项目"), self.duplicate),
            (t("Project cache & offline", "项目缓存及离线模式"), self.storage),
            (
                t("Open project folder", "打开文件夹"),
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.pr.folder.resolve()))),
            ),
            (t("Export selected decklists", "导出所选牌表"), self.export_list),
        ]:
            self.menu.addAction(title, fn)
        menu.setMenu(self.menu)
        bar.addWidget(menu)
        self.token_btn = button(t("Tokens  T", "衍生物  T"), self.tokens)
        self.set_btn = button(t("Preferred sets  S", "优先系列  S"), self.preferences, True)
        self.off_btn = button("", self.storage)
        self.download_btn = button(t("Download  D", "下载  D"), self.download, True)
        for b in [
            button(t("Edit deck", "编辑牌表"), self.edit),
            self.set_btn,
            button(t("Filters", "筛选"), self.filters),
            self.token_btn,
            button(t("Overview  V", "总览  V"), self.overview_dialog),
        ]:
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(self.off_btn)
        bar.addWidget(button("?", self.help))
        bar.addWidget(self.download_btn)
        split = QSplitter(Qt.Horizontal)
        root.addWidget(split, 1)
        left = QWidget()
        v = QVBoxLayout(left)
        v.setContentsMargins(0, 0, 3, 0)
        self.total = label("")
        self.total.setStyleSheet("font-weight:bold;")
        v.addWidget(self.total)
        self.scan_label = label("Scanning…")
        v.addWidget(self.scan_label)
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("Find in deck   Ctrl+F", "查找卡牌   Ctrl+F"))
        self.search.setClearButtonEnabled(True)
        v.addWidget(self.search)
        self.only = combo(
            [
                t("All entries", "全部"),
                t("Unselected only", "未选择"),
                t("No preferred set match", "无优先系列"),
                t("Tokens and aids", "衍生物"),
                t("Warnings / missing", "警告或未找到"),
            ],
            "",
        )
        v.addWidget(self.only)
        self.deck = QListWidget()
        v.addWidget(self.deck, 1)
        v.addLayout(
            line(
                button(t("Undo", "撤销"), lambda: self.undo(False)),
                button(t("Redo", "重做"), lambda: self.undo(True)),
                button(t("Clear pick", "清除"), self.clear_pick),
            )
        )
        split.addWidget(left)
        main = QWidget()
        v = QVBoxLayout(main)
        v.setContentsMargins(5, 0, 0, 0)
        self.title = label("")
        self.title.setObjectName("heading")
        self.title.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.info = label("")
        self.alert = label("")
        self.alert.setStyleSheet("background:#ffedc8;color:#754300;border-radius:4px;padding:6px")
        self.retry_btn = button(t("Retry  R", "重试 R"), self.retry)
        v.addLayout(line(self.title, self.retry_btn, button(t("Scryfall  O", "网页 O"), self.open_web)))
        v.addWidget(self.info)
        v.addWidget(self.alert)
        self.preview = label("")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.preview.setMinimumHeight(230)
        self.preview.setStyleSheet("background:#111e27;color:#deebee;border-radius:6px;")
        self.preview.mouseDoubleClickEvent = lambda _: self.view(True)
        v.addWidget(self.preview, 1)
        self.quality = label("")
        self.quality.setAlignment(Qt.AlignCenter)
        v.addWidget(self.quality)
        self.prev = button("←", lambda: self.shift(-1))
        self.next = button("→", lambda: self.shift(1))
        self.flip_btn = button(t("Flip  F", "翻面 F"), self.flip)
        self.pin_btn = button("Pin", self.pin)
        self.compare_btn = button(t("Compare  C", "对比 C"), lambda: self.view(False))
        self.all_btn = button(t("All prints  0", "全部印刷 0"), self.toggle_all)
        v.addLayout(
            line(
                self.prev,
                self.next,
                self.flip_btn,
                button(t("Zoom", "放大"), lambda: self.view(True)),
                self.pin_btn,
                self.compare_btn,
                self.all_btn,
                None,
                button(t("Skip", "跳过"), lambda: self.move(1)),
                button(t("Select + next  ↓", "选择并前进 ↓"), self.choose, True),
            )
        )
        self.strip = QListWidget()
        self.strip.setViewMode(QListWidget.IconMode)
        self.strip.setFlow(QListWidget.LeftToRight)
        self.strip.setWrapping(False)
        self.strip.setMovement(QListWidget.Static)
        self.strip.setIconSize(QSize(86, 119))
        self.strip.setGridSize(QSize(128, 154))
        self.strip.setFixedHeight(179)
        self.strip.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.strip.setUniformItemSizes(True)
        self.strip.setWordWrap(False)
        v.addWidget(self.strip)
        split.addWidget(main)
        split.setSizes([330, 995])
        split.setStretchFactor(1, 1)
        self.search.textChanged.connect(self.filter_rows)
        self.only.currentIndexChanged.connect(self.filter_rows)
        self.search.returnPressed.connect(self.search_enter)
        self.deck.currentRowChanged.connect(self.go)
        self.strip.itemClicked.connect(lambda item: self.show_print(self.strip.row(item)))
        self.strip.itemDoubleClicked.connect(lambda _: self.view(True))
        self.strip.horizontalScrollBar().valueChanged.connect(lambda _: self.redraw.start(25))
        split.splitterMoved.connect(lambda *_: self.redraw.start(40))
        self.statusBar().showMessage(
            t(
                "↑ Previous    ↓ Select + next    Shift+↓ Skip    ← → Printings    Space Fullscreen    0 All prints    ? Help",
                "↑ 上一张    ↓ 选择并前进    Shift+↓ 跳过    ← → 印刷    空格 全屏    0 全部版本    ? 帮助",
            )
        )
        app = QApplication.instance()
        app.installEventFilter(self)
        self.restart()

    def t(self, en, zh):
        return tr(self.pr.lang, en, zh)

    def current(self):
        return self.pr.rows[self.pr.index] if self.pr.rows else None

    def save(self):
        try:
            self.pr.save()
        except Exception as e:
            notify(self, "Project save failed: " + str(e))

    def restart(self):
        self.generation += 1
        gen = self.generation
        self.all_rows.clear()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.pins.clear()
        self.finished = False
        self.state = ""
        self.results = {}
        self.errors.clear()
        self.pr.index = max(0, min(self.pr.index, len(self.pr.rows) - 1))
        self.refresh_title()
        self.queries = {r["q"]: r["token"] for r in self.pr.rows}
        self.rebuild()
        self.go(self.pr.index, True)
        self.update_scan()
        snapshot = list(self.queries.items())
        if self.current():
            q = self.current()["q"]
            snapshot.sort(key=lambda pair: pair[0] != q)
        _scan_executor.submit(self.scan, gen, snapshot)
        _scan_executor.submit(self.catalogue, gen)

    def refresh_title(self):
        self.setWindowTitle(f"{self.pr.title}   ·   MTG Art Picker {__version__}")
        self.off_btn.setText(self.t("Offline", "离线") if self.pr.offline else self.t("Cache", "缓存"))
        self.set_btn.setText(self.t("Preferred sets", "优先系列") + f"  ({len(self.pr.sets)})")

    def catalogue(self, gen):
        try:
            names = self.pr.cached("@sets")
            if not names and not self.pr.offline:
                names = {
                    s["code"].upper(): s["name"] for s in api_json("https://api.scryfall.com/sets")["data"]
                }
                self.pr.put("@sets", names)
            self.events.names.emit(gen, names or {})
        except Exception:
            logging.warning("Using names from card records", exc_info=True)

    def catalogued(self, gen, names):
        if gen == self.generation:
            self.names.update(names)
            self.later.start(80)

    def scan(self, gen, entries):
        valid = lambda: not self.closed and self.generation == gen and not _STOP.is_set()
        try:
            missing = {}
            for q, tok in entries:
                if not valid():
                    return
                cached = self.pr.cached(q)
                if cached:
                    self.events.result.emit(gen, q, cached)
                else:
                    missing[q] = tok
            regular = [q for q, tok in missing.items() if not tok]
            if regular and (
                len(regular) >= BULK_THRESHOLD or (self.pr.cache / "default-cards.jsonl.gz").exists()
            ):
                self.events.status.emit(gen, "Reading project catalogue…")
                try:
                    bulk(self.pr, regular, valid)
                except InterruptedError:
                    return
                except Exception:
                    logging.warning("Bulk unavailable, using paced searches", exc_info=True)
                self.events.status.emit(gen, "")
            failures = 0
            for q, tok in missing.items():
                if not valid():
                    return
                try:
                    result = self.pr.lookup(q, tok)
                    failures = 0
                    self.events.result.emit(gen, q, result)
                except Exception as e:
                    failures += 1
                    self.events.result.emit(gen, q, dict(prints=[], warning=str(e), error=True))
                    if failures >= 3 or "rate limit" in str(e):
                        break
        except Exception as e:
            self.events.status.emit(gen, str(e))
        finally:
            if valid():
                self.events.done.emit(gen)

    def status(self, gen, text):
        if gen == self.generation:
            self.state = text
            self.update_scan()

    def complete(self, gen):
        if gen == self.generation:
            self.finished = True
            self.update_scan()
            _disk_executor.submit(self.pr.trim)

    def request(self, r, force=False):
        if not r:
            return
        q = r["q"]
        gen = self.generation
        if not force and q in self.results:
            return

        def task():
            if gen != self.generation or self.closed:
                return
            try:
                d = self.pr.lookup(q, r["token"], force)
            except Exception as exc:
                d = dict(prints=[], error=True, warning=str(exc))
            self.events.result.emit(gen, q, d)

        if getattr(self, "foreground", None):
            self.foreground.cancel()
        self.foreground = _meta_executor.submit(task)

    def got(self, gen, q, d):
        if self.closed or gen != self.generation:
            return
        if q in self.results and self.results[q].get("prints") and not d.get("forced"):
            return
        d["token"] = self.queries.get(q, False)
        self.pr.register_faces(d["prints"])
        self.results[q] = d
        for p in d["prints"]:
            self.names[p["set"]] = p["set_name"]
        for r in self.pr.rows:
            if r["q"] == q and r.get("pick", {}).get("legacy"):
                new = next((p for p in d["prints"] if same(p, r["pick"])), None)
                if new:
                    r["pick"] = new
                    self.save_timer.start(300)
        if self.current() and q == self.current()["q"]:
            self.render()
        if not self.later.isActive():
            self.later.start(180)

    def sources(self):
        out = defaultdict(set)
        for r in self.pr.rows:
            if r["token"]:
                continue
            d = self.results.get(r["q"], {})
            if d.get("approx"):
                continue
            if "tokens" not in d and d.get("prints"):
                d["tokens"] = detect(d["prints"])
            for n in d.get("tokens", []):
                out[n].add(r["label"])
        return out

    def update_scan(self):
        if self.closed:
            return
        self.counts = Counter()
        for d in self.results.values():
            if not d.get("approx"):
                self.counts.update({p["set"] for p in d["prints"]})
        n = sum(bool(d["prints"]) for d in self.results.values())
        total = len(self.queries)
        text = f"{n}/{total} matched  ·  {sum(v > 1 for v in self.counts.values())} repeated sets"
        if self.state:
            text += "\n" + self.state
        elif self.finished and n < total:
            text += f"\n{total - n} unresolved · use R or edit the list"
        self.scan_label.setText(text)
        self.token_btn.setText(self.t("Tokens", "衍生物") + f"  ({len(self.sources())})")
        if self.set_dialog:
            self.set_dialog.refresh()
        self.filter_rows()
        self.preload()

    def rebuild(self):
        self.deck.blockSignals(True)
        self.deck.clear()
        for i in range(len(self.pr.rows)):
            self.deck.addItem("")
            self.update_item(i)
        self.deck.blockSignals(False)
        self.filter_rows()

    def update_item(self, i):
        r = self.pr.rows[i]
        p = r.get("pick")
        qty = r["qty"]
        s = (
            ("✓  " if p else "○  ")
            + ("◇ " if r["token"] else "")
            + r["label"]
            + (f" ×{qty}" if qty > 1 else "")
        )
        if p:
            s += "   ·   " + p.get("set_name", p["set"]) + " #" + str(p["collector"])
        item = self.deck.item(i)
        item.setText(s)
        item.setToolTip(s)

    def filter_rows(self, *_):
        if self.deck.count() != len(self.pr.rows):
            return
        text = self.search.text().casefold().strip()
        mode = self.only.currentIndex()
        shown = 0
        for i, r in enumerate(self.pr.rows):
            d = self.results.get(r["q"])
            hide = text not in (r["label"] + " " + r.get("pick", {}).get("set_name", "")).casefold()
            if mode == 1:
                hide |= bool(r.get("pick"))
            if mode == 2:
                matches = self.pr.sets + (
                    ["T" + code for code in self.pr.sets] if r["token"] and self.pr.match_tokens else []
                )
                hide |= (
                    not matches or not d or not d["prints"] or any(p["set"] in matches for p in d["prints"])
                )
            if mode == 3:
                hide |= not r["token"]
            if mode == 4:
                hide |= not d or not (
                    d.get("warning")
                    or not d["prints"]
                    or not any(passes(x, self.pr.filters) for x in d["prints"])
                )
            self.deck.item(i).setHidden(bool(hide))
            shown += not hide
        total = len(self.pr.rows)
        chosen = sum(bool(r.get("pick")) for r in self.pr.rows)
        self.total.setText(
            f"{chosen}/{total} selected   ·   {shown} shown"
            if mode != 2 or self.pr.sets
            else "Choose preferred sets first (S)"
        )

    def indices(self):
        return [i for i in range(self.deck.count()) if not self.deck.item(i).isHidden()]

    def search_enter(self):
        self.search.clearFocus()
        if self.indices():
            self.go(self.indices()[0])

    def move(self, delta):
        available = [i for i in self.indices() if (i - self.pr.index) * delta > 0]
        if available:
            self.go(available[0] if delta > 0 else available[-1])
        else:
            self.statusBar().showMessage("No more matching entries in this direction.", 2300)

    def go(self, i, force=False):
        if not self.pr.rows:
            self.title.setText("Use Edit deck or Tokens to add entries")
            self.clear_view()
            return
        if i < 0 or i >= len(self.pr.rows) or (self.pr.index == i and not force):
            return
        self.pr.index = i
        self.pins = []
        self.side = 0
        self.errors.clear()
        self.deck.blockSignals(True)
        self.deck.setCurrentRow(i)
        self.deck.blockSignals(False)
        self.save_timer.start(350)
        self.render()
        self.request(self.current())

    def clear_view(self):
        self.compare_btn.setText(self.t("Compare  C", "对比 C"))
        self.strip.clear()
        self.prints = []
        self.pins = []
        self.targets = {}
        self.current_url = None
        self.thumb_jobs = {}
        self.preloads = []
        self.quality.clear()
        self.preview.clear()
        self.alert.hide()
        self.info.clear()
        self.flip_btn.setEnabled(False)

    def render(self):
        self.clear_view()
        r = self.current()
        if not r:
            return
        self.title.setText(r["label"])
        data = self.results.get(r["q"])
        all_prints = self.pr.index in self.all_rows
        self.all_btn.setText("Ranked view  0" if all_prints else self.t("All prints  0", "全部印刷 0"))
        if data is None:
            self.preview.setText("Looking up printings…")
            return
        self.prints, self.warning, self.hidden = view_list(self.pr, data, all_prints)
        if not self.prints and r.get("pick"):
            self.prints = [r["pick"]]
            self.pr.register_faces(self.prints)
            self.warning += " Showing only the saved selection."
        if not self.prints:
            self.preview.setText("No result  ·  Edit the entry or retry")
            self.alert.setText(self.warning or "No matches.")
            self.alert.show()
            return
        chosen = r.get("pick")
        saved = next((i for i, p in enumerate(self.prints) if chosen and same(p, chosen)), None)
        if chosen and saved is None:
            self.warning += "   Saved selection hidden. Press 0 for all prints."
        self.strip.setUpdatesEnabled(False)
        for idx, p in enumerate(self.prints):
            mark = ("✓ " if idx == saved else "") + ("★ " if p["set"] in self.pr.sets else "")
            desc = mark + p["set_name"]
            item = data_item(self.strip.fontMetrics().elidedText(desc, Qt.ElideRight, 116), idx)
            item.setSizeHint(QSize(126, 150))
            item.setToolTip(f"{desc}  #{p['collector']}  ·  {p['released_at']}")
            self.strip.addItem(item)
        self.strip.setUpdatesEnabled(True)
        self.strip.doItemsLayout()
        idx = saved if saved is not None else 0
        self.show_print(idx, self.match_face(idx))
        self.preload()

    def shift(self, delta):
        if self.prints:
            self.show_print(max(0, min(self.pos + delta, len(self.prints) - 1)))

    def match_face(self, i):
        r = self.current()
        if not r or not self.prints:
            return 0
        q = r["q"]
        m = re.search(r'!"([^"]+)"', q)
        target = normal_name(m[1] if m else q)
        return next(
            (j for j, f in enumerate(self.prints[i]["faces"]) if normal_name(f["name"]) == target), 0
        )

    def show_print(self, i, side=None):
        if not 0 <= i < len(self.prints):
            return
        if side is None:
            side = self.match_face(i)
        self.pos = i
        self.side = side
        p = self.prints[i]
        f = p["faces"][side]
        self.current_url = face_url(f)
        self.flip_btn.setEnabled(len(p["faces"]) > 1)
        self.pin_btn.setText("Unpin" if i in self.pins else "Pin")
        self.strip.setCurrentRow(i)
        self.strip.scrollToItem(self.strip.item(i), QAbstractItemView.PositionAtCenter)
        self.info.setText(
            f"{i + 1} / {len(self.prints)}   ·   {p['set_name']} #{p['collector']}   ·   {p['released_at']}   ·   "
            + ", ".join(p.get("styles", []))
            + (f"   ·   {self.hidden} repeated artworks hidden" if self.hidden else "")
        )
        hints = [self.warning]
        if p.get("layout") == "art_series":
            hints.append("Art Series · illustration card")
        if p.get("status") in ("placeholder", "missing", "lowres"):
            hints.append("Image status: " + p["status"])
        if p.get("digital"):
            hints.append("Digital printing")
        warning = "  ·  ".join(x.strip() for x in hints if x.strip())
        self.alert.setVisible(bool(warning))
        self.alert.setText(warning)
        self.face_label = (
            f"{f['name']}   ·   "
            + ("Back" if side else "Front")
            + f"   ·   {p.get('status', 'unknown').replace('_', ' ')}"
        )
        self.quality.setText(self.face_label)
        self.preview.setText("Loading…" if self.current_url else "No image published")
        self.visible()

    def flip(self):
        if self.prints and len(self.prints[self.pos]["faces"]) > 1:
            self.show_print(self.pos, 1 - self.side)

    def pin(self):
        if not self.prints:
            return
        if self.pos in self.pins:
            self.pins.remove(self.pos)
        elif len(self.pins) < 4:
            self.pins.append(self.pos)
        else:
            return notify(self, "Unpin a printing first. Compare up to four at once.")
        self.pin_btn.setText("Unpin" if self.pos in self.pins else "Pin")
        self.compare_btn.setText(f"Compare ({len(self.pins)})  C")

    def view(self, zoom):
        if not self.prints:
            return
        ids = [self.pos] if zoom else list(dict.fromkeys(self.pins + [self.pos]))[:4]
        if not zoom and len(ids) == 1:
            if len(self.prints) < 2:
                return notify(self, "Only one printing is visible. Press 0 to display all prints.")
            ids.append((self.pos + 1) % len(self.prints))
        dialog = Viewer(self, [(i, self.prints[i]) for i in ids], zoom)
        self.viewer = dialog
        if zoom:
            dialog.showFullScreen()
        self.pump()
        dialog.exec()
        self.viewer = None
        if dialog.chosen is not None:
            self.show_print(dialog.chosen)
        dialog.deleteLater()
        self.visible()

    def toggle_all(self):
        i = self.pr.index
        if i in self.all_rows:
            self.all_rows.remove(i)
        else:
            self.all_rows.add(i)
        self.render()

    def retry(self):
        r = self.current()
        if not r:
            return
        self.errors.clear()
        self.misses.clear()
        self.results.pop(r["q"], None)
        self.render()
        self.request(r, True)

    def open_web(self):
        if self.prints:
            url = self.prints[self.pos].get("scryfall_uri", "")
            if url.startswith("https://scryfall.com/"):
                webbrowser.open(url)

    def preload(self):
        urls = []
        for i in [j for j in self.indices() if j > self.pr.index][: self.pr.preload]:
            r = self.pr.rows[i]
            d = self.results.get(r["q"])
            if not d:
                continue
            ps = view_list(self.pr, d, i in self.all_rows)[0]
            if not ps:
                continue
            first = r.get("pick") or ps[0]
            urls.append(face_url(first["faces"][0]))
            if len(urls) < 6:
                urls.extend(face_url(p["faces"][0], "small") for p in ps[:3])
        self.preloads = urls
        self.pump()

    def visible(self):
        if self.closed:
            return
        self.thumb_jobs = defaultdict(list)
        if self.prints:
            start = self.strip.horizontalScrollBar().value() // 128
            limit = self.strip.viewport().width() // 128 + 4
            for i in range(max(0, start - 2), min(len(self.prints), start + limit)):
                item = self.strip.item(i)
                if item and item.icon().isNull():
                    self.thumb_jobs[face_url(self.prints[i]["faces"][self.match_face(i)], "small")].append(
                        i
                    )
        self.pump()

    def pump(self):
        if self.closed:
            return
        urls = {}
        if self.viewer:
            urls.update(dict.fromkeys(self.viewer.targets, True))
        if self.current_url:
            urls[self.current_url] = True
        urls.update(dict.fromkeys(self.thumb_jobs, True))
        if self.overview:
            for url in self.overview[1]:
                urls[url] = True
        for url in self.preloads:
            urls.setdefault(url, False)
        busy = Counter(self.inflight.values())
        for url, priority in urls.items():
            if not url or url in self.inflight:
                continue
            if url in self.images:
                self.images.move_to_end(url)
                if priority:
                    self.paint(url, self.images[url])
                continue
            if url in self.errors:
                if url == self.current_url:
                    self.preview.setText(self.errors[url] + "\nPress R to retry.")
                if self.viewer:
                    for w in self.viewer.targets.get(url, []):
                        w.setText(self.errors[url])
                continue
            network = url in self.misses
            if busy[network] >= (IMAGE_WORKERS if network else 3) or (not priority and busy[network] >= 2):
                continue
            self.inflight[url] = network
            busy[network] += 1
            (_image_executor if network else _disk_executor).submit(self.image_job, url, network)

    def image_job(self, url, network):
        try:
            im = self.pr.load_image(url, network)
            self.events.image.emit(url, im, "")
        except Exception as e:
            self.events.image.emit(url, None, str(e))

    def got_image(self, url, img, error):
        self.inflight.pop(url, None)
        if self.closed:
            return
        if error:
            self.errors[url] = error
        elif img is None:
            self.misses.add(url)
        else:
            self.misses.discard(url)
            self.images[url] = img
            self.memsize += img.sizeInBytes()
            while self.memsize > MEMORY_LIMIT and len(self.images) > 1:
                _, old = self.images.popitem(last=False)
                self.memsize -= old.sizeInBytes()
        self.pump()

    def paint(self, url, img):
        widgets = []
        if url == self.current_url:
            widgets.append(self.preview)
            self.quality.setText(self.face_label + f"   ·   Preview {img.width()} × {img.height()} px")
        if self.viewer:
            widgets.extend(self.viewer.targets.get(url, []))
            for info, base in self.viewer.details.get(url, []):
                info.setText(base + f"   ·   {img.width()} × {img.height()} px")
        for widget in widgets:
            marker = (url, widget.width(), widget.height())
            if getattr(widget, "marker", None) != marker or widget.text():
                widget.setPixmap(
                    QPixmap.fromImage(img).scaled(
                        widget.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
                    )
                )
                widget.marker = marker
        icons = []
        for i in self.thumb_jobs.pop(url, []):
            item = self.strip.item(i)
            if item:
                icons.append(item)
        if self.overview:
            icons.extend(self.overview[1].pop(url, []))
        if icons:
            icon = QIcon(
                QPixmap.fromImage(img).scaled(138, 194, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
            for item in icons:
                item.setIcon(icon)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "redraw"):
            self.redraw.start(45)

    def overview_dialog(self):
        d = Panel(self, self.t("Deck overview", "牌组总览"), (1100, 760))
        grid = QListWidget()
        grid.setViewMode(QListWidget.IconMode)
        grid.setResizeMode(QListWidget.Adjust)
        grid.setMovement(QListWidget.Static)
        grid.setGridSize(QSize(166, 227))
        grid.setIconSize(QSize(133, 185))
        d.v.addWidget(
            label("Double-click any tile to review that entry. Only your chosen images appear here.")
        )
        d.v.addWidget(grid)
        targets = defaultdict(list)
        self.overview = (grid, targets)
        for i, r in enumerate(self.pr.rows):
            p = r.get("pick")
            name = ("✓ " if p else "○ ") + r["label"]
            item = data_item(grid.fontMetrics().elidedText(name, Qt.ElideRight, 153), i)
            item.setSizeHint(QSize(162, 222))
            item.setToolTip(name)
            grid.addItem(item)
            if p:
                targets[face_url(p["faces"][0], "small")].append(item)
        grid.itemDoubleClicked.connect(lambda item: d.accept())
        self.pump()
        if d.exec() and grid.currentRow() >= 0:
            self.only.setCurrentIndex(0)
            self.search.clear()
            self.go(grid.currentRow())
        self.overview = None
        d.deleteLater()

    def set_pick(self, i, p):
        r = self.pr.rows[i]
        if p:
            r["pick"] = p
        else:
            r.pop("pick", None)
        self.update_item(i)
        self.filter_rows()
        self.save()

    def choose(self):
        if self.current() and self.deck.item(self.pr.index).isHidden():
            choices = self.indices()
            if choices:
                self.go(choices[0])
            return
        if not self.prints:
            return
        p = self.prints[self.pos]
        r = self.current()
        if self.results[r["q"]].get("approx") and not ask(
            self, f"Use {p['name']} for {r['label']}? This is an approximate result."
        ):
            return
        i = self.pr.index
        self.undo_stack.append((i, r.get("pick"), p))
        self.undo_stack = self.undo_stack[-UNDO_STACK_LIMIT:]
        self.redo_stack.clear()
        self.set_pick(i, p)
        self.move(1)
        if i == self.pr.index:
            self.render()

    def clear_pick(self):
        r = self.current()
        if r and r.get("pick"):
            self.undo_stack.append((self.pr.index, r["pick"], None))
            self.redo_stack.clear()
            self.set_pick(self.pr.index, None)
            self.render()

    def undo(self, redo=False):
        source, other = (self.redo_stack, self.undo_stack) if redo else (self.undo_stack, self.redo_stack)
        if not source:
            return
        i, before, after = entry = source.pop()
        other.append(entry)
        self.set_pick(i, after if redo else before)
        self.go(i, True)

    def preferences(self):
        self.set_dialog = Priorities(self)
        d = self.set_dialog
        if d.exec():
            self.all_rows.clear()
            self.refresh_title()
            self.save()
            self.filter_rows()
            self.render()
        self.set_dialog = None
        d.deleteLater()

    def filters(self):
        d = Filters(self)
        if d.exec():
            self.all_rows.clear()
            self.save()
            self.render()
            self.filter_rows()
        d.deleteLater()

    def edit(self):
        self.edit_dialog(DeckEditor)

    def tokens(self):
        self.edit_dialog(Tokens)

    def edit_dialog(self, cls):
        if self.downloading:
            return notify(self, "Please wait for this export to finish.")
        d = cls(self)
        if d.exec():
            self.only.blockSignals(True)
            self.search.blockSignals(True)
            self.only.setCurrentIndex(0)
            self.search.clear()
            self.only.blockSignals(False)
            self.search.blockSignals(False)
            self.save()
            self.restart()
        d.deleteLater()

    def rename(self):
        title, ok = QInputDialog.getText(
            self, "Rename project", "Display name (the folder stays where it is)", text=self.pr.title
        )
        if ok and title.strip():
            self.pr.title = title.strip()
            self.refresh_title()
            self.save()

    def duplicate(self):
        parent = QFileDialog.getExistingDirectory(
            self, "Choose parent folder for copy", str(self.pr.folder.parent)
        )
        if not parent:
            return
        name, ok = QInputDialog.getText(
            self, "Duplicate project", "New folder name", text=self.pr.title + " copy"
        )
        if not ok:
            return
        name = safe_filename(name).strip(" .")
        if not name:
            return
        dest = Path(parent) / name
        try:
            if dest.exists():
                raise ValueError("Choose a new folder name.")
            self.pr.duplicate(dest)
            update_recent_projects(self.settings, str(dest))
            notify(
                self,
                f"Copied deck, choices, preferences and database to {dest}. Open it from Recent projects. Images can be reused from this project.",
            )
        except Exception as e:
            notify(self, e)

    def storage(self):
        if self.downloading:
            return notify(self, "Please finish or cancel the export first.")
        d = Storage(self)
        if d.exec():
            self.images.clear()
            self.memsize = 0
            self.save()
            self.restart()
        d.deleteLater()

    def export_list(self):
        root = self.pr.folder / OUT
        try:
            root.mkdir(exist_ok=True)
            deck_files(root, self.pr.rows)
            notify(self, f"Saved Decklist.txt and Tokens.txt in {root}")
        except Exception as e:
            notify(self, e)

    def download(self):
        if self.downloading:
            return
        if not any(r.get("pick") for r in self.pr.rows):
            return notify(self, "Choose a printing first.")
        d = DownloadPanel(self)
        ok = d.exec()
        d.deleteLater()
        if not ok:
            return
        self.save()
        self.downloading = True
        self.download_btn.setEnabled(False)
        self.cancel.clear()
        self.prog = QProgressDialog("Verifying downloads…", "Cancel", 0, 0, self)
        self.prog.setWindowModality(Qt.WindowModal)
        self.prog.setAutoClose(False)
        self.prog.setAutoReset(False)
        self.prog.canceled.connect(self.cancel.set)
        self.prog.show()
        rows = copy.deepcopy(self.pr.rows)
        options = self.pr.options.copy()

        def run():
            try:
                msg = export_project(self.pr, rows, options, self.cancel, self.events.progress.emit)
            except Exception as e:
                logging.exception("Export failed")
                msg = "Export stopped: " + str(e)
            self.events.exported.emit(msg)

        _download_executor.submit(run)

    def progress(self, i, n):
        if self.downloading and not self.cancel.is_set():
            self.prog.setMaximum(n)
            self.prog.setValue(i)
            self.prog.setLabelText(f"Processing {i} of {n} files…")

    def exported(self, msg):
        self.downloading = False
        self.download_btn.setEnabled(True)
        self.prog.close()
        self.prog.deleteLater()
        if not self.closed:
            notify(self, msg)

    def help(self):
        notify(
            self,
            self.t(
                """↑ Previous   ↓ Choose and advance   Shift+↓ Skip
← → Browse printings   0 All prints / ranked view
Space Fullscreen   F Flip   C Compare   V Overview
Pin up to four prints to compare. Without pins C adds the next print.
S Preferred sets   T Tokens   R Retry   D Download
Ctrl+F Find   G Go to number   O Scryfall
Ctrl+Z or U Undo   Ctrl+Y Redo   Backspace Clear
A opens the first ranked preview without selecting it.
Selections are always manual. Token estimates need review.
Preview dimensions are for the displayed file. The gallery shows exported dimensions.""",
                "↑ 上一张  ↓ 选择并前进  Shift+↓ 跳过\\n← → 浏览  0 所有印刷  F 翻面  空格 全屏\\nC 对比  V 总览  S 优先系列  T 衍生物  D 下载\\nCtrl+F 查找  Ctrl+Z 撤销  Ctrl+Y 重做  R 重试  G 跳转  O 官网\\nA 仅预览第一张，不会自动选择。",
            ),
        )

    def eventFilter(self, obj, e):
        if (
            self.closed
            or e.type() != QEvent.KeyPress
            or QApplication.activeModalWidget()
            or QApplication.activePopupWidget()
            or QApplication.activeWindow() != self
        ):
            return False
        key = e.key()
        mods = e.modifiers()
        if mods & Qt.ControlModifier and key == Qt.Key_F:
            self.search.setFocus()
            self.search.selectAll()
            return True
        if self.search.hasFocus():
            if key == Qt.Key_Escape:
                self.search.clear()
                self.search.clearFocus()
                return True
            return False
        if mods & Qt.ControlModifier:
            if key in (Qt.Key_Z, Qt.Key_Y):
                self.undo(key == Qt.Key_Y)
                return True
            return False
        if mods & Qt.AltModifier:
            return False
        if key == Qt.Key_G:
            if self.pr.rows:
                n, ok = QInputDialog.getInt(
                    self, "Go to card", "Entry number", self.pr.index + 1, 1, len(self.pr.rows)
                )
                if ok:
                    self.only.setCurrentIndex(0)
                    self.search.clear()
                    self.go(n - 1)
            return True
        actions = {
            Qt.Key_Up: lambda: self.move(-1),
            Qt.Key_Down: (lambda: self.move(1)) if mods & Qt.ShiftModifier else self.choose,
            Qt.Key_Left: lambda: self.shift(-1),
            Qt.Key_Right: lambda: self.shift(1),
            Qt.Key_0: self.toggle_all,
            Qt.Key_F: self.flip,
            Qt.Key_C: lambda: self.view(False),
            Qt.Key_Space: lambda: self.view(True),
            Qt.Key_A: lambda: self.show_print(0),
            Qt.Key_V: self.overview_dialog,
            Qt.Key_T: self.tokens,
            Qt.Key_S: self.preferences,
            Qt.Key_R: self.retry,
            Qt.Key_U: self.undo,
            Qt.Key_Backspace: self.clear_pick,
            Qt.Key_O: self.open_web,
            Qt.Key_D: self.download,
            Qt.Key_Question: self.help,
        }
        if key in actions:
            actions[key]()
            return True
        return False

    def closeEvent(self, e):
        if self.downloading and not ask(
            self, "Stop this export and close? Completed files can be resumed."
        ):
            e.ignore()
            return
        self.cancel.set()
        self.closed = True
        self.save_timer.stop()
        self.save()
        QApplication.instance().removeEventFilter(self)
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    settings = QSettings("LocalTools", "MTGArtPicker")
    lang = str(settings.value("ui_language", "en"))
    recent = settings.value("recent_projects", [])
    if not isinstance(recent, list):
        recent = []
    while True:
        start = StartDialog(recent=recent, ui_language=lang)
        if not start.exec() or not start.choice:
            return
        lang = start.lang
        mode, path = start.choice
        try:
            if mode == "new":
                d = NewProjectDialog(ui_language=lang)
                if not d.exec():
                    continue
                folder = Path(d.project_folder).expanduser().resolve()
                if project_files(folder):
                    raise ValueError(
                        "This folder already has a project. Use Continue or choose another folder."
                    )
                pr = Project(folder)
                pr.lang = lang
                pr.replace_cards(d.deck_text, d.duplicate_mode == "different")
                for raw in d.token_text.splitlines():
                    if not raw.strip() or raw.strip().startswith(("#", "//")):
                        continue
                    qty, name = token_entry(raw.strip())
                    if pr.separate:
                        pr.rows.extend(row(name, 1, True) for _ in range(qty))
                    else:
                        pr.rows.append(row(name, qty, True))
                if not pr.rows:
                    raise ValueError("Enter a card or token.")
            else:
                if not path or not (Path(path) / "project.json").is_file():
                    raise ValueError("Project unavailable. Browse to an existing project folder.")
                pr = Project(path)
                pr.load()
                if start.lang_explicitly_changed:
                    pr.lang = lang
            if start.offline.isChecked():
                pr.offline = True
            pr.recent = [Path(p) for p in recent if isinstance(p, str)][:15]
            pr.save()
            settings.setValue("ui_language", pr.lang)
            update_recent_projects(settings, str(pr.folder))
            setup_project_logging(pr.folder)
            break
        except Exception as e:
            notify(None, e)
    w = MainWindow(pr, settings)
    w.show()
    try:
        app.exec()
    finally:
        _STOP.set()
        for pool in (_scan_executor, _meta_executor, _disk_executor, _image_executor, _download_executor):
            pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()
