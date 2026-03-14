import sys
import os
import threading
import bcrypt
import socket
import re  # 新增：用于替换config.py中的哈希值
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QProgressBar, QTextEdit, QMessageBox, QFrame
)
from PySide6.QtCore import (
    Qt, QTimer, QThread, Signal, Slot  # 保留核心信号槽
)
from PySide6.QtGui import QFont, QColor, QPalette
import webbrowser
from deployer import Deployer

# 新增：从1.py整合的wg-easy兼容哈希生成函数
def generate_wg_easy_hash(password):
    """
    生成wg-easy兼容的bcrypt哈希（适配 bcrypt 5.0.0+ 最新版本）
    :param password: 明文密码（如 admin123）
    :return: 标准60位$2a$开头哈希
    """
    if not password:
        raise ValueError("密码不能为空")
    
    password_bytes = password.encode('utf-8')
    
    # bcrypt 5.0.0+ 标准写法：prefix=b'2a' 指定版本，rounds=10 迭代次数
    salt = bcrypt.gensalt(prefix=b'2a', rounds=10)
    
    # 生成哈希并转换为字符串
    hash_bytes = bcrypt.hashpw(password_bytes, salt)
    password_hash = hash_bytes.decode('utf-8')
    
    # 强制校验（确保格式正确）
    assert len(password_hash) == 60, f"哈希长度错误，应为60位，实际{len(password_hash)}位"
    assert password_hash.startswith('$2a$'), f"哈希版本错误，应为$2a$开头，实际{password_hash[:4]}"
    
    return password_hash

# ========== 部署线程类（无改动） ==========
class DeployWorker(QThread):
    # 定义信号：子线程→主线程（线程安全更新UI）
    update_log = Signal(str)          # 更新日志文本
    update_progress = Signal(int)     # 更新进度条
    deploy_success = Signal()         # 部署成功
    deploy_failed = Signal(str)       # 部署失败（带错误信息）

    def __init__(self, ip, pwd, password_hash):
        super().__init__()
        self.ip = ip
        self.pwd = pwd
        self.password_hash = password_hash
        self.deployer = Deployer()  # 实例化改造后的 Deployer

    def run(self):
        """子线程执行部署逻辑"""
        try:
            # 调用 Deployer 的 deploy 方法（生成器）
            for log, progress in self.deployer.deploy(self.ip, self.pwd, self.password_hash):
                # 发送信号更新UI（主线程处理）
                self.update_log.emit(log)
                self.update_progress.emit(progress)

            # 部署成功
            self.deploy_success.emit()

        except FileNotFoundError as e:
            self.deploy_failed.emit(str(e))
        except Exception as e:
            self.deploy_failed.emit(str(e))

class WireGuardGUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("中继服务器一键部署")
        self.setFixedSize(650, 650)

        self.deploy_worker = None  # 部署线程对象
        self.auto_progress_running = False
        self.ip_file = "Web UI.txt"  # 部署后保存IP的文件

        self.root_password_cleared = False
        self.admin_password_cleared = False

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self._build_ui()

    def _build_ui(self):
        main_layout = QVBoxLayout(self.central_widget)
        main_layout.setContentsMargins(40, 30, 40, 30)
        main_layout.setSpacing(10)

        # 标题
        title = QLabel("中继服务器一键部署")
        title.setFont(QFont("微软雅黑", 18, QFont.Bold))
        title.setAlignment(Qt.AlignCenter)
        main_layout.addWidget(title)

        subtitle = QLabel("安装完成后进入管理页面添加客户端")
        subtitle.setFont(QFont("微软雅黑", 10))
        subtitle.setAlignment(Qt.AlignCenter)
        main_layout.addWidget(subtitle)

        main_layout.addSpacing(20)

        # IP 输入（仅部署时使用，跳转时不再读取）
        ip_label = QLabel("服务器公网 IP:")
        ip_label.setFont(QFont("微软雅黑", 12))
        main_layout.addWidget(ip_label)

        self.entry_ip = QLineEdit()
        self.entry_ip.setPlaceholderText("请输入服务器公网 IP")
        self.entry_ip.setFont(QFont("微软雅黑", 12))
        self._set_placeholder_style(self.entry_ip)
        self.entry_ip.focusInEvent = lambda e: (self.on_ip_focus_in(e), super(QLineEdit, self.entry_ip).focusInEvent(e))
        self.entry_ip.focusOutEvent = lambda e: (self.on_ip_focus_out(e), super(QLineEdit, self.entry_ip).focusOutEvent(e))
        main_layout.addWidget(self.entry_ip)

        # Root 密码
        root_label = QLabel("Root 密码:")
        root_label.setFont(QFont("微软雅黑", 12))
        main_layout.addWidget(root_label)

        root_frame = QHBoxLayout()
        self.entry_password = QLineEdit()
        self.entry_password.setPlaceholderText("请输入服务器 Root 密码")
        self.entry_password.setFont(QFont("微软雅黑", 12))
        self.entry_password.setEchoMode(QLineEdit.Password)
        self._set_placeholder_style(self.entry_password)
        self.entry_password.focusInEvent = lambda e: (self.on_root_focus_in(e), super(QLineEdit, self.entry_password).focusInEvent(e))
        self.entry_password.focusOutEvent = lambda e: (self.on_root_focus_out(e), super(QLineEdit, self.entry_password).focusOutEvent(e))
        root_frame.addWidget(self.entry_password)

        self.show_root_btn = QPushButton("显示")
        self.show_root_btn.setFont(QFont("微软雅黑", 10))
        self.show_root_btn.setEnabled(False)
        self.show_root_btn.clicked.connect(self.toggle_root_password)
        root_frame.addWidget(self.show_root_btn)
        main_layout.addLayout(root_frame)

        # 管理页面密码
        admin_label = QLabel("管理页面密码（创建 admin 密码）:")
        admin_label.setFont(QFont("微软雅黑", 12))
        main_layout.addWidget(admin_label)

        admin_frame = QHBoxLayout()
        self.entry_admin_pass = QLineEdit()
        self.entry_admin_pass.setPlaceholderText("请输入管理页面密码（创建 admin 密码）")
        self.entry_admin_pass.setFont(QFont("微软雅黑", 12))
        self.entry_admin_pass.setEchoMode(QLineEdit.Password)
        self._set_placeholder_style(self.entry_admin_pass)
        self.entry_admin_pass.focusInEvent = lambda e: (self.on_admin_focus_in(e), super(QLineEdit, self.entry_admin_pass).focusInEvent(e))
        self.entry_admin_pass.focusOutEvent = lambda e: (self.on_admin_focus_out(e), super(QLineEdit, self.entry_admin_pass).focusOutEvent(e))
        admin_frame.addWidget(self.entry_admin_pass)

        self.show_admin_btn = QPushButton("显示")
        self.show_admin_btn.setFont(QFont("微软雅黑", 10))
        self.show_admin_btn.setEnabled(False)
        self.show_admin_btn.clicked.connect(self.toggle_admin_password)
        admin_frame.addWidget(self.show_admin_btn)
        main_layout.addLayout(admin_frame)

        # 按钮区
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        self.btn_deploy = QPushButton("开始离线部署")
        self.btn_deploy.setFont(QFont("微软雅黑", 14, QFont.Bold))
        self.btn_deploy.setStyleSheet("""
            QPushButton {
                background-color: #4CAF50; 
                color: white;
                border: none;
                padding: 8px 16px;
                border-radius: 4px;
            }
            QPushButton:pressed {
                background-color: #388E3C;
            }
            QPushButton:disabled {
                background-color: #9E9E9E;
            }
        """)
        self.btn_deploy.clicked.connect(self.start_deploy)
        btn_layout.addWidget(self.btn_deploy)

        self.btn_manage = QPushButton("进入管理页面")
        self.btn_manage.setFont(QFont("微软雅黑", 12, QFont.Bold))
        self.btn_manage.setStyleSheet("""
            QPushButton {
                background-color: #2196F3; 
                color: white;
                border: none;
                padding: 8px 16px;
                border-radius: 4px;
            }
            QPushButton:pressed {
                background-color: #1976D2;
            }
            QPushButton:disabled {
                background-color: #9E9E9E;
            }
        """)
        self.btn_manage.setEnabled(True)
        self.btn_manage.clicked.connect(self.open_manage_page)
        btn_layout.addWidget(self.btn_manage)

        main_layout.addLayout(btn_layout)

        # 进度条
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximum(100)
        self.progress_bar.setValue(0)
        main_layout.addWidget(self.progress_bar)

        # 输出文本区
        self.output_text = QTextEdit()
        self.output_text.setFont(QFont("微软雅黑", 10))
        self.output_text.setReadOnly(True)
        main_layout.addWidget(self.output_text, stretch=1)

    def _set_placeholder_style(self, widget: QLineEdit):
        palette = widget.palette()
        palette.setColor(QPalette.PlaceholderText, QColor("grey"))
        widget.setPalette(palette)

    # 焦点事件方法（无改动）
    def on_ip_focus_in(self, event):
        pass

    def on_ip_focus_out(self, event):
        pass

    def on_root_focus_in(self, event):
        if not self.root_password_cleared:
            self.entry_password.clear()
            self.root_password_cleared = True
            self.show_root_btn.setEnabled(True)

    def on_root_focus_out(self, event):
        if not self.entry_password.text():
            self.root_password_cleared = False
            self.show_root_btn.setEnabled(False)

    def on_admin_focus_in(self, event):
        if not self.admin_password_cleared:
            self.entry_admin_pass.clear()
            self.admin_password_cleared = True
            self.show_admin_btn.setEnabled(True)

    def on_admin_focus_out(self, event):
        if not self.entry_admin_pass.text():
            self.admin_password_cleared = False
            self.show_admin_btn.setEnabled(False)

    # 密码显示/隐藏（无改动）
    def toggle_root_password(self):
        if self.entry_password.echoMode() == QLineEdit.Normal:
            self.entry_password.setEchoMode(QLineEdit.Password)
            self.show_root_btn.setText("显示")
        else:
            self.entry_password.setEchoMode(QLineEdit.Normal)
            self.show_root_btn.setText("隐藏")

    def toggle_admin_password(self):
        if self.entry_admin_pass.echoMode() == QLineEdit.Normal:
            self.entry_admin_pass.setEchoMode(QLineEdit.Password)
            self.show_admin_btn.setText("显示")
        else:
            self.entry_admin_pass.setEchoMode(QLineEdit.Normal)
            self.show_admin_btn.setText("隐藏")

    # 新增：写入哈希值到config.py
    def write_hash_to_config(self, password_hash):
        """将生成的哈希值写入config.py的HASH_PASSWORD变量"""
        config_path = os.path.join(os.getcwd(), "config.py")
        if not os.path.exists(config_path):
            QMessageBox.warning(self, "警告", "config.py文件不存在，无法写入哈希值")
            return
        
        # 读取config.py内容
        with open(config_path, "r", encoding="utf-8") as f:
            config_content = f.read()
        
        # 替换HASH_PASSWORD行（正则匹配，确保精准替换）
        pattern = r'HASH_PASSWORD = .*'
        new_line = f'HASH_PASSWORD = \'{password_hash}\''
        new_config_content = re.sub(pattern, new_line, config_content)
        
        # 写入修改后的内容
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(new_config_content)
        
        self.append_log(f"✅ 已将哈希值写入config.py：{password_hash[:10]}...\n")

    # 部署启动方法（核心修改：替换哈希生成逻辑 + 写入config）
    @Slot()
# gui.py 中 start_deploy 方法修改
    @Slot()
    def start_deploy(self):
        ip = self.entry_ip.text().strip()
        pwd = self.entry_password.text().strip()
        admin_pass = self.entry_admin_pass.text().strip()

        # 基础校验
        if not ip:
            QMessageBox.critical(self, "错误", "请填写服务器公网 IP")
            return
        if not pwd:
            QMessageBox.critical(self, "错误", "请填写 Root 密码")
            return
        if not admin_pass:
            QMessageBox.critical(self, "错误", "请填写管理页面密码")
            return

        # 初始化UI状态
        self.progress_bar.setValue(0)
        self.btn_deploy.setEnabled(False)
        self.btn_manage.setEnabled(False)
        self.output_text.clear()

        # 创建并启动部署线程（传递原始明文密码）
        self.deploy_worker = DeployWorker(ip, pwd, admin_pass)  # 关键：传递明文密码
        # 绑定信号槽
        self.deploy_worker.update_log.connect(self.append_log)
        self.deploy_worker.update_progress.connect(self.progress_bar.setValue)
        self.deploy_worker.deploy_success.connect(self.on_deploy_success)
        self.deploy_worker.deploy_failed.connect(self.on_deploy_failed)
        # 启动线程
        self.deploy_worker.start()

    # 线程安全的日志更新（无改动）
    @Slot(str)
    def append_log(self, text):
        self.output_text.append(text)
        self.output_text.ensureCursorVisible()

    # 部署成功回调（无改动，部署成功后保存IP到文件）
    @Slot()
    def on_deploy_success(self):
        # 部署成功后，将输入框的IP保存到Web UI.txt（仅这一步写入文件）
        ip = self.entry_ip.text().strip()
        with open(self.ip_file, "w", encoding="utf-8") as f:
            f.write(ip)
        
        self.btn_deploy.setEnabled(True)
        self.btn_manage.setEnabled(True)
        QMessageBox.information(self, "成功", "部署完成！可点击「进入管理页面」访问")
        # 清理线程对象
        self.deploy_worker.deleteLater()
        self.deploy_worker = None

    # 部署失败回调（无改动）
    @Slot(str)
    def on_deploy_failed(self, error_msg):
        self.btn_deploy.setEnabled(True)  # 失败后可重新点击部署
        QMessageBox.critical(self, "失败", f"部署失败：{error_msg}")
        # 清理线程对象
        self.deploy_worker.deleteLater()
        self.deploy_worker = None

    # ========== 核心修改：进入管理页面逻辑 ==========
    def open_manage_page(self):
        print("进入管理页面按钮被点击！")
        
        # 1. 检查文件是否存在（无文件提示部署）
        if not os.path.exists(self.ip_file):
            QMessageBox.information(self, "提示", "请先完成离线部署，部署后才能进入管理页面！")
            return
        
        # 2. 读取文件中的IP（不再读取输入框）
        with open(self.ip_file, "r", encoding="utf-8") as f:
            saved_ip = f.read().strip()
        
        # 3. 检查文件中的IP是否有效
        if not saved_ip:
            QMessageBox.critical(self, "错误", "本地保存的服务器IP为空，请重新部署！")
            return
        
        # 4. 跳转文件中保存的IP（输入框内容不影响）
        webbrowser.open(f"http://{saved_ip}:51821")

    def enable_manage_button(self):
        self.btn_manage.setEnabled(True)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = WireGuardGUI()
    window.show()
    sys.exit(app.exec())