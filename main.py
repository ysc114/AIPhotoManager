import os
import sys
import traceback
from pathlib import Path


def _configure_frozen_runtime():
    """Point optional AI runtimes at the model caches shipped with the app."""
    if not getattr(sys, "frozen", False):
        return
    app_root = Path(sys.executable).resolve().parent
    hf_cache = app_root / "models" / "huggingface" / "hub"
    if hf_cache.is_dir():
        os.environ.setdefault("HF_HUB_CACHE", str(hf_cache))
        os.environ.setdefault("HF_HUB_OFFLINE", "1")


_configure_frozen_runtime()


def main():
    from PySide6.QtWidgets import QApplication
    from ui.main_window_v3 import MainWindow
    from core.thumbnail_cache import thumbnail_cache

    app = QApplication(sys.argv)

    window = MainWindow()
    window.show()

    # 退出时关闭缩略图缓存后台线程，避免 PySide6 清理时崩溃
    app.aboutToQuit.connect(thumbnail_cache.shutdown)

    sys.exit(app.exec())


def _write_startup_error():
    """Persist frozen startup failures because windowed builds have no console."""
    if not getattr(sys, "frozen", False):
        return
    try:
        log_path = Path(sys.executable).resolve().parent / "startup_error.log"
        log_path.write_text(traceback.format_exc(), encoding="utf-8")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _write_startup_error()
        raise
