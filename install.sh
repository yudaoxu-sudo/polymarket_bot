#!/bin/bash
# 一键安装脚本 - 在服务器上运行
# 用法: bash install.sh

set -e

echo "========================================="
echo "Polymarket Bot 自动安装"
echo "========================================="

# 检查 Python
echo ""
echo "[1/4] 检查 Python..."
if ! command -v python3 &> /dev/null; then
    echo "❌ 未找到 python3，请先安装"
    exit 1
fi
python3 --version

# 安装 pip
echo ""
echo "[2/4] 安装 pip..."
if ! command -v pip3 &> /dev/null; then
    apt update
    apt install -y python3-pip
fi
pip3 --version

# 安装依赖
echo ""
echo "[3/4] 安装 Python 依赖..."
pip3 install --upgrade pip
pip3 install requests

# 检查时区
echo ""
echo "[4/4] 配置时区..."
timedatectl set-timezone Asia/Shanghai
date

echo ""
echo "========================================="
echo "✅ 安装完成"
echo "========================================="
echo ""
echo "下一步："
echo "1. 检查 config.py 里的 API Key 是否正确"
echo "2. 跑测试: python3 test.py telegram"
echo "3. 跑完整流程: python3 test.py all"
echo "4. 设置定时任务: crontab -e"
echo "   加入: 30 8 * * * cd $(pwd) && /usr/bin/python3 main.py >> run.log 2>&1"
echo ""
