# Changelog

## 1.1.0 (2026-12-09)

- Setup check, dictionaries: a **Recommended dictionaries** button downloads and imports a dictionary in one
  click (JMdict in English, French, German, Spanish and other languages; KANJIDIC; JMnedict), from the
  jmdict-yomitan project. Importing your own `.zip` files (Jitendex, frequency lists…) is still there.
- Setup check, Anki: a button copies AnkiConnect's add-on code, and the line turns green by itself once Anki
  answers; Ukiyomi now checks that AnkiConnect really answers, not only that its port is open.
- Setup check, text recognition: Ukiyomi tests it by reading a sample text. On Windows 10 (or when the Snipping
  Tool's recognition is unavailable), an **Install Japanese OCR** button installs Windows' Japanese text
  recognition (Windows asks for administrator permission).
- Two screens with different scaling (for example 100 % and 150 %) on Windows: the overlay and the card now show
  on the screen that was read.
- OneOCR now and then crashed while starting, and Ukiyomi then read with Windows' less accurate recognition until
  the next restart: it now tries OneOCR once more, and goes back to it when the setup check finds it working.

Thanks to @Beurreboule for these three contributions.

## 1.0.0 (2026-12-04)

First public version. Out of the box: English interface, plain hover (the card appears when the mouse rests
0.2 s on a word), built-in offline dictionary (the setup check helps import the first one), mouse on the overlay
and pronunciation off; everything can be changed in Settings.

- Screen OCR on demand (Alt+S): window under the mouse, around the mouse, whole screen or a fixed area;
  horizontal and vertical Japanese, furigana ignored. OneOCR (Snipping Tool) with Windows OCR as a fallback;
  on Windows 10, Windows OCR once the Japanese language is added (the setup check opens the right settings).
- Hover lookups in the built-in dictionary (offline, the default): import Yomitan dictionary .zip files
  (Jitendex, JMdict, KANJIDIC, frequency lists…), same deinflection as Yomitan. Or through Yomitan in the browser,
  with Ukiyomi's own bridge to the extension, installed in one click from the setup check; the bridge answers
  programs of this computer only, never web pages.
- Dictionary card: meanings, reading, estimated JLPT level, frequency, example sentence, optional second-language
  line, other possible words, kanji readings, optional ▶ to hear the word (JapanesePod101, needs the internet);
  adjustable text size, dark or light theme.
- Anki: one-key cards with the sentence read on screen (without the name box of a game's dialogue window) and kanji
  tiles, optional pronunciation (off by default), "already known" marks across the whole collection.
- Made for games: optional automatic re-read when the dialogue changes, text copy by selection; optionally, the
  mouse is held on the overlay while reading, and a click or the wheel outside the card goes straight to the
  game.
- Settings in tabs (Reading, Mouse, Dictionary, Card, Shortcuts, Anki, General), setup check window, diagnostic
  for bug reports, English and French interface, installer and portable version; the license texts of
  everything inside the app are in its `licenses` folder.
- macOS 13+: Ukiyomi.app in a `.dmg` for Apple silicon, nothing else to install (Intel Macs: from source, with
  `packaging/make_mac_launcher.sh` for an Ukiyomi.app launcher). Live Text reads the screen at Retina
  sharpness, vertical text included, with the Vision framework as a fallback; ⌥S / ⇧ shortcuts, menu bar icon,
  Yomitan bridge for Firefox, Zen, Chrome, Edge and Brave, opening at login; scrolling the page closes the
  overlay (optionally, on a highlighted word, the wheel changes its length), and Ukiyomi's messages show
  briefly under the menu bar; mouse on the overlay for games (Quartz event tap, off by default). Both options
  need the Accessibility permission, which Ukiyomi asks for when one of them is turned on.
