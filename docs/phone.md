# MiniSkydive Phone Control (Android via ADB)

Control any Android phone or tablet in real time with voice, mid-speech early action, and instant barge-in — **zero mobile app or accessibility service installation required on the phone**.

## Setup (USB or Wireless ADB)

1. On your Android phone, enable **Developer Options → USB Debugging** (and *USB Debugging (Security Settings)* on Xiaomi/HyperOS so touch injection is permitted).
2. Connect the phone via USB cable (or wirelessly via `adb connect <phone-ip>:5555`) and tap **Allow USB debugging** on the phone screen.
3. Switch MiniSkydive's **Control Target** to **Android Phone (ADB)** in any of three ways:
   - **macOS App (`.dmg`)**: Open **Settings → General → Control Target** → select **`Android Phone (ADB)`** → click **`Open Live Phone Mirror`**.
   - **Windows App (`.exe`)**: Click **`⚙`** on the Floating Bar → select **`📱 Android Phone (ADB)`** → **Save & Apply**.
   - **CLI / Source**: Run `./start_phone.sh` (or `skydive-agent serve --target phone --live`) and open `http://127.0.0.1:8790/phone`.

## Features

- **Automatic Orientation Sync**: Tracks portrait (`1080×2400`) and landscape (`2400×1080`) rotation automatically with subpixel touch mapping.
- **Natural Touch Gestures**: Tap, double-tap, long-press, drag, natural edge-safe touch scrolling, and continuous curve drawing.
- **Chinese / Unicode Input**: Uses `ADBKeyboard` (`ADB_INPUT_B64`) when installed, or falls back automatically to Android 10+ native shell clipboard paste.
- **Direct App Launch**: Built-in package aliases for 30+ popular apps (`WeChat`, `Alipay`, `Meituan`, `Taobao`, `JD`, `Xiaohongshu`, `Douyin`, `Bilibili`, `Chrome`, `Settings`, etc.) plus dynamic `pm list packages` matching.
