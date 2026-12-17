# Changelog

## 1.1.0 (2026-12-10)

- Setup check, dictionaries: a **Recommended dictionaries** button downloads and imports a dictionary in one
  click (JMdict in English, French, German, Spanish and other languages; KANJIDIC; JMnedict), from the
  jmdict-yomitan project. Languages other than English know fewer words: they are offered together with the
  English JMdict, which answers for the missing ones. Importing your own `.zip` files (Jitendex, frequency
  lists…) is still there.
- Importing a newer edition of a dictionary (the date in its name changes) replaces the older one instead of
  adding a second copy, and an import can be cancelled.
- Setup check, Anki: a button copies AnkiConnect's add-on code, and the line turns green by itself once Anki
  answers; Ukiyomi now checks that AnkiConnect really answers, not only that its port is open.
- Setup check, text recognition: Ukiyomi tests it by reading a sample text. On Windows 10 (or when the Snipping
  Tool's recognition is unavailable), an **Install Japanese OCR** button installs Windows' Japanese text
  recognition (Windows asks for administrator permission).
- Two screens with different scaling (for example 100 % and 150 %) on Windows: the overlay and the card now show
  on the screen that was read.
- Setup check: the checks run in the background, so the window shows at once and never freezes (it could
  freeze while reading its sample text or waiting for Anki).
- Visual novels: an option reads the same area again 1 to 5 s after a click closes the overlay (the click has
  shown the next line): **Settings › Reading › After a click closes the overlay**.
- Card: the conjugation applied to the word read is named in plain words (食べなかった ← negative · past).
- Card: the room kept below the word for the kanji readings (unfolded by a click on a kanji) is measured with
  their real readings when the built-in dictionary knows them, so the card no longer jumps for kanji with many
  readings.
- Settings › Card: sliders for text size, width and background opacity, number of meanings shown, and a live
  preview of the card.
- Settings: an **Apply** button uses the settings at once and keeps the window open, to try them and come back.
- Settings › Dictionary: a **Recommended dictionaries…** button, as in the setup check.
- OneOCR now and then crashed while starting, and Ukiyomi then read with Windows' less accurate recognition until
  the next restart: it now tries OneOCR once more, and goes back to it when the setup check finds it working.

- The pronunciation and the dictionary downloads have their secure connections checked by Windows or macOS, like a
  browser: on some PCs, and in the Mac app, they could be refused.
- macOS: a ready-made app, **`Ukiyomi-<version>-macOS-apple-silicon.dmg`** (Macs with an Apple chip): drag
  Ukiyomi to Applications, nothing else to install. It is built on GitHub with each version; Intel Macs still
  install from the source code.
- macOS: with **On a highlighted word, the wheel changes its length** already on, a new or updated Ukiyomi never
  asked for the Accessibility permission, and scrolling on a word silently closed the overlay. Ukiyomi now asks
  macOS itself (its dialog adds the right app to the list), and the log says whether Accessibility is granted.

Thanks to @Beurreboule for the guided setup (recommended dictionaries, AnkiConnect), the Japanese OCR test and
installation on Windows, and the two-screen fix.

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
