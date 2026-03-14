# main.py
import sys
from PySide6.QtWidgets import QApplication
from gui import WireGuardGUI   # 注意文件名要对上你保存的 PySide6 GUI 文件

if __name__ == "__main__":
    app = QApplication(sys.argv)      # 先创建 QApplication（必须第一步）
    window = WireGuardGUI()           # 再创建窗口
    window.show()                     # 显示窗口
    sys.exit(app.exec())              # 启动事件循环（PySide6 用 exec()）