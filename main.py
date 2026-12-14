"""多功能计算平台 — 应用入口。

运行方式（注意：本机 PATH 中 python 被 Windows 商店存根遮蔽，一律使用 py 启动器）：
    py -3 main.py
"""

import logging
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from fiber_tensile.config import APP_NAME, APP_VERSION, asset_path, default_db_path
from fiber_tensile.data.db import open_database
from fiber_tensile.data.maintenance import create_daily_backup
from fiber_tensile.logging_setup import install_excepthook, setup_logging
from fiber_tensile.ui.main_window import MainWindow


def _crash_dialog(exc_value) -> None:
    """未捕获异常时弹窗提示（日志已由钩子写入）。"""
    if QApplication.instance() is not None:
        QMessageBox.critical(
            None, "程序出错",
            f"发生未预期的错误：\n{exc_value}\n\n"
            "详细信息已记录到日志文件 app.log，可连同日志反馈问题。")


def main() -> int:
    db_path = default_db_path()
    log_path = setup_logging(db_path)
    logger = logging.getLogger("app")
    install_excepthook(logger, on_crash=_crash_dialog)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(asset_path("app_icon.png")))
    logger.info(f"启动 {APP_NAME} v{APP_VERSION}（数据库：{db_path}，日志：{log_path}）")

    conn = open_database(db_path)
    backup_error = ""
    try:
        backup = create_daily_backup(conn, db_path)
        if backup is not None:
            logger.info(f"已创建每日自动备份：{backup}")
    except Exception as exc:
        backup_error = str(exc)
        # 备份失败不阻止软件启动，但必须写入日志供诊断。
        logger.exception("每日自动备份失败")
    win = MainWindow(conn)
    if backup_error:
        win.backup_error = backup_error
        win.statusBar().showMessage("自动备份失败，请在文件菜单查看备份状态。")
    if len(sys.argv) == 3 and sys.argv[1] == "--measure-startup":
        from pathlib import Path
        from PySide6.QtCore import QTimer

        def ready():
            try:
                with Path(sys.argv[2]).open("x", encoding="ascii") as marker:
                    marker.write("ready")
            finally:
                app.quit()

        QTimer.singleShot(0, ready)
    else:
        win.show()
    return app.exec()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--measure-startup":
        from scripts.test_environment import isolated_environment
        with isolated_environment():
            sys.exit(main())
    if len(sys.argv) == 3 and sys.argv[1] == "--verify-package":
        from fiber_tensile.package_check import run
        sys.exit(run(sys.argv[2]))
    else:
        sys.exit(main())
