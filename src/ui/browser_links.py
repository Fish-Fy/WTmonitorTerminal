"""Open HTTPS links in the default browser selected by the operating system."""
import logging
import os
import sys

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices

from ..external_process import system_dll_directory


logger = logging.getLogger(__name__)


def _open_with_windows_shell(url):
    try:
        with system_dll_directory():
            # ShellExecute resolves the user's HTTPS association.
            os.startfile(url, "open", cwd=os.environ.get("SystemRoot"))
    except OSError as error:
        logger.warning("Windows Shell could not open the browser: %s", error)
        return False
    return True


def open_https_link(url, dialog, finished):
    target = QUrl(url)
    if target.scheme() != "https" or not target.isValid() or not target.host():
        finished(False)
        return
    if sys.platform != "win32":
        finished(QDesktopServices.openUrl(target))
        return

    address = target.toString(QUrl.FullyEncoded)
    try:
        from winrt.windows.foundation import AsyncStatus, Uri
        from winrt.windows.system import Launcher

        launch = Launcher.launch_uri_async(Uri(address))
    except (ImportError, OSError) as error:
        logger.info("WinRT could not start the browser: %s", error)
        finished(_open_with_windows_shell(address))
        return

    # Query the result on the Qt thread, keeping the dialog responsive throughout.
    timer = QTimer(dialog)

    def check_result():
        try:
            status = launch.status
            if status == AsyncStatus.STARTED:
                return
            opened = status == AsyncStatus.COMPLETED and launch.get_results()
            if not opened:
                logger.info("WinRT declined the browser launch (status %s)", status)
        except OSError as error:
            logger.info("WinRT browser launch failed: %s", error)
            opened = False
        timer.stop()
        timer.deleteLater()
        finished(opened or _open_with_windows_shell(address))

    timer.timeout.connect(check_result)
    dialog.finished.connect(timer.stop)
    timer.start(50)
