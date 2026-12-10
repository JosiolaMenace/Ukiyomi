"""Windows: text recognition engines.

- "oneocr"  : engine of Windows 11's Snipping Tool, called directly (recommended)
- "windows" : Windows' built-in OCR (Windows.Media.Ocr), fallback when the Snipping Tool is missing, and the
              engine of Windows 10, whose Snipping Tool cannot read text (it needs the Japanese language)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

from PIL import Image

from ...engines import EngineStartError, OcrError, RawLine, RawWord
from ...i18n import tr
from ...model import Box

ONEOCR_DIR = Path.home() / ".config" / "oneocr"
ONEOCR_FILES = ("oneocr.dll", "oneocr.onemodel", "onnxruntime.dll")
# full path: never a "powershell.exe" placed in the current folder
POWERSHELL = str(Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                      "powershell.exe"))
WINDOWS_11_BUILD = 22000
LANGUAGE_SETTINGS = "ms-settings:regionlanguage"   # Windows settings › Time & Language › Language


def snipping_tool_reads_text() -> bool:
    """The Snipping Tool reads text (OneOCR) on Windows 11 only."""
    return sys.getwindowsversion().build >= WINDOWS_11_BUILD


# ---------------------------------------------------------------- OneOCR
def ensure_oneocr_files() -> None:
    """Copies the Snipping Tool's OCR files to ~/.config/oneocr if they are missing."""
    if all((ONEOCR_DIR / f).exists() for f in ONEOCR_FILES):
        return
    if not snipping_tool_reads_text():
        raise OcrError(tr("The Snipping Tool reads text only on Windows 11."))
    try:
        out = subprocess.run(
            [POWERSHELL, "-NoProfile", "-Command",
             "(Get-AppxPackage Microsoft.ScreenSketch).InstallLocation"],
            capture_output=True, text=True, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
    except Exception as e:  # noqa: BLE001
        raise OcrError(tr("Snipping Tool not found ({error})").format(error=e)) from e
    src = Path(out) / "SnippingTool"
    if not out or not src.is_dir():
        raise OcrError(tr("Ukiyomi reads the screen with the text recognition of Windows' Snipping Tool, which is "
                         "not installed: install “Snipping Tool” from the Microsoft Store, then restart Ukiyomi."))
    if not all((src / f).exists() for f in ONEOCR_FILES):     # version too old: no OCR in it yet
        raise OcrError(tr("This version of Snipping Tool has no text recognition yet: update it in the Microsoft "
                          "Store (Library › Get updates), then restart Ukiyomi."))
    try:
        ONEOCR_DIR.mkdir(parents=True, exist_ok=True)
        for f in ONEOCR_FILES:
            shutil.copy2(src / f, ONEOCR_DIR / f)
    except OSError as e:
        raise OcrError(tr("The files of Snipping Tool could not be copied: {error}").format(error=e)) from e


def _quad(r: dict) -> Box:
    return Box.from_quad(r["x1"], r["y1"], r["x2"], r["y2"], r["x3"], r["y3"], r["x4"], r["y4"])


_ONEOCR_START = threading.Lock()


class OneOcrEngine:
    name = "oneocr"
    MIN_SIDE = 50  # OneOCR refuses smaller images

    def __init__(self) -> None:
        with _ONEOCR_START:   # one start at a time (the reading engine, the setup check's test)
            ensure_oneocr_files()
            import oneocr
            try:
                self._engine = oneocr.OcrEngine()
            except Exception as e:  # noqa: BLE001
                raise EngineStartError(tr("OneOCR could not start: {error}").format(error=e)) from e

    def recognize(self, image: Image.Image) -> list[RawLine]:
        img = image.convert("RGB") if image.mode != "RGB" else image
        if img.width < self.MIN_SIDE or img.height < self.MIN_SIDE:
            # the canvas is enlarged without resizing: coordinates stay valid
            canvas = Image.new("RGB", (max(img.width, self.MIN_SIDE), max(img.height, self.MIN_SIDE)), img.getpixel((0, 0)))
            canvas.paste(img, (0, 0))
            img = canvas
        res = self._engine.recognize_pil(img)
        if res.get("error"):
            raise OcrError(str(res["error"]))
        lines = []
        for l in res.get("lines", []):
            words = [RawWord(w.get("text", ""), _quad(w["bounding_rect"]), w.get("confidence"))
                     for w in l.get("words", []) if w.get("bounding_rect")]
            lines.append(RawLine(l.get("text", ""), _quad(l["bounding_rect"]), words))
        return lines


# ---------------------------------------------------------------- Windows' built-in OCR (fallback)
def _joins_with_space(a: str, b: str) -> bool:
    """Windows separates every word with a space, even in Japanese: it is only kept between two Latin words."""
    from ...textutil import is_latin_alnum
    return bool(a and b) and is_latin_alnum(a[-1]) and is_latin_alnum(b[0])


class WindowsOcrEngine:
    """Windows text recognition (Windows.Media.Ocr), present on every Windows 10 / 11 once the
    Japanese language and its "optical character recognition" are added. Less accurate than OneOCR and no
    vertical text: fallback when the Snipping Tool is missing."""
    name = "windows"

    def __init__(self, language: str = "ja") -> None:
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine as WinOcr
        except ImportError as e:
            raise OcrError(tr("Windows text recognition is not available ({error}).").format(error=e)) from e
        if not WinOcr.is_language_supported(Language(language)):
            raise OcrError(tr("Windows' Japanese text recognition is not installed: in Windows settings, add the "
                              "Japanese language with its “Optical character recognition” feature."))
        self._engine = WinOcr.try_create_from_language(Language(language))
        self._max_side = int(WinOcr.max_image_dimension or 10000)

    def recognize(self, image: Image.Image) -> list[RawLine]:
        import asyncio
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import DataWriter
        img = image.convert("RGBA")
        scale = min(1.0, self._max_side / max(img.size))
        if scale < 1.0:
            img = img.resize((int(img.width * scale), int(img.height * scale)))
        writer = DataWriter()
        writer.write_bytes(img.tobytes("raw", "BGRA"))
        bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8,
                                                        img.width, img.height, BitmapAlphaMode.PREMULTIPLIED)

        async def run():
            return await self._engine.recognize_async(bitmap)

        result = asyncio.run(run())
        lines = []
        for ln in result.lines:
            words, text = [], ""
            for wd in ln.words:
                r = wd.bounding_rect
                x, y, w, h = r.x / scale, r.y / scale, r.width / scale, r.height / scale
                words.append(RawWord(wd.text, Box(x + w / 2, y + h / 2, w, h)))
                text += (" " if _joins_with_space(text, wd.text) else "") + wd.text
            if not words:
                continue
            l = min(w.box.cx - w.box.w / 2 for w in words)
            t = min(w.box.cy - w.box.h / 2 for w in words)
            r_ = max(w.box.cx + w.box.w / 2 for w in words)
            b = max(w.box.cy + w.box.h / 2 for w in words)
            lines.append(RawLine(text, Box((l + r_) / 2, (t + b) / 2, r_ - l, b - t), words))
        return lines


def windows_ocr_available(language: str = "ja") -> bool:
    """True if Windows' OCR can read this language (winrt packages present, language installed)."""
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine as WinOcr
        return bool(WinOcr.is_language_supported(Language(language)))
    except (ImportError, OSError):
        return False


# best engine first: open_engine() moves to the next one if the requested one does not start
ENGINES = {"oneocr": OneOcrEngine, "windows": WindowsOcrEngine}


def ocr_engines() -> dict:
    return dict(ENGINES)


def oneocr_present() -> bool:
    return all((ONEOCR_DIR / f).exists() for f in ONEOCR_FILES)


def ocr_ready() -> bool:
    """Cheap first-run check. Recognition probes belong to the setup dialog."""
    if snipping_tool_reads_text():
        return oneocr_present()
    return windows_ocr_available()


def probe(engine_type) -> str:
    """Exercise the recognition API too: model files alone do not prove readiness."""
    from PIL import ImageDraw, ImageFont
    try:
        sample = Image.new("RGB", (400, 100), "white")
        try:
            font = ImageFont.truetype("meiryo.ttc", 48)
            expected = "こんにちは"
        except OSError:  # Japanese display fonts are optional, independently of the OCR capability.
            font = ImageFont.load_default(size=48)
            expected = "12345"
        ImageDraw.Draw(sample).text((12, 12), expected, font=font, fill="black")
        try:
            engine = engine_type()
        except EngineStartError:   # OneOCR now and then crashes while starting: once more, as open_engine() does
            engine = engine_type()
        lines = engine.recognize(sample)
        if not any(expected in line.text.replace(" ", "") for line in lines):
            return tr("The OCR test text was not recognized.")
    except Exception as error:
        return str(error) or type(error).__name__
    return ""


def install_japanese_ocr() -> str:
    """Windows owns the UAC prompt. Wait for DISM before the setup dialog retests."""
    from PySide6.QtCore import QEventLoop, QProcess, Qt
    from PySide6.QtWidgets import QProgressDialog

    process = QProcess()
    progress = QProgressDialog(tr("Installing Japanese OCR…"), "", 0, 0)
    progress.setCancelButton(None)
    progress.setWindowModality(Qt.WindowModality.ApplicationModal)
    loop = QEventLoop()
    process.finished.connect(loop.quit)
    process.errorOccurred.connect(loop.quit)
    command = ("$ErrorActionPreference='Stop'; "
               "$p=Start-Process -FilePath ([IO.Path]::Combine([Environment]::SystemDirectory,'dism.exe')) "
               "-ArgumentList '/Online','/Add-Capability','/CapabilityName:Language.OCR~~~ja-JP~0.0.1.0' "
               "-WorkingDirectory ([Environment]::SystemDirectory) -Verb RunAs -Wait -PassThru; exit $p.ExitCode")
    process.start(POWERSHELL, ["-NoProfile", "-NonInteractive", "-Command", command])
    if process.state() != QProcess.ProcessState.NotRunning:   # refused at once (PowerShell blocked): no wait
        progress.show()
        loop.exec()
    progress.close()
    if process.error() == QProcess.ProcessError.FailedToStart:
        return tr("Windows PowerShell could not start. Add Japanese from “Language settings” instead.")
    if process.exitCode() == 3010:
        return tr("Restart Windows to finish installing Japanese OCR.")
    if process.exitCode() != 0:
        return tr("Installation failed or was cancelled (code {code}).").format(code=process.exitCode())
    return ""


def ocr_summary() -> str:
    return (f"OneOCR {'present' if oneocr_present() else 'missing'}"
            f"{'' if snipping_tool_reads_text() else ' (Windows 10: no Snipping Tool OCR)'}, Windows OCR (Japanese) "
            f"{'available' if windows_ocr_available() else 'missing'}")


def ocr_fallback_note() -> str:
    """OneOCR did not start (no Snipping Tool): Windows' OCR reads instead, less accurately
    (≈ 4 % errors versus 0.2 %). Nothing to say on Windows 10, which has no better engine."""
    if not snipping_tool_reads_text():
        return ""
    return tr("Using Windows' text recognition, which is less accurate. For better results, install Snipping Tool "
              "from the Microsoft Store, then restart Ukiyomi.")


STORE_SNIPPING_TOOL = "ms-windows-store://pdp/?productid=9MZ95KL8MR0L"


def ocr_row():
    """"Text recognition" line of the check window."""
    from ...setup_check import BAD, OK, WARN, Row, open_link
    details, actions = [], []
    if snipping_tool_reads_text():
        error = probe(OneOcrEngine)
        if not error:
            return Row("ocr", OK, tr("Text recognition"),
                       tr("Ready: a sample text was read with the Snipping Tool's recognition (OneOCR)."))
        details.append("OneOCR: " + error)
        actions.append((tr("Get Snipping Tool"), lambda: open_link(STORE_SNIPPING_TOOL)))
    error = probe(WindowsOcrEngine)
    details.append(tr("Japanese Windows OCR") + ": " + (error or tr("ready")))
    if error and not windows_ocr_available():
        actions.extend([(tr("Install Japanese OCR"), install_japanese_ocr),
                        (tr("Language settings"), lambda: open_link(LANGUAGE_SETTINGS))])
    state = BAD if error else (WARN if actions else OK)
    return Row("ocr", state, tr("Text recognition"), " · ".join(details), actions)
