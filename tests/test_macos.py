"""macOS version of the code tied to the system (ukiyomi/native/macos/): folders, keys, shortcuts, login item,
Yomitan bridge, OCR, screen coordinates."""
import json
import plistlib
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

if sys.platform != "darwin":
    pytest.skip("macOS only", allow_module_level=True)

from ukiyomi.native.macos import browsers, input as keys, ocr, system  # noqa: E402

HIRAGINO = Path("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc")


def test_settings_logs_and_bridge_live_in_application_support():
    from ukiyomi import bridge
    base = Path.home() / "Library" / "Application Support" / "Ukiyomi"
    assert system.CONFIG_DIR == base and system.LOG_DIR == base / "logs"
    assert bridge.host_dir() == base / "yomitan_bridge"        # next to the logs (LOG_DIR.parent)
    assert system.system_language().isalpha()


def test_letters_follow_the_keyboard_layout():
    # whatever the layout (QWERTY, AZERTY…), the letter at QWERTY's A place is typed by that key
    letter = system.physical_key("a")
    assert keys.VK[letter] == system.QWERTY_KEYCODES["a"]
    assert sorted(system.letter_keycodes()) == sorted(system.QWERTY_KEYCODES)


def test_shortcuts_use_qt_names_of_mac_keys():
    assert keys.parse_hotkey("alt+s") == (keys.OPTION_KEY, keys.VK["s"])                 # Option+S
    assert keys.parse_hotkey("ctrl+alt+f1") == (keys.CMD_KEY | keys.OPTION_KEY, 0x7A)  # Command+Option+F1
    assert keys.parse_hotkey("win+q")[0] == keys.CONTROL_KEY                            # Control ⌃
    assert keys.parse_hotkey("esc") == (0, 0x35)
    for bad in ("alt+lbutton", "alt+é", "hyper+s", "", "alt+shift"):
        with pytest.raises(ValueError):
            keys.parse_hotkey(bad)
    assert keys.qt_to_spec("Meta+Q") == "win+q" and keys.qt_to_spec("Alt+S") == "alt+s"
    assert keys.qt_to_spec("Alt+S, Alt+D") is None


def test_held_keys_and_mouse_can_be_read():
    for name in ("lbutton", "shift", "alt", "ctrl", "esc", "s"):
        assert keys.key_down(keys.VK[name]) in (True, False)
    assert keys.other_key_down() in (True, False)


def test_global_shortcut_can_be_registered_and_released():
    hits = []
    hk = keys.HotkeyThread(hits.append)
    hk.start()
    try:
        assert hk.register(99, "ctrl+alt+shift+f19")
        hk.unregister(99)
        assert hk.register(99, "ctrl+alt+shift+f19")          # free again
        hk.simulate(99)
        assert hits == [99]
    finally:
        hk.stop()
    hk.join(2)
    assert not hk.is_alive()


def test_login_item_is_a_launch_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "launcher_app", lambda: None)     # without Ukiyomi.app: Python itself
    path = tmp_path / "LaunchAgents" / "ukiyomi.plist"
    assert not system.autostart_enabled(path) and not system.refresh_autostart(path)
    system.set_autostart(True, path)
    job = plistlib.loads(path.read_bytes())
    assert job["Label"] == system.LABEL and job["RunAtLoad"] is True
    assert job["ProgramArguments"][1:] == ["-m", "ukiyomi", "run"]
    job["ProgramArguments"][0] = "/old/place/python"                # project moved since
    path.write_bytes(plistlib.dumps(job))
    assert system.refresh_autostart(path)
    assert plistlib.loads(path.read_bytes()) == system.autostart_plist()
    system.set_autostart(False, path)
    assert not system.autostart_enabled(path)


def test_bridge_is_registered_with_the_browsers_used_on_this_mac(tmp_path):
    home, folder = tmp_path / "home", tmp_path / "host"
    (home / "Library" / "Application Support" / "Mozilla").mkdir(parents=True)     # only Firefox was used
    assert browsers.install_bridge(folder=folder, home=home, python=Path("/usr/bin/python3")) == ["firefox"]
    found = browsers.bridge_registered(home=home)
    assert found["firefox"] is not None and found["chrome"] is None
    data = json.loads(found["firefox"].read_text(encoding="utf-8"))
    launcher = Path(data["path"])
    assert launcher == folder / browsers.LAUNCHER and launcher.stat().st_mode & 0o111      # executable
    assert launcher.read_text() == "#!/bin/sh\nexec /usr/bin/python3 -u -m ukiyomi bridge\n"
    other = browsers.hosts_dir("chrome", home)                      # yomitan-api installed by someone else
    other.mkdir(parents=True)
    (other / f"{browsers.HOST_NAME}.json").write_text(json.dumps({"path": "/elsewhere/host"}), encoding="utf-8")
    assert browsers.uninstall_bridge(folder=folder, home=home) == ["firefox"]
    assert browsers.bridge_registered(home=home) == {**{b: None for b in browsers.BROWSERS},
                                                     "chrome": other / f"{browsers.HOST_NAME}.json"}
    assert not launcher.exists()


def test_bridge_follows_the_project_to_its_new_folder(tmp_path):
    from ukiyomi.runtime import bridge_command
    home, folder = tmp_path / "home", tmp_path / "host"
    (home / "Library" / "Application Support" / "Mozilla").mkdir(parents=True)
    launcher = folder / browsers.LAUNCHER
    assert not browsers.refresh_bridge(folder=folder) and not launcher.exists()      # not installed: nothing
    browsers.install_bridge(folder=folder, home=home, python=Path("/old/place/.venv/bin/python"))
    description = browsers.hosts_dir("firefox", home) / f"{browsers.HOST_NAME}.json"
    before = description.read_bytes()
    # the project now lives elsewhere: the browser must start this folder's bridge, not the old one
    assert browsers.refresh_bridge(folder=folder)
    assert launcher.read_text() == browsers.launcher_text(*bridge_command())
    assert launcher.stat().st_mode & 0o111 and description.read_bytes() == before    # browsers untouched
    assert not browsers.refresh_bridge(folder=folder)                                 # up to date: nothing


def page_image():
    from PIL import Image, ImageDraw, ImageFont
    if not HIRAGINO.exists():
        pytest.skip("Hiragino font missing")
    img = Image.new("RGB", (1280, 560), "white")
    d = ImageDraw.Draw(img)
    d.text((40, 40), "親譲りの無鉄砲で小供の時から損ばかりしている。", font=ImageFont.truetype(str(HIRAGINO), 38),
           fill="black")
    for i, ch in enumerate("一週間ほど腰を抜かした事がある"):
        d.text((1150, 80 + i * 30), ch, font=ImageFont.truetype(str(HIRAGINO), 28), fill="black")
    return img


def test_live_text_reads_horizontal_and_vertical_japanese():
    from ukiyomi.pipeline import ocr_image
    page = ocr_image(page_image(), ocr.LiveTextEngine())
    assert [(b.text, b.vertical) for b in page.blocks] == [
        ("親譲りの無鉄砲で小供の時から損ばかりしている。", False), ("一週間ほど腰を抜かした事がある", True)]
    assert page.hit(211, 62).char.text == "無"                      # one box per character
    assert page.hit(1164, 245).char.text == "腰"


def test_vision_reads_horizontal_japanese():
    from ukiyomi.pipeline import ocr_image
    page = ocr_image(page_image(), ocr.VisionEngine())
    assert page.blocks[0].text == "親譲りの無鉄砲で小供の時から損ばかりしている。"
    assert page.hit(211, 62).char.text == "無"


def test_live_text_cells_are_centred_on_the_characters():
    """Live Text's boxes are about centred but of uneven widths: cells from the start of a box to the start of the
    next one reached into the neighbour. Here the glyphs are 40 px wide, from x = 100."""
    from ukiyomi.engines import RawLine, RawWord
    from ukiyomi.layout import build_page
    from ukiyomi.model import Box
    widths = [20, 60, 24, 56]
    words = [RawWord(ch, Box(120 + 40 * i, 120, w, 40)) for i, (ch, w) in enumerate(zip("他には何", widths))]
    line_box = Box(180, 120, 160, 40)
    before = build_page([RawLine("他には何", line_box, words)], 600, 200)
    assert before.hit(135, 120).char.text == "に"                  # right part of 他: its neighbour
    page = build_page([RawLine("他には何", line_box, ocr._centred(words, line_box))], 600, 200)
    for i, ch in enumerate("他には何"):
        assert [page.hit(x, 120).char.text for x in (102 + 40 * i, 120 + 40 * i, 138 + 40 * i)] == [ch] * 3


def glyph_line(starts, width=32, y0=100, h=40, size=(200, 1400)):
    """Grey image of a line: each "glyph" is two thin-stroked halves with a blank in the middle (as い, は…)."""
    import numpy as np
    gray = np.full(size, 255, dtype=np.uint8)
    for x in starts:
        for a, b in ((x, x + width // 2 - 3), (x + width // 2 + 3, x + width)):   # the two halves
            gray[y0 + 4:y0 + h - 4, a:a + 3] = 0
            gray[y0 + 4:y0 + h - 4, b - 3:b] = 0
            gray[y0 + h // 2:y0 + h // 2 + 3, a:b] = 0
    return gray


def drifting_words(text, x0, widths, y=120, h=40):
    """Words laid end to end with uneven widths, as Live Text gives them."""
    from ukiyomi.engines import RawWord
    from ukiyomi.model import Box
    out, x = [], x0
    for ch, w in zip(text, widths):
        out.append(RawWord(ch, Box(x + w / 2, y, w, h)))
        x += w
    return out


def test_live_text_boxes_go_to_the_slots_of_their_glyphs():
    """Glyphs every 40 px; Live Text's boxes drift by up to half a glyph. Each character gets its glyph's slot,
    and the blank inside a glyph (い, は…) never becomes an edge."""
    from ukiyomi.model import Box
    text = "他にはいかがでしょうかね"
    starts = [104 + 40 * i for i in range(len(text))]
    gray = glyph_line(starts)
    widths = [30, 52, 34, 50, 30, 52, 34, 50, 30, 52, 34, 50]          # same total, uneven
    words = drifting_words(text, 100, widths)
    out = ocr._on_grid(words, Box(340, 120, 480, 40), gray)
    assert out is not None and [w.text for w in out] == list(text)
    for w, x in zip(out, starts):
        assert abs(w.box.cx - (x + 16)) <= 3 and 36 <= w.box.w <= 44, (w.text, w.box.cx, w.box.w)


def test_live_text_line_with_a_speaker_name_and_a_missing_character():
    """「はるか：」 then a wide blank and the line itself, at another phase; Live Text left one glyph out.
    The glyphs of the line still get their slots."""
    from ukiyomi.model import Box
    name = [104 + 36 * i for i in range(4)]                            # the name, closer set
    body = [320 + 40 * i for i in range(10)]
    gray = glyph_line(name + body, width=30)
    text = "はるか：これなんだけどうね"                                  # 13 read, 14 glyphs: one left out
    widths = [36, 36, 36, 36] + [76] + [50] * 8                     # over the whole line, as Live Text
    words = drifting_words(text, 100, widths)
    out = ocr._on_grid(words, Box(410, 120, 620, 40), gray)
    assert out is not None and len(out) == len(text)
    body_centres = [x + 15 for x in body]
    for w in out[5:]:                                                  # the body: on glyph centres
        assert min(abs(w.box.cx - c) for c in body_centres) <= 3, (w.text, w.box.cx)


def typeset(parts, y=100):
    """Grey image of a line set at an even pitch: [(text, font size, pitch)], one after the other from x = 100;
    each character centred in its cell, as type is set. (image, centre of each glyph)."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    if not HIRAGINO.exists():
        pytest.skip("Hiragino font missing")
    img = Image.new("L", (1400, 200), 255)
    d = ImageDraw.Draw(img)
    x, centres = 100, []
    for text, size, pitch in parts:
        font = ImageFont.truetype(str(HIRAGINO), size)
        for ch in text:
            d.text((x + pitch / 2, y + 20), ch, font=font, fill=0, anchor="mm")
            centres.append(x + pitch / 2)
            x += pitch
    return np.asarray(img), centres


def test_live_text_boxes_a_whole_cell_off_go_to_their_glyphs():
    """Live Text's first box twice too wide and a glyph it did not read (「心」は read 「心は): the boxes in between
    are a whole cell off. Each character still gets its own glyph, told by its shape."""
    from ukiyomi.model import Box
    glyphs = "日本のスポーツでは「心」は精神力だ"
    gray, centres = typeset([(glyphs, 36, 40)])
    read = glyphs.replace("」", "")
    words = drifting_words(read, 100, [80] + [40] * (len(read) - 1))
    out = ocr._on_grid(words, Box(100 + 20 * len(glyphs), 120, 40 * len(glyphs), 44), gray)
    assert out is not None and [w.text for w in out] == list(read)
    which = [i for i, ch in enumerate(glyphs) if ch != "」"]
    for w, i in zip(out, which):
        assert abs(w.box.cx - centres[i]) <= 3, (w.text, w.box.cx, centres[i])


class FakeReader:
    """Stands for Vision reading holes again: gives `lines` [(text, height, centre in the image)], keeps the
    images it was given."""
    def __init__(self, *lines):
        self.lines, self.images = lines, []

    def recognize(self, image):
        from ukiyomi.engines import RawLine
        from ukiyomi.model import Box
        self.images.append(image)
        return [RawLine(t, Box(image.width / 2, y, image.width, h)) for t, h, y in self.lines]


def test_live_text_glyph_left_out_is_read_again():
    """「心」は read 「心は by Live Text: the slot of 」 stays empty between two characters. It is read again with the
    characters around it (furigana read as a line of their own), and 」 gets that slot."""
    from PIL import Image
    from ukiyomi.model import Box
    glyphs = "日本のスポーツでは「心」は精神力だ"
    gray, centres = typeset([(glyphs, 36, 40)])
    read = glyphs.replace("」", "")
    words = drifting_words(read, 100, [80] + [40] * (len(read) - 1))
    out, holes = ocr._placed(words, Box(100 + 20 * len(glyphs), 120, 40 * len(glyphs), 44), gray)
    assert len(holes) == 1
    hole, k = holes[0], glyphs.index("」")
    assert hole.at == k and len(hole.boxes) == 1 and abs(hole.boxes[0].cx - centres[k]) <= 3
    assert (hole.before, hole.after) == (2, 2)
    reader = FakeReader(("しん", 12, 10), ("「心」は精", 40, 30))
    again, = ocr._read_again(Image.fromarray(gray), [hole], reader)
    assert again == "「心」は精"
    assert reader.images[0].width >= 5 * 40                          # the hole and two characters on each side
    filled = ocr._fill(out, hole, again)
    assert "".join(w.text for w in filled) == glyphs
    assert abs(filled[k].box.cx - centres[k]) <= 3


def test_live_text_glyph_read_again_corrects_its_neighbour_or_is_left_out():
    """Read again, 穏り (稲刈り, 刈 left out) becomes 稲刈り; a reading that does not line up with the characters
    around leaves the line as it was."""
    from ukiyomi.engines import RawWord
    from ukiyomi.model import Box
    words = [RawWord(ch, Box(100 + 40 * i, 120, 40, 40)) for i, ch in enumerate("取る＝穏り")]
    hole = ocr._Hole(at=4, boxes=[Box(300, 120, 40, 40)], x0=200, y0=100, x1=360, y1=140, before=2, after=1)
    filled = ocr._fill(words, hole, "＝稲刈り")
    assert "".join(w.text for w in filled) == "取る＝稲刈り"
    assert filled[4].box.cx == 300 and filled[3].box.cx == 220      # 稲 keeps 穏's cell
    assert ocr._fill(words, hole, "＝穏り") is words                  # nothing more read
    assert ocr._fill(words, hole, "") is words


def test_live_text_furigana_inside_their_line_are_left_out():
    """いなさく, read by Live Text as a line of its own inside the box of 「稲作」と呼ばれ: left out, so that pointing
    under 稲作 gives 稲作. Furigana next to their line, and a line of kana as large as the text, stay."""
    from ukiyomi.engines import RawLine
    from ukiyomi.model import Box
    base = RawLine("「稲作」と呼ばれ", Box(400, 120, 400, 70))          # y 85–155: text and furigana below
    inner = RawLine("いなさく", Box(330, 140, 100, 28))                 # y 126–154: inside it
    beside = RawLine("こめ", Box(500, 170, 60, 26))                     # y 157–183: under it, outside
    kana = RawLine("ありがとう", Box(400, 200, 300, 60))
    out = ocr._without_inner_furigana([base, inner, beside, kana])
    assert [l.text for l in out] == ["「稲作」と呼ばれ", "こめ", "ありがとう"]


def test_kanji_read_again_without_furigana_replace_live_texts_when_their_glyph_agrees():
    """Read again in their band alone, the kanji 主 (read 声 by Live Text) is taken; a reading whose glyph is not
    in the cell (一 for 本) and a change of a letter or a sign are not."""
    from ukiyomi.engines import RawWord
    from ukiyomi.model import Box
    gray, centres = typeset([("日本人の主食はＡ：", 36, 40)])
    words = [RawWord(ch, Box(c, 120, 40, 44)) for ch, c in zip("日本人の声食はＡ：", centres)]
    out = ocr._swap(words, "日一人の主食はＢ；", gray, 100, 140)
    assert "".join(w.text for w in out) == "日本人の主食はＡ："
    assert out[4].box is words[4].box
    assert ocr._swap(words, "日本人の声食はＡ：", gray, 100, 140) is words


def test_kanji_band_leaves_furigana_out():
    """The band read again holds the line's characters, not their furigana below."""
    import numpy as np
    from ukiyomi.engines import RawLine, RawWord
    from ukiyomi.model import Box
    gray, centres = typeset([("主食はお米です", 36, 40)])
    gray = gray.copy()
    gray[150:166, 100:180] = 0                                         # furigana below 主食
    words = [RawWord(ch, Box(c, 128, 40, 60)) for ch, c in zip("主食はお米です", centres)]
    x0, y0, x1, y1, p = ocr._body(RawLine("主食はお米です", Box(240, 128, 280, 60), words), gray)
    assert y0 <= 104 and 136 <= y1 < 150 and 38 <= p <= 42
    assert ocr._body(RawLine("abcお米", Box(240, 128, 280, 60), words[:5]), gray) is None   # English beside


def test_kanji_with_furigana_are_read_again_with_two_characters_around():
    """Furigana under 主食 (a block of a kana's height below the band): 主食 and two characters on each side are read
    again; a line without furigana is not."""
    from ukiyomi.engines import RawLine, RawWord
    from ukiyomi.model import Box
    gray, centres = typeset([("日本人の主食はお米です", 36, 40)])
    words = [RawWord(ch, Box(c, 128, 40, 60)) for ch, c in zip("日本人の主食はお米です", centres)]
    line = RawLine("日本人の主食はお米です", Box(320, 128, 440, 60), words)
    assert ocr._ruby_windows(words, gray, ocr._body(line, gray)) == []
    gray = gray.copy()
    gray[148:160, int(centres[4]) - 16:int(centres[5]) + 16] = 0          # しゅしょく below 主食
    assert ocr._ruby_windows(words, gray, ocr._body(line, gray)) == [(2, 7)]


def test_live_text_line_after_a_smaller_speaker_name():
    """「マイク：」 set smaller than what is said, at another pitch: what is said keeps its own pitch (the name's
    was forced on it)."""
    from ukiyomi.model import Box
    name, said = "マイク：", "うん、いいよ。"
    gray, centres = typeset([(name, 26, 28), (said, 36, 40)])
    widths = [28] * len(name) + [40] * len(said)
    words = drifting_words(name + said, 100, widths)
    out = ocr._on_grid(words, Box(100 + sum(widths) / 2, 120, sum(widths), 44), gray)
    assert out is not None and [w.text for w in out] == list(name + said)
    for w, c in zip(out[len(name):], centres[len(name):]):
        assert abs(w.box.cx - c) <= 3 and 36 <= w.box.w <= 44, (w.text, w.box.cx, c, w.box.w)


def test_live_text_boxes_go_to_their_slots_without_the_fonts(monkeypatch):
    """Without the Mac's Japanese fonts to draw the characters, the slots are given by Live Text's places alone."""
    monkeypatch.setattr(ocr, "_glyph", lambda ch: ())
    test_live_text_boxes_go_to_the_slots_of_their_glyphs()


def test_live_text_boxes_left_alone_without_an_even_pitch():
    """Proportional text (widths all different): no grid, Live Text's boxes are kept (centred)."""
    import random
    from ukiyomi.model import Box
    rnd = random.Random(3)
    starts, x = [], 104
    for _ in range(12):
        starts.append(x)
        x += rnd.choice([18, 26, 40, 55, 70])
    gray = glyph_line(starts, width=16)
    words = drifting_words("abcdefghijkl", 100, [x1 - x0 for x0, x1 in zip(starts, starts[1:] + [x])])
    assert ocr._on_grid(words, Box((100 + x) / 2, 120, x - 100, 40), gray) is None


def test_live_text_cells_are_not_moved_to_blank_columns(monkeypatch):
    """The move of the cells to the blank columns of the image (made for OneOCR's narrow boxes) cut い, は, う… in
    two with Live Text's boxes: it is skipped for this engine, and only for it."""
    from PIL import Image

    from ukiyomi import layout, pipeline
    from ukiyomi.engines import RawLine, RawWord
    from ukiyomi.model import Box
    moved = []
    monkeypatch.setattr(layout, "snap_cells_to_ink", lambda *args: moved.append(args))

    class Engine:
        name = "other"

        def recognize(self, image):
            return [RawLine("日本", Box(140, 120, 80, 40), [RawWord("日", Box(120, 120, 40, 40)),
                                                            RawWord("本", Box(160, 120, 40, 40))])]
    image = Image.new("RGB", (400, 200), "white")
    pipeline.ocr_image(image, Engine())
    assert len(moved) == 1
    Engine.snap_to_ink = ocr.LiveTextEngine.snap_to_ink
    pipeline.ocr_image(image, Engine())
    assert len(moved) == 1


def test_live_text_answers_an_ocr_thread():
    """In the app, OCR runs in a thread of its own; Live Text answers on the main thread, whose run loop is
    turned by Qt (here by the test)."""
    from concurrent.futures import ThreadPoolExecutor

    from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode
    engine, image = ocr.LiveTextEngine(), page_image()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(engine.recognize, image)
        end = time.monotonic() + 15
        while not future.done() and time.monotonic() < end:
            CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.02, False)
        assert len(future.result(timeout=0)) == 2
    assert ocr.ocr_ready() == system.screen_readable() and "Live Text available" in ocr.ocr_summary()


def test_open_engine_falls_back_from_the_windows_setting():
    from ukiyomi.engines import open_engine
    engine, reason = open_engine("oneocr")             # settings made on Windows
    assert engine.name == "livetext" and reason is None


def test_screen_coordinates_are_physical_pixels():
    if not system.screen_readable():
        pytest.skip("no Screen Recording permission for the app running the tests")
    screens = system.displays()
    (l, t, w, h), scale = screens[0]
    with system.open_capture() as cap:
        mon = cap.monitors[1]
        assert (mon["width"], mon["height"]) == (round(w * scale), round(h * scale))
        shot = cap.grab({"left": mon["left"], "top": mon["top"], "width": 200, "height": 100})
    assert shot.size == (200, 100) and len(shot.bgra) == 200 * 100 * 4       # full sharpness, no halving
    assert system.to_physical(l + 10, t + 20) == (round((l + 10) * scale), round((t + 20) * scale))
    assert system.to_points(*system.to_physical(l + 10, t + 20))[:2] == pytest.approx((l + 10, t + 20))
    x, y = keys.cursor_pos()
    assert isinstance(x, int) and isinstance(y, int)
    assert keys.window_rect_at(-10 ** 6, -10 ** 6) is None


def test_only_one_copy_runs(tmp_path):
    code = ("import time; from ukiyomi.native.macos import input as k; print(k.single_instance('test_lock'), "
            "flush=True); time.sleep(3)")
    first = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert first.stdout.readline().strip() == "True"
        second = subprocess.run([sys.executable, "-c", code.replace("time.sleep(3)", "0")],
                                capture_output=True, text=True, timeout=30)
        assert second.stdout.strip() == "False"
    finally:
        first.kill()
        first.wait()
        (system.CONFIG_DIR / "test_lock").unlink(missing_ok=True)


def test_menu_bar_icon_has_one_menu_with_the_mouse_layer_off():
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from ukiyomi.app import App
    from ukiyomi.config import Settings
    from ukiyomi.i18n import tr
    qapp = QApplication.instance() or QApplication([])
    app = App.__new__(App)
    app.s, app.qapp, app.icon = Settings(), qapp, QIcon()
    app.links, app._links_busy = {"yomitan": True, "anki": False}, True
    tray = app._make_tray()
    try:
        labels = [a.text().strip() for a in tray.contextMenu().actions() if a.text()]
        assert app._quick is None                                    # a click opens this menu, no second one
        assert labels[:2] == [tr("Read the screen ({key})").format(key="⌥S"),
                              tr("Choose the fixed area… ({key})").format(key="⌥⇧S")]
        assert "✓ Yomitan (navigateur)" in labels and "✗ Anki fermé : pas de ＋ ni de ✓" in labels
        assert labels.index("Touche pour chercher") < labels.index("⇧ Maj") < labels.index("⌘ Commande")
        assert "Souris sur le calque" in labels and "Retour de la souris" not in labels   # option, off on a Mac
        layer_action = next(a for a in tray.contextMenu().actions() if a.text() == "Souris sur le calque")
        assert layer_action.isCheckable() and not layer_action.isChecked()
        assert "Fermer le calque" in labels and labels[-1] == "Quitter"
        assert tray.toolTip().startswith("Ukiyomi — ⌥S : lire")
    finally:
        tray.hide()


def test_settings_window_speaks_mac():
    from PySide6.QtWidgets import QApplication

    from ukiyomi.config import Settings
    from ukiyomi.settings_ui import SettingsDialog
    QApplication.instance() or QApplication([])
    dlg = SettingsDialog(Settings(), autostart=True)
    assert dlg.autostart.text() == "Ouvrir Ukiyomi à l'ouverture de session"
    assert dlg.language.itemText(0) == "Automatique (langue de macOS)"
    assert [dlg.lookup.itemText(i) for i in range(3)] == ["⇧ Maj", "⌘ Commande", "⌥ Option"]
    assert dlg.mouse_layer.parentWidget() is not None and not dlg.mouse_layer.isChecked()   # for games, off
    assert "Accessibilité" in dlg.mouse_layer.toolTip() and not dlg.cursor_return.isEnabled()
    assert "sans ⌥S" in dlg.text_change.toolTip()
    dlg._accept()
    assert dlg.result_settings()[0].hotkey == "alt+s"


def test_bridge_launcher_keeps_odd_folder_names_in_one_piece(tmp_path):
    odd = tmp_path / "Mes projets $HOME `id` l'été" / "python"
    script = tmp_path / "launcher.sh"
    script.write_text(browsers.launcher_text(odd, "-c pass"), encoding="utf-8")
    out = subprocess.run(["/bin/sh", "-n", str(script)], capture_output=True, text=True)
    assert out.returncode == 0                                    # valid shell, nothing run from the name
    assert f"'{tmp_path}/Mes projets $HOME `id` l'\"'\"'été/python'" in script.read_text()


def test_login_item_opens_the_launcher_app_when_there_is_one(tmp_path, monkeypatch):
    from ukiyomi.runtime import SOURCE_ROOT
    app = tmp_path / "Ukiyomi.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    (app / "Contents" / "Resources" / "project_folder.txt").write_text(f"{SOURCE_ROOT}\n", encoding="utf-8")
    monkeypatch.setenv("UKIYOMI_APP", str(app))
    assert system.launcher_app() == app
    assert system.autostart_plist()["ProgramArguments"] == ["/usr/bin/open", str(app)]   # permissions of "Ukiyomi"
    (app / "Contents" / "Resources" / "project_folder.txt").write_text("/another/project\n", encoding="utf-8")
    monkeypatch.setattr(system.Path, "home", staticmethod(lambda: tmp_path / "nobody"))
    if not Path("/Applications/Ukiyomi.app").exists():
        assert system.launcher_app() is None                     # another project's app: Python itself
        assert system.autostart_plist()["ProgramArguments"][1:] == ["-m", "ukiyomi", "run"]


def test_downloaded_app_starts_itself_at_login_and_as_the_bridge(tmp_path, monkeypatch):
    """Ukiyomi.app made by make_mac_app.sh (PyInstaller): one program, also the bridge with "bridge"."""
    from ukiyomi import runtime
    app = tmp_path / "Ukiyomi.app"
    exe = app / "Contents" / "MacOS" / "Ukiyomi"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(runtime.sys, "executable", str(exe))
    assert runtime.app_bundle() == app.resolve()
    assert runtime.bridge_command() == (exe.resolve(), "bridge")
    assert system.autostart_plist()["ProgramArguments"] == ["/usr/bin/open", str(app.resolve())]
    home, folder = tmp_path / "home", tmp_path / "host"
    (home / "Library" / "Application Support" / "Mozilla").mkdir(parents=True)
    browsers.install_bridge(folder=folder, home=home)
    description = json.loads((browsers.hosts_dir("firefox", home) / f"{browsers.HOST_NAME}.json").read_text())
    assert description["path"] == str(folder / browsers.LAUNCHER)              # a script: it gives the argument
    assert (folder / browsers.LAUNCHER).read_text() == f"#!/bin/sh\nexec {exe.resolve()} bridge\n"
    moved = tmp_path / "Applications" / "Ukiyomi.app" / "Contents" / "MacOS" / "Ukiyomi"   # app moved: followed
    monkeypatch.setattr(runtime.sys, "executable", str(moved))
    assert browsers.refresh_bridge(folder=folder)
    assert (folder / browsers.LAUNCHER).read_text() == f"#!/bin/sh\nexec {moved} bridge\n"


def test_captures_of_other_pixel_formats_become_bgrx():
    import Quartz
    from PIL import Image
    rgbx = Image.new("RGB", (4, 2), (200, 30, 10)).convert("RGBX")       # red first: not what capture.py reads
    data = rgbx.tobytes()
    image = Quartz.CGImageCreate(4, 2, 8, 32, 16, Quartz.CGColorSpaceCreateDeviceRGB(),
                                 Quartz.kCGImageAlphaNoneSkipLast,
                                 Quartz.CGDataProviderCreateWithCFData(__import__("Foundation").NSData
                                                                       .dataWithBytes_length_(data, len(data))),
                                 None, False, Quartz.kCGRenderingIntentDefault)
    assert not system._is_bgrx(image)
    converted = system._to_bgrx(image, 4, 2)
    assert system._is_bgrx(converted)
    raw = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(converted)))
    b, g, r = raw[0], raw[1], raw[2]
    assert abs(r - 200) < 12 and abs(g - 30) < 12 and abs(b - 10) < 12


def test_overlay_windows_stay_visible_while_ukiyomi_is_in_the_background():
    """Ukiyomi never takes the focus from the app being read: without this, macOS hides its tool windows."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtWidgets import QApplication

    from ukiyomi.overlay import Overlay
    from ukiyomi.picker import RegionPicker
    QApplication.instance() or QApplication([])
    overlay = Overlay(exclude_capture=False)
    picker = RegionPicker(QRect(0, 0, 200, 100), 2.0, (0, 0), None)
    always = Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow
    assert all(w.testAttribute(always) for w in (overlay, overlay.popup, overlay.pointer, picker))


def test_without_screen_recording_nothing_is_read_and_the_setup_check_says_why(monkeypatch):
    from ukiyomi.setup_check import BAD, needs_setup
    asked = []
    monkeypatch.setattr(system, "screen_readable", lambda: False)
    monkeypatch.setattr(system, "ask_screen_access", lambda: asked.append(True))   # never opens System Settings
    with pytest.raises(OSError, match="Enregistrement de l'écran"):
        system.open_capture().grab({"left": 0, "top": 0, "width": 10, "height": 10})   # no silent empty capture
    assert not ocr.ocr_ready() and "NOT allowed" in ocr.ocr_summary()
    row = ocr.ocr_row()
    assert row.state == BAD and "Enregistrement de l'écran" in row.detail
    assert [label for label, _ in row.actions] == ["Autoriser l'accès à l'écran"]
    assert "relancez Ukiyomi" in row.actions[0][1]() and asked == [True]

    class Browser:
        def listening(self):
            return True
    assert needs_setup(Browser())                                  # even with Yomitan answering


def test_launcher_app_runs_ukiyomi_inside_its_own_program(tmp_path):
    """Ukiyomi.app runs the .venv's Python inside its own program (not the python command, which Homebrew
    restarts as Python.app): macOS then asks the Screen Recording permission for Ukiyomi alone."""
    import shutil
    from ukiyomi.runtime import SOURCE_ROOT
    if shutil.which("clang") is None or not (SOURCE_ROOT / ".venv" / "bin" / "python").exists():
        pytest.skip("needs Apple's command line tools and the project's .venv")
    built = subprocess.run(["sh", str(SOURCE_ROOT / "packaging" / "make_mac_launcher.sh"), str(tmp_path)],
                           capture_output=True, text=True, timeout=180)
    assert built.returncode == 0, built.stderr
    app = tmp_path / "Ukiyomi.app"
    assert (app / "Contents" / "Resources" / "project_folder.txt").read_text().strip() == str(SOURCE_ROOT)
    program = app / "Contents" / "MacOS" / "Ukiyomi"
    assert program.read_bytes()[:4] in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")      # compiled, not a script
    out = subprocess.run([str(program), "diagnose"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.startswith("Ukiyomi "), out.stderr      # the .venv's packages load


class FakeScroll:
    """What ScrollWatcher reads from an NSEvent of the scroll wheel."""

    def __init__(self, dy, precise=True, momentum=0):
        self.dy, self.precise, self.momentum = dy, precise, momentum

    def momentumPhase(self):  # noqa: N802
        return self.momentum

    def scrollingDeltaX(self):  # noqa: N802
        return 0.0

    def scrollingDeltaY(self):  # noqa: N802
        return self.dy

    def hasPreciseScrollingDeltas(self):  # noqa: N802
        return self.precise


def test_scrolling_the_page_is_seen_but_not_inertia_nor_a_resting_finger():
    calls = []
    watcher = keys.ScrollWatcher(lambda: calls.append(1))
    watcher.start()
    try:
        assert len(watcher._monitors) == 2                     # over other apps, and over Ukiyomi's card
        watcher._seen(FakeScroll(30, momentum=4))              # inertia of a scroll begun before the overlay
        watcher._seen(FakeScroll(1.5))                          # finger resting on the trackpad
        assert calls == []
        watcher._seen(FakeScroll(3))                            # real scrolling: 4.5 points in all
        assert calls == [1]
        watcher._seen(FakeScroll(1, precise=False))             # one notch of a plain mouse wheel
        assert calls == [1, 1]
    finally:
        watcher.stop()
    assert watcher._monitors == []
    watcher._seen(FakeScroll(50))                               # stopped: nothing more
    assert calls == [1, 1]


def test_app_closes_the_overlay_when_the_page_scrolls(monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from ukiyomi.app import App
    from ukiyomi.config import Settings
    QApplication.instance() or QApplication([])
    app = App.__new__(App)
    app.s, app.scroll_watch = Settings(), keys.ScrollWatcher(lambda: None)
    assert app._close_label() == "Échap ou défilement"
    closed = []
    app.close_overlay = lambda: closed.append(True)
    monkeypatch.setattr(QTimer, "singleShot", staticmethod(lambda _ms, f: f()))
    app.overlay = type("O", (), {"isVisible": lambda self: False})()
    app._on_scrolled()
    assert closed == []                                         # nothing shown: nothing to close
    app.overlay = type("O", (), {"isVisible": lambda self: True})()
    app._on_scrolled()
    assert closed == [True]


def test_messages_show_under_the_menu_bar():
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    from ukiyomi import overlay as ov
    from ukiyomi.native.macos.notify import Toaster
    QApplication.instance() or QApplication([])
    o = ov.Overlay(exclude_capture=False)
    o.cover(QRect(0, 0, 800, 300), 1.0, (0, 0))
    o._top_inset = 38                                           # menu bar of a Mac
    o.show_banner("No longer word")
    image = o.grab().toImage()
    d = image.devicePixelRatio()                                # 2 on a Retina screen: pixels, not points

    def alpha(x, y):
        return image.pixelColor(int(x * d), int(y * d)).alpha()
    assert alpha(400, 25) == 0                                                          # under the menu bar: free
    assert alpha(400, 38 + ov.BANNER_TOP + 15) > 150                                    # the pill
    assert Toaster().show("Zone fixe enregistrée")              # shown by Ukiyomi itself
    notice = ov._NOTICE
    area = QApplication.primaryScreen().availableGeometry()
    assert notice.isVisible() and notice.y() == area.top() + ov.BANNER_TOP and notice.width() <= notice.MAX_WIDTH
    assert notice.windowFlags() & ov.Qt.WindowType.WindowTransparentForInput            # never in the way
    notice.hide()


def test_card_never_takes_the_focus_from_the_app_being_read(monkeypatch):
    """Qt makes the whole app active when it raises a window: the card, raised at each word, took the focus from
    the PDF reader, which then no longer scrolled until clicked. Windows opened on purpose take it explicitly."""
    from ukiyomi.native.macos import notify
    monkeypatch.delenv("QT_MAC_SET_RAISE_PROCESS", raising=False)
    notify.ensure_identity(Path("."), Path("."), Path("/nonexistent"))
    import os
    assert os.environ["QT_MAC_SET_RAISE_PROCESS"] == "0"
    assert callable(keys.keep_passive) and callable(keys.bring_to_front)
    keys.keep_passive(0)                                        # not a macOS window (offscreen tests): nothing


def held_layer(start=(400, 300)):
    """A Mac mouse layer that holds the mouse on paper: its tap is never created nor enabled (the real mouse of
    the Mac running the tests stays free); events are given to its callback by hand."""
    from ukiyomi.native.macos.mouse_layer import MouseLayer
    signals = []
    layer = MouseLayer(lambda: signals.append(1))
    (l, t, w, h), scale = system.displays()[0]
    layer.state.engage((round(start[0] * scale), round(start[1] * scale)), (0, 0, round(w * scale), round(h * scale)))
    layer._frozen = (float(start[0]), float(start[1]))
    layer.beat()
    return layer, signals, scale


def mouse_event(kind, dx=0.0, dy=0.0, button=0, at=(400, 300)):
    import Quartz
    event = Quartz.CGEventCreateMouseEvent(None, kind, at, button)
    Quartz.CGEventSetDoubleValueField(event, Quartz.kCGMouseEventDeltaX, dx)
    Quartz.CGEventSetDoubleValueField(event, Quartz.kCGMouseEventDeltaY, dy)
    return event


def scroll_event(points, momentum=0, phase=0):
    import Quartz
    event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 1, int(points))
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGScrollWheelEventIsContinuous, 1)
    Quartz.CGEventSetDoubleValueField(event, Quartz.kCGScrollWheelEventPointDeltaAxis1, float(points))
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGScrollWheelEventMomentumPhase, momentum)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGScrollWheelEventScrollPhase, phase)
    return event


def test_mac_mouse_layer_holds_moves_and_drives_ukiyomis_pointer():
    import Quartz
    layer, signals, scale = held_layer()
    before = layer.pos
    assert layer._on_event(None, Quartz.kCGEventMouseMoved, mouse_event(Quartz.kCGEventMouseMoved, 10, -5), None) is None
    assert layer.pos == (before[0] + round(10 * scale), before[1] - round(5 * scale)) and signals == [1]
    drag = mouse_event(Quartz.kCGEventLeftMouseDragged, 3, 0)    # a drag moves it too (selection on the card)
    assert layer._on_event(None, Quartz.kCGEventLeftMouseDragged, drag, None) is None
    assert layer.pos[0] == before[0] + round(13 * scale)
    assert not layer.follows_cursor and layer.pointer_needed     # real cursor frozen: Ukiyomi draws its pointer


def test_mac_mouse_layer_uses_the_real_cursor_when_macos_lets_it_move():
    """macOS freezes the cursor only for the app in front: in a game, the real cursor moves and is the pointer."""
    import Quartz
    layer, _, _ = held_layer()
    assert not layer.pointer_needed                              # before any move: no pointer of Ukiyomi's
    move = mouse_event(Quartz.kCGEventMouseMoved, 10, -5, at=(410, 295))   # the real cursor moved
    assert layer._on_event(None, Quartz.kCGEventMouseMoved, move, None) is None     # still held from the game
    assert layer.follows_cursor and not layer.pointer_needed and layer.pos == system.to_physical(410, 295)
    later = mouse_event(Quartz.kCGEventMouseMoved, 30, 0, at=(440, 295))
    layer._on_event(None, Quartz.kCGEventMouseMoved, later, None)
    assert layer.pos == system.to_physical(440, 295)


def test_mac_mouse_layer_does_not_ask_macos_for_the_screens_on_each_move(monkeypatch):
    """Each call to macOS from the tap gives the GIL away; another Ukiyomi thread computing then made every move
    wait (~50 ms: the cursor froze and jumped). The screens are read when the tap is turned on, not per move."""
    import Quartz
    layer, _, _ = held_layer()
    frozen, _, scale = held_layer()                                 # real cursor frozen: Ukiyomi's pointer moves
    for one in (layer, frozen):
        one._screens = [((0, 0, 1000, 800), 2.0)]
    monkeypatch.setattr(system, "displays", lambda: pytest.fail("screens asked for during a move"))
    for follow, at in ((None, (410, 295)), (True, (440, 295))):     # first move, then the real cursor as pointer
        move = mouse_event(Quartz.kCGEventMouseMoved, 10, 0, at=at)
        assert layer._on_event(None, Quartz.kCGEventMouseMoved, move, None) is None
        assert layer.pos == (at[0] * 2, at[1] * 2)
    frozen._follow = False
    frozen._on_event(None, Quartz.kCGEventMouseMoved, mouse_event(Quartz.kCGEventMouseMoved, 5, 0), None)
    # held from (400, 300) at the scale of the Mac running the tests (2 on a Retina screen, 1 on GitHub's), then
    # moved by 5 points at the scale of the screens read when the tap was turned on
    assert frozen.pos == (round(400 * scale) + 5 * 2, round(300 * scale))


def test_mac_mouse_layer_shortens_pythons_switch_interval_while_a_tap_is_on():
    import sys
    from ukiyomi.native.macos.mouse_layer import SWITCH_INTERVAL_S, MouseLayer
    layer, before = MouseLayer(lambda: None), sys.getswitchinterval()
    try:
        layer._wheel_enabled = True
        layer._sync_switch()
        assert sys.getswitchinterval() == pytest.approx(SWITCH_INTERVAL_S)
        layer._enabled, layer._wheel_enabled = True, False          # still one tap on
        layer._sync_switch()
        assert sys.getswitchinterval() == pytest.approx(SWITCH_INTERVAL_S)
        layer._enabled = False
        layer._sync_switch()
        assert sys.getswitchinterval() == before
    finally:
        sys.setswitchinterval(before)


def test_app_draws_no_pointer_of_its_own_over_a_moving_cursor():
    from ukiyomi.app import App
    calls = []
    app = App.__new__(App)
    app.overlay = type("O", (), {"show_pointer": lambda self, x, y: calls.append(("show", x, y)),
                                 "hide_pointer": lambda self: calls.append(("hide",))})()
    for need in (False, True):                                   # unknown yet or cursor moving / frozen
        app.layer = type("L", (), {"pointer_needed": need})()
        app._draw_pointer(10, 20)
    assert calls == [("hide",), ("show", 10, 20)]


def test_mac_mouse_layer_holds_clicks_and_reports_them():
    import Quartz
    layer, _, _ = held_layer()
    for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGEventRightMouseDown):
        assert layer._on_event(None, kind, mouse_event(kind), None) is None
    middle = mouse_event(Quartz.kCGEventOtherMouseDown, button=2)
    assert layer._on_event(None, Quartz.kCGEventOtherMouseDown, middle, None) is None
    assert [e[:2] for e in layer.take_events()] == [("down", "left"), ("up", "left"), ("down", "right"),
                                                    ("down", "middle")]


def test_mac_mouse_layer_turns_scrolling_into_wheel_notches_without_inertia():
    import Quartz
    layer, _, _ = held_layer()
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(80), None) is None     # 2 notches
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(-40), None) is None    # 1 notch back
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(40, momentum=2), None) is None
    assert [e[1] for e in layer.take_events() if e[0] == "wheel"] == [240, -120, 0]   # inertia: held, worth 0

def test_mac_mouse_layer_lets_everything_through_when_idle_or_when_the_interface_hangs():
    import Quartz
    from ukiyomi.native.macos.mouse_layer import MouseLayer
    idle = MouseLayer(lambda: None)
    move = mouse_event(Quartz.kCGEventMouseMoved, 10, 0)
    assert idle._on_event(None, Quartz.kCGEventMouseMoved, move, None) is move       # not held: passes
    layer, _, _ = held_layer()
    layer._beat -= MouseLayer.WATCHDOG_S + 1                                         # no sign of life
    assert layer._on_event(None, Quartz.kCGEventMouseMoved, move, None) is move
    assert not layer.state.engaged                                                   # mouse given back


def test_mac_mouse_layer_thread_starts_and_stops_without_touching_the_mouse():
    from ukiyomi.native.macos.mouse_layer import MouseLayer, permission_text
    layer = MouseLayer(lambda: None)
    layer._make_tap = lambda: False                              # as without Accessibility: never a real tap here
    layer.start()
    assert layer._loop is not None and layer._tap is None        # no tap before the option is used
    layer.capture_wheel(True)                                    # no permission: the wheel is not held
    assert not layer.wheel_only and not MouseLayer.recover(None)
    layer.stop()
    layer.join(2)
    assert not layer.is_alive()
    assert "Accessibilité" in permission_text()


def test_with_the_mouse_layer_off_the_word_scrolling_is_held_when_its_wheel_option_is_off(monkeypatch):
    """"The wheel outside the word goes to the game" unchecked: the wheel stays with Ukiyomi (as on Windows), even with
    "Scrolling the page closes the overlay": it no longer goes through where the real cursor stood frozen."""
    import Quartz
    done = no_real_mouse(monkeypatch)
    layer, _, _ = held_layer()
    assert layer.pass_wheel is False
    assert not hasattr(layer, "pass_scrolling")
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(24, phase=1), None) is None
    assert layer.state.engaged and layer.take_left() is False and done == []
    assert [e[0] for e in layer.take_events()] == ["wheel"]     # a notch for the word (if the option is on)


def no_real_mouse(monkeypatch):
    """What leaving the layer would do to the real mouse (warp, free, post the event again), noted instead."""
    import Quartz
    done = []
    monkeypatch.setattr(Quartz, "CGWarpMouseCursorPosition", lambda where: done.append(("warp", tuple(where))))
    monkeypatch.setattr(Quartz, "CGAssociateMouseAndMouseCursorPosition", lambda on: done.append(("free", bool(on))))
    monkeypatch.setattr(Quartz, "CGEventPost", lambda tap, event: done.append(
        ("post", tuple(Quartz.CGEventGetLocation(event)), Quartz.CGEventGetType(event))))
    return done


def test_mac_layer_has_the_settings_of_the_windows_one():
    """Settings › Mouse shows "click outside the card" and "wheel outside the word" when the layer has them."""
    from ukiyomi.native.macos.mouse_layer import MouseLayer
    layer, _, _ = held_layer()
    assert hasattr(MouseLayer, "take_left")
    assert layer.pass_clicks is False and layer.pass_wheel is False        # off until the app says otherwise
    layer.pass_clicks = True
    assert layer.state.pass_clicks is True
    layer.set_keep([(1, 2, 3, 4)])
    assert layer.state.keep == [(1, 2, 3, 4)]
    assert layer.take_left() is False


def test_mac_layer_click_outside_the_card_ends_it_and_lands_under_ukiyomis_pointer(monkeypatch):
    import Quartz
    from ukiyomi.native.macos.system import to_points
    done = no_real_mouse(monkeypatch)
    layer, signals, scale = held_layer()
    layer.pass_clicks = True
    layer.set_keep([(0, 0, 10, 10)])                             # the card, far from the pointer
    move = mouse_event(Quartz.kCGEventMouseMoved, 30, 20)
    assert layer._on_event(None, Quartz.kCGEventMouseMoved, move, None) is None
    where = to_points(*layer.state.pos, layer._screens)[:2]
    assert where != (400, 300)                                   # the pointer moved, the real cursor did not
    click = mouse_event(Quartz.kCGEventLeftMouseDown, button=Quartz.kCGMouseButtonLeft)
    assert layer._on_event(None, Quartz.kCGEventLeftMouseDown, click, None) is None   # held where it was…
    assert done == [("warp", where), ("free", True), ("post", where, Quartz.kCGEventLeftMouseDown)]   # …sent there
    assert not layer.state.engaged and layer._frozen is None
    assert layer.take_left() is True and layer.take_left() is False  # the interface closes the card once
    assert layer.take_events() == []                             # the click is the game's, not Ukiyomi's
    up = mouse_event(Quartz.kCGEventLeftMouseUp, button=Quartz.kCGMouseButtonLeft)
    assert layer._on_event(None, Quartz.kCGEventLeftMouseUp, up, None) is up   # its release: from the mouse


def test_mac_layer_click_on_the_card_or_with_the_setting_off_stays_with_ukiyomi(monkeypatch):
    import Quartz
    done = no_real_mouse(monkeypatch)
    click = mouse_event(Quartz.kCGEventLeftMouseDown, button=Quartz.kCGMouseButtonLeft)
    layer, _, _ = held_layer()
    layer.pass_clicks = True
    x, y = layer.state.pos
    layer.set_keep([(x - 5, y - 5, 10, 10)])                     # the pointer is on the card
    assert layer._on_event(None, Quartz.kCGEventLeftMouseDown, click, None) is None
    assert layer.state.engaged and layer.take_left() is False
    assert [e[:2] for e in layer.take_events()] == [("down", "left")]
    layer, _, _ = held_layer()                                   # setting off: a click anywhere is Ukiyomi's
    assert layer._on_event(None, Quartz.kCGEventLeftMouseDown, click, None) is None
    assert layer.state.engaged and layer.take_left() is False
    assert done == []


def test_mac_layer_wheel_off_the_word_goes_to_the_game_under_the_pointer(monkeypatch):
    import Quartz
    from ukiyomi.native.macos.system import to_points
    done = no_real_mouse(monkeypatch)
    layer, _, _ = held_layer()
    layer.pass_wheel = True
    layer.wheel_zone = False
    where = to_points(*layer.state.pos, layer._screens)[:2]
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(24, phase=1), None) is None
    assert done == [("warp", where), ("free", True), ("post", where, Quartz.kCGEventScrollWheel)]
    assert not layer.state.engaged and layer.take_left() is True
    rest = scroll_event(24, phase=2)                             # rest of the gesture: the layer is over
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, rest, None) is rest


def test_mac_layer_wheel_on_the_word_or_with_a_button_down_stays_with_ukiyomi(monkeypatch):
    import Quartz
    done = no_real_mouse(monkeypatch)
    layer, _, _ = held_layer()
    layer.pass_wheel = True
    layer.wheel_zone = True                                      # gesture started on the word: it changes the word
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(24, phase=1), None) is None
    layer.wheel_zone = False                                     # the pointer drifts off: same gesture, still held
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(24, phase=2), None) is None
    assert layer.state.engaged and layer.take_left() is False
    assert [e[0] for e in layer.take_events()] == ["wheel", "wheel"]
    layer, _, _ = held_layer()                                   # a button held on the layer: not left mid-drag
    layer.pass_wheel = True
    down = mouse_event(Quartz.kCGEventLeftMouseDown, button=Quartz.kCGMouseButtonLeft)
    layer._on_event(None, Quartz.kCGEventLeftMouseDown, down, None)
    assert layer._on_event(None, Quartz.kCGEventScrollWheel, scroll_event(24, phase=1), None) is None
    assert layer.state.engaged and layer.take_left() is False
    assert done == []


def test_with_the_mouse_layer_its_wheel_option_decides_and_the_cursor_stays_when_scrolling_closes():
    from ukiyomi.app import App
    from ukiyomi.config import Settings
    app = App.__new__(App)
    app.s, app.scroll_watch = Settings(mouse_layer=True), keys.ScrollWatcher(lambda: None)
    app._set_wheel_capture = lambda on: None
    app.overlay = type("O", (), {"show_pointer": lambda self, x, y: None, "hide_pointer": lambda self: None})()
    layer = type("L", (), {"pass_clicks": False, "pass_wheel": False, "wheel_zone": False, "active": True,
                           "pos": (7, 8), "pointer_needed": False, "set_bounds": lambda self, b: None,
                           "set_keep": lambda self, rects: None, "take_left": lambda self: False})()
    app.layer = layer
    for scroll_closes in (True, False):                          # "Scrolling the page…" changes nothing here
        app.s.scroll_closes = scroll_closes
        for passes in (True, False):
            app.s.layer_wheel_passes = passes
            app._engage_layer((0, 0), (0, 0, 10, 10))
            assert layer.pass_wheel is passes and not hasattr(layer, "pass_scrolling")
            assert app._close_label().endswith("défilement") is (scroll_closes and passes)
    released = []
    app.layer = type("L", (), {"state": type("S", (), {"engaged": True})(), "active": True, "pos": (7, 8),
                               "release": lambda self, warp: released.append(warp)})()
    app.beat_timer = type("T", (), {"stop": lambda self: None})()
    app._scroll_closing = True                                   # closed by scrolling: no jump
    app._release_layer()
    app._scroll_closing = False                                  # Esc, click: back where it was (setting)
    app._release_layer()
    assert released == [(7, 8), None]


def test_settings_offer_the_scroll_option_on_a_mac():
    from PySide6.QtWidgets import QApplication

    from ukiyomi.config import Settings
    from ukiyomi.settings_ui import SettingsDialog
    QApplication.instance() or QApplication([])
    dlg = SettingsDialog(Settings(), autostart=False)
    assert dlg.scroll_close.parentWidget() is not None and dlg.scroll_close.isChecked()
    assert dlg.scroll_close.text() == "Faire défiler la page (trackpad, molette) ferme le calque"
    assert dlg.wheel_adjust.text() == "Sur un mot surligné, la molette change sa longueur"
    assert not dlg.wheel_adjust.isChecked() and dlg.wheel_adjust.parentWidget() is dlg.scroll_close.parentWidget()
    assert dlg.scroll_close.isEnabled()                          # without the mouse layer, it decides
    dlg.mouse_layer.setChecked(True)                             # with it, its own wheel option decides
    assert not dlg.scroll_close.isEnabled() and dlg.layer_wheel.isEnabled()
    dlg.mouse_layer.setChecked(False)
    assert dlg.scroll_close.isEnabled() and not dlg.layer_wheel.isEnabled()
    dlg.scroll_close.setChecked(False)
    dlg.wheel_adjust.setChecked(True)
    dlg._accept()
    assert (dlg.result_settings()[0].scroll_closes, dlg.result_settings()[0].wheel_adjust) == (False, True)


def watching_layer(signals):
    """The wheel watched as during the overlay (mouse not held), without any real tap."""
    from ukiyomi.native.macos.mouse_layer import MouseLayer
    layer = MouseLayer(lambda: signals.append(1))
    layer.beat()
    layer.wheel_only = True                                      # what watch_wheel(True) sets with its tap
    return layer


def test_a_scroll_gesture_is_decided_once_at_its_start():
    """Started on the word: the whole gesture is for the word, inertia included, even if the pointer leaves.
    Started elsewhere: the whole gesture goes to the page (where it closes the overlay)."""
    import Quartz
    signals = []
    layer = watching_layer(signals)
    wheel = Quartz.kCGEventScrollWheel
    layer.wheel_zone = True                                      # pointer resting on the highlighted word
    assert layer._on_wheel_event(None, wheel, scroll_event(40, phase=1), None) is None          # began
    layer.wheel_zone = False                                     # the pointer drifts off: same gesture
    assert layer._on_wheel_event(None, wheel, scroll_event(40, phase=2), None) is None          # changed
    assert layer._on_wheel_event(None, wheel, scroll_event(30, momentum=2), None) is None       # its inertia
    assert [e[:2] for e in layer.take_events()] == [("wheel", 120), ("wheel", 120)] and signals
    page = scroll_event(40, phase=1)                             # new gesture, out of the zone
    assert layer._on_wheel_event(None, wheel, page, None) is page
    later = scroll_event(40, phase=2)
    layer.wheel_zone = True                                      # reaches a word mid-gesture: still the page
    assert layer._on_wheel_event(None, wheel, later, None) is later
    inertia = scroll_event(30, momentum=2)
    assert layer._on_wheel_event(None, wheel, inertia, None) is inertia and layer.take_events() == []


def test_mouse_wheel_notches_split_gestures_by_pauses_and_moves():
    import Quartz
    from ukiyomi.native.macos import mouse_layer as ml
    layer = watching_layer([])
    wheel = Quartz.kCGEventScrollWheel

    def notch(at=(400, 300)):
        event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, 1)
        Quartz.CGEventSetLocation(event, at)
        return layer._on_wheel_event(None, wheel, event, None)
    layer.wheel_zone = True
    assert notch() is None and notch() is None                   # quick notches: one gesture, for the word
    layer.wheel_zone = False
    assert notch() is None                                       # still the same gesture
    layer._last_scroll -= ml.GESTURE_GAP_S + 0.1                 # a pause: a new gesture, out of the zone
    assert notch() is not None
    layer.wheel_zone = True
    layer._last_scroll -= ml.GESTURE_GAP_S + 0.1
    assert notch() is None                                       # resting on a word again: for the word
    layer.wheel_zone = False
    assert notch(at=(400 + 3 * ml.GESTURE_MOVE, 300)) is not None   # the mouse moved: a new gesture, at once


def test_wheel_watching_gives_the_wheel_back_when_the_interface_hangs():
    import Quartz
    from ukiyomi.native.macos.mouse_layer import MouseLayer
    layer = watching_layer([])
    layer.wheel_zone = True
    layer._beat -= MouseLayer.WATCHDOG_S + 1
    scroll = scroll_event(40, phase=1)
    assert layer._on_wheel_event(None, Quartz.kCGEventScrollWheel, scroll, None) is scroll and not layer.wheel_only
    layer.wheel_only, layer.state.engaged = True, True           # mouse layer on: its own tap decides
    layer.beat()
    assert layer._on_wheel_event(None, Quartz.kCGEventScrollWheel, scroll, None) is scroll

def test_the_wheel_means_the_word_only_after_resting_on_it_or_its_card(monkeypatch):
    """Not on a word merely passed over, nor right after moving: scrolling then closes the overlay."""
    import ukiyomi.app as app_module
    from ukiyomi.app import WHEEL_DWELL_S, App
    from ukiyomi.config import Settings
    from ukiyomi.model import Box, Char
    assert Settings().wheel_adjust is False                      # an option on a Mac, off by default
    clock = [100.0]
    monkeypatch.setattr(app_module.time, "monotonic", lambda: clock[0])
    app = App.__new__(App)
    app.s, app.scroll_watch = Settings(wheel_adjust=True), keys.ScrollWatcher(lambda: None)
    word = [Char("読", Box(100, 50, 20, 20)), Char("む", Box(120, 50, 20, 20))]    # 90..130 × 40..60
    card = (100, 80, 300, 200)                                   # left, top, right, bottom
    app.overlay = type("O", (), {"span": word, "hover": word[0],
                                 "on_popup": lambda self, x, y: card[0] <= x <= card[2] and card[1] <= y <= card[3]})()
    app.layer = type("L", (), {"wheel_zone": False})()
    first = app.shown = object()                                 # a card is shown
    app._sync_wheel_hold(115, 52)
    assert app.layer.wheel_zone is False                         # just arrived: scrolling still closes
    clock[0] += WHEEL_DWELL_S
    app._sync_wheel_hold(115, 52)
    assert app.layer.wheel_zone is True                          # resting on the word: the wheel is for it
    app._sync_wheel_hold(200, 150)                               # on its card: still the word
    assert app.layer.wheel_zone is True
    app._sync_wheel_hold(500, 52)                                # elsewhere: closes
    assert app.layer.wheel_zone is False
    app.shown = object()                                         # another word highlighted on the way
    app._sync_wheel_hold(115, 52)
    assert app.layer.wheel_zone is False and app.shown is not first   # merely passed over: closes
    app.s.wheel_adjust = False                                   # option off: never for the word
    clock[0] += 5
    app._sync_wheel_hold(115, 52)
    assert app.layer.wheel_zone is False

def test_shared_events_wait_on_threads():
    done = threading.Event()
    threading.Timer(0.05, done.set).start()
    assert ocr._wait(done, 2)                          # main thread: the run loop turns while waiting


def test_app_watches_the_wheel_while_the_overlay_is_shown_only_with_the_option():
    from ukiyomi.app import App
    from ukiyomi.config import Settings
    calls, beats = [], []
    app = App.__new__(App)
    app.s, app.scroll_watch = Settings(wheel_adjust=True), keys.ScrollWatcher(lambda: None)
    app.layer = type("L", (), {"watch_wheel": lambda self, on: calls.append(on) or True})()
    app.beat_timer = type("T", (), {"start": lambda self: beats.append(1)})()
    app._watch_wheel(True)                                       # overlay shown
    assert calls == [True] and beats == [1]
    app._watch_wheel(False)                                      # overlay closed
    app.s.wheel_adjust = False
    app._watch_wheel(True)                                       # option off: the wheel is never held
    assert calls == [True, False, False]


def test_wheel_on_the_word_says_when_macos_refuses_it():
    """Without the Accessibility permission the wheel cannot be held: scrolling on the word would close the
    overlay without a word of explanation. The user is told once."""
    from ukiyomi.app import App
    from ukiyomi.config import Settings
    told = []
    app = App.__new__(App)
    app.s, app.scroll_watch = Settings(wheel_adjust=True), keys.ScrollWatcher(lambda: None)
    app.layer = type("L", (), {"watch_wheel": lambda self, on: False, "denied": True,
                               "denied_reason": "not trusted", "ask_permission": staticmethod(lambda: False),
                               "permission_text": staticmethod(lambda: "Accessibility")})()
    app.beat_timer = type("T", (), {"start": lambda self: told.append("beat")})()
    app.notify = lambda text, error=False: told.append((text, error))
    app._watch_wheel(True)
    app._watch_wheel(False)
    app._watch_wheel(True)                                       # next overlay: not said again
    assert told == [("Accessibility", True)]
