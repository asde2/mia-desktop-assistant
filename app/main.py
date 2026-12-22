"""Desktop assistant UI shell: transparent always-on-top window with the mascot.

Owns the Qt side of the world (window, tray, hotkeys) and publishes a thread-safe
UI snapshot that the voice/LLM pipeline fills in.
"""
from __future__ import annotations

import ctypes
import faulthandler
import logging
import math
import random
import signal
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QAction, QCursor, QGuiApplication, QIcon, QImage, QPixmap, QRegion
from PySide6.QtQuick import QQuickView
from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QMenu,
    QSlider,
    QSystemTrayIcon,
    QWidgetAction,
)

from . import APP_VERSION, config as cfgmod
from .config import Config
from .ui.chat_model import ChatModel
from .ui_state import UiState

ROOT = cfgmod.ROOT
LOG_DIR = cfgmod.LOG_DIR

WIN_W, WIN_H = 460, 620          # design size at ui_scale = 1.0
PET_RECT = (56, 192, 348, 420)
DOCK_RECT = (398, 228, 62, 260)
BUBBLE_H = 210


log = logging.getLogger("app")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8", mode="a")
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    root.addHandler(console)


def single_instance() -> bool:
    """Return True if we are the first instance (named mutex, cheap and robust)."""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW(None, False, "Local\\dsh_desktop_pet_mutex")
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


class Bridge(QObject):
    """QML-facing object: read-only properties + commands the UI can invoke."""

    micOnChanged = Signal()
    voiceEnabledChanged = Signal()
    walkingChanged = Signal()
    lookChanged = Signal()
    stateChanged = Signal()
    energyChanged = Signal()
    micLevelChanged = Signal()
    bubbleTextChanged = Signal()
    bubbleVisibleChanged = Signal()
    bubbleTypingChanged = Signal()
    uiScaleChanged = Signal()
    spriteUrlChanged = Signal()
    glowUrlChanged = Signal()
    shadowUrlChanged = Signal()
    iconUrlChanged = Signal()

    def __init__(self, app: "PetApp") -> None:
        super().__init__(app)
        self.app = app

    # ---- read-only state pushed by the poller -----------------------------
    @Property(bool, notify=micOnChanged)
    def micOn(self) -> bool:
        return self.app.ui.mic_on

    @Property(bool, notify=voiceEnabledChanged)
    def voiceEnabled(self) -> bool:
        return bool(self.app.pipeline.voice_enabled()) if self.app.pipeline else self.app.cfg.voice_enabled

    @Property(bool, notify=walkingChanged)
    def walking(self) -> bool:
        return self.app.ui.walking

    @Property(int, notify=walkingChanged)
    def walkDir(self) -> int:
        return self.app.ui.walk_dir

    @Property(float, notify=lookChanged)
    def look(self) -> float:
        return self.app.ui.look

    @Property("QVariantList", constant=True)
    def parallaxUrls(self) -> list:
        frames = sorted((ROOT / "assets" / "parallax").glob("p*.png"))
        return [QUrl.fromLocalFile(str(p)).toString() for p in frames]

    @Property("QVariantList", constant=True)
    def blinkUrls(self) -> list:
        frames = sorted((ROOT / "assets" / "parallax").glob("b*.png"))
        return [QUrl.fromLocalFile(str(p)).toString() for p in frames]

    @Property("QVariantList", constant=True)
    def talkUrls(self) -> list:
        frames = sorted((ROOT / "assets" / "parallax").glob("t*.png"))
        return [QUrl.fromLocalFile(str(p)).toString() for p in frames]

    @Property(bool, constant=True)
    def render3d(self) -> bool:
        return bool(self.app.render3d)

    @Property(str, constant=True)
    def pet3dUrl(self) -> str:
        page = ROOT / "assets" / "chan3d_pet" / "index.html"
        return QUrl.fromLocalFile(str(page)).toString()

    @Property(bool, constant=True)
    def forceBlink(self) -> bool:
        return bool(getattr(self.app, "_force_blink", False))

    @Property(str, notify=stateChanged)
    def state(self) -> str:
        return self.app.ui.state

    @Property(float, notify=energyChanged)
    def energy(self) -> float:
        return self.app.ui.energy

    @Property(float, notify=micLevelChanged)
    def micLevel(self) -> float:
        return self.app.ui.mic_level

    @Property(str, notify=bubbleTextChanged)
    def bubbleText(self) -> str:
        return self.app.ui.bubble_text

    @Property(bool, notify=bubbleVisibleChanged)
    def bubbleVisible(self) -> bool:
        return self.app.ui.bubble_visible

    @Property(bool, notify=bubbleTypingChanged)
    def bubbleTyping(self) -> bool:
        return self.app.ui.bubble_typing

    @Property(float, notify=uiScaleChanged)
    def uiScale(self) -> float:
        return self.app.cfg.ui_scale

    @Property(str, constant=True)
    def spriteUrl(self) -> str:
        return QUrl.fromLocalFile(str(ROOT / "assets" / "whale.png")).toString()

    @Property(str, constant=True)
    def glowUrl(self) -> str:
        return QUrl.fromLocalFile(str(ROOT / "assets" / "glow.png")).toString()

    @Property(str, constant=True)
    def shadowUrl(self) -> str:
        return QUrl.fromLocalFile(str(ROOT / "assets" / "shadow.png")).toString()

    @Property(str, constant=True)
    def blinkUrl(self) -> str:
        return QUrl.fromLocalFile(str(ROOT / "assets" / "blink.png")).toString()

    @Property(str, constant=True)
    def iconUrl(self) -> str:
        return QUrl.fromLocalFile(str(ROOT / "assets" / "icon.png")).toString()

    # ---- commands from QML -------------------------------------------------
    @Slot()
    def toggleMic(self) -> None:
        self.app.toggle_mic()

    @Slot()
    def toggleVoice(self) -> None:
        self.app.toggle_voice()

    @Slot()
    def wake(self) -> None:
        self.app.wake_from_ui()

    @Slot()
    def requestTextInput(self) -> None:
        self.app.open_chat()

    @Slot()
    def openChat(self) -> None:
        self.app.open_chat()

    @Slot(str)
    def sendChatText(self, text: str) -> None:
        self.app.send_chat_text(text)

    @Slot()
    def resetChat(self) -> None:
        self.app.reset_chat()

    @Slot()
    def pet3dLoaded(self) -> None:
        self.app.pet3d_loaded = True
        for delay in (1500, 5000, 12000, 30000):  # модель может грузиться дольше страницы
            QTimer.singleShot(delay, lambda: self.app.push_looks())
        logging.info("3D page finished loading")

    @Slot()
    def petted(self) -> None:
        self.app.on_petted()

    @Slot()
    def openSettings(self) -> None:
        self.app.open_settings()

    @Slot()
    def hidePet(self) -> None:
        self.app.hide()

    @Slot()
    def openMenu(self) -> None:
        self.app.show_menu_at_cursor()

    @Slot(int, int)
    def moveWindow(self, x: int, y: int) -> None:
        self.app.move_window(x, y)

    @Slot()
    def savePosition(self) -> None:
        self.app.save_position()


class PetApp(QObject):
    chatEvent = Signal(str, str)  # (kind, text) → chat window, always delivered on the GUI thread
    uiAction = Signal(str)        # hotkey thread → GUI thread (menus must not cross threads)

    def __init__(
        self,
        cfg: Config,
        shot: str | None = None,
        demo: bool = False,
        hear: str | None = None,
        say: str | None = None,
        look: float | None = None,
        force_blink: bool = False,
        render3d: bool = False,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self._shot = shot
        self._demo = demo
        self._hear = hear
        self._say = say
        self._forced_look = look
        self._force_blink = force_blink
        self.render3d = render3d
        self.pet3d_loaded = False
        self._last_look_push = 0.0
        self.ui = UiState()
        self.view = QQuickView()
        self.bridge = Bridge(self)
        self.chat_model = ChatModel()
        self.chat_view: QQuickView | None = None
        self.chatEvent.connect(self._on_chat_event, Qt.QueuedConnection)
        self.uiAction.connect(self._run_ui_action, Qt.QueuedConnection)
        self.pipeline = None
        self._dragging = False
        self._bubble_shown_at = 0.0
        self._walk_anim: QPropertyAnimation | None = None
        self._walk: dict | None = None
        self._walk_timer = QTimer(self)
        self._walk_timer.setInterval(16)
        self._walk_timer.timeout.connect(self._walk_tick)
        self._last_drag = 0.0
        self._wander_timer = QTimer(self)
        self._wander_timer.setSingleShot(True)
        self._wander_timer.timeout.connect(self._maybe_wander)
        self._walk_guard = QTimer(self)
        self._walk_guard.timeout.connect(self._guard_walk)
        self._walk_guard.start(160)
        self._topmost_timer = QTimer(self)
        self._topmost_timer.timeout.connect(self._keep_topmost)
        self._topmost_timer.start(2200)

        self._build_window()
        self._build_tray()
        self._build_hotkeys()

        self.poller = QTimer(self)
        self.poller.timeout.connect(self._sync_ui)
        self.poller.start(33)

        if self.render3d:
            # the WebEngine item appears only after the QML scene is built
            self._chan_timer = QTimer(self)
            self._chan_timer.timeout.connect(self._grab_chan_view)
            self._chan_timer.start(400)

        self._start_pipeline()
        if self.pipeline:
            self.pipeline.on_chat = self._from_pipeline_chat
        self._maybe_capture(demo)
        self._maybe_inject()
        self._schedule_wander()

    def _grab_chan_view(self) -> None:
        if getattr(self, "chan_view", None) is not None:
            self._chan_timer.stop()
            return
        root = self.view.rootObject()
        if root is not None:
            self.chan_view = root.findChild(QObject, "chan3d")
            if self.chan_view is not None:
                logging.info("3D view attached")
                self._chan_timer.stop()

    def _maybe_inject(self) -> None:
        """Debug seam: --hear behaves like a recognized phrase, --say like typed text."""
        if not (self._hear or self._say):
            return

        def _go() -> None:
            if not self.pipeline:
                return
            if self._hear:
                logging.info("inject (heard): %s", self._hear)
                self.pipeline.handle_wake_text(self._hear)
            elif self._say:
                logging.info("inject (typed): %s", self._say)
                self.pipeline.handle_user_text(self._say)

        QTimer.singleShot(4000, _go)

    # --------------------------------------------------------------- debug
    def _maybe_capture(self, demo: bool) -> None:
        """--demo fills the bubble, --shot saves the rendered window and exits."""
        if demo:
            self.ui.state = "speaking"
            self.ui.say(
                f"Привет! Я {self.cfg.name} {APP_VERSION} — китодевочка на твоём рабочем столе. "
                f"Теперь я учусь на опыте и умею сочинять музыку. "
                f"Скажи «{self.cfg.wake_words[0].capitalize()}» — и я услышу."
            )
            self.ui.energy = 0.62
        if not self._shot:
            return

        def _grab() -> None:
            img = self.view.grabWindow()
            path = Path(self._shot)
            path.parent.mkdir(parents=True, exist_ok=True)
            img.save(str(path))
            logging.info("shot saved: %s (%dx%d)", path, img.width(), img.height())
            logging.shutdown()
            import os

            os._exit(0)

        if not self.render3d:
            QTimer.singleShot(1600, _grab)
            return

        # the 3D page needs a few seconds: wait until the model reports ready
        tries = {"left": 80}

        def _poll() -> None:
            if self.pet3d_loaded or tries["left"] <= 0:
                logging.info("3d ready (loaded=%s, left=%d)", self.pet3d_loaded, tries["left"])
                QTimer.singleShot(1500, _grab)
                return
            tries["left"] -= 1
            QTimer.singleShot(400, _poll)

        QTimer.singleShot(1200, _poll)

    # ------------------------------------------------------------------ UI
    def _build_window(self) -> None:
        v = self.view
        v.setFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        v.setColor(Qt.transparent)
        v.resize(self._window_size())
        v.rootContext().setContextProperty("bridge", self.bridge)
        v.setSource(QUrl.fromLocalFile(str(ROOT / "app" / "ui" / "Scene.qml")))
        if v.status() == QQuickView.Error:
            for err in v.errors():
                logging.error("QML: %s", err.toString())
        self.restore_position()
        v.show()
        self._apply_mask()
        self._assert_topmost()
        v.setTitle(self.cfg.name)

    # ------------------------------------------------------------- topmost
    def _hwnd(self) -> int:
        try:
            return int(self.view.winId())
        except Exception:
            return 0

    def _assert_topmost(self) -> None:
        """Force the window into the topmost band without stealing focus."""
        hwnd = self._hwnd()
        if not hwnd:
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            HWND_TOPMOST = -1
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
            user32.SetWindowPos(
                hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            )
        except Exception:
            log.debug("SetWindowPos failed", exc_info=True)

    def _keep_topmost(self) -> None:
        if not self.cfg.always_on_top or not self.view.isVisible():
            return
        try:
            import ctypes

            ex_style = ctypes.windll.user32.GetWindowLongW(self._hwnd(), -20)  # GWL_EXSTYLE
            if not (ex_style & 0x00000008):  # WS_EX_TOPMOST lost
                log.info("topmost flag lost, restoring")
                self._assert_topmost()
        except Exception:
            pass

    def _window_size(self) -> QSize:
        s = float(self.cfg.ui_scale)
        return QSize(int(WIN_W * s), int(WIN_H * s))

    def _screen(self):
        scr = QGuiApplication.screenAt(self.view.geometry().center()) if self.view.isVisible() else None
        return scr or QGuiApplication.primaryScreen()

    def _visible_position(self) -> bool:
        point = self.view.position()
        size = self._window_size()
        screen = QGuiApplication.screenAt(point + QPoint(size.width() // 2, size.height() // 3))
        if screen is None:
            return False
        return screen.availableGeometry().intersects(QRect(point, size))

    def restore_position(self) -> None:
        pos = self.cfg.position
        if pos and len(pos) == 2:
            wanted = QPoint(int(pos[0]), int(pos[1]))
            size = self._window_size()
            screen = QGuiApplication.screenAt(wanted) or QGuiApplication.primaryScreen()
            avail = screen.availableGeometry()
            x = min(max(wanted.x(), avail.left()), max(avail.left(), avail.right() - size.width()))
            y = min(max(wanted.y(), avail.top()), max(avail.top(), avail.bottom() - size.height() + 10))
            self.view.setPosition(QPoint(x, y))
            return
        avail = QGuiApplication.primaryScreen().availableGeometry()
        size = self._window_size()
        self.view.setPosition(
            QPoint(avail.right() - size.width() - 20, avail.bottom() - size.height() + 8)
        )

    def save_position(self) -> None:
        p = self.view.position()
        self.cfg.position = [p.x(), p.y()]
        self.cfg.save()

    @Slot(int, int)
    def move_window(self, x: int, y: int) -> None:
        self.view.setPosition(QPoint(x, y))
        self._last_drag = time.time()

    def _apply_mask(self) -> None:
        """Keep only the sprite + dock (+ bubble while visible) clickable."""
        s = float(self.cfg.ui_scale)

        def scaled(rect: tuple[int, int, int, int]) -> QRect:
            return QRect(
                int(rect[0] * s), int(rect[1] * s), int(rect[2] * s), int(rect[3] * s)
            )

        if getattr(self, "render3d", False):
            # the 3D model is drawn by the page and is taller than the 2D sprite:
            # a sprite-shaped mask would slice the top of her head off.
            region = QRegion(scaled((18, 24, 424, 596)))
            region = region.united(QRegion(scaled(DOCK_RECT)))
            if self.ui.bubble_visible:
                region = region.united(QRegion(QRect(0, 0, int(WIN_W * s), int(BUBBLE_H * s))))
            self.view.setMask(region)
            return

        region = QRegion(scaled(PET_RECT)).united(QRegion(scaled(DOCK_RECT)))
        if self.ui.bubble_visible:
            region = region.united(QRegion(QRect(0, 0, int(WIN_W * s), int(BUBBLE_H * s))))
        self.view.setMask(region)

    # ------------------------------------------------------------- size/zoom
    def set_ui_scale(self, value: float, persist: bool = True) -> None:
        value = max(0.6, min(1.5, float(value)))
        old_size = self._window_size()
        old_pos = self.view.position()
        self.cfg.ui_scale = value
        if persist:
            self.cfg.save()
        new_size = self._window_size()
        self.view.resize(new_size)
        # keep the figurine roughly centred where it was
        self.view.setPosition(
            QPoint(
                old_pos.x() + (old_size.width() - new_size.width()) // 2,
                old_pos.y() + (old_size.height() - new_size.height()),
            )
        )
        self._apply_mask()
        self.bridge.uiScaleChanged.emit()

    def nudge_scale(self, delta: float) -> None:
        self.set_ui_scale(round(self.cfg.ui_scale + delta, 2))
        self.ui.notify(f"Размер {int(self.cfg.ui_scale * 100)}%")

    def test_microphone(self) -> None:
        """Sample the live input level for a few seconds and report it in a bubble."""
        if not self.pipeline:
            return
        self.ui.say("Скажи что-нибудь — слушаю микрофон…", hold=6)
        samples: list[float] = []
        timer = QTimer(self)
        timer.setInterval(80)

        def _tick() -> None:
            samples.append(float(self.pipeline.mic.level))
            if len(samples) >= 48:  # ~4 seconds
                timer.stop()
                top = max(samples) if samples else 0.0
                if top < 0.03:
                    verdict = "почти тишина — проверь микрофон (кнопка mute/уровень в Windows)"
                elif top < 0.12:
                    verdict = "слышу тихо, но речи хватит"
                else:
                    verdict = "слышу отлично"
                device = self.pipeline.mic.device
                self.ui.say(f"Уровень {top:.2f} — {verdict}\nУстройство: {device}", hold=8)

        timer.timeout.connect(_tick)
        self.ui.state = "listening"
        timer.start()

    def set_input_device(self, index: int) -> None:
        if self.pipeline:
            self.pipeline.set_input_device(index)

    def stop_speaking(self) -> None:
        if self.pipeline:
            self.pipeline.stop_speaking()

    def toggle_wander(self) -> None:
        self.cfg.wander_enabled = not self.cfg.wander_enabled
        self.cfg.save()
        if self.cfg.wander_enabled:
            self._schedule_wander()
        else:
            self._stop_walk()
        self.ui.notify("Гуляю по экрану" if self.cfg.wander_enabled else "Стою на месте")

    def toggle_autostart(self) -> None:
        from .autostart import set_enabled

        self.cfg.autostart = not self.cfg.autostart
        self.cfg.save()
        set_enabled(self.cfg.autostart)
        self._build_menu()
        self.ui.notify("Буду запускаться с Windows" if self.cfg.autostart else "Автозапуск выключен")

    def toggle_desktop(self) -> None:
        self.cfg.desktop_enabled = not self.cfg.desktop_enabled
        self.cfg.save()
        if not self.cfg.desktop_enabled and self.pipeline and self.pipeline.autoreply_enabled():
            self.pipeline.set_autoreply_user_enabled(False)
        self._build_menu()
        self.ui.notify(
            "Прямое управление мышью и клавиатурой включено"
            if self.cfg.desktop_enabled
            else "Прямое управление мышью и клавиатурой выключено"
        )

    def toggle_chat_sending(self) -> None:
        self.cfg.chat_enabled = not self.cfg.chat_enabled
        self.cfg.save()
        if not self.cfg.chat_enabled and self.pipeline and self.pipeline.autoreply_enabled():
            self.pipeline.set_autoreply_user_enabled(False)
        self._build_menu()
        self.ui.notify(
            "Отправка сообщений в чаты разрешена"
            if self.cfg.chat_enabled
            else "Отправка сообщений в чаты запрещена"
        )

    def toggle_autoreply(self) -> None:
        if not self.pipeline:
            return
        wanted = not self.pipeline.autoreply_enabled()
        ok, _message = self.pipeline.set_autoreply_user_enabled(wanted)
        if not ok:
            logging.getLogger("app").warning("autoreply toggle rejected")
        self._build_menu()

    # -------------------------------------------------------------- wandering
    def _schedule_wander(self) -> None:
        if not self.cfg.wander_enabled:
            return
        self._wander_timer.start(random.randint(15000, 30000))

    def _can_wander(self) -> bool:
        if not self.view.isVisible() or not self.cfg.wander_enabled:
            return False
        if time.time() - self._last_drag < 1.5:
            return False
        if self.menu.isVisible():
            return False
        if self.ui.state in ("thinking", "speaking"):
            return False
        if self.view.geometry().contains(QCursor.pos()):
            return False
        return True

    def _maybe_wander(self) -> None:
        if not self._can_wander():
            self._schedule_wander()
            return
        self._start_walk()

    def _start_walk(self) -> None:
        screen = self._screen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        size = self._window_size()
        cur = self.view.position()
        left = avail.left() + 8
        right = max(left, avail.right() - size.width() - 8)
        top = avail.top() + 30
        bottom = max(top, avail.bottom() - size.height() + 10)

        target = None
        for _ in range(16):
            tx = random.randint(left, right)
            ty = random.randint(top, bottom)
            dist = math.hypot(tx - cur.x(), ty - cur.y())
            if dist < 140:
                continue
            target = (tx, ty, dist)
            if dist > 280:
                break
        if target is None:
            self._schedule_wander()
            return

        tx, ty, dist = target
        speed = random.choice((250.0, 330.0, 410.0))
        duration = int(max(1100, min(8000, dist / speed * 1000)))
        self.ui.walk_dir = 1 if tx > cur.x() else -1
        self.ui.walking = True

        self._walk = {
            "sx": cur.x(),
            "sy": cur.y(),
            "ex": tx,
            "ey": ty,
            "t0": time.monotonic(),
            "dur": duration / 1000.0,
        }
        self._walk_timer.start()
        logging.info("walk -> (%d,%d) in %d ms", tx, ty, duration)

    def _walk_tick(self) -> None:
        walk = self._walk
        if walk is None:
            self._walk_timer.stop()
            return
        progress = (time.monotonic() - walk["t0"]) / max(0.05, walk["dur"])
        progress = min(1.0, max(0.0, progress))
        eased = 0.5 - math.cos(math.pi * progress) / 2.0  # ease-in-out sine
        x = int(walk["sx"] + (walk["ex"] - walk["sx"]) * eased)
        y = int(walk["sy"] + (walk["ey"] - walk["sy"]) * eased)
        self.view.setPosition(QPoint(x, y))
        if progress >= 1.0:
            self._walk_timer.stop()
            self._walk = None
            self._walk_finished()

    def _walk_finished(self) -> None:
        self.ui.walking = False
        self.ui.walk_dir = 0
        # keep the on-screen spot, but never persist a position outside the screen
        if self._visible_position():
            self.save_position()
        self._schedule_wander()

    def _stop_walk(self) -> None:
        self._walk_timer.stop()
        self._walk = None
        self.ui.walking = False
        self.ui.walk_dir = 0
        self.save_position()
        self._schedule_wander()

    def _guard_walk(self) -> None:
        if not self.ui.walking:
            return
        if (
            self.menu.isVisible()
            or self.ui.state in ("thinking", "speaking")
            or time.time() - self._last_drag < 0.4
            or not self.cfg.wander_enabled
        ):
            self._stop_walk()

    # ----------------------------------------------------------------- tray
    def _build_tray(self) -> None:
        icon = QIcon(str(ROOT / "assets" / "icon.png"))
        self.tray = QSystemTrayIcon(icon)
        self.tray.setToolTip(f"{self.cfg.name} {APP_VERSION} — голосовой ассистент")
        self.menu = QMenu()
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_tray)
        self.tray.show()

    def _build_menu(self) -> None:
        m = self.menu
        m.clear()
        self.act_mic = QAction("Микрофон включён", m, checkable=True)
        self.act_mic.setChecked(self.ui.mic_on)
        self.act_mic.triggered.connect(self.toggle_mic)
        m.addAction(self.act_mic)

        together = m.addMenu("Вместе с Мией")
        for title, phrase in (
            ("Урок китайского", "урок китайского"),
            ("Фокус на 40 минут", "фокус на 40 минут"),
            ("Не мешать час", "не мешай час"),
            ("Можно болтать", "можешь говорить"),
            ("Сценка на английском", "сценка на английском"),
            ("Приключение", "давай приключение"),
            ("Дневник Мии", "покажи свой дневник"),
            ("Потанцуй", "потанцуй"),
            ("Почитать скопированное вслух", "почитай буфер"),
            ("Объяснить скопированное (Ctrl+Alt+E)", "объясни буфер"),
            ("Исправить скопированное (Ctrl+Alt+R)", "исправь буфер"),
        ):
            together.addAction(title).triggered.connect(
                lambda _checked=False, text=phrase: self.ask_mia(text))

        self.skills_menu = m.addMenu("Мои команды")
        self.skills_menu.aboutToShow.connect(self._fill_skills_menu)
        self._fill_skills_menu()

        for heading, rows in (
            ("Гардероб", (("Что есть?", "гардероб"), ("Шапка Санты", "надень шапку санты"), ("Цветок", "надень цветок"),
                          ("Бантик", "надень бантик"), ("Очки", "надень очки"), ("Шарф", "надень шарф"),
                          ("Наушники", "надень наушники"), ("Шляпа волшебницы", "надень шляпу волшебницы"),
                          ("Корона", "надень корону"), ("Шапка выпускницы", "надень шапку выпускницы"),
                          ("Снять всё", "сними всё"), ("Пусть выбирает сама", "переоденься"))),
            ("Краски и китёнок", (("Розовые волосы", "покрась волосы в розовый"), ("Сиреневые волосы", "покрась волосы в сиреневый"),
                                  ("Белые волосы", "покрась волосы в белый"), ("Рыжие волосы", "покрась волосы в рыжий"),
                                  ("Чёрные волосы", "покрась волосы в черный"), ("Красное платье", "надень красное платье"),
                                  ("Белое платье", "надень белое платье"), ("Мятное платье", "надень мятное платье"),
                                  ("Зелёные глаза", "сделай зеленые глаза"), ("Золотые глаза", "сделай золотые глаза"),
                                  ("Вернуть родные цвета", "верни свои цвета"), ("Позвать китёнка", "позови китенка"),
                                  ("Спрятать китёнка", "убери китенка"))),
            ("Язык", (("Русский", "говори по-русски"), ("Английский", "говори по-английски"), ("Китайский", "говори по-китайски"),
                      ("Японский", "говори по-японски"), ("Корейский", "говори по-корейски"), ("Немецкий", "говори по-немецки"),
                      ("Другой иностранный голос", "смени иностранный голос"))),
            ("Фоновые звуки", (("Дождь", "включи дождь"), ("Море", "включи море"), ("Камин", "включи камин"),
                               ("Мягкий шум", "включи мягкий шум"), ("Тише", "фон тише"), ("Громче", "фон громче"),
                               ("Выключить", "выключи фон"))),
        ):
            sub = m.addMenu(heading)
            for title, phrase in rows:
                sub.addAction(title).triggered.connect(lambda _checked=False, text=phrase: self.ask_mia(text))

        self.act_voice = QAction("Голос включён", m, checkable=True)
        self.act_voice.setChecked(self._voice_on())
        self.act_voice.triggered.connect(self.toggle_voice)
        m.addAction(self.act_voice)

        self.act_voice_full = QAction("Озвучивать длинные ответы полностью", m, checkable=True)
        self.act_voice_full.setChecked(self._voice_full_on())
        self.act_voice_full.setToolTip(
            "Выключено — Мия озвучивает первые 3 предложения (до 230 символов). "
            "Включено — весь ответ целиком, до 1200 символов; дальше — в чате."
        )
        self.act_voice_full.triggered.connect(self.toggle_voice_full)
        m.addAction(self.act_voice_full)

        # Мия 3.4: юмор по настроению — можно выключить инициативу и/или
        # отдельные взрослые/чёрные стили.
        for attr, flag, label, tip in (
            (
                "act_humor_spontaneous", "humor_spontaneous_enabled",
                "Шутить по настроению (сама)",
                "Включено — Мия изредка сама шутит, когда у неё подходящее настроение. "
                "Выключено — шутит только по просьбе.",
            ),
            (
                "act_humor_adult", "humor_adult",
                "Пошлые шутки разрешены",
                "Взрослый флирт и двусмысленности; выключи, если хочешь только добрый юмор.",
            ),
            (
                "act_humor_dark", "humor_dark",
                "Чёрный юмор разрешён",
                "Мрачноватые шутки про абсурд и дедлайны; выключи, если хочешь без них.",
            ),
        ):
            act = QAction(label, m, checkable=True)
            act.setChecked(bool(getattr(self.cfg, flag, True)))
            act.setToolTip(tip)
            act.triggered.connect(lambda _checked=False, name=flag: self.toggle_humor_flag(name))
            setattr(self, attr, act)
            m.addAction(act)

        act_show = QAction("Показать на экране", m)
        act_show.triggered.connect(self.show_pet)
        m.addAction(act_show)

        act_chat = QAction("Чат с Мией (Ctrl+Alt+C)", m)
        act_chat.triggered.connect(self.open_chat)
        m.addAction(act_chat)

        act_mic_test = QAction("Проверить микрофон", m)
        act_mic_test.triggered.connect(self.test_microphone)
        m.addAction(act_mic_test)

        act_stop = QAction("Замолчать (Ctrl+Alt+X)", m)
        act_stop.triggered.connect(self.stop_speaking)
        m.addAction(act_stop)

        mic_menu = m.addMenu("Устройство ввода")
        try:
            import sounddevice as sd

            current = self.pipeline.mic.device if self.pipeline else None
            for index, dev in enumerate(sd.query_devices()):
                if dev["max_input_channels"] < 1:
                    continue
                label = f"{index}: {dev['name']}"[:64]
                action = QAction(label, mic_menu, checkable=True)
                action.setChecked(current == index)
                action.triggered.connect(lambda _=False, i=index: self.set_input_device(i))
                mic_menu.addAction(action)
        except Exception:
            logging.getLogger("app").warning("cannot list input devices", exc_info=True)

        act_new = QAction("Новый диалог", m)
        act_new.triggered.connect(self.new_dialog)
        m.addAction(act_new)

        act_learning = QAction("Чему я научилась (уроки)", m)
        act_learning.triggered.connect(self.show_learning)
        m.addAction(act_learning)

        act_music = QAction("Сочинить музыку…", m)
        act_music.triggered.connect(self.compose_music_from_tray)
        m.addAction(act_music)

        act_brief = QAction("Мой день — сводка", m)
        act_brief.triggered.connect(self.show_daily_brief)
        m.addAction(act_brief)

        act_notes = QAction("Мои заметки и дела", m)
        act_notes.triggered.connect(self.show_notes)
        m.addAction(act_notes)

        act_stop_music = QAction("Остановить музыку", m)
        act_stop_music.triggered.connect(self.stop_music)
        m.addAction(act_stop_music)

        act_diary = QAction("Дневник Мии", m)
        act_diary.triggered.connect(self.show_diary)
        m.addAction(act_diary)

        act_help = QAction("Что я умею (шпаргалка)", m)
        act_help.triggered.connect(self.show_help)
        m.addAction(act_help)

        m.addSeparator()
        label = QAction("Громкость", m)
        label.setEnabled(False)
        m.addAction(label)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(int(round(self.cfg.volume * 100)))
        slider.setMinimumWidth(170)
        slider.valueChanged.connect(lambda v: self.set_volume(v / 100.0, persist=False))
        slider.sliderReleased.connect(self._persist_volume)
        holder = QWidgetAction(m)
        holder.setDefaultWidget(slider)
        m.addAction(holder)

        size_label = QAction("Размер", m)
        size_label.setEnabled(False)
        m.addAction(size_label)
        size_slider = QSlider(Qt.Horizontal)
        size_slider.setRange(60, 150)
        size_slider.setValue(int(round(self.cfg.ui_scale * 100)))
        size_slider.setMinimumWidth(170)
        size_slider.valueChanged.connect(lambda v: self.set_ui_scale(v / 100.0, persist=False))
        size_slider.sliderReleased.connect(lambda: self.set_ui_scale(self.cfg.ui_scale, persist=True))
        size_holder = QWidgetAction(m)
        size_holder.setDefaultWidget(size_slider)
        m.addAction(size_holder)

        self.act_wander = QAction("Гуляет по экрану", m, checkable=True)
        self.act_wander.setChecked(bool(self.cfg.wander_enabled))
        self.act_wander.triggered.connect(self.toggle_wander)
        m.addAction(self.act_wander)

        self.act_autostart = QAction("Автозапуск с Windows", m, checkable=True)
        self.act_autostart.setChecked(bool(self.cfg.autostart))
        self.act_autostart.triggered.connect(self.toggle_autostart)
        m.addAction(self.act_autostart)

        m.addSeparator()
        self.act_desktop = QAction("Прямое управление ПК (мышь/клавиатура)", m, checkable=True)
        self.act_desktop.setChecked(bool(self.cfg.desktop_enabled))
        self.act_desktop.triggered.connect(self.toggle_desktop)
        m.addAction(self.act_desktop)

        self.act_chat_send = QAction("Отправка сообщений в чаты", m, checkable=True)
        self.act_chat_send.setChecked(bool(self.cfg.chat_enabled))
        self.act_chat_send.triggered.connect(self.toggle_chat_sending)
        m.addAction(self.act_chat_send)

        self.act_autoreply = QAction("Разрешить автоответ в чате", m, checkable=True)
        self.act_autoreply.setToolTip(
            "Автоответ включается только этим переключателем — вручную. "
            "Голосом, из чата или самой Мией он не включается. "
            "Пока выключен, Мия не читает чаты и не отвечает сама."
        )
        self.act_autoreply.setChecked(bool(self.pipeline and self.pipeline.autoreply_enabled()))
        self.act_autoreply.triggered.connect(self.toggle_autoreply)
        m.addAction(self.act_autoreply)

        m.addSeparator()
        self.act_top = QAction("Поверх всех окон", m, checkable=True)
        self.act_top.setChecked(bool(self.view.flags() & Qt.WindowStaysOnTopHint))
        self.act_top.triggered.connect(self.toggle_on_top)
        m.addAction(self.act_top)

        act_settings = QAction("Настройки…", m)
        act_settings.triggered.connect(self.open_settings)
        m.addAction(act_settings)

        m.addSeparator()
        act_quit = QAction("Выход", m)
        act_quit.triggered.connect(self.quit)
        m.addAction(act_quit)

    def _on_tray(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.show_pet()

    def show_menu_at_cursor(self) -> None:
        self._build_menu()
        self.menu.popup(QCursor.pos())

    def show_pet(self) -> None:
        self.view.show()
        self.view.raise_()
        self._assert_topmost()

    def hide(self) -> None:
        self.view.hide()

    # ------------------------------------------------------------- hotkeys
    def _build_hotkeys(self) -> None:
        self._hotkey_ok = False
        try:
            import keyboard  # type: ignore

            # `keyboard` callbacks run on its own listener thread: never touch Qt
            # widgets there.  Hop to the GUI thread through a queued signal.
            if self.cfg.hotkey_mic:
                keyboard.add_hotkey(self.cfg.hotkey_mic, lambda: self.uiAction.emit("mic"))
            if self.cfg.hotkey_voice:
                keyboard.add_hotkey(self.cfg.hotkey_voice, lambda: self.uiAction.emit("voice"))
            if self.cfg.hotkey_volume_up:
                keyboard.add_hotkey(self.cfg.hotkey_volume_up, lambda: self.uiAction.emit("vol_up"))
            if self.cfg.hotkey_volume_down:
                keyboard.add_hotkey(self.cfg.hotkey_volume_down, lambda: self.uiAction.emit("vol_down"))
            if self.cfg.hotkey_scale_up:
                keyboard.add_hotkey(self.cfg.hotkey_scale_up, lambda: self.uiAction.emit("scale_up"))
            if self.cfg.hotkey_scale_down:
                keyboard.add_hotkey(self.cfg.hotkey_scale_down, lambda: self.uiAction.emit("scale_down"))
            keyboard.add_hotkey("ctrl+alt+c", lambda: self.uiAction.emit("chat"))
            keyboard.add_hotkey("ctrl+alt+x", lambda: self.uiAction.emit("stop"))
            if getattr(self.cfg, "hotkey_explain", ""):
                keyboard.add_hotkey(self.cfg.hotkey_explain, lambda: self.uiAction.emit("explain"))
            if getattr(self.cfg, "hotkey_fix", ""):
                keyboard.add_hotkey(self.cfg.hotkey_fix, lambda: self.uiAction.emit("fix"))
            if self.cfg.hotkey_push_to_talk:
                pass  # press/release handled in the voice pipeline later
            self._hotkey_ok = True
        except Exception as exc:  # pragma: no cover - depends on host
            logging.warning("global hotkeys unavailable: %s", exc)

    @Slot(str)
    def _run_ui_action(self, name: str) -> None:
        actions = {
            "mic": self.toggle_mic,
            "voice": self.toggle_voice,
            "vol_up": lambda: self.nudge_volume(+0.1),
            "vol_down": lambda: self.nudge_volume(-0.1),
            "scale_up": lambda: self.nudge_scale(+0.05),
            "scale_down": lambda: self.nudge_scale(-0.05),
            "chat": self.open_chat,
            "stop": self.stop_speaking,
            "explain": lambda: self.clipboard_help("explain"),
            "fix": lambda: self.clipboard_help("fix"),
        }
        action = actions.get(name)
        if action:
            action()

    # -------------------------------------------------------------- actions
    def toggle_mic(self) -> None:
        new_state = not self.ui.mic_on
        self.ui.mic_on = new_state
        self.ui.touch()
        if self.pipeline:
            self.pipeline.set_mic_enabled(new_state)
        self._build_menu()
        self.ui.notify(f"Микрофон {'включён' if new_state else 'выключен'}")

    def _voice_on(self) -> bool:
        if self.pipeline:
            return bool(self.pipeline.voice_enabled())
        return bool(self.cfg.voice_enabled)

    def _voice_full_on(self) -> bool:
        pipeline = getattr(self, "pipeline", None)
        if pipeline:
            getter = getattr(pipeline, "voice_full_answers", None)
            try:
                if callable(getter):
                    return bool(getter())
                if getter is not None:
                    return bool(getter)
            except Exception:
                logging.getLogger("app").warning("cannot read voice_full_answers", exc_info=True)
        return bool(getattr(getattr(self, "cfg", None), "voice_full_answers", False))

    def toggle_voice_full(self) -> None:
        """Трей: озвучивать длинные ответы полностью или первые 3 предложения."""
        logger = logging.getLogger("app")
        new_state = not self._voice_full_on()
        handled = False
        if self.pipeline:
            setter = getattr(self.pipeline, "set_voice_full_answers", None)
            if callable(setter):
                try:
                    setter(new_state, persist=True)
                    handled = True
                except Exception:
                    logger.warning("cannot set voice_full_answers", exc_info=True)
        self.cfg.voice_full_answers = bool(new_state)
        if not handled:
            save = getattr(self.cfg, "save", None)
            if callable(save):
                try:
                    save()
                except Exception:
                    logger.warning("cannot persist voice_full_answers", exc_info=True)
        action = getattr(self, "act_voice_full", None)
        if action is not None:
            try:
                action.setChecked(bool(new_state))
            except Exception:
                logger.debug("cannot update voice_full action", exc_info=True)
        if new_state:
            self.ui.notify("Длинные ответы теперь озвучиваются полностью")
        else:
            self.ui.notify("Озвучиваю первые 3 предложения…")
        logger.info("voice_full_answers -> %s", bool(new_state))

    def toggle_humor_flag(self, flag: str) -> None:
        """Трей: инициатива юмора / пошлые / чёрные шутки."""
        logger = logging.getLogger("app")
        attr = {
            "humor_spontaneous_enabled": "act_humor_spontaneous",
            "humor_adult": "act_humor_adult",
            "humor_dark": "act_humor_dark",
        }.get(str(flag))
        if attr is None:
            return
        new_state = not bool(getattr(self.cfg, flag, True))
        setattr(self.cfg, flag, bool(new_state))
        save = getattr(self.cfg, "save", None)
        if callable(save):
            try:
                save()
            except Exception:
                logger.warning("cannot persist %s", flag, exc_info=True)
        action = getattr(self, attr, None)
        if action is not None:
            try:
                action.setChecked(bool(new_state))
            except Exception:
                logger.debug("cannot update %s action", attr, exc_info=True)
        messages = {
            "humor_spontaneous_enabled": (
                "Шучу сама, когда настроение подходящее.",
                "Ладно, шучу только по просьбе.",
            ),
            "humor_adult": ("Пошлые шутки разрешены.", "Без пошлости — только добрый юмор и лёгкая игра."),
            "humor_dark": ("Чёрный юмор разрешён.", "Чёрный юмор — без него, значит, светлее."),
        }
        on_msg, off_msg = messages[str(flag)]
        try:
            self.ui.notify(on_msg if new_state else off_msg)
        except Exception:
            pass
        logger.info("%s -> %s", flag, bool(new_state))

    def toggle_voice(self) -> None:
        new_state = not self._voice_on()
        if self.pipeline:
            self.pipeline.set_voice_enabled(new_state)
        self.cfg.voice_enabled = new_state
        self._build_menu()
        self.bridge.voiceEnabledChanged.emit()
        self.ui.notify("Голос включён" if new_state else "Голос выключен — отвечаю текстом в облачке")

    def set_volume(self, value: float, persist: bool = True) -> None:
        value = max(0.0, min(1.0, float(value)))
        self.cfg.volume = value
        if self.pipeline:
            self.pipeline.set_volume(value, persist=False)
        if persist:
            self.cfg.save()

    def nudge_volume(self, delta: float) -> None:
        self.set_volume(round(self.cfg.volume + delta, 2))
        self.ui.notify(f"Громкость {int(self.cfg.volume * 100)}%")

    def _persist_volume(self) -> None:
        if self.pipeline:
            self.pipeline.set_volume(self.cfg.volume, persist=True)
        else:
            self.cfg.save()

    def wake_from_ui(self) -> None:
        if self.pipeline:
            self.pipeline.wake()

    def ask_text(self) -> None:
        text, ok = QInputDialog.getText(None, self.cfg.name, "Что сделать?")
        if ok and text.strip() and self.pipeline:
            self.pipeline.handle_user_text(text.strip())

    def toggle_on_top(self) -> None:
        flags = self.view.flags()
        flags = flags & ~Qt.WindowStaysOnTopHint if (flags & Qt.WindowStaysOnTopHint) else flags | Qt.WindowStaysOnTopHint
        self.view.setFlags(flags)
        self.view.show()
        self.cfg.always_on_top = bool(flags & Qt.WindowStaysOnTopHint)
        self.cfg.save()
        if self.cfg.always_on_top:
            self._assert_topmost()
        self.ui.notify("Всегда поверх окон" if self.cfg.always_on_top else "Обычный слой окон")

    def open_settings(self) -> None:
        from .settings import open_settings_window

        open_settings_window(self)

    def show_learning(self) -> None:
        """Показать последние выученные уроки (Мия 3.0)."""
        report = self.pipeline.learning_report() if self.pipeline else "Уроки пока недоступны."
        self.ui.say(str(report)[:1400], hold=14.0)

    def show_daily_brief(self) -> None:
        """Быстрый вход в «Мой день»: передать команду пайплайну."""
        if self.pipeline:
            self.pipeline.handle_user_text("мой день")

    def show_notes(self) -> None:
        """Показать заметки и дела в облачке, не занимая агента."""
        try:
            from .brain import tools as tools_mod

            report = tools_mod.call("notes", {"action": "list"})
        except Exception:
            logging.exception("notes tray action failed")
            report = "Не получилось открыть заметки."
        self.ui.say(str(report)[:1600], hold=14.0)

    def stop_music(self) -> None:
        """Остановить воспроизведение своей музыки."""
        try:
            from .brain import tools as tools_mod

            tools_mod.call("music", {"action": "stop"})
            self.ui.notify("Музыка остановлена")
        except Exception:
            logging.exception("music stop action failed")

    def show_diary(self) -> None:
        """Показать последние записи личного дневника Мии."""
        try:
            from .brain import tools as tools_mod

            report = tools_mod.call("diary", {"action": "history"})
        except Exception:
            logging.exception("diary tray action failed")
            report = "Не получилось открыть дневник."
        self.ui.say(str(report)[:1600], hold=14.0)

    def show_help(self) -> None:
        """Показать шпаргалку по возможностям Мии 3.1."""
        if self.pipeline:
            self.pipeline.handle_user_text("что ты умеешь?")
        else:
            self.ui.say("Я Мия 3.1 — спроси меня «что ты умеешь?».", hold=10.0)

    def compose_music_from_tray(self) -> None:
        """Быстрый вход в композитор: спросить идею и отдать её агенту."""
        if not self.pipeline:
            return
        idea, ok = QInputDialog.getText(
            None,
            f"{self.cfg.name} {APP_VERSION} — музыка",
            "Какую музыку сочинить? (настроение, стиль, идея):",
        )
        if ok and str(idea or "").strip():
            self.pipeline.handle_user_text(
                "Сочини, пожалуйста, оригинальную инструментальную музыку: " + str(idea).strip()
            )

    # ------------------------------------------------------------------ chat
    def open_chat(self) -> None:
        if self.chat_view is None:
            view = QQuickView()
            view.setTitle(f"{self.cfg.name} {APP_VERSION} — чат")
            view.setColor(Qt.transparent)
            view.resize(QSize(440, 600))
            view.setResizeMode(QQuickView.SizeRootObjectToView)
            view.rootContext().setContextProperty("chatModel", self.chat_model)
            view.rootContext().setContextProperty("bridge", self.bridge)
            view.setSource(QUrl.fromLocalFile(str(ROOT / "app" / "ui" / "Chat.qml")))
            if view.status() == QQuickView.Error:
                for err in view.errors():
                    logging.error("chat QML: %s", err.toString())
            self.chat_view = view
            scr = QGuiApplication.primaryScreen().availableGeometry()
            view.setPosition(
                QPoint(scr.center().x() - 220, max(scr.top() + 40, scr.center().y() - 320))
            )
        self.chat_view.show()
        self.chat_view.raise_()
        self.chat_view.requestActivate()

    def _from_pipeline_chat(self, kind: str, text: str) -> None:
        """Called from worker threads; the signal hops to the GUI thread."""
        self.chatEvent.emit(kind, text)

    def _on_chat_event(self, kind: str, text: str) -> None:
        if kind == "user":
            self.chat_model.add("user", text)
        elif kind == "delta":
            self.chat_model.append_to_last(text)
        elif kind == "tool":
            self.chat_model.add("tool", text)
        elif kind == "final":
            self.chat_model.set_last(text)
        elif kind == "error":
            self.chat_model.add("error", text)

    def send_chat_text(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if self.pipeline:
            self.pipeline.handle_user_text(text)

    def reset_chat(self) -> None:
        self.chat_model.clear()
        if self.pipeline:
            self.pipeline.reset_context()

    def new_dialog(self) -> None:
        if self.pipeline:
            self.pipeline.reset_context()
        self.ui.notify("Начнём заново")

    def quit(self) -> None:
        # aboutToQuit снова зовёт quit(): без этой проверки выход уходил в круг
        # и программа навсегда оставалась в процессах.
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        try:
            if self.pipeline:
                self.pipeline.stop()
        finally:
            self.tray.hide()
            QApplication.quit()

    # ------------------------------------------------------------ pipeline
    def _start_pipeline(self) -> None:
        from .pipeline import Pipeline

        self.pipeline = Pipeline(self.cfg, self.ui, silent_warmup=self._demo)
        self.pipeline.start()

    # ---------------------------------------------------------------- sync
    def _sync_ui(self) -> None:
        ui = self.ui
        self._update_look()
        changed = ui.take_changes()
        if "state" in changed:
            self.bridge.stateChanged.emit()
        if "energy" in changed:
            self.bridge.energyChanged.emit()
        if "mic_level" in changed:
            self.bridge.micLevelChanged.emit()
        if "mic_on" in changed:
            self.bridge.micOnChanged.emit()
        if "bubble_text" in changed:
            self.bridge.bubbleTextChanged.emit()
        if "bubble_visible" in changed:
            self.bridge.bubbleVisibleChanged.emit()
            self._apply_mask()
        if "bubble_typing" in changed:
            self.bridge.bubbleTypingChanged.emit()
        if "move" in changed:
            self._push_move(ui.move)
        if "wear" in changed:
            self.push_wear()
        if "dye" in changed:
            self.push_dye()
        if "whale" in changed:
            self.push_whale(ui.whale)
        if "effect" in changed:
            name, ms, *_rest = f"{ui.effect}:0:0".split(":")
            if ms.isdigit() and (name.isalpha() or not name):
                self._run_js(f"window.__petEffect && window.__petEffect('{name}', {int(ms)});")
        if getattr(self, "render3d", False) and (ui.state == "speaking" or "energy" in changed):
            self._push_talk(ui.energy)
        if "walking" in changed or "walk_dir" in changed:
            self.bridge.walkingChanged.emit()
        if "look" in changed:
            self.bridge.lookChanged.emit()
        if ui.bubble_visible and not ui.bubble_typing and ui.bubble_timer_expired():
            ui.bubble_visible = False
            ui.bubble_text = ""

    def _update_look(self) -> None:
        """Head/body parallax target: follow the cursor, lean into a walk."""
        ui = self.ui
        if self._forced_look is not None:
            ui.look = float(self._forced_look)
            self._push_look()
            return
        geo = self.view.geometry()
        pos = QCursor.pos()
        target = 0.0
        if geo.adjusted(-180, -180, 180, 180).contains(pos):
            half = max(1, geo.width() / 2.0)
            target = max(-1.0, min(1.0, (pos.x() - geo.center().x()) / (half * 0.55)))
        elif ui.walking and ui.walk_dir:
            target = ui.walk_dir * 0.8
        ui.look = ui.look + (target - ui.look) * 0.16
        self._push_look()

    def _run_js(self, script: str) -> None:
        view = getattr(self, "chan_view", None)
        if view is not None and getattr(self, "render3d", False):
            view.runJavaScript(script, None)

    def _push_move(self, move: str) -> None:
        """Лицо или жест для 3D-модели (см. app/body.py)."""
        parts = str(move or "").split(":")
        if len(parts) != 4 or parts[0] not in ("face", "gesture") or not parts[2].isdigit():
            return
        name = parts[1] if parts[1].isalpha() else ""
        target = "__petReact" if parts[0] == "face" else "__petGesture"
        self._run_js(f"window.{target} && window.{target}('{name}', {int(parts[2])});")

    def push_wear(self) -> None:
        names = ",".join(n for n in str(self.ui.wear or "").split(",") if n.isalpha())
        self._run_js(f"window.__petWear && window.__petWear('{names}');")

    def push_dye(self) -> None:
        pairs = ",".join(p for p in str(self.ui.dye or "").split(",") if p.replace("-", "", 1).isalpha())
        self._run_js(f"window.__petDye && window.__petDye('{pairs}');")

    def push_whale(self, value: str) -> None:
        on, trick, *_rest = f"{value}::".split(":")
        self._run_js(f"window.__petWhale && window.__petWhale({1 if on == '1' else 0}, '{trick if trick.isalpha() else ''}');")

    def push_looks(self) -> None:
        """Повторить весь облик: страница могла загрузиться позже первых команд."""
        self.push_wear()
        self.push_dye()
        self.push_whale(str(self.ui.whale or "").split(":")[0])

    def _push_talk(self, energy: float) -> None:
        now = time.monotonic()
        if now - getattr(self, "_last_talk_push", 0.0) < 0.07:
            return
        self._last_talk_push = now
        self._run_js(f"window.__petTalk && window.__petTalk({max(0.0, min(1.0, float(energy))):.2f});")

    def on_petted(self) -> None:
        if self.pipeline:
            threading.Thread(target=self.pipeline.on_petted, daemon=True, name="petted").start()

    def clipboard_help(self, kind: str) -> None:
        if self.pipeline:
            self.pipeline.clipboard_help(kind)

    def _fill_skills_menu(self) -> None:
        """Список меняется на ходу, поэтому собирается при каждом открытии."""
        self.skills_menu.clear()
        skills = getattr(self.pipeline, "skills", None) if self.pipeline else None
        rows = [("Научить новой команде", "научу тебя новой команде")]
        rows += [(name.replace("&", "&&"), name) for name in (skills.names() if skills else [])]
        for title, phrase in rows:
            self.skills_menu.addAction(title).triggered.connect(lambda _checked=False, text=phrase: self.ask_mia(text))

    def ask_mia(self, text: str) -> None:
        if self.pipeline:
            self.pipeline.handle_user_text(text)

    def _push_look(self) -> None:
        """In 3D mode the character looks/leans via the three.js page."""
        if not getattr(self, "render3d", False):
            return
        now = time.monotonic()
        if now - getattr(self, "_last_look_push", 0.0) < 0.07:
            return
        self._last_look_push = now
        view = getattr(self, "chan_view", None)
        if view is None:
            return
        w = view.width() or 460
        h = view.height() or 620
        # small offsets = look around; a big one (walking) makes her trot
        if self.ui.walking and self.ui.walk_dir:
            x = w / 2 + self.ui.walk_dir * w * 0.36
        else:
            x = w / 2 + self.ui.look * w * 0.12
        y = h / 2 + 0.0
        script = f"window.__petMove && window.__petMove({x:.1f}, {y:.1f});"
        # PySide6 requires the second argument; None is the cheapest no-op.
        view.runJavaScript(script, None)


def main() -> int:
    setup_logging()
    log = logging.getLogger("app")
    log.info("=== starting %s ===", "pet")

    try:
        crash = open(LOG_DIR / "crash.log", "a", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(file=crash, all_threads=True)
    except Exception:
        log.warning("faulthandler unavailable", exc_info=True)

    def _excepthook(exc_type, exc, tb):  # noqa: ANN001
        log.critical("unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = _excepthook

    argv = list(sys.argv)
    shot = None
    hear = None
    say = None
    look = None
    demo = "--demo" in argv
    if "--shot" in argv:
        idx = argv.index("--shot")
        shot = argv[idx + 1]
        del argv[idx : idx + 2]
    if "--hear" in argv:
        idx = argv.index("--hear")
        hear = argv[idx + 1]
        del argv[idx : idx + 2]
    if "--say" in argv:
        idx = argv.index("--say")
        say = argv[idx + 1]
        del argv[idx : idx + 2]
    if "--look" in argv:
        idx = argv.index("--look")
        look = float(argv[idx + 1])
        del argv[idx : idx + 2]
    force_blink = "--blink" in argv
    argv = [a for a in argv if a != "--blink"]
    argv = [a for a in argv if a != "--demo"]

    if shot is None and not (hear or say) and not single_instance():
        log.warning("another instance is already running")
        return 0

    from PySide6.QtCore import QCoreApplication

    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    app = QApplication(argv)
    app.setQuitOnLastWindowClosed(False)

    cfg = Config.load()
    render3d = False
    if cfg.render_mode == "3d" and (ROOT / "assets" / "chan3d_pet" / "index.html").exists():
        try:
            from PySide6.QtWebEngineQuick import QtWebEngineQuick

            QtWebEngineQuick.initialize()
            render3d = True
            log.info("3D character enabled (three.js page)")
        except Exception:
            log.exception("WebEngine unavailable - falling back to the photo sprite")

    signal.signal(signal.SIGINT, lambda *_: app.quit())

    try:
        from .autostart import ensure as ensure_autostart

        ensure_autostart(cfg.autostart)
    except Exception:
        log.exception("autostart setup failed")
    pet = PetApp(
        cfg,
        shot=shot,
        demo=demo,
        hear=hear,
        say=say,
        look=look,
        force_blink=force_blink,
        render3d=render3d,
    )

    def _shutdown() -> None:
        # Мы уже внутри aboutToQuit: повторный app.quit() зациклил бы выход.
        if pet.pipeline and not getattr(pet, "_quitting", False):
            pet._quitting = True
            pet.pipeline.stop()

    app.aboutToQuit.connect(_shutdown)
    log.info("window up at %s", pet.view.position())
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
