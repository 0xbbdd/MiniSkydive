"""Centralized English / Simplified Chinese localization for the MiniSkydive Linux client."""
from __future__ import annotations

import locale
import os
from typing import Any

SUPPORTED_UI_LANGUAGES = ("auto", "en", "zh-CN")

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        # Status badges
        "st_listening": "LISTENING",
        "st_live": "LIVE",
        "st_hearing": "HEARING",
        "st_thinking": "THINKING",
        "st_planning": "PLANNING",
        "st_working": "ACTION",
        "st_action": "ACTION",
        "st_search": "SEARCH",
        "st_tool": "TOOL",
        "st_paused": "PAUSED",
        "st_idle": "IDLE",
        "st_connecting": "SYNC",
        "st_reconnecting": "RETRY",
        "st_offline": "OFFLINE",
        # Floating bar
        "bar_placeholder": "Ask MiniSkydive, or just speak…",
        "bar_placeholder_busy": "Ask MiniSkydive…",
        "bar_placeholder_paused": "Voice paused. Type a request…",
        "btn_stop": "Stop",
        "tip_ink": "Screen ink & captions",
        "tip_api": "API URL, Model & Key",
        "tip_activity": "Recent runs & quit",
        "tip_settings": "Settings",
        # Cards & drawers
        "card_reply_kicker": "MiniSkydive",
        "card_voice_kicker": "LIVE VOICE",
        "card_warning": "Notice",
        "drawer_api_title": "API & Model",
        "lbl_llm_url": "API base URL",
        "lbl_ws": "Realtime URL",
        "lbl_model": "Model ID",
        "lbl_llm_key": "API key",
        "lbl_key_placeholder": "Enter API key",
        "lbl_asr_short": "Speech recognition",
        "lbl_asr_endpoint": "Speech URL",
        "lbl_asr_model": "Speech model",
        "asr_local": "On device",
        "asr_remote": "Remote API",
        "btn_all_settings": "All Settings…",
        "btn_save_apply": "Save & Apply",
        "applying": "Applying…",
        "drawer_act_title": "Recent runs",
        "drawer_act_active": "Active task",
        "btn_full_history": "Full History",
        "btn_quit": "Quit",
        "act_empty": "Speak or type a request to start your first task.",
        "shortcut_foot": "Enter   Send       Ctrl + Space   Voice       Esc   Stop       Esc × 2   Pause",
        "lbl_virtual_cursor": "Virtual AI cursor",
        "lbl_bottom_caption": "Reply captions",
        "btn_clear_ink": "Clear ink",
        # Settings window
        "settings_title": "MiniSkydive Settings",
        "tab_api": "API & Model",
        "tab_general": "General",
        "tab_permissions": "Permissions",
        "tab_shortcuts": "Shortcuts",
        "runtime_connected": "Connected",
        "runtime_offline": "Offline",
        "api_title": "API & Model",
        "grp_llm": "Vision model & realtime API",
        "lbl_protocol": "Protocol",
        "ph_model": "Enter model ID",
        "ph_key_keep": "Saved. Leave blank to keep.",
        "btn_clear": "Clear",
        "grp_asr": "Speech recognition",
        "lbl_asr_engine": "Engine",
        "desc_asr_local": "Speech is recognized locally. No API key needed.",
        "lbl_asr_key": "ASR key",
        "saved_synced": "Changes applied",
        "saved_local_offline": "Saved locally. Reconnect to sync.",
        "saved_bad_capture": "Use 640–3840 px and 30–95% quality.",
        "btn_close": "Close",
        "grp_lang_theme": "Language & appearance",
        "lbl_ui_lang": "Interface language",
        "opt_auto": "System",
        "lbl_theme": "Appearance",
        "opt_dark": "Dark",
        "opt_light": "Light",
        "grp_target": "Device & connection",
        "lbl_target": "Control target",
        "opt_linux": "Linux",
        "opt_android": "Android (ADB)",
        "btn_web_mirror": "Open Web Mirror",
        "grp_capture": "Screen capture",
        "lbl_cap_edge": "Longest edge",
        "lbl_cap_quality": "JPEG quality",
        "grp_behavior": "Behavior",
        "sw_cursor": "Show the virtual AI cursor",
        "sw_caption": "Show short replies and voice transcripts as captions",
        # Linux permissions panel
        "perm_group": "Linux Desktop & Access",
        "perm_session": "Display session",
        "perm_capture": "Screen capture",
        "perm_capture_portal": "XDG Portal ScreenCast (PipeWire, silent streaming).",
        "perm_capture_fallback": "Using {backend} ({reason}).",
        "perm_capture_ready": "Using {backend}.",
        "perm_input": "Desktop input",
        "perm_input_portal": "XDG RemoteDesktop Portal ready (native Wayland input).",
        "perm_input_ready": "Active backend: {backend}.",
        "perm_input_missing": "No input backend ready — grant RemoteDesktop on GNOME Wayland, run ydotoold on wlroots, or install xdotool on X11.",
        "perm_mic": "Microphone",
        "perm_mic_desc": "Check PipeWire / PulseAudio / ALSA microphone permissions in system sound settings.",
        "st_ready": "Ready",
        "st_missing": "Missing",
        "st_unknown": "Unverified",
        "btn_refresh": "Refresh Status",
        # Shortcuts
        "hk_group_bar": "When the bar is focused",
        "hk_group_global": "While connected",
        "hk_voice": "Pause or resume voice input",
        "hk_send": "Send request",
        "hk_esc": "Stop the task and clear ink",
        "hk_esc2": "Pause voice and screen capture",
        # History window
        "hist_title": "MiniSkydive Task History",
        "hist_count": "Session Runs ({n})",
        "btn_clear_done": "Clear Finished",
        "hist_empty_title": "No Session History Yet",
        "hist_empty_desc": "Speak or type a request to see its progress here.",
        "btn_rerun": "Re-run",
        "badge_active": "Active",
        "badge_done": "Done",
        "badge_stopped": "Stopped",
        "note_interrupted": "Interrupted: the connection to the brain was lost.",
        # Runtime notices
        "msg_not_sent": "Not sent: backend disconnected. Retry after reconnecting.",
        "msg_mic_unavailable": "Microphone unavailable — check PipeWire / PulseAudio input settings.",
        "age_now": "now",
        "age_min": "{n}m",
        "age_hour": "{n}h",
    },
    "zh-CN": {
        # Status badges
        "st_listening": "监听中",
        "st_live": "在线",
        "st_hearing": "聆听中",
        "st_thinking": "思考中",
        "st_planning": "规划中",
        "st_working": "执行中",
        "st_action": "执行中",
        "st_search": "检索中",
        "st_tool": "工具中",
        "st_paused": "已暂停",
        "st_idle": "空闲",
        "st_connecting": "连接中",
        "st_reconnecting": "重连中",
        "st_offline": "已离线",
        # Floating bar
        "bar_placeholder": "尽管开口，或输入指令…",
        "bar_placeholder_busy": "输入新指令…",
        "bar_placeholder_paused": "语音已暂停，可输入指令…",
        "btn_stop": "停止",
        "tip_ink": "屏幕标注与字幕",
        "tip_api": "接口地址、模型与密钥",
        "tip_activity": "近期任务与退出",
        "tip_settings": "设置",
        # Cards & drawers
        "card_reply_kicker": "MiniSkydive",
        "card_voice_kicker": "实时语音",
        "card_warning": "提示",
        "drawer_api_title": "接口与模型",
        "lbl_llm_url": "接口地址",
        "lbl_ws": "实时接口地址",
        "lbl_model": "模型 ID",
        "lbl_llm_key": "API 密钥",
        "lbl_key_placeholder": "输入 API 密钥",
        "lbl_asr_short": "语音识别",
        "lbl_asr_endpoint": "语音接口地址",
        "lbl_asr_model": "语音模型",
        "asr_local": "本地识别",
        "asr_remote": "远程接口",
        "btn_all_settings": "全部设置…",
        "btn_save_apply": "保存并应用",
        "applying": "正在应用…",
        "drawer_act_title": "近期任务",
        "drawer_act_active": "当前任务",
        "btn_full_history": "全部历史",
        "btn_quit": "退出",
        "act_empty": "说出或输入指令以开始你的第一个任务。",
        "shortcut_foot": "Enter   发送       Ctrl + Space   语音       Esc   停止       Esc × 2   暂停",
        "lbl_virtual_cursor": "虚拟 AI 光标",
        "lbl_bottom_caption": "字幕显示回复",
        "btn_clear_ink": "清除标注",
        # Settings window
        "settings_title": "MiniSkydive 设置",
        "tab_api": "接口与模型",
        "tab_general": "通用",
        "tab_permissions": "权限",
        "tab_shortcuts": "快捷键",
        "runtime_connected": "已连接",
        "runtime_offline": "未连接",
        "api_title": "接口与模型",
        "grp_llm": "视觉模型与实时接口",
        "lbl_protocol": "接口协议",
        "ph_model": "输入模型 ID",
        "ph_key_keep": "已保存，留空则保持不变",
        "btn_clear": "清除",
        "grp_asr": "语音识别",
        "lbl_asr_engine": "识别引擎",
        "desc_asr_local": "语音在本地离线识别，无需 API 密钥。",
        "lbl_asr_key": "ASR 密钥",
        "saved_synced": "设置已生效",
        "saved_local_offline": "已保存到本地，重连后自动同步。",
        "saved_bad_capture": "请输入 640–3840 px 和 30–95% 画质。",
        "btn_close": "关闭",
        "grp_lang_theme": "语言与外观",
        "lbl_ui_lang": "界面语言",
        "opt_auto": "跟随系统",
        "lbl_theme": "外观主题",
        "opt_dark": "深色",
        "opt_light": "浅色",
        "grp_target": "控制设备与连接",
        "lbl_target": "控制目标",
        "opt_linux": "Linux 桌面",
        "opt_android": "Android (ADB)",
        "btn_web_mirror": "打开网页控制台",
        "grp_capture": "屏幕采集",
        "lbl_cap_edge": "最长边分辨率",
        "lbl_cap_quality": "JPEG 画质",
        "grp_behavior": "交互行为",
        "sw_cursor": "显示虚拟 AI 光标",
        "sw_caption": "用浮动字幕显示简短回复与语音转写",
        # Linux permissions panel
        "perm_group": "Linux 桌面与权限",
        "perm_session": "桌面会话",
        "perm_capture": "屏幕采集",
        "perm_capture_portal": "XDG Portal ScreenCast（PipeWire 视频流，无快门音）。",
        "perm_capture_fallback": "当前使用 {backend}（{reason}）。",
        "perm_capture_ready": "当前使用 {backend}。",
        "perm_input": "桌面键鼠注入",
        "perm_input_portal": "XDG RemoteDesktop Portal 已就绪（原生 Wayland 输入）。",
        "perm_input_ready": "当前后端：{backend}。",
        "perm_input_missing": "未检测到可用输入后端 —— GNOME Wayland 请授权 RemoteDesktop，wlroots 请运行 ydotoold，X11 请安装 xdotool。",
        "perm_mic": "麦克风",
        "perm_mic_desc": "请在系统声音设置中检查 PipeWire / PulseAudio / ALSA 麦克风输入权限。",
        "st_ready": "已就绪",
        "st_missing": "未就绪",
        "st_unknown": "未确认",
        "btn_refresh": "刷新状态",
        # Shortcuts
        "hk_group_bar": "悬浮栏获得焦点时",
        "hk_group_global": "会话连接期间",
        "hk_voice": "暂停或恢复语音输入",
        "hk_send": "发送指令",
        "hk_esc": "停止任务并清除屏幕标注",
        "hk_esc2": "暂停语音与屏幕采集",
        # History window
        "hist_title": "MiniSkydive 任务历史",
        "hist_count": "会话任务（{n}）",
        "btn_clear_done": "清除已完成",
        "hist_empty_title": "暂无任务历史",
        "hist_empty_desc": "说出或输入指令后，可在这里查看执行进度。",
        "btn_rerun": "重新运行",
        "badge_active": "进行中",
        "badge_done": "已完成",
        "badge_stopped": "已停止",
        "note_interrupted": "已中断：与后端的连接断开。",
        # Runtime notices
        "msg_not_sent": "连接已断开，指令未发送。请在重连后再试。",
        "msg_mic_unavailable": "麦克风不可用 —— 请检查 PipeWire / PulseAudio 输入设备权限。",
        "age_now": "刚刚",
        "age_min": "{n}m",
        "age_hour": "{n}h",
    },
}


def detect_system_language() -> str:
    """Return 'zh-CN' if Linux OS locale looks Chinese, otherwise 'en'."""
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = (os.environ.get(env_key) or "").strip().lower()
        if val:
            first = val.split(":", 1)[0]
            if first.startswith("zh"):
                return "zh-CN"
            if first not in ("c", "posix"):
                return "en"
    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("zh"):
            return "zh-CN"
    except Exception:
        pass
    return "en"


def resolve_language(pref: str | None) -> str:
    norm = str(pref or "").strip()
    if norm in ("zh", "zh-CN", "zh_CN", "zh-Hans"):
        return "zh-CN"
    if norm == "en":
        return "en"
    if norm == "auto":
        return detect_system_language()
    return "en"


def tr(lang: str, key: str, **fmt: Any) -> str:
    resolved = resolve_language(lang)
    table = STRINGS.get(resolved) or STRINGS["en"]
    template = table.get(key) or STRINGS["en"].get(key) or key
    if fmt:
        try:
            return template.format(**fmt)
        except Exception:
            return template
    return template


def status_label_text(lang: str, raw_status: str) -> str:
    low = str(raw_status or "").strip().lower()
    mapping = {
        "listening": "st_listening",
        "live": "st_live",
        "hearing": "st_hearing",
        "thinking": "st_thinking",
        "planning": "st_planning",
        "plan": "st_planning",
        "working": "st_working",
        "action": "st_action",
        "search": "st_search",
        "recall": "st_search",
        "tool": "st_tool",
        "bash": "st_tool",
        "paused": "st_paused",
        "idle": "st_idle",
        "connecting": "st_connecting",
        "reconnecting": "st_reconnecting",
        "offline": "st_offline",
    }
    key = mapping.get(low)
    if key:
        return tr(lang, key)
    if any(tok in low for tok in ("plan", "think")):
        return tr(lang, "st_thinking")
    if any(tok in low for tok in ("search", "recall")):
        return tr(lang, "st_search")
    if any(tok in low for tok in ("tool", "bash")):
        return tr(lang, "st_tool")
    if "action" in low:
        return tr(lang, "st_action")
    return str(raw_status or "").upper()[:12]
