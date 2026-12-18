# MiniSkydive 手机实时控制指南（Android ADB）

无需在手机上安装大模型或开启无障碍服务，直接通过 USB 或无线 ADB 用语音实时操控任意安卓手机/平板，支持**边说边做、中途改口随时打断**与网页实时投屏。

## 快速连接步骤

1. 在安卓手机上开启 **开发者选项 → USB 调试**（小米/澎湃 OS 请同时勾选「**USB 调试（安全设置）**」以允许模拟点击）。
2. 用数据线将手机连上电脑（或无线执行 `adb connect <手机IP>:5555`），在手机弹窗点 **允许 USB 调试**。
3. 任选一种方式切换到 **Android 手机模式**：
   - **macOS 客户端（`.dmg`）**：打开 **Settings → General → Control Target** → 选择 **`Android Phone (ADB)`** → 点击 **`Open Live Phone Mirror`** 打开实时投屏；
   - **Windows 客户端（`.exe`）**：点击底部悬浮栏 **`⚙`** → 勾选 **`📱 Android Phone (ADB)`** → **Save & Apply**；
   - **命令行一键启动**：运行 `./start_phone.sh`（或 `skydive-agent serve --target phone --live`），浏览器访问 `http://127.0.0.1:8790/phone`。

## 核心支持能力

- **横竖屏自动对齐**：竖屏与横屏切换时自动同步物理分辨率，触控坐标零偏移；
- **完整触屏手势**：点击、双击、长按、拖拽、避开边缘返回区的自然上下滑动、连续轨迹绘制；
- **中文与 Emoji 输入**：已装 `ADBKeyboard` 时走 Base64 广播，未装时自动回退 Android 10+ 原生剪贴板粘贴；
- **常用应用直启**：内置微信、支付宝、美团、淘宝、京东、小红书、抖音、B 站、高德、设置、Chrome 等 30+ 常用包名直启，并支持已安装应用动态模糊匹配。
