"""Launch the DSP Equalizer desktop application."""
import sys

from PySide6.QtWidgets import QApplication

from ui.window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("DSP Equalizer")
    window = MainWindow()
    window.show()
    try:
        return app.exec()
    finally:
        window.transport.close()
        window.transport.thread.join()


if __name__ == "__main__":
    sys.exit(main())
