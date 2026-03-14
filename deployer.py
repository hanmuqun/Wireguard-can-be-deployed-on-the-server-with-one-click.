# deployer.py
import paramiko
import os
import time
from config import BASH_SCRIPT, DEFAULT_NUM_USERS


class Deployer:
    def __init__(self):
        self.ssh_client = None
        self.stop_flag = False

    def connect(self, ip, pwd):
        try:
            self.ssh_client = paramiko.SSHClient()
            self.ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            self.ssh_client.connect(ip, username='root', password=pwd, timeout=30)
            return f"连接 {ip} 成功（Ubuntu 系统）\n", 20
        except Exception as e:
            raise Exception(f"SSH连接失败: {str(e)}")

    # 封装SSH命令执行（带容错）
    def execute_ssh_command(self, cmd, desc="执行命令"):
        """封装SSH命令执行，带错误处理和日志输出"""
        try:
            stdin, stdout, stderr = self.ssh_client.exec_command(cmd, timeout=120)
            exit_status = stdout.channel.recv_exit_status()
            stdout_output = stdout.read().decode(errors='ignore').strip()
            stderr_output = stderr.read().decode(errors='ignore').strip()
            
            if exit_status != 0:
                raise Exception(f"{desc}失败（状态码：{exit_status}）：{stderr_output}")
            return stdout_output
        except Exception as e:
            raise Exception(f"{desc}异常: {str(e)}")

    def generate_remote_hash(self, password):
        try:
            # 恢复原始镜像名（含ghcr.io前缀），保证哈希生成兼容性
            stdin, stdout, stderr = self.ssh_client.exec_command(
                f"docker run --rm ghcr.io/wg-easy/wg-easy:latest wgpw '{password}'"
            )
            # 读取完整输出（包含stdout+stderr，避免哈希输出到stderr导致提取失败）
            stdout_output = stdout.read().decode(errors='ignore').strip()
            stderr_output = stderr.read().decode(errors='ignore').strip()
            full_output = stdout_output + "\n" + stderr_output

            # 优先提取PASSWORD_HASH=开头的行（兼容wg-easy官方输出格式）
            hash_value = ""
            for line in full_output.split('\n'):
                line = line.strip()
                if line.startswith('PASSWORD_HASH='):
                    hash_value = line.split('=', 1)[1].strip("'\"")
                    break
            # 备用方案：提取最后一行非空内容（兼容直接输出哈希的情况）
            if not hash_value:
                lines = [l.strip() for l in full_output.split('\n') if l.strip()]
                hash_value = lines[-1].strip("'\"") if lines else ""

            # 关键：恢复哈希值可见性，部署时能直接看到生成的哈希
            print(f"【调试】生成的密码哈希原始值：{hash_value}")
            if not hash_value:
                raise Exception(f"哈希生成输出为空，原始输出：{full_output}")
            return hash_value

        except Exception as e:
            raise Exception(f"远程生成密码哈希失败: {str(e)}")

    def deploy(self, ip, pwd, original_password):
        deb_root = os.path.join(os.getcwd(), "debs")
        tar_file = os.path.join(deb_root, "wg-easy.tar")

        if not os.path.exists(tar_file):
            yield f"缺少本地 tar 文件: {tar_file}\n", 10
            raise FileNotFoundError("缺少 wg-easy.tar 文件")

        yield "本地文件检查通过，开始部署...\n", 10

        try:
            # 1️⃣ SSH连接
            log, progress = self.connect(ip, pwd)
            yield log, progress

            # 2️⃣ 保留原始tar检测逻辑
            sftp = self.ssh_client.open_sftp()
            try:
                sftp.mkdir('/tmp')
            except IOError:
                pass

            upload_tar = True
            try:
                sftp.stat('/tmp/wg-easy.tar')
                upload_tar = False
                yield "服务器已有 tar，跳过上传\n", 30
            except IOError:
                pass

            if upload_tar:
                yield "开始上传 tar 文件...\n", 30
                sftp.put(tar_file, "/tmp/wg-easy.tar")
                yield "tar 文件上传完成\n", 50

            sftp.close()

            # 修复Ubuntu apt依赖并更新源
            yield "修复Ubuntu apt依赖并更新源...\n", 35
            try:
                self.execute_ssh_command("apt clean", "清理apt缓存")
                self.execute_ssh_command("apt update -y || apt update -y", "更新apt源（重试1次）")
                self.execute_ssh_command("apt --fix-broken install -y", "修复损坏的依赖")
                self.execute_ssh_command("apt install -y dpkg apt-utils", "确保基础包管理工具")
                yield "apt依赖修复完成\n", 40
            except Exception as e:
                yield f"⚠️ apt修复警告（非致命）：{str(e)}\n", 40

            # 检查并上传Docker deb包
            yield "开始检查并上传Docker deb包...\n", 45
            sftp = self.ssh_client.open_sftp()
            try:
                sftp.mkdir('/tmp/debs')
            except IOError:
                pass

            # 定义完整的deb包列表（匹配本地文件）
            deb_files = [
                "containerd.io_1.6.33-1_amd64.deb",
                "docker-buildx-plugin_0.17.1-1~ubuntu.24.04~noble_amd64.deb",
                "docker-ce_27.3.1-1~ubuntu.24.04~noble_amd64.deb",
                "docker-ce-cli_27.3.1-1~ubuntu.24.04~noble_amd64.deb",
                "docker-compose-plugin_2.29.7-1~ubuntu.24.04~noble_amd64.deb",
                "wireguard-tools_1.0.20210914-1ubuntu4_amd64.deb"
            ]

            for deb_file in deb_files:
                local_deb_path = os.path.join(deb_root, deb_file)
                remote_deb_path = f"/tmp/debs/{deb_file}"
                
                # 检查服务器是否已有该deb包
                try:
                    sftp.stat(remote_deb_path)
                    yield f"服务器已有 {deb_file}，跳过上传\n", 46
                    continue
                except IOError:
                    pass

                # 上传deb包
                yield f"开始上传 {deb_file}...\n", 47
                sftp.put(local_deb_path, remote_deb_path)
                yield f"{deb_file} 上传完成\n", 48

            sftp.close()

            # 安装Docker deb包（增加容错）
            yield "开始安装Docker依赖包...\n", 50
            try:
                # 按依赖顺序安装 + 自动修复依赖
                install_cmds = [
                    "dpkg -i /tmp/debs/containerd.io_*.deb || apt install -yf",
                    "dpkg -i /tmp/debs/docker-ce-cli_*.deb || apt install -yf",
                    "dpkg -i /tmp/debs/docker-ce_*.deb || apt install -yf",
                    "dpkg -i /tmp/debs/docker-buildx-plugin_*.deb || apt install -yf",
                    "dpkg -i /tmp/debs/docker-compose-plugin_*.deb || apt install -yf",
                    "dpkg -i /tmp/debs/wireguard-tools_*.deb || apt install -yf"
                ]
                for cmd in install_cmds:
                    self.execute_ssh_command(cmd, "安装Docker deb包")
                
                # 配置Docker服务
                yield "配置Docker服务...\n", 52

                # 创建docker组（如果不存在）
                self.execute_ssh_command("groupadd -f docker", "创建docker组")

                # 启动Docker服务
                self.execute_ssh_command("systemctl start docker", "启动Docker服务")
                self.execute_ssh_command("systemctl enable docker", "设置Docker开机自启")

                # 等待Docker就绪
                time.sleep(5)

                # 验证Docker是否运行
                self.execute_ssh_command("docker ps", "验证Docker运行状态")
                
                yield "Docker安装完成\n", 55
            except Exception as e:
                raise Exception(f"依赖安装失败: {str(e)}")

            # 3️⃣ 生成密码哈希（恢复可见输出）
            yield "Docker环境已准备就绪，生成密码哈希...\n", 55
            password_hash = self.generate_remote_hash(original_password)
            # 关键：部署日志中显示完整哈希值，恢复可见性
            yield f"密码哈希生成成功: {password_hash}\n", 60

            # 4️⃣ 执行原有脚本（不启动容器）
            modified_script = BASH_SCRIPT.replace('{WG_HOST}', ip)
            modified_script = modified_script.replace('{PASSWORD_HASH}', 'PLACEHOLDER_FOR_HASH')
            modified_script = modified_script.replace('{NUM_USERS}', str(DEFAULT_NUM_USERS))
            modified_script = modified_script.replace(
                'docker compose -f /root/wg-easy-docker-compose.yml up -d --force-recreate',
                '# 暂不启动容器'
            )

            yield "开始执行部署脚本（仅安装依赖/加载镜像）...\n", 65

            cmd = "cd /root && bash -s"
            stdin, stdout, stderr = self.ssh_client.exec_command(cmd)
            stdin.write(modified_script)
            stdin.close()

            yield "脚本执行中，请稍候...\n", 70

            while not stdout.channel.exit_status_ready() or \
                    stdout.channel.recv_ready() or stderr.channel.recv_ready():

                if stdout.channel.recv_ready():
                    chunk = stdout.read(1024).decode(errors='ignore')
                    yield chunk, 75

                if stderr.channel.recv_ready():
                    echunk = stderr.read(1024).decode(errors='ignore')
                    yield f"[脚本输出] {echunk}", 75

                time.sleep(0.1)

            # 重新生成 docker-compose.yml（保留$转义逻辑）
            yield "重新生成 docker-compose.yml...\n", 80

            # 保留$转义，避免docker-compose解析失败
            safe_hash = password_hash.replace('$', '$$')

            compose_content = f"""version: "3.8"

services:
  wg-easy:
    image: ghcr.io/wg-easy/wg-easy:latest
    container_name: wg-easy
    restart: unless-stopped
    environment:
      - WG_HOST={ip}
      - PASSWORD_HASH={safe_hash}
      - WG_PORT=51820
      - WG_PERSISTENT_KEEPALIVE=25
      - WG_DEFAULT_ALLOWED_IPS=10.8.0.0/24
    volumes:
      - ./wg-data:/etc/wireguard
    ports:
      - "51820:51820/udp"
      - "51821:51821"
    cap_add:
      - NET_ADMIN
      - SYS_MODULE
    sysctls:
      - net.ipv4.ip_forward=1
      - net.ipv4.conf.all.src_valid_mark=1
"""

            sftp = self.ssh_client.open_sftp()
            with sftp.file("/root/wg-easy-docker-compose.yml", "w") as f:
                f.write(compose_content)
            sftp.close()

            yield "docker-compose.yml 已重写\n", 85

            # 5️⃣ 启动容器（保留原有逻辑）
            yield "启动wg-easy容器...\n", 92
            start_cmd = "docker compose -f /root/wg-easy-docker-compose.yml up -d --force-recreate"
            stdin, stdout, stderr = self.ssh_client.exec_command(start_cmd)

            yield stdout.read().decode(), 95
            yield stderr.read().decode(), 95

            time.sleep(5)

            # 修改容器内的 WireGuard.js 配置（打洞模式）
            yield "正在修改容器配置以实现打洞模式...\n", 96

            modify_cmd = """
# 等待容器完全启动
sleep 10

# 进入容器修改配置
docker exec wg-easy bash -c '
# 备份原文件
cp /app/lib/WireGuard.js /app/lib/WireGuard.js.bak 2>/dev/null || echo "备份失败"

# 核心修改：AllowedIPs 改为 10.8.0.0/24
sed -i "s/AllowedIPs = \\${WG_ALLOWED_IPS}/AllowedIPs = 10.8.0.0\\/24/" /app/lib/WireGuard.js

# 修改 PersistentKeepalive 为 25
sed -i "s/PersistentKeepalive = \\${WG_PERSISTENT_KEEPALIVE}/PersistentKeepalive = 25/" /app/lib/WireGuard.js

# 验证修改
echo "修改后的配置："
grep -E "AllowedIPs|PersistentKeepalive" /app/lib/WireGuard.js | grep -v grep | tail -5
'

# 重启容器使配置生效
docker restart wg-easy
sleep 5

# 删除现有配置重新生成
rm -rf /root/wg-data/*
docker restart wg-easy
sleep 5
"""

            stdin, stdout, stderr = self.ssh_client.exec_command(modify_cmd)
            yield stdout.read().decode(), 97
            error = stderr.read().decode()
            if error:
                yield f"配置修改警告: {error}\n", 97

            yield "✅ 打洞模式配置完成！\n", 98

            time.sleep(5)

            yield "\n部署完成，验证配置...\n", 98

            log_cmd = "docker logs wg-easy 2>&1 | tail -5"
            stdin, stdout, stderr = self.ssh_client.exec_command(log_cmd)
            logs = stdout.read().decode().strip()
            yield f"容器日志:\n{logs}\n", 98

            yield f"\nWeb UI 地址: http://{ip}:51821\n", 100
            yield "用户名: admin\n", 100
            yield f"密码: {original_password}\n", 100

        except Exception as e:
            yield f"\n异常: {str(e)}\n", 0
            raise

        finally:
            if self.ssh_client:
                self.ssh_client.close()
                self.ssh_client = None
            yield "SSH连接已关闭\n", 100

    def stop_deploy(self):
        self.stop_flag = True