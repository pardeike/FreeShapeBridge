"""Expose the active Part Studio to GABS."""

from concurrent.futures import Future, TimeoutError
import logging
import os
from pathlib import Path
import sys

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication

import freeshape

# Frozen FreeShape cannot see packages in another Python installation.
_vendor = Path(__file__).resolve().with_name("freeshape_gabs_vendor")
if _vendor.is_dir():
    sys.path.insert(0, str(_vendor))

from freeshape_bridge import __version__ as bridge_version
from freeshape_bridge.tools import register_tools
from lib_gab import Server, ToolError

_LOG = logging.getLogger(__name__)


class Dispatcher(QObject):
    requested = Signal(object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.active = True
        self.busy = False
        self.requested.connect(self.run, Qt.ConnectionType.QueuedConnection)

    @Slot(object, object)
    def run(self, work, future):
        if not future.set_running_or_notify_cancel():
            return
        try:
            if not self.active:
                raise ToolError("The FreeShape bridge has stopped.")
            if self.busy:
                raise ToolError("FreeShape is already processing a bridge request.")
            self.busy = True
            try:
                result = work()
            finally:
                self.busy = False
            future.set_result(result)
        except Exception as error:
            future.set_exception(error)

    def call(self, work):
        future = Future()
        try:
            self.requested.emit(work, future)
        except RuntimeError:
            raise ToolError("The FreeShape bridge has stopped.") from None
        try:
            return future.result(timeout=5)
        except TimeoutError:
            if future.cancel():
                raise ToolError("FreeShape is busy. The operation did not start.") from None
            return future.result()


class Bridge:
    def __init__(self, window, host=None):
        self.server = Server.from_environment("FreeShape", freeshape.__version__)
        self.dispatcher = Dispatcher(window)
        register_tools(self.server, window, self.dispatcher.call, host=host)
        try:
            self.server.start()
        except OSError:
            self.dispatcher.deleteLater()
            raise
        self.app = QApplication.instance()
        self.window = window
        self.legacy = host is None
        if self.legacy:
            self.app.aboutToQuit.connect(self.stop)
            self.window.destroyed.connect(self.stop)

    def stop(self, destroyed_window=None):
        if not self.dispatcher.active:
            return
        self.dispatcher.active = False
        self.server.close()
        if self.legacy:
            self.app.aboutToQuit.disconnect(self.stop)
            if destroyed_window is None:
                self.window.destroyed.disconnect(self.stop)
        self.dispatcher.deleteLater()


def start(ctx, host=None):
    window = ctx.main
    if getattr(window, "_freeshape_gabs_bridge", None) is not None:
        ctx.message("The GABS bridge is already running.")
        return
    try:
        window._freeshape_gabs_bridge = Bridge(window, host)
    except (KeyError, ValueError, OSError) as error:
        ctx.message(f"Cannot start the GABS bridge. Check the GABS launch environment. {error}")
        return
    window.status.showMessage("The GABS bridge is running.", 6000)


def stop(ctx, *, announce=True):
    window = ctx.main
    bridge = getattr(window, "_freeshape_gabs_bridge", None)
    if bridge is not None:
        bridge.stop()
        window._freeshape_gabs_bridge = None
    if announce:
        window.status.showMessage("The GABS bridge is stopped.", 6000)


def _autostart(window, host=None):
    if getattr(window, "_freeshape_gabs_bridge", None) is not None:
        return
    try:
        window._freeshape_gabs_bridge = Bridge(window, host)
    except (KeyError, ValueError, OSError):
        _LOG.exception("Could not start the FreeShape bridge")


class StartOnShow(QObject):
    def eventFilter(self, target, event):
        if event.type() == QEvent.Type.Show:
            from freeshape.ui.mainwindow import MainWindow

            if isinstance(target, MainWindow):
                self.parent().removeEventFilter(self)
                QTimer.singleShot(0, target, lambda: _autostart(target))
                self.deleteLater()
        return False


def _schedule_start():
    from freeshape.ui.mainwindow import MainWindow

    app = QApplication.instance()
    windows = [window for window in app.topLevelWidgets()
               if isinstance(window, MainWindow) and window.isVisible()]
    if len(windows) == 1:
        window = windows[0]
        QTimer.singleShot(0, window, lambda: _autostart(window))
    elif not windows:
        app.installEventFilter(StartOnShow(app))
    else:
        _LOG.error("FreeShape bridge needs one main window. Start it from the Plugins menu.")


def register(api):
    api.info(name="FreeShape GABS bridge", version=bridge_version)
    autostart = (os.environ.get("FREESHAPE_GABS_AUTOSTART") == "1"
                 and os.environ.get("GABP_SERVER_PORT") and os.environ.get("GABP_TOKEN"))
    if getattr(api, "version", 1) >= 2:
        api.add_command("Start GABS bridge", lambda ctx: start(ctx, api.host))
        if autostart:
            api.on_ready(lambda host: _autostart(host.context().main, host))
        api.on_shutdown(lambda host: stop(host.context(), announce=False))
    else:
        api.add_command("Start GABS bridge", start)
        if autostart and QApplication.instance() is not None:
            _schedule_start()
    api.add_command("Stop GABS bridge", stop)
