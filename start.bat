@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 链接转文字+音频

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 没有找到 Python，请先安装 Python 3.9+ ：winget install Python.Python.3.11
  echo        安装时勾选 "Add python.exe to PATH"
  pause & exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 创建虚拟环境 .venv ...
  python -m venv .venv || (echo 创建虚拟环境失败 & pause & exit /b 1)
)

if not exist ".venv\.deps_ok" (
  echo [2/3] 安装依赖（首次较慢）...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (
    echo 依赖安装失败。国内网络可执行：
    echo   .venv\Scripts\pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    pause & exit /b 1
  )
  echo ok> ".venv\.deps_ok"
) else (
  echo [2/3] 依赖已安装，顺便更新 yt-dlp（平台经常改版，保持最新）...
  ".venv\Scripts\python.exe" -m pip install -q -U "yt-dlp[default]"
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo [提示] 系统里没有 ffmpeg，将使用 imageio-ffmpeg 自带的版本。
  echo        想用系统版可执行：winget install Gyan.FFmpeg
)

if not exist ".env" copy ".env.example" ".env" >nul

echo [3/3] 启动服务 ...
start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"
".venv\Scripts\python.exe" backend\app.py
pause
