import os
import subprocess

# 【仅新增】定义中继服务器内网IP（根据你的实际环境修改，wg-easy默认是10.8.0.1）
RELAY_SERVER_IP = "10.8.0.1"

def generate_password_hash(password):
    """使用docker命令生成bcrypt哈希值"""
    try:
        result = subprocess.run([
            'docker', 'run', '--rm', 'ghcr.io/wg-easy/wg-easy', 'wgpw', password
        ], capture_output=True, text=True, check=True)
        
        # 提取哈希值（最后一行通常是哈希值）
        lines = result.stdout.strip().split('\n')
        hash_value = lines[-1].strip()
        
        # 清理可能的引号或其他格式问题
        if hash_value.startswith("PASSWORD_HASH="):
            hash_value = hash_value[13:].strip("'\"")
        
        return hash_value
    except subprocess.CalledProcessError as e:
        raise Exception(f"生成密码哈希失败: {e}")
    except Exception as e:
        raise Exception(f"生成密码哈希时出错: {e}")

BASH_SCRIPT = r"""
#!/bin/bash

cd /root || { echo "Error: 无法 cd 到 /root"; exit 1; }
whoami=$(whoami)
if [ "$whoami" != "root" ]; then
    echo "Error: 当前用户不是 root，是 $whoami，无法写入 /root"
    exit 1
fi
echo "已确认 root 用户权限"

set -e

# 这些变量将在传输脚本前被Python替换
WG_HOST="{WG_HOST}"
PASSWORD_HASH="{PASSWORD_HASH}"
NUM_USERS="{NUM_USERS}"
RELAY_SERVER_IP="{RELAY_SERVER_IP}"

# 检查并安装 wireguard-tools
if ! command -v wg >/dev/null 2>&1; then
    echo "宿主机无 wireguard-tools，尝试安装"
    if ls /tmp/deb/wireguard-tools*.deb 1> /dev/null 2>&1; then
        dpkg -i /tmp/deb/wireguard-tools*.deb || apt-get -f install -y
        if command -v wg >/dev/null 2>&1; then
            echo "使用本地 deb 成功安装 wireguard-tools"
        else
            echo "本地 deb 安装失败，尝试 apt 方式（需要联网）"
            apt update -qq && apt install -y wireguard-tools || echo "安装 wireguard-tools 失败，继续尝试"
        fi
    else
        echo "debs/ 里没有 wireguard-tools deb，尝试 apt 方式（需要联网）"
        apt update -qq && apt install -y wireguard-tools || echo "安装 wireguard-tools 失败，继续尝试"
    fi
else
    echo "wireguard-tools 已存在，跳过安装"
fi

# 检查 Docker
if command -v docker >/dev/null 2>&1; then
    echo "Docker 已存在，跳过安装"
else
    echo "服务器无 Docker，开始安装 deb 包"
    mkdir -p /tmp/deb
    dpkg -i /tmp/deb/*.deb || apt-get -f install -y
    systemctl start docker
    systemctl enable docker
fi

echo "加载 wg-easy Docker 镜像"
docker load -i /tmp/wg-easy.tar || { echo "Error: 加载镜像失败，请检查 /tmp/wg-easy.tar 是否存在"; exit 1; }

echo "清理旧容器和配置..."
docker rm -f wg-easy 2>/dev/null || true
docker volume prune -f 2>/dev/null || true

# 彻底清理旧的配置文件和客户端数据
echo "彻底清理旧的 WireGuard 配置..."
rm -rf /root/wg-data/* 2>/dev/null || true
rm -f /root/wg-easy-docker-compose.yml 2>/dev/null || true

echo "创建 docker-compose.yml"
cat > /root/wg-easy-docker-compose.yml << 'EOF'
services:
  wg-easy:
    environment:
      - WG_HOST={WG_HOST}
      - PASSWORD_HASH='{PASSWORD_HASH}'
      - WG_DEFAULT_DNS=8.8.8.8
      - PEERS={NUM_USERS}
      - WG_DEVICE=userspace
      - WG_DEFAULT_ALLOWED_IPS=10.8.0.0/24  # 核心修改：从RELAY_SERVER_IP/32改为10.8.0.0/24
      - WG_PERSISTENT_KEEPALIVE=25
    image: ghcr.io/wg-easy/wg-easy
    container_name: wg-easy
    volumes:
      - /root/wg-data:/etc/wireguard
    ports:
      - '51820:51820/udp'
      - '51821:51821/tcp'
    restart: unless-stopped
    cap_add:
      - NET_ADMIN
      - SYS_MODULE
    sysctls:
      - net.ipv4.ip_forward=1
      - net.ipv4.conf.all.src_valid_mark=1
EOF

# 使用sed安全替换
sed -i "s|{WG_HOST}|$WG_HOST|g" /root/wg-easy-docker-compose.yml
sed -i "s|{PASSWORD_HASH}|$PASSWORD_HASH|g" /root/wg-easy-docker-compose.yml
sed -i "s|{NUM_USERS}|$NUM_USERS|g" /root/wg-easy-docker-compose.yml
sed -i "s|{RELAY_SERVER_IP}|$RELAY_SERVER_IP|g" /root/wg-easy-docker-compose.yml

echo "启动 wg-easy 容器"
docker compose -f /root/wg-easy-docker-compose.yml up -d --force-recreate

# 等待容器完全启动
echo "等待容器完全启动..."
sleep 30

# 检查容器是否正常运行
if ! docker ps | grep -q wg-easy; then
    echo "错误：容器启动失败，查看日志："
    docker logs wg-easy
    exit 1
fi

echo "容器已启动，继续配置..."

echo "配置系统参数"
sysctl -w net.ipv4.ip_forward=1
echo "net.ipv4.ip_forward = 1" >> /etc/sysctl.conf
sysctl -p

echo "设置防火墙规则"
iptables -t nat -A POSTROUTING -s 10.8.0.0/24 -o eth0 -j MASQUERADE

# 再次等待确保iptables规则生效
sleep 5

# 【智能匹配修改】基于文本内容，不依赖行号
echo "正在智能修改 WireGuard 配置..."

# 确保容器内文件系统已就绪
sleep 10

docker exec wg-easy bash -c "
# 等待文件就绪
sleep 5

# 备份原文件
cp /app/lib/WireGuard.js /app/lib/WireGuard.js.bak 2>/dev/null || echo '备份失败，继续...'

# 1. 修改 AllowedIPs - 核心修改：从RELAY_SERVER_IP/32改为10.8.0.0/24
sed -i 's/AllowedIPs = ${WG_ALLOWED_IPS}/AllowedIPs = 10.8.0.0\/24/' /app/lib/WireGuard.js

# 2. 修改 PersistentKeepalive
sed -i 's/PersistentKeepalive = ${WG_PERSISTENT_KEEPALIVE}/PersistentKeepalive = 25/' /app/lib/WireGuard.js

# 验证修改
echo '=== 修改后的配置 ==='
grep -E 'AllowedIPs|PersistentKeepalive' /app/lib/WireGuard.js | grep -v 'grep' | tail -10
"

# 重启容器使修改生效
echo "重启容器应用修改..."
docker restart wg-easy
sleep 10

# 删除旧配置重新生成
echo "删除旧配置重新生成..."
rm -rf /root/wg-data/*
docker restart wg-easy
sleep 15

# 终极保险：直接修改所有已生成的配置文件
echo "终极保险：强制修改现有配置文件..."
if [ -d "/root/wg-data" ]; then
    # 等待配置文件生成
    sleep 10
    find /root/wg-data -name "*.conf" -type f 2>/dev/null | while read conf; do
        echo "修改配置: $conf"
        # 备份原文件
        cp "$conf" "$conf.bak"
        # 核心修改：从RELAY_SERVER_IP/32改为10.8.0.0/24
        sed -i 's/AllowedIPs = 0.0.0.0\/0, ::\/0/AllowedIPs = 10.8.0.0\/24/g' "$conf"
        sed -i 's/AllowedIPs = 0.0.0.0\/0/AllowedIPs = 10.8.0.0\/24/g' "$conf"
        sed -i 's/PersistentKeepalive = 0/PersistentKeepalive = 25/g' "$conf"
        echo "修改完成"
    done
fi

# 最终状态检查
echo ""
echo "=== 最终状态 ==="
docker ps -a | grep wg-easy
echo ""
echo "=== 最新日志 ==="
docker logs wg-easy --tail 20

echo ""
echo "========================================="
echo "✅ 部署完成！"
echo "========================================="
echo "Web UI: http://$WG_HOST:51821"
echo "默认用户名: admin"
echo "密码: 你设置的密码"
echo ""
echo "【重要】配置已自动优化："
echo "✅ AllowedIPs = 10.8.0.0/24（整个10.8.0.x网段走隧道）"  # 仅修改提示文案
echo "✅ PersistentKeepalive = 25（保活间隔，确保稳定连接）"
echo ""
echo "现在从Web UI下载的配置将是修改后的版本"
echo "========================================="

# 显示当前配置文件状态
echo ""
echo "当前配置文件状态:"
ls -la /root/wg-data/ 2>/dev/null || echo "等待配置生成..."
"""

DEFAULT_NUM_USERS = 5
DEFAULT_SAVE_PATH = os.getcwd()
WG_PORT = 51820