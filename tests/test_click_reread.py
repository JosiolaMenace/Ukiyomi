"""Visual novels: the click that closes the overlay shows the next line; the same area is read again after a moment."""
from ukiyomi.config import CLICK_REREADS, Settings


class Timer:
    def __init__(self):
        self.started = None

    def start(self, ms):
        self.started = ms

    def stop(self):
        self.started = None


def make_app(seconds):
    from ukiyomi.app import App
    app = App.__new__(App)
    app.s = Settings(click_reread_s=seconds)
    app.cap_rect = (10, 20, 800, 200)
    app.closed, app.reads = 0, []
    app.close_overlay = lambda: setattr(app, "closed", app.closed + 1)
    app.read_screen = lambda rect=None, auto=False: app.reads.append((rect, auto))
    app.click_reread, app._click_reread_rect = Timer(), None
    app.active = app.busy = False
    app._picker = None
    return app


def test_click_closes_then_reads_the_same_area_again():
    app = make_app(2)
    app._close_by_click()
    assert app.closed == 1 and app.click_reread.started == 2000
    app._reread_after_click()
    assert app.reads == [((10, 20, 800, 200), True)]           # same area, without a message


def test_no_reread_when_off_or_when_already_reading():
    app = make_app(0)
    app._close_by_click()
    assert app.closed == 1 and app.click_reread.started is None
    app = make_app(3)
    app._close_by_click()
    app.active = True                                             # read again by hand meanwhile
    app._reread_after_click()
    assert app.reads == []


def test_setting_values_are_checked(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"click_reread_s": 7}', encoding="utf-8")
    assert Settings.load(path).click_reread_s == 0
    path.write_text('{"click_reread_s": 2}', encoding="utf-8")
    assert Settings.load(path).click_reread_s == 2 and 2 in CLICK_REREADS


def test_no_reread_over_a_window_of_ukiyomi(monkeypatch):
    from ukiyomi import app as app_module
    app = make_app(2)
    app._close_by_click()
    app._picker = object()                                        # choosing the fixed area
    app._reread_after_click()
    assert app.reads == []
    app = make_app(2)
    app._close_by_click()
    monkeypatch.setattr(app_module.QApplication, "activeWindow", staticmethod(lambda: object()))   # settings
    app._reread_after_click()
    assert app.reads == []


def test_only_a_click_starts_the_reread_not_the_wheel():
    from ukiyomi.pointer import WM_MOUSEWHEEL, PointerState

    class Layer:
        left_by_click = False

        def ack(self):
            pass

        def take_left(self):
            return True

    app = make_app(2)
    app.layer = Layer()
    app._on_pointer()
    assert app.closed == 1 and app.click_reread.started is None
    Layer.left_by_click = True
    app._on_pointer()
    assert app.closed == 2 and app.click_reread.started == 2000

    state = PointerState()
    state.pass_clicks = state.pass_wheel = True
    for msg, click in ((WM_MOUSEWHEEL, False), (0x0201, True)):   # 0x0201: left button pressed
        state.engage((5, 5), (0, 0, 100, 100))
        state.handle(msg, (5, 5), 120 << 16)
        assert state.left and state.left_click is click
