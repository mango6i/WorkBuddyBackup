#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import math
import random
import json
import os
import shutil
import filecmp
import zipfile
import sqlite3
import tempfile
import subprocess
import logging
import time
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath
import urllib.request
import urllib.error
from datetime import datetime

try:
    import PyQt6
except ImportError as _e:
    if sys.platform != "win32":
        raise
    from ctypes import windll
    windll.user32.MessageBoxW(
        0,
        f"缺少 PyQt6 依赖，请运行以下命令安装：\n\n"
        f"python -m pip install PyQt6\n\n"
        f"原始错误：{_e}",
        "依赖缺失",
        0x10
    )
    sys.exit(1)

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QDialog, QSystemTrayIcon, QMenu,
    QScrollArea, QFrame, QGridLayout, QColorDialog, QFileDialog,
    QLineEdit, QTextEdit, QProgressBar, QCheckBox, QSpacerItem,
    QSizePolicy, QTreeWidget, QTreeWidgetItem, QStackedWidget,
    QHeaderView, QAbstractItemView, QComboBox, QMessageBox,
    QStyle, QStyleOptionViewItem
)
from PyQt6.QtGui import (
    QColor, QLinearGradient, QRadialGradient, QConicalGradient,
    QBrush, QPainter, QPainterPath, QFont, QIcon, QPixmap,
    QShortcut, QKeySequence
)
from PyQt6.QtCore import Qt, QPoint, QRect, QTimer, pyqtSignal, QTranslator, QLibraryInfo, QLocale, QThread


def get_app_dir():
    """程序数据目录：打包后固定用 %LOCALAPPDATA%\\WorkBuddyBackup
    （exe 可能在桌面，绝不能把日志/配置写进 exe 所在目录）；
    脚本运行为脚本目录。"""
    try:
        if getattr(sys, 'frozen', False):
            base = os.path.join(
                os.environ.get('LOCALAPPDATA', os.path.expanduser('~')),
                'WorkBuddyBackup')
            os.makedirs(base, exist_ok=True)
            return base
        return os.path.dirname(os.path.abspath(__file__))
    except Exception:
        return os.path.expanduser("~")


APP_DIR = get_app_dir()


class _LazyFileHandler(logging.Handler):
    """懒日志文件：只有真正产生 WARNING/ERROR 时才创建文件。

    正常使用时不在电脑上留下任何与备份无关的文件。"""

    def __init__(self, path, level=logging.WARNING):
        super().__init__(level)
        self.path = path
        self._stream = None
        self.setFormatter(
            logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

    def emit(self, record):
        try:
            if self._stream is None:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                self._stream = open(self.path, 'a', encoding='utf-8')
            self._stream.write(self.format(record) + '\n')
            self._stream.flush()
        except Exception:
            pass

    def close(self):
        try:
            if self._stream:
                self._stream.close()
        except Exception:
            pass
        super().close()


LOG = logging.getLogger("WorkBuddyBackup")   # 统一日志入口（代码内一律用 LOG.xxx）
LOG.setLevel(logging.DEBUG)
LOG.addHandler(_LazyFileHandler(os.path.join(APP_DIR, 'WorkBuddyBackup_error.log')))
LOG.propagate = False

APP_VERSION = "1.1.0"
REPO_OWNER = "mango6i"
REPO_NAME = "WorkBuddyBackup"
PROJECT_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"

# ─────────────────────────────────────────────
# 配置文件路径
# ─────────────────────────────────────────────
def get_config_path():
    """外观配置（背景/窗口尺寸）独立文件，绝不能与备份设置共用同一个文件。"""
    try:
        return os.path.join(APP_DIR, "WorkBuddyBackup_config.json")
    except Exception:
        return os.path.join(os.path.expanduser("~"), "WorkBuddyBackup_config.json")


def get_backup_settings_path():
    """备份设置（保存位置/数据目录/排除项）独立文件，避免被外观配置覆盖。"""
    try:
        return os.path.join(APP_DIR, "backup_settings.json")
    except Exception:
        return os.path.join(os.path.expanduser("~"), "backup_settings.json")


CONFIG_PATH = get_config_path()
BACKUP_CONFIG_PATH = get_backup_settings_path()


def _atomic_write_json(path, data):
    """原子写 JSON：先写临时文件再替换，避免写入中断导致配置损坏。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_json(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}

# ─────────────────────────────────────────────
# 全局背景状态（供主窗口和设置对话框共享）
# ─────────────────────────────────────────────
BG_MODE = "dual"
BG_DIRECTION = "diagonal"
BG_EFFECTIVE_DIR = "diagonal"
BG_RANDOM_PARAMS = {}
BG_COLORS = [
    QColor(210, 235, 255),
    QColor(230, 210, 255),
    QColor(200, 245, 220),
    QColor(255, 245, 220),
]

WINDOW_WIDTH = 1080
WINDOW_HEIGHT = 840

PRESETS = [
    ("樱粉·海蓝",  [QColor(255,209,220), QColor(180,210,255), QColor(200,245,230), QColor(255,240,200)]),
    ("薰衣草",     [QColor(230,210,255), QColor(210,225,255), QColor(240,230,255), QColor(220,240,255)]),
    ("晴空蓝",     [QColor(200,235,255), QColor(180,220,255), QColor(215,245,255), QColor(190,230,250)]),
    ("橙霞暖光",   [QColor(255,220,180), QColor(255,200,160), QColor(255,235,200), QColor(255,215,175)]),
    ("薄荷清风",   [QColor(200,245,220), QColor(185,240,210), QColor(215,250,230), QColor(195,245,215)]),
    ("玫瑰金",     [QColor(255,210,200), QColor(255,195,190), QColor(255,225,215), QColor(250,205,195)]),
]

RANDOM_PATTERN_TYPES = [
    "random-linear", "radial", "conical", "wave",
    "spiral", "diamond", "noise", "burst"
]


# ══════════════════════════════════════════════════════
#  配置保存 / 加载
# ══════════════════════════════════════════════════════
DEFAULT_BACKUP_CONFIG = {
    "save_root": "D:\\",
    "workspaces_root": os.path.expanduser("~\\WorkBuddy"),
    "workbuddy_dir": os.path.expanduser("~\\.workbuddy"),
    "excludes": [
        "node_modules", "__pycache__", ".venv", "venv", ".gradle",
        "build", "dist", "out", "target", ".next", ".dart_tool",
        "DerivedData", "xcuserdata", ".DS_Store", "Thumbs.db",
    ],
    "wb_exclude_app_session": True,
    "wb_exclude_traces": True,
    "wb_exclude_appearance": True,
    "wb_exclude_connectors_marketplace": True,
}

def load_backup_config():
    cfg = dict(DEFAULT_BACKUP_CONFIG)
    try:
        data = _read_json(BACKUP_CONFIG_PATH)
        if data:
            cfg.update({k: v for k, v in data.items() if v is not None})
    except Exception as e:
        LOG.error(f"加载备份配置失败: {e}")
    return cfg


def save_backup_config(cfg):
    """保存备份设置：与已有内容合并后写入，绝不整文件覆盖导致其它字段丢失。"""
    try:
        merged = _read_json(BACKUP_CONFIG_PATH)
        merged.update(cfg)
        _atomic_write_json(BACKUP_CONFIG_PATH, merged)
        return True
    except Exception as e:
        LOG.error(f"保存备份配置失败: {e}")
        return False


def detect_workbuddy_paths():
    """自动检测 WorkBuddy 安装路径与数据路径，返回 (install_path, workbuddy_dir, workspaces_root)。"""
    user_home = os.path.expanduser("~")
    install_candidates = [
        os.path.join(user_home, "AppData", "Local", "Programs", "WorkBuddy", "WorkBuddy.exe"),
        "C:/Program Files/WorkBuddy/WorkBuddy.exe",
        "C:/Program Files (x86)/WorkBuddy/WorkBuddy.exe",
        os.path.join(user_home, "AppData", "Local", "Programs", "WorkBuddy", "WorkBuddy"),
    ]
    install_path = ""
    for c in install_candidates:
        if os.path.exists(c):
            install_path = c
            break
    wb_candidates = [
        os.path.join(user_home, ".workbuddy"),
        os.path.join(user_home, "AppData", "Roaming", ".workbuddy"),
    ]
    workbuddy_dir = ""
    for c in wb_candidates:
        if os.path.isdir(c):
            workbuddy_dir = c
            break
    ws_candidates = [
        os.path.join(user_home, "WorkBuddy"),
        os.path.join(user_home, "AppData", "Roaming", "WorkBuddy"),
    ]
    workspaces_root = ""
    for c in ws_candidates:
        if os.path.isdir(c):
            workspaces_root = c
            break
    return install_path, workbuddy_dir, workspaces_root


def auto_adjust_config(cfg):
    """软件启动时自动校准：若配置的数据路径不存在，则用自动检测结果填充，并写入检测到的安装路径。"""
    install_path, workbuddy_dir, workspaces_root = detect_workbuddy_paths()
    if install_path:
        cfg["install_path"] = install_path
    if workbuddy_dir and not os.path.isdir(cfg.get("workbuddy_dir", "")):
        cfg["workbuddy_dir"] = workbuddy_dir
    if workspaces_root and not os.path.isdir(cfg.get("workspaces_root", "")):
        cfg["workspaces_root"] = workspaces_root
    return cfg


def save_config():
    """保存外观配置：合并写入独立文件，不影响备份设置。"""
    try:
        merged = _read_json(CONFIG_PATH)
        merged.update({
            "bg_mode": BG_MODE,
            "bg_direction": BG_DIRECTION,
            "bg_effective_dir": BG_EFFECTIVE_DIR,
            "bg_colors": [[c.red(), c.green(), c.blue()] for c in BG_COLORS],
            "bg_random_params": BG_RANDOM_PARAMS,
            "window_width": WINDOW_WIDTH,
            "window_height": WINDOW_HEIGHT,
        })
        _atomic_write_json(CONFIG_PATH, merged)
    except Exception as e:
        LOG.error(f"保存配置失败: {e}")

def load_config():
    global BG_MODE, BG_DIRECTION, BG_EFFECTIVE_DIR, BG_COLORS, BG_RANDOM_PARAMS
    global WINDOW_WIDTH, WINDOW_HEIGHT
    try:
        data = _read_json(CONFIG_PATH)
        if data:
            BG_MODE = data.get("bg_mode", BG_MODE)
            BG_DIRECTION = data.get("bg_direction", BG_DIRECTION)
            BG_EFFECTIVE_DIR = data.get("bg_effective_dir", BG_EFFECTIVE_DIR)
            BG_RANDOM_PARAMS = data.get("bg_random_params", {})
            loaded_colors = data.get("bg_colors", [])
            if loaded_colors and len(loaded_colors) >= 1:
                BG_COLORS = [QColor(*c[:3]) for c in loaded_colors]
            WINDOW_WIDTH = max(int(data.get("window_width", WINDOW_WIDTH)), WINDOW_WIDTH)
            WINDOW_HEIGHT = max(int(data.get("window_height", WINDOW_HEIGHT)), WINDOW_HEIGHT)
    except Exception as e:
        LOG.error(f"加载外观配置失败: {e}")


# ══════════════════════════════════════════════════════
#  随机图案生成
# ══════════════════════════════════════════════════════
def generate_random_pattern():
    pattern_type = random.choice(RANDOM_PATTERN_TYPES)
    params = {}
    if pattern_type == "random-linear":
        params = {"angle": random.uniform(0, 360)}
    elif pattern_type == "radial":
        params = {
            "cx": random.uniform(0.2, 0.8), "cy": random.uniform(0.2, 0.8),
            "fx": random.uniform(0.1, 0.9), "fy": random.uniform(0.1, 0.9),
            "radius_ratio": random.uniform(0.5, 1.0),
        }
    elif pattern_type == "conical":
        params = {
            "cx": random.uniform(0.3, 0.7), "cy": random.uniform(0.3, 0.7),
            "start_angle": random.uniform(0, 360),
        }
    elif pattern_type == "wave":
        params = {
            "direction": random.choice(["h", "v"]),
            "frequency": random.uniform(3, 10),
            "amplitude": random.uniform(0.15, 0.45),
        }
    elif pattern_type == "spiral":
        params = {
            "cx": random.uniform(0.3, 0.7), "cy": random.uniform(0.3, 0.7),
            "turns": random.uniform(2, 8), "tightness": random.uniform(0.4, 2.0),
        }
    elif pattern_type == "diamond":
        params = {"angle": random.uniform(0, 90), "exponent": random.uniform(0.5, 2.0)}
    elif pattern_type == "noise":
        params = {"density": random.uniform(0.15, 0.5), "scale": random.uniform(4, 16)}
    elif pattern_type == "burst":
        params = {
            "cx": random.uniform(0.3, 0.7), "cy": random.uniform(0.3, 0.7),
            "num_rays": random.randint(10, 30), "softness": random.uniform(0.3, 0.8),
        }
    return pattern_type, params


# ══════════════════════════════════════════════════════
#  渐变/图案绘制核心
# ══════════════════════════════════════════════════════
def get_stops_for_mode(mode, colors):
    if mode == "single":
        return [colors[0]] if colors else [QColor(240, 240, 240)]
    elif mode == "dual":
        c0 = colors[0] if colors else QColor(240, 240, 240)
        c1 = colors[1] if len(colors) > 1 else c0
        return [c0, c1]
    else:
        c0 = colors[0] if len(colors) > 0 else QColor(255, 255, 255)
        c1 = colors[1] if len(colors) > 1 else c0
        c2 = colors[2] if len(colors) > 2 else c0
        c3 = colors[3] if len(colors) > 3 else c1
        return [c0, c1, c2, c3]

def apply_gradient_stops(gradient, mode, colors):
    stops = get_stops_for_mode(mode, colors)
    if mode == "single":
        gradient.setColorAt(0.0, stops[0])
    elif mode == "dual":
        gradient.setColorAt(0.0, stops[0])
        gradient.setColorAt(1.0, stops[1])
    else:
        gradient.setColorAt(0.0,  stops[0])
        gradient.setColorAt(0.33, stops[1])
        gradient.setColorAt(0.66, stops[2])
        gradient.setColorAt(1.0,  stops[3])

def paint_background(painter, x, y, w, h, mode, colors, direction, params=None):
    if not colors:
        painter.fillRect(x, y, w, h, QBrush(QColor(240, 240, 240)))
        return
    if mode == "single":
        painter.fillRect(x, y, w, h, QBrush(colors[0]))
        return
    params = params or {}
    if direction == "diagonal":
        g = QLinearGradient(x, y, x + w, y + h)
        apply_gradient_stops(g, mode, colors)
        painter.fillRect(x, y, w, h, QBrush(g))
    elif direction == "reverse":
        g = QLinearGradient(x + w, y + h, x, y)
        apply_gradient_stops(g, mode, colors)
        painter.fillRect(x, y, w, h, QBrush(g))
    elif direction == "s-curve":
        paint_s_wave(painter, x, y, w, h, mode, colors)
    elif direction == "random-linear":
        angle = params.get("angle", 45)
        rad = math.radians(angle)
        dx = math.cos(rad) * w * 0.8
        dy = math.sin(rad) * h * 0.8
        cx, cy = x + w / 2, y + h / 2
        g = QLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy)
        apply_gradient_stops(g, mode, colors)
        painter.fillRect(x, y, w, h, QBrush(g))
    elif direction == "radial":
        cx = x + w * params.get("cx", 0.5)
        cy = y + h * params.get("cy", 0.5)
        fx = x + w * params.get("fx", 0.5)
        fy = y + h * params.get("fy", 0.5)
        radius = min(w, h) * params.get("radius_ratio", 0.8)
        g = QRadialGradient(cx, cy, radius, fx, fy)
        apply_gradient_stops(g, mode, colors)
        painter.fillRect(x, y, w, h, QBrush(g))
    elif direction == "conical":
        cx = x + w * params.get("cx", 0.5)
        cy = y + h * params.get("cy", 0.5)
        start_angle = params.get("start_angle", 0)
        g = QConicalGradient(cx, cy, start_angle)
        apply_gradient_stops(g, mode, colors)
        painter.fillRect(x, y, w, h, QBrush(g))
    elif direction == "wave":
        paint_wave(painter, x, y, w, h, mode, colors, params)
    elif direction == "spiral":
        paint_spiral(painter, x, y, w, h, mode, colors, params)
    elif direction == "diamond":
        paint_diamond(painter, x, y, w, h, mode, colors, params)
    elif direction == "noise":
        paint_noise(painter, x, y, w, h, mode, colors, params)
    elif direction == "burst":
        paint_burst(painter, x, y, w, h, mode, colors, params)
    else:
        g = QLinearGradient(x, y, x + w, y + h)
        apply_gradient_stops(g, mode, colors)
        painter.fillRect(x, y, w, h, QBrush(g))

def paint_s_wave(painter, x, y, w, h, mode, colors):
    if not colors or h <= 0 or w <= 0:
        return
    strip_h = 2
    stops = get_stops_for_mode(mode, colors)
    for row in range(0, h, strip_h):
        t = row / h
        phase = t * math.pi * 5
        wave = math.sin(phase)
        shift = wave * w * 0.35
        gx1 = shift
        gy1 = row
        gx2 = w - shift
        gy2 = row + strip_h * 3
        g = QLinearGradient(gx1, gy1, gx2, gy2)
        if mode == "dual":
            g.setColorAt(0.0, stops[0])
            g.setColorAt(1.0, stops[1])
        else:
            g.setColorAt(0.0,  stops[0])
            g.setColorAt(0.33, stops[1])
            g.setColorAt(0.66, stops[2])
            g.setColorAt(1.0,  stops[3])
        painter.fillRect(x, y + row, w, strip_h, QBrush(g))

def paint_wave(painter, x, y, w, h, mode, colors, params):
    if not colors or h <= 0 or w <= 0:
        return
    direction = params.get("direction", "h")
    frequency = params.get("frequency", 5)
    amplitude = params.get("amplitude", 0.3)
    stops = get_stops_for_mode(mode, colors)
    strip = 2
    if direction == "h":
        for row in range(0, h, strip):
            t = row / h
            wave = math.sin(t * math.pi * frequency)
            shift = wave * w * amplitude
            g = QLinearGradient(shift, row, w - shift, row + strip * 2)
            if mode == "dual":
                g.setColorAt(0.0, stops[0])
                g.setColorAt(1.0, stops[1])
            else:
                g.setColorAt(0.0,  stops[0])
                g.setColorAt(0.33, stops[1])
                g.setColorAt(0.66, stops[2])
                g.setColorAt(1.0,  stops[3])
            painter.fillRect(x, y + row, w, strip, QBrush(g))
    else:
        for col in range(0, w, strip):
            t = col / w
            wave = math.sin(t * math.pi * frequency)
            shift = wave * h * amplitude
            g = QLinearGradient(col, shift, col + strip * 2, h - shift)
            if mode == "dual":
                g.setColorAt(0.0, stops[0])
                g.setColorAt(1.0, stops[1])
            else:
                g.setColorAt(0.0,  stops[0])
                g.setColorAt(0.33, stops[1])
                g.setColorAt(0.66, stops[2])
                g.setColorAt(1.0,  stops[3])
            painter.fillRect(x + col, y, strip, h, QBrush(g))

def paint_spiral(painter, x, y, w, h, mode, colors, params):
    if not colors or w <= 0 or h <= 0:
        return
    cx = x + w * params.get("cx", 0.5)
    cy = y + h * params.get("cy", 0.5)
    turns = params.get("turns", 4)
    tightness = params.get("tightness", 1.0)
    stops = get_stops_for_mode(mode, colors)
    num_bands = 80
    max_r = math.hypot(w, h)
    for i in range(num_bands, -1, -1):
        t = i / num_bands
        r = t * max_r
        band_width = max_r / num_bands * 1.2
        color_idx = int(t * (len(stops) - 1))
        color_t = (t * (len(stops) - 1)) - color_idx
        c1 = stops[min(color_idx, len(stops) - 1)]
        c2 = stops[min(color_idx + 1, len(stops) - 1)]
        r_val = int(c1.red() * (1 - color_t) + c2.red() * color_t)
        g_val = int(c1.green() * (1 - color_t) + c2.green() * color_t)
        b_val = int(c1.blue() * (1 - color_t) + c2.blue() * color_t)
        color = QColor(r_val, g_val, b_val)
        path = QPainterPath()
        for a in range(0, 360 * 2, 5):
            rad = math.radians(a)
            sr = r + (a / 360) * band_width * tightness
            px = cx + math.cos(rad * turns + rad) * sr
            py = cy + math.sin(rad * turns + rad) * sr
            if a == 0:
                path.moveTo(px, py)
            else:
                path.lineTo(px, py)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPath(path)

def paint_diamond(painter, x, y, w, h, mode, colors, params):
    if not colors or w <= 0 or h <= 0:
        return
    angle = math.radians(params.get("angle", 0))
    exponent = params.get("exponent", 1.0)
    stops = get_stops_for_mode(mode, colors)
    strip = 3
    for row in range(0, h, strip):
        for col in range(0, w, strip):
            rx = (col / w - 0.5) * 2
            ry = (row / h - 0.5) * 2
            rot_x = rx * math.cos(angle) - ry * math.sin(angle)
            rot_y = rx * math.sin(angle) + ry * math.cos(angle)
            dist = (abs(rot_x) ** exponent + abs(rot_y) ** exponent) / 2
            dist = max(0, min(1, dist))
            color_idx = int(dist * (len(stops) - 1))
            color_t = (dist * (len(stops) - 1)) - color_idx
            c1 = stops[min(color_idx, len(stops) - 1)]
            c2 = stops[min(color_idx + 1, len(stops) - 1)]
            r_val = int(c1.red() * (1 - color_t) + c2.red() * color_t)
            g_val = int(c1.green() * (1 - color_t) + c2.green() * color_t)
            b_val = int(c1.blue() * (1 - color_t) + c2.blue() * color_t)
            painter.fillRect(x + col, y + row, strip, strip, QBrush(QColor(r_val, g_val, b_val)))

def paint_noise(painter, x, y, w, h, mode, colors, params):
    if not colors or w <= 0 or h <= 0:
        return
    g = QLinearGradient(x, y, x + w, y + h)
    apply_gradient_stops(g, mode, colors)
    painter.fillRect(x, y, w, h, QBrush(g))
    density = params.get("density", 0.3)
    scale = int(params.get("scale", 8))
    stops = get_stops_for_mode(mode, colors)
    for row in range(0, h, scale):
        for col in range(0, w, scale):
            if random.random() < density:
                base_color = random.choice(stops)
                noise_r = max(0, min(255, base_color.red() + random.randint(-40, 40)))
                noise_g = max(0, min(255, base_color.green() + random.randint(-40, 40)))
                noise_b = max(0, min(255, base_color.blue() + random.randint(-40, 40)))
                painter.fillRect(x + col, y + row, scale, scale,
                                 QBrush(QColor(noise_r, noise_g, noise_b, 120)))

def paint_burst(painter, x, y, w, h, mode, colors, params):
    if not colors or w <= 0 or h <= 0:
        return
    cx = x + w * params.get("cx", 0.5)
    cy = y + h * params.get("cy", 0.5)
    num_rays = params.get("num_rays", 16)
    softness = params.get("softness", 0.5)
    stops = get_stops_for_mode(mode, colors)
    max_r = math.hypot(w, h)
    g = QRadialGradient(cx, cy, max_r, cx, cy)
    apply_gradient_stops(g, mode, colors)
    painter.fillRect(x, y, w, h, QBrush(g))
    for i in range(num_rays):
        ray_angle = (2 * math.pi / num_rays) * i
        next_angle = (2 * math.pi / num_rays) * (i + 1)
        mid_angle = (ray_angle + next_angle) / 2
        color = stops[i % len(stops)]
        path = QPainterPath()
        path.moveTo(cx, cy)
        for step in range(0, 101, 5):
            t = step / 100
            r = max_r * t
            spread = softness * (1 - t) * math.pi / num_rays
            a1 = mid_angle - spread
            a2 = mid_angle + spread
            px1 = cx + math.cos(a1) * r
            py1 = cy + math.sin(a1) * r
            px2 = cx + math.cos(a2) * r
            py2 = cy + math.sin(a2) * r
            path.lineTo(px1, py1)
            path.lineTo(px2, py2)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), 60)))
        painter.drawPath(path)


# ══════════════════════════════════════════════════════
#  备份/恢复 核心引擎
# ══════════════════════════════════════════════════════
def _workspace_project(cwd, root):
    """只按完整目录边界匹配；清单中的旧路径仅作字符串处理，不访问原机器。"""
    if not isinstance(cwd, str) or not isinstance(root, str) or not root or not cwd:
        return None
    style = PureWindowsPath if PureWindowsPath(root).is_absolute() else PurePosixPath
    base, directory = style(root), style(cwd)
    if not base.is_absolute() or ".." in base.parts or ".." in directory.parts:
        return None
    try:
        relative = directory.relative_to(base)
    except ValueError:
        return None
    return base / relative.parts[0] if relative.parts else None


def _archive_projects(members):
    """仅含有效文件的项目目录，不能把单独的目录占位符当成项目备份。"""
    names = set()
    for member in members:
        if member.startswith("workspaces/") and not member.endswith("/"):
            parts = member.split("/")
            if len(parts) >= 3 and not any(p in ("", ".", "..") for p in parts):
                names.add(parts[1])
    return names


class BackupEngine:
    WB_EXCLUDE_FILES = {
        'workbuddy.db-shm', 'workbuddy.db-wal', 'workbuddy.db-journal', 'usage-log.json',
        'desktop_conversation_migrated', 'session_fragment_repair_done',
        'session_fragment_repair_done520', 'epoch-marker.json',
        'clean_residual.py',
    }

    def __init__(self, cfg=None):
        self.cfg = cfg or load_backup_config()
        self.wb_dir = os.path.normpath(self.cfg.get("workbuddy_dir", os.path.expanduser("~\\.workbuddy")))
        self.ws_root = os.path.normpath(self.cfg.get("workspaces_root", os.path.expanduser("~\\WorkBuddy")))
        self.save_root = os.path.normpath(self.cfg.get("save_root", "D:\\"))
        self.excludes = [e.strip() for e in self.cfg.get("excludes", []) if e.strip()]

    def _wb_exclude_paths(self):
        paths = {
            'binaries', 'cache', 'clipboard-images', 'logs', 'plugins', 'vendor',
            'blobs', 'local_storage', 'audit-log',
            'automation-backups', 'pending-telemetry',
        }
        if self.cfg.get("wb_exclude_app_session", True):
            paths.add('app/session')
        if self.cfg.get("wb_exclude_traces", True):
            paths.add('traces')
        if self.cfg.get("wb_exclude_appearance", True):
            paths.add('appearance-resources')
        if self.cfg.get("wb_exclude_connectors_marketplace", True):
            paths.add('connectors-marketplace')
        return paths

    def _path_excluded_in_wb(self, rel):
        rel = rel.replace('\\', '/')
        for ep in self._wb_exclude_paths():
            if rel == ep or rel.startswith(ep + '/'):
                return True
        return False

    def _workspace_path_excluded(self, rel):
        rel_l = rel.replace('\\', '/').lower()
        parts = rel_l.split('/')
        for pat in self.excludes:
            if pat.lower() in parts:
                return True
        return False

    @staticmethod
    def _contains_path(root, item):
        try:
            root = os.path.normcase(os.path.realpath(root))
            item = os.path.normcase(os.path.realpath(item))
            return os.path.commonpath([root, item]) == root
        except ValueError:  # 不同 Windows 盘符
            return False

    @staticmethod
    def _walk_error(error):
        raise error

    @staticmethod
    def _is_link(path):
        isjunction = getattr(os.path, 'isjunction', None)
        if isjunction is not None and isjunction(path):
            return True
        if os.path.islink(path):
            return True
        if os.name == 'nt':
            import stat
            return bool(os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return False

    def collect_items(self, progress=None, selected_ws=None, selected_ids=None, out_path=None):
        items = []
        selected_ws = None if selected_ws is None else set(selected_ws)
        selected_ids = None if selected_ids is None else {str(sid) for sid in selected_ids}
        selected_bodies = None if selected_ids is None else {f"{sid}.json" for sid in selected_ids}
        backup_folder = os.path.normcase(os.path.realpath(self.get_default_backup_folder()))
        excludes_backup = {root: self._contains_path(root, backup_folder)
                           for root in (self.wb_dir, self.ws_root)}
        output = os.path.normcase(os.path.realpath(out_path)) if out_path is not None else None
        # 已有备份不应因保存目录放在 WorkBuddy 下而被再次打包。
        def allowed(path, root):
            if self._is_link(path):
                return False
            absolute = os.path.normcase(os.path.realpath(path))
            return absolute != output and not (
                excludes_backup[root] and self._contains_path(backup_folder, absolute))

        def add(kind, source, archive):
            items.append((kind, source, archive.replace('\\', '/')))
            if progress and len(items) % 500 == 0:
                progress.emit("count", len(items), 0)

        if os.path.isdir(self.wb_dir):
            for root, dirs, files in os.walk(self.wb_dir, onerror=self._walk_error):
                rel = os.path.relpath(root, self.wb_dir)
                dirs[:] = [d for d in dirs
                           if not self._path_excluded_in_wb(os.path.normpath(os.path.join(rel, d)))
                           and allowed(os.path.join(root, d), self.wb_dir)]
                is_session_tree = rel.replace('\\', '/').split('/')[0].lower() == 'sessions'
                for name in files:
                    src = os.path.join(root, name)
                    folded = name.lower()
                    if (folded in self.WB_EXCLUDE_FILES or folded.startswith('workbuddy.db.bak.')
                            or not allowed(src, self.wb_dir)):
                        continue
                    if selected_bodies is not None and is_session_tree and (
                            rel.lower() != 'sessions' or name not in selected_bodies):
                        continue
                    add('wb', src, os.path.join('.workbuddy', os.path.normpath(os.path.join(rel, name))))

        if os.path.isdir(self.ws_root):
            for name in os.listdir(self.ws_root):
                path = os.path.join(self.ws_root, name)
                if not os.path.isdir(path) or not allowed(path, self.ws_root):
                    continue
                if (selected_ws is not None and name not in selected_ws) or self._workspace_path_excluded(name):
                    continue
                for root, dirs, files in os.walk(path, onerror=self._walk_error):
                    rel = os.path.relpath(root, path)
                    dirs[:] = [d for d in dirs
                               if not self._workspace_path_excluded(os.path.join(rel, d))
                               and allowed(os.path.join(root, d), self.ws_root)]
                    for filename in files:
                        source = os.path.join(root, filename)
                        arc = os.path.normpath(os.path.join('workspaces', name, rel, filename))
                        if not self._workspace_path_excluded(arc) and allowed(source, self.ws_root):
                            add('ws', source, arc)
        return items

    @staticmethod
    def _open_readonly(path):
        return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)

    @staticmethod
    def _account_ids(conn, schema="main", *, selection=False):
        owners = set()
        tables = (("sessions", "user_id"),) if selection else (
            ("sessions", "user_id"), ("automations", "owner_user_id"))
        for table, column in tables:
            columns = {row[1] for row in conn.execute(f"PRAGMA {schema}.table_info({table})")}
            if column not in columns:
                continue
            where = f"{column} IS NOT NULL AND CAST({column} AS TEXT) != ''"
            if selection:
                where += " AND CAST(id AS TEXT) IN (SELECT id FROM wb_selected_sessions)"
            owners.update(row[0] for row in conn.execute(
                f"SELECT DISTINCT CAST({column} AS TEXT) FROM {schema}.{table} WHERE {where} LIMIT 2"))
        return owners

    def _current_user_id(self, db_path):
        # 仅保留旧版备份清单字段；恢复不信任清单或用此字段猜测账号。
        with closing(self._open_readonly(db_path)) as conn:
            owners = self._account_ids(conn)
            return next(iter(owners)) if len(owners) == 1 else ""

    @staticmethod
    def _snapshot_db(source, target):
        """复制 SQLite 的一致快照，无需写入源库或依赖 WAL 检查点。"""
        uri = Path(source).resolve().as_uri() + "?mode=ro"
        wait_until = time.monotonic() + 15

        def check_lock(status, _remaining, _total):
            if status in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} and time.monotonic() >= wait_until:
                raise TimeoutError("WorkBuddy 数据库持续占用，请关闭后再试。")

        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=256, progress=check_lock, sleep=0.25)
            if dst.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise sqlite3.DatabaseError("WorkBuddy 数据库快照未通过完整性检查。")

    @staticmethod
    def _check_selected_bodies(selected_ids, read_bytes, notice):
        # 备份时核对临时 ZIP 实际写下的字节，避免先检查源文件再打包的竞态。
        for sid in selected_ids:
            try:
                data = read_bytes(sid)
            except (KeyError, FileNotFoundError, IsADirectoryError):
                data = None
            if not data:
                raise ValueError(f"所选对话缺少本工具支持的独立 JSON 正文；{notice}")
            try:
                json.loads(data.decode("utf-8-sig"))
            except (ValueError, RecursionError) as error:
                raise ValueError(f"所选对话含有无法读取的独立 JSON 正文；{notice}") from error

    def _check_selected_index(self, db, selected_ids, selected_ws, root):
        """只查询暂存数据库，不以清单或对话记录中的路径打开文件。"""
        if not os.path.isfile(db):
            raise ValueError("所选对话缺少数据库索引。")
        with closing(self._open_readonly(db)) as conn:
            self._selected_sessions_table(conn, selected_ids)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
            if "id" not in columns:
                raise ValueError("无法识别所选对话的索引。")
            cwd = "cwd" if "cwd" in columns else "NULL"
            rows = conn.execute(
                f"SELECT CAST(id AS TEXT), {cwd} FROM sessions "
                "WHERE CAST(id AS TEXT) COLLATE BINARY IN (SELECT id FROM wb_selected_sessions)"
            ).fetchall()
        if len(rows) != len(selected_ids) or {sid for sid, _ in rows} != set(selected_ids):
            raise ValueError("所选对话与暂存数据库中的索引不匹配。")
        if selected_ws:
            projects = {_workspace_project(path, root) for _, path in rows}
            if not set(selected_ws) <= {project.name for project in projects if project}:
                raise ValueError("无法确认所选工作空间与对话目录对应，已停止。")

    def backup(self, out_path, progress=None, selected_ids=None, selected_ws=None):
        selected_ids = self._selection_names(selected_ids)
        selected_ws = self._selection_names(selected_ws)
        if selected_ids is not None or selected_ws is not None:
            selected_ids, selected_ws = selected_ids or [], selected_ws or []
        items = self.collect_items(progress, selected_ws, selected_ids, out_path)
        if not items and (selected_ids or selected_ws):
            raise ValueError("未找到所选对话或工作空间，未生成备份。")
        if not items:
            return 0, 0, 0
        total = len(items)
        folder = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".wb_backup_", dir=folder) as staging:
            partial = os.path.join(staging, "archive.partial")
            snapshot = os.path.join(staging, "workbuddy.db")
            db = next((src for kind, src, arc in items
                       if kind == 'wb' and arc.casefold() == '.workbuddy/workbuddy.db'), None)
            if db is not None:
                self._snapshot_db(db, snapshot)
            if selected_ids:
                self._check_selected_index(snapshot, selected_ids, selected_ws, self.ws_root)
            with zipfile.ZipFile(partial, 'w', zipfile.ZIP_DEFLATED) as zf:
                manifest = {
                    "version": APP_VERSION,
                    "created_at": datetime.now().isoformat(),
                    "source_user": os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
                    "source_user_id": self._current_user_id(snapshot) if db is not None else "",
                    "source_wb_dir": self.wb_dir,
                    "source_workspaces_root": self.ws_root,
                    "item_count": total,
                    "selection_version": 2,
                    "selected_sessions": selected_ids,
                    "selected_workspaces": selected_ws,
                }
                zf.writestr('backup_manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
                for i, (kind, src, arc) in enumerate(items, 1):
                    # 任何读取失败都不把不完整文件暴露为可恢复的 ZIP。
                    if kind == 'wb' and arc.casefold() == '.workbuddy/workbuddy.db':
                        src = snapshot
                    if not os.path.isfile(src):
                        raise FileNotFoundError(f"备份期间文件消失，未保存不完整备份：{arc}")
                    zf.write(src, arc)
                    if progress and i < total and i % 200 == 0:
                        progress.emit("progress", i, total)
            if selected_ids or selected_ws:
                with zipfile.ZipFile(partial) as archived:
                    self._check_selected_bodies(
                        selected_ids, lambda sid: archived.read(f".workbuddy/sessions/{sid}.json"),
                        "未保存不完整的备份。请检查源文件或取消勾选相关对话。")
                    if not set(selected_ws) <= _archive_projects(archived.namelist()):
                        raise ValueError("所选工作空间没有可备份的项目文件，未保存不完整的备份。")
            with open(partial, 'rb+') as finished:
                os.fsync(finished.fileno())
            os.replace(partial, out_path)
        if progress:
            progress.emit("progress", total, total)
        return total, 0, total

    def restore(self, zip_path, progress=None, selected_ids=None, selected_ws=None, *, full_restore=False):
        current_user = os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"
        temp_dir = tempfile.mkdtemp(prefix="wb_restore_")
        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                available_ws = _archive_projects(zf.namelist())
                zf.extractall(temp_dir)
            manifest_path = os.path.join(temp_dir, 'backup_manifest.json')
            old_user, old_wb, old_ws = current_user, self.wb_dir, ""
            selected_ids = self._selection_names(selected_ids)
            selected_ws = self._selection_names(selected_ws)
            if os.path.exists(manifest_path):
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    manifest = json.load(f)
                if not isinstance(manifest, dict):
                    raise ValueError("备份清单格式无效。")
                old_user = manifest.get("source_user", current_user)
                old_wb = manifest.get("source_wb_dir", self.wb_dir)
                old_ws = manifest.get("source_workspaces_root", "")
                exact = manifest.get("selection_version") == 2
                allowed_ids = manifest.get("selected_sessions")
                allowed_ws = manifest.get("selected_workspaces")
                allowed_ids = self._selection_names(allowed_ids if exact else allowed_ids or None)
                allowed_ws = self._selection_names(allowed_ws if exact else allowed_ws or None)
                if selected_ids is None and selected_ws is None:
                    selected_ids = allowed_ids
                    selected_ws = allowed_ws
                    if selected_ws and (not selected_ids or not old_ws):
                        # 无对话或原始根目录时，不能仅凭清单里的项目名自动恢复文件。
                        selected_ws = []
                elif allowed_ids is not None and not set(selected_ids or []) <= set(allowed_ids):
                    raise ValueError("所选对话超出备份清单范围。")
                if allowed_ws is not None:
                    available_ws.intersection_update(allowed_ws)

            scoped = selected_ids is not None or selected_ws is not None
            if scoped:
                if full_restore:
                    raise ValueError("备份或调用参数限定了恢复范围，不能改为整库恢复。")
                # 某一项明确选中时，省略另一项不能扩大成「全选」。
                selected_ids = selected_ids or []
                selected_ws = selected_ws or []
                if not selected_ids and not selected_ws:
                    raise ValueError("没有选中对话或工作空间，未恢复数据。")
            elif not full_restore:
                raise ValueError("未明确选中恢复范围；请勾选对话或工作空间后重试。")

            if selected_ws and not set(selected_ws) <= available_ws:
                raise ValueError("备份中缺少所选工作空间的项目文件，未恢复任何数据。")
            source_wb = os.path.join(temp_dir, '.workbuddy')
            src_db = os.path.join(source_wb, 'workbuddy.db')
            dst_db = os.path.join(self.wb_dir, 'workbuddy.db')
            src_sessions = Path(source_wb) / 'sessions'
            dst_sessions_dir = Path(self.wb_dir) / 'sessions'
            if selected_ids:
                if not os.path.isfile(src_db):
                    raise ValueError("备份缺少 WorkBuddy 对话索引，未恢复任何数据。")
                self._check_selected_bodies(
                    selected_ids, lambda sid: (src_sessions / f"{sid}.json").read_bytes(),
                    "未恢复任何数据，请检查原备份或取消勾选相关对话。")
                self._check_selected_index(src_db, selected_ids, selected_ws, old_ws)
                if not os.path.isfile(dst_db):
                    raise ValueError("目标尚无 WorkBuddy 数据库。请先启动并登录同一账号，完全关闭 WorkBuddy 后再恢复所选对话。")

            if not scoped:
                if os.path.exists(dst_db):
                    raise ValueError("整库恢复只支持目标没有 WorkBuddy 数据库的情况；已有数据库时请使用所选对话恢复。")
                if not os.path.isfile(src_db):
                    raise ValueError("备份缺少 WorkBuddy 数据库，未执行整库恢复。")

            # 仅修改暂存的备份副本，从不重写目标设备已有的数据。
            self._fix_paths(source_wb, self.ws_root, old_user, current_user, old_wb, old_ws, progress)
            copy_ids = []
            if selected_ids:
                if os.path.lexists(dst_sessions_dir) and self._is_link(dst_sessions_dir):
                    raise ValueError("目标对话目录是链接；为避免写入其他位置，未恢复数据。")
                for sid in selected_ids:
                    source = src_sessions / f"{sid}.json"
                    target = dst_sessions_dir / f"{sid}.json"
                    if not os.path.lexists(target):
                        copy_ids.append(sid)
                    elif (self._is_link(target) or not target.is_file()
                          or not filecmp.cmp(source, target, shallow=False)):
                        raise ValueError("所选对话与本机已有同 ID 正文冲突，未覆盖任何文件。")

            rollback = None
            if selected_ids:
                if progress:
                    progress.emit("log", "按所选对话合并索引；不会写入自动化、设置或空间登记。")
                rollback = self._merge_selected_sessions_db(src_db, dst_db, selected_ids, progress)
            elif not scoped:
                with closing(self._open_readonly(src_db)) as conn:
                    if len(self._account_ids(conn)) > 1:
                        raise ValueError("备份包含多个账号，无法安全整库恢复。")
                if dst_sessions_dir.exists() and any(dst_sessions_dir.iterdir()):
                    raise ValueError("目标已有对话正文；为避免覆盖，请改用空目标或按所选对话恢复。")
                if (Path(temp_dir, "workspaces").exists() and Path(self.ws_root).exists()
                        and any(Path(self.ws_root).iterdir())):
                    raise ValueError("目标已有工作空间，未执行整库恢复。")
                os.makedirs(self.wb_dir, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".wb_restore_db_", dir=self.wb_dir) as stage:
                    fresh = os.path.join(stage, "restored.db")
                    self._snapshot_db(src_db, fresh)
                    self._publish_new_file(fresh, dst_db)

            try:
                # 2) 复制选中对话正文
                if copy_ids:
                    if progress:
                        progress.emit("log", f"正在恢复 {len(copy_ids)} 个对话内容...")
                    dst_sessions_dir.mkdir(parents=True, exist_ok=True)
                    for sid in copy_ids:
                        self._copy_file(src_sessions / f"{sid}.json", dst_sessions_dir / f"{sid}.json",
                                        allow_replace=False)
                elif not scoped and src_sessions.is_dir():
                    if progress:
                        progress.emit("log", "正在恢复全部对话内容...")
                    self._copytree_merge(src_sessions, dst_sessions_dir)

                # 3) 恢复选中项目空间
                src_ws = os.path.join(temp_dir, 'workspaces')
                if os.path.isdir(src_ws):
                    names = selected_ws if selected_ws is not None else [
                        d for d in os.listdir(src_ws) if os.path.isdir(os.path.join(src_ws, d))
                    ]
                    if progress:
                        progress.emit("log", f"正在恢复 {len(names)} 个项目空间...")
                    for name in names:
                        source = os.path.join(src_ws, name)
                        if os.path.isdir(source):
                            self._copytree_merge(source, os.path.join(self.ws_root, name))
            except OSError as error:
                # 文件写入与 SQLite 事务无法原子提交。保留回滚快照并报告
                # 部分完成；不得让用户误以为对话与项目均已恢复。
                detail = f"恢复文件中断：{error}。部分数据可能已写入，请保留原 ZIP。"
                if rollback:
                    detail += f" 恢复前数据库快照：{rollback}"
                raise RuntimeError(detail) from error

            if progress:
                progress.emit("log", "恢复完成，请重新启动 WorkBuddy 并登录同一账号。")
            return True
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @staticmethod
    def _selection_names(values):
        if values is None:
            return None
        if not isinstance(values, (list, tuple, set)):
            raise ValueError("备份中的选择记录格式错误。")
        names = [str(value) for value in values]
        if any(not value or value.rstrip(" .") != value or value in {".", ".."} or
               any(ord(char) < 32 or char in '/:*?"<>|' or char == chr(92) for char in value) for value in names):
            raise ValueError("备份中的对话或工作空间名称无效。")
        return list(dict.fromkeys(names))

    @staticmethod
    def _quote_identifier(value):
        return '"' + value.replace('"', '""') + '"'

    @staticmethod
    def _selected_sessions_table(conn, selected_ids):
        if selected_ids is not None:
            conn.execute("CREATE TEMP TABLE wb_selected_sessions (id TEXT PRIMARY KEY)")
            conn.executemany("INSERT INTO wb_selected_sessions VALUES (?)", ((sid,) for sid in selected_ids))

    def _merge_selected_sessions_db(self, src_db, dst_db, selected_ids, progress=None):
        """仅导入所选对话的索引；相同记录不改，不同则整次停止。"""
        quote = self._quote_identifier
        with closing(sqlite3.connect(dst_db, timeout=3)) as conn, conn:
            conn.execute("ATTACH DATABASE ? AS src", (src_db,))
            conn.execute("BEGIN IMMEDIATE")
            self._selected_sessions_table(conn, selected_ids)
            src_cols = [row[1] for row in conn.execute("PRAGMA src.table_info(sessions)")]
            dst_cols = {row[1] for row in conn.execute("PRAGMA main.table_info(sessions)")}
            cols = [col for col in src_cols if col in dst_cols]
            if "id" not in cols or ("user_id" in src_cols) != ("user_id" in dst_cols):
                raise sqlite3.DatabaseError("源或目标数据库的对话索引格式不兼容。")
            owners = self._account_ids(conn)
            source_owners = self._account_ids(conn, "src", selection=True)
            if len(owners) > 1:
                raise ValueError("目标数据库存在多个账号，无法确认恢复账号；未写入数据。")
            if len(source_owners) > 1:
                raise ValueError("所选对话属于多个账号，无法恢复；未写入数据。")
            if owners and (source_owners != owners or conn.execute(
                "SELECT 1 FROM src.sessions WHERE CAST(id AS TEXT) IN (SELECT id FROM wb_selected_sessions) "
                "AND (user_id IS NULL OR CAST(user_id AS TEXT) = '') LIMIT 1"
            ).fetchone()):
                raise ValueError("无法确认备份与目标使用同一账号；本工具不会转移对话归属。")
            installed = conn.execute(
                "SELECT COUNT(DISTINCT CAST(id AS TEXT)) FROM src.sessions "
                "WHERE CAST(id AS TEXT) IN (SELECT id FROM wb_selected_sessions)").fetchone()[0]
            if installed != len(selected_ids):
                raise ValueError("所选对话在备份索引中缺失；未写入数据。")
            relation = "CAST(local.id AS TEXT) = CAST(archived.id AS TEXT)"
            differences = " OR ".join(f"local.{quote(col)} IS NOT archived.{quote(col)}" for col in cols)
            conflict = conn.execute(
                "SELECT 1 FROM src.sessions AS archived JOIN main.sessions AS local ON " + relation +
                " WHERE CAST(archived.id AS TEXT) IN (SELECT id FROM wb_selected_sessions) "
                f"AND ({differences}) LIMIT 1").fetchone()
            if conflict:
                raise ValueError("所选对话与本机已有同 ID 数据库记录冲突，未覆盖原记录。")
            missing_where = (
                "WHERE CAST(archived.id AS TEXT) IN (SELECT id FROM wb_selected_sessions) "
                "AND NOT EXISTS (SELECT 1 FROM main.sessions AS local WHERE " + relation + ")")
            if not conn.execute(
                    "SELECT 1 FROM src.sessions AS archived " + missing_where + " LIMIT 1").fetchone():
                return None
            if conn.execute("SELECT 1 FROM main.sqlite_master WHERE type='trigger' "
                            "AND lower(tbl_name)='sessions' LIMIT 1").fetchone():
                raise ValueError("目标会话表存在未验证的自动操作；为避免改动其他数据，未执行恢复。")
            bak = f"{dst_db}.bak.{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
            with tempfile.TemporaryDirectory(prefix=".wb_restore_db_", dir=os.path.dirname(dst_db)) as stage:
                rollback = os.path.join(stage, "previous.db")
                self._snapshot_db(dst_db, rollback)
                os.replace(rollback, bak)
            if progress:
                progress.emit("log", f"已备份当前数据表 -> {os.path.basename(bak)}")
            columns = ", ".join(quote(col) for col in cols)
            cur = conn.execute(f"INSERT INTO main.sessions ({columns}) SELECT {columns} "
                               "FROM src.sessions AS archived " + missing_where)
            if progress:
                progress.emit("log", f"合并所选对话索引：{cur.rowcount} 行")
        return bak

    @staticmethod
    def _publish_new_file(src, dst):
        """将同卷暂存文件发布到新路径；目标已出现或不支持硬链接时不覆盖。"""
        try:
            os.link(src, dst)
        except FileExistsError as error:
            raise FileExistsError("恢复期间出现新的同名目标文件，未覆盖原文件。") from error
        except OSError as error:
            raise OSError("目标卷无法原子写入新文件且保留同名文件；未尝试覆盖。") from error

    @classmethod
    def _copy_file(cls, src, dst, *, allow_replace=True):
        with tempfile.TemporaryDirectory(prefix=".wb_restore_file_", dir=os.path.dirname(dst)) as stage:
            temporary = os.path.join(stage, "restored")
            shutil.copy2(src, temporary)
            if allow_replace:
                os.replace(temporary, dst)
            else:
                cls._publish_new_file(temporary, dst)

    def _copytree_merge(self, src, dst):
        for root, dirs, files in os.walk(src, onerror=self._walk_error):
            rel = os.path.relpath(root, src)
            target_dir = os.path.join(dst, rel) if rel != '.' else dst
            if os.path.exists(target_dir) and self._is_link(target_dir):
                raise OSError(f"目标目录是链接，已停止：{target_dir}")
            os.makedirs(target_dir, exist_ok=True)
            for f in files:
                self._copy_file(os.path.join(root, f), os.path.join(target_dir, f))

    def _fix_paths(self, wb_dir, ws_root, old_user, new_user, old_wb, old_ws, progress):
        slash = chr(92)
        pairs = [(old_ws, ws_root), (old_wb, self.wb_dir)]
        if isinstance(old_user, str) and old_user and isinstance(new_user, str) and new_user:
            pairs.append((f"C:{slash}Users{slash}{old_user}", f"C:{slash}Users{slash}{new_user}"))

        def map_path(value):
            if not isinstance(value, str):
                return value
            for old, new in pairs:
                if not isinstance(old, str) or not old:
                    continue
                old = old.rstrip("/" + slash)
                if not old:
                    continue
                lead = value[:len(old)]
                if lead.casefold() == old.casefold() and (
                        len(value) == len(old) or value[len(old)] in ("/", slash)):
                    return new.rstrip("/" + slash) + value[len(old):]
            return value

        db_path = os.path.join(wb_dir, 'workbuddy.db')
        if os.path.exists(db_path):
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.create_function("wb_restore_path", 1, map_path, deterministic=True)
                for table, column in (("sessions", "cwd"), ("workspaces", "path")):
                    present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    if column not in present:
                        continue
                    conn.execute(f"UPDATE {table} SET {column} = wb_restore_path({column}) "
                                 f"WHERE {column} != wb_restore_path({column})")

        # 只改已知路径字段；聊天消息或命令正文不得因包含旧路径而被替换。
        path_fields = {"workDir", "cwd", "path", "filePath", "workspacePath"}

        def update_fields(obj):
            if isinstance(obj, dict):
                for key, value in obj.items():
                    obj[key] = map_path(value) if key in path_fields and isinstance(value, str) else update_fields(value)
            elif isinstance(obj, list):
                for idx, value in enumerate(obj):
                    obj[idx] = update_fields(value)
            return obj

        sessions_dir = Path(wb_dir) / 'sessions'
        if sessions_dir.is_dir():
            for file in sessions_dir.glob('*.json'):
                try:
                    text = file.read_text(encoding='utf-8-sig')
                    original = json.dumps(json.loads(text), ensure_ascii=False)
                    updated = json.dumps(update_fields(json.loads(text)), ensure_ascii=False)
                    if updated != original:
                        file.write_text(updated, encoding='utf-8')
                except (ValueError, OSError) as e:
                    LOG.warning(f"修复 sessions/{file.name} 路径失败: {e}")

    def get_default_backup_folder(self):
        return os.path.join(self.save_root, "WorkBuddy备份")

    def get_next_backup_path(self):
        folder = self.get_default_backup_folder()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        return os.path.join(folder, f"WorkBuddy备份_{ts}.zip")


def is_workbuddy_running():
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorkBuddy.exe", "/NH"],
            capture_output=True, text=True, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW  # 不弹黑色控制台窗口
        )
        return "WorkBuddy.exe" in result.stdout
    except Exception:
        return False


def scan_local_sessions(wb_dir):
    """扫描本机 WorkBuddy 对话列表，返回 [{'id','title','cwd','updated_at'}]"""
    rows = []
    db_path = os.path.join(wb_dir, 'workbuddy.db')
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id, title, custom_title, cwd, updated_at, created_at "
                    "FROM sessions WHERE deleted_at IS NULL "
                    "ORDER BY COALESCE(updated_at, created_at) DESC"
                )
            except sqlite3.Error:
                cur.execute(
                    "SELECT id, title, custom_title, cwd, updated_at, created_at FROM sessions"
                )
            for r in cur.fetchall():
                title = (r['custom_title'] or r['title'] or '').strip() or '(无标题对话)'
                rows.append({
                    'id': str(r['id']),
                    'title': title,
                    'cwd': r['cwd'] or '',
                    'updated_at': r['updated_at'] or r['created_at'] or '',
                })
            conn.close()
            if rows:
                return rows
        except Exception as e:
            LOG.warning(f"读取本机会话(db)失败: {e}")
    sj = os.path.join(wb_dir, 'app', 'sessions.json')
    if os.path.exists(sj):
        try:
            with open(sj, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for s in data.get('sessions', []):
                cid = s.get('conversationId')
                if not cid:
                    continue
                rows.append({
                    'id': str(cid),
                    'title': s.get('title') or f"对话 {cid}",
                    'cwd': s.get('workDir', ''),
                    'updated_at': s.get('resumedAt') or s.get('startedAt') or '',
                })
        except Exception as e:
            LOG.warning(f"读取 app/sessions.json 失败: {e}")
    return rows


def scan_local_workspaces(ws_root):
    """扫描本机项目空间列表，返回 [{'name','path'}]"""
    items = []
    if os.path.isdir(ws_root):
        try:
            for name in sorted(os.listdir(ws_root)):
                p = os.path.join(ws_root, name)
                if os.path.isdir(p):
                    items.append({'name': name, 'path': p})
        except Exception as e:
            LOG.warning(f"扫描项目空间失败: {e}")
    return items


def scan_backup_catalog(zip_path):
    """只读取备份的主索引，不把工作空间中同名数据库误认成会话库。"""
    with tempfile.TemporaryDirectory(prefix="wb_scan_") as tmp, zipfile.ZipFile(zip_path, 'r') as zf:
        members = set(zf.namelist())
        data = {}
        if 'backup_manifest.json' in members:
            data = json.loads(zf.read('backup_manifest.json').decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError("无法读取备份清单。")
        root = Path(tmp)
        db = root / 'workbuddy.db'
        for candidate in ('.workbuddy/workbuddy.db', 'workbuddy.db'):
            if candidate in members:
                with zf.open(candidate) as source, db.open('wb') as target:
                    shutil.copyfileobj(source, target)
                break
        legacy = '.workbuddy/app/sessions.json'
        if legacy in members:
            path = root / 'app' / 'sessions.json'
            path.parent.mkdir()
            with zf.open(legacy) as source, path.open('wb') as target:
                shutil.copyfileobj(source, target)
        rows = scan_local_sessions(tmp)
        chosen = data.get("selected_sessions")
        if chosen is not None and (data.get("selection_version") == 2 or chosen):
            chosen_set = set(BackupEngine._selection_names(chosen))
            rows = [row for row in rows if row['id'] in chosen_set]
        projects = _archive_projects(members)
        allowed = data.get("selected_workspaces")
        if allowed is not None and (data.get("selection_version") == 2 or allowed):
            projects.intersection_update(BackupEngine._selection_names(allowed))
        for row in rows:
            project = _workspace_project(row.get("cwd"), data.get("source_workspaces_root"))
            row["_archive_project"] = project if project and project.name in projects else None
        return rows, scan_workspace_map(db)


def scan_backup_sessions(zip_path):
    """兼容调用；备份页可一次读取对话和空间索引。"""
    rows, _ = scan_backup_catalog(zip_path)
    for row in rows:
        row.pop("_archive_project", None)
    return rows


def scan_backup_workspaces(zip_path):
    """从备份 zip 读取项目空间列表"""
    names = set()
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            for n in zf.namelist():
                if n.startswith('workspaces/'):
                    parts = n.split('/')
                    if len(parts) >= 2 and parts[1]:
                        names.add(parts[1])
    except Exception as e:
        LOG.warning(f"读取备份包项目空间失败: {e}")
    return [{'name': x, 'path': x} for x in sorted(names)]


def scan_workspace_map(db_path):
    """读取 workspaces 表登记的空间路径，返回小写规范化路径集合。
    官方侧边栏的「空间」只认这里登记过的目录；未登记目录下的对话归「任务」。"""
    paths = set()
    if not os.path.exists(db_path):
        return paths
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        try:
            cur.execute("SELECT path FROM workspaces")
            for (p,) in cur.fetchall():
                if p:
                    paths.add(os.path.normpath(str(p)).lower())
        except sqlite3.Error:
            pass
        conn.close()
    except Exception as e:
        LOG.warning(f"读取 workspaces 表失败: {e}")
    return paths


def strip_focus_rect(widget):
    """去掉所有按钮/复选框/下拉框的键盘焦点虚线框（Qt 焦点指示器）。"""
    for w in widget.findChildren(QPushButton):
        w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    for w in widget.findChildren(QCheckBox):
        w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    for w in widget.findChildren(QComboBox):
        w.setFocusPolicy(Qt.FocusPolicy.NoFocus)


class SessionTree(QTreeWidget):
    """对话树交互（不猜测坐标，全部基于 Qt 真实事件结果）：
    - 复选框（对话 / 空间组）：由 Qt 原生切换，itemChanged 信号统一联动
      （组 → 全部子项；子项 → 父节点三态）
    - 组名（任务 / 空间 / 各空间名）：点击收起 / 展开
    - 对话行文字：点击切换勾选
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._updating = False   # 批量/程序化设置勾选时抑制联动
        self.itemChanged.connect(self._on_item_changed)
        self._press_item = None
        self._press_state = None
        self._press_expanded = None
        self._press_modifiers = None

    # ── 勾选联动中枢：无论 Qt 在 press 还是 release 切换复选框都能联动 ──
    def _on_item_changed(self, item, column):
        if self._updating or column != 0:
            return
        # 顶层组（任务/空间）无复选框，其状态值无意义（改名等也会触发本信号），忽略
        if not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        self._updating = True
        try:
            if item.childCount() > 0:
                state = item.checkState(0)

                def walk(node):
                    for i in range(node.childCount()):
                        c = node.child(i)
                        if c.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                            c.setCheckState(0, state)
                        walk(c)

                walk(item)
            parent = item.parent()
            if parent is not None and (parent.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                self.sync_parent_state(parent)
        finally:
            self._updating = False

    # ── 鼠标：识别「点击文字」并做出折叠 / 切换动作 ──
    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        if item is None or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            self._press_item = None
            return
        self._press_item = item
        self._press_state = item.checkState(0)
        self._press_expanded = item.isExpanded()
        self._press_modifiers = event.modifiers()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        super().mouseReleaseEvent(event)
        if item is None or event.button() != Qt.MouseButton.LeftButton:
            return
        if self._press_item is not item:
            return
        press_state = self._press_state
        press_expanded = self._press_expanded
        modifiers = getattr(self, '_press_modifiers', Qt.KeyboardModifier.NoModifier)
        self._press_item = None
        # Qt 已处理（复选框切换 / 展开箭头）→ itemChanged 已联动，不再干预
        if item.checkState(0) != press_state:
            return
        if item.isExpanded() != press_expanded:
            return
        # 点击的是文字：
        if item.childCount() > 0:
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                # Ctrl + 点项目名：整组勾选 / 取消（项目行与官方一致，不带复选框）
                self.toggle_group_check(item)
            else:
                item.setExpanded(not item.isExpanded())   # 收起 / 展开
        else:
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                new_state = (Qt.CheckState.Unchecked
                             if item.checkState(0) == Qt.CheckState.Checked
                             else Qt.CheckState.Checked)
                item.setCheckState(0, new_state)   # 触发 itemChanged 自动联动父节点

    def toggle_group_check(self, group_item):
        """整组勾选 / 取消（Ctrl+点项目名），递归应用到所有后代。"""
        all_checked = all(
            group_item.child(i).checkState(0) == Qt.CheckState.Checked
            for i in range(group_item.childCount()))
        target = (Qt.CheckState.Unchecked if all_checked
                  else Qt.CheckState.Checked)
        self._updating = True
        try:
            def walk(node):
                for i in range(node.childCount()):
                    c = node.child(i)
                    if c.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                        c.setCheckState(0, target)
                    walk(c)
            walk(group_item)
        finally:
            self._updating = False

    def sync_parent_state(self, parent):
        total = parent.childCount()
        if total == 0:
            return
        checked = sum(1 for i in range(total)
                      if parent.child(i).checkState(0) == Qt.CheckState.Checked)
        if checked == 0:
            parent.setCheckState(0, Qt.CheckState.Unchecked)
        elif checked == total:
            parent.setCheckState(0, Qt.CheckState.Checked)
        else:
            parent.setCheckState(0, Qt.CheckState.PartiallyChecked)

    def apply_group_check(self, item):
        """把组节点当前勾选状态应用到其所有后代。"""
        state = item.checkState(0)

        def walk(node):
            for i in range(node.childCount()):
                c = node.child(i)
                if c.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    c.setCheckState(0, state)
                walk(c)

        walk(item)

    def toggle_item(self, item):
        """叶子对话：切换勾选"""
        if item.childCount() == 0 and (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            new_state = (Qt.CheckState.Unchecked
                         if item.checkState(0) == Qt.CheckState.Checked
                         else Qt.CheckState.Checked)
            item.setCheckState(0, new_state)
        self._sync_up(item)

    def _sync_up(self, item):
        parent = item.parent()
        if parent is not None and (parent.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            self.sync_parent_state(parent)

    def sync_parent_state(self, parent):
        total = parent.childCount()
        if total == 0:
            return
        checked = sum(1 for i in range(total)
                      if parent.child(i).checkState(0) == Qt.CheckState.Checked)
        if checked == 0:
            parent.setCheckState(0, Qt.CheckState.Unchecked)
        elif checked == total:
            parent.setCheckState(0, Qt.CheckState.Checked)
        else:
            parent.setCheckState(0, Qt.CheckState.PartiallyChecked)


# ══════════════════════════════════════════════════════
#  工作线程
# ══════════════════════════════════════════════════════
class BackupWorker(QThread):
    log_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int, int)
    done_signal = pyqtSignal(bool, str)

    def __init__(self, mode, engine, path=None, selected_ids=None, selected_ws=None):
        super().__init__()
        self.mode = mode
        self.engine = engine
        self.path = path
        self.selected_ids = selected_ids
        self.selected_ws = selected_ws

    def emit_log(self, msg):
        self.log_signal.emit(msg)

    def emit_progress(self, current, total):
        self.progress_signal.emit(current, total)

    def emit(self, kind, *args):
        if kind == "log":
            self.log_signal.emit(str(args[0]) if args else "")
            return
        cur = int(args[0]) if len(args) > 0 else 0
        tot = int(args[1]) if len(args) > 1 else 0
        self.progress_signal.emit(cur, tot)

    def run(self):
        try:
            if self.mode == "backup":
                if is_workbuddy_running():
                    self.emit_log("[警告] 检测到 WorkBuddy 正在运行，请先关闭 WorkBuddy 再备份，否则部分文件会被跳过。")
                out_path = self.path or self.engine.get_next_backup_path()
                self.emit_log(f"开始备份到: {out_path}")
                self.emit_log(f"WorkBuddy 数据目录: {self.engine.wb_dir}")
                self.emit_log(f"项目工作空间目录: {self.engine.ws_root}")
                written, skipped, total = self.engine.backup(out_path, self, self.selected_ids, self.selected_ws)
                self.emit_log(f"备份完成。成功 {written} 个文件，跳过 {skipped} 个，总计 {total} 个。")
                self.emit_log(f"输出文件: {out_path}")
                if total == 0:
                    self.done_signal.emit(False, "未发现任何可备份文件，请检查设置中的数据目录是否正确")
                    return
                if written == 0:
                    self.done_signal.emit(False, "未写入任何文件，可能被第三方软件占用或路径无权限")
                    return
                self.done_signal.emit(True, out_path)
            elif self.mode == "restore":
                if is_workbuddy_running():
                    self.emit_log("[错误] 检测到 WorkBuddy 正在运行，请先完全关闭 WorkBuddy 再进行恢复。")
                    self.done_signal.emit(False, "WorkBuddy 未关闭")
                    return
                self.emit_log(f"开始恢复备份: {self.path}")
                self.engine.restore(self.path, self, self.selected_ids, self.selected_ws)
                self.emit_log("恢复完成。请重新启动 WorkBuddy 并登录同一账号。")
                self.done_signal.emit(True, "恢复完成")
        except Exception as e:
            LOG.error(f"工作线程异常: {e}", exc_info=True)
            self.emit_log(f"[错误] {e}")
            self.done_signal.emit(False, str(e))


# ══════════════════════════════════════════════════════
#  UI 组件
# ══════════════════════════════════════════════════════
# 说明：原 CustomToolTip（自绘半透明气泡）在部分环境会让进程直接崩溃，
# 已废弃，改为使用 Qt 原生 tooltip（全局 QSS 已设为白底黑字，不会出现黑色提示框）。


class GradientFrame(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent; border: none;")
        self.setMouseTracking(True)
        self._resize_active = False
        self._dragging = False
        self._drag_start = QPoint()
        self._last_cursor_edge = None

    def _get_main_window(self):
        w = self.window()
        if isinstance(w, TransparentMacWindow):
            return w
        return None

    def mousePressEvent(self, event):
        main = self._get_main_window()
        if main and event.button() == Qt.MouseButton.LeftButton:
            pos = self.mapTo(main, event.position().toPoint())
            edge = main._detect_edge(pos)
            if edge:
                self._resize_active = True
                main._resizing = True
                main._resize_edge = edge
                main._resize_start_pos = event.globalPosition().toPoint()
                main._resize_start_geom = main.geometry()
            else:
                self._dragging = True
                self._drag_start = event.position().toPoint()

    def mouseMoveEvent(self, event):
        main = self._get_main_window()
        if not main:
            return
        if self._resize_active and main._resizing:
            main._do_resize(event.globalPosition().toPoint())
        elif self._dragging:
            movement = event.position().toPoint() - self._drag_start
            main.move(main.pos() + movement)
        else:
            pos = self.mapTo(main, event.position().toPoint())
            m = main.RESIZE_MARGIN
            near_edge = (pos.x() < m or pos.x() > main.width() - m or
                         pos.y() < m or pos.y() > main.height() - m)
            if near_edge:
                edge = main._detect_edge(pos)
                if edge != self._last_cursor_edge:
                    self._last_cursor_edge = edge
                    main._apply_edge_cursor(edge)
            elif self._last_cursor_edge is not None:
                self._last_cursor_edge = None
                main.unsetCursor()

    def mouseReleaseEvent(self, event):
        main = self._get_main_window()
        if main and event.button() == Qt.MouseButton.LeftButton:
            if self._resize_active:
                self._resize_active = False
                main._resizing = False
                main._resize_edge = None
                save_window_size(main.width(), main.height())
            self._dragging = False

    def leaveEvent(self, event):
        main = self._get_main_window()
        if main:
            if not self._resize_active and not self._dragging:
                main.unsetCursor()
                self._last_cursor_edge = None

    def paintEvent(self, event):
        try:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.eraseRect(self.rect())
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            path = QPainterPath()
            rect = self.rect()
            path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), 30, 30)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setClipPath(path)
            paint_background(painter, rect.x(), rect.y(), rect.width(), rect.height(),
                             BG_MODE, BG_COLORS, BG_EFFECTIVE_DIR, BG_RANDOM_PARAMS)
            painter.setClipping(False)
            super().paintEvent(event)
        except Exception as e:
            LOG.error(f"GradientFrame paintEvent error: {str(e)}")


class ControlButton(QPushButton):
    """标题栏圆形控制按钮（设置 / 最小化 / 关闭）。"""

    def __init__(self, icon, tooltip_text, parent=None, danger=False):
        super().__init__(icon, parent)
        self.tooltip_text = tooltip_text
        self._danger = danger
        self.setToolTip(tooltip_text)   # 原生 tooltip（全局样式为白底，安全且不崩溃）
        self.setFixedSize(34, 34)
        if danger:
            hover_bg = "background-color: #ff5f56; color: white;"
        else:
            hover_bg = "background-color: rgba(255,255,255,215); color: #1f2937;"
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 70);
                color: rgba(31, 41, 55, 200);
                border-radius: 17px;
                border: 1px solid rgba(255, 255, 255, 110);
                font-size: 15px;
                font-weight: bold;
            }}
            QPushButton:hover {{ {hover_bg} }}
            QPushButton:pressed {{ background-color: rgba(0,0,0,45); color: white; }}
        """)
        self.setMouseTracking(True)

    # 不再自绘 tooltip：Qt 原生 tooltip + 全局白色样式即可，
    # 自绘半透明气泡窗口会导致进程崩溃，这里彻底不再使用。


class GradientDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._dragging = False
        self._drag_start = QPoint()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging:
            movement = event.position().toPoint() - self._drag_start
            self.move(self.pos() + movement)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        try:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            rect = self.rect()
            path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), 15, 15)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setClipPath(path)
            paint_background(painter, rect.x(), rect.y(), rect.width(), rect.height(),
                             BG_MODE, BG_COLORS, BG_EFFECTIVE_DIR, BG_RANDOM_PARAMS)
            painter.setClipping(False)
            super().paintEvent(event)
        except Exception as e:
            LOG.error(f"GradientDialog paintEvent error: {str(e)}")


class ConfirmDialog(GradientDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(500, 250)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 25, 25, 25)
        layout.setSpacing(20)
        title = QLabel("请选择以下功能")
        title.setStyleSheet("QLabel { font-size: 22px; color: #333; text-align: center; font-weight: bold; }")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        info_layout = QVBoxLayout()
        info_layout.setSpacing(8)
        for text in ["是（退出程序）", "否（最小化到托盘）", "取消（取消操作）"]:
            lbl = QLabel(text)
            lbl.setStyleSheet("QLabel { font-size: 16px; color: #555; text-align: center; }")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            info_layout.addWidget(lbl)
        layout.addLayout(info_layout)
        buttons_layout = QHBoxLayout()
        buttons_layout.setSpacing(10)
        exit_btn = QPushButton("是")
        exit_btn.setFixedSize(60, 30)
        exit_btn.setStyleSheet("""
            QPushButton { background-color: #ff5f56; color: white; border-radius: 6px;
                          padding: 2px 8px; font-weight: 600; border: none; font-size: 11px; }
            QPushButton:hover { background-color: #ff3b30; }
        """)
        exit_btn.clicked.connect(self.on_exit)
        minimize_btn = QPushButton("否")
        minimize_btn.setFixedSize(60, 30)
        minimize_btn.setStyleSheet("""
            QPushButton { background-color: #ffbd2e; color: white; border-radius: 6px;
                          padding: 2px 8px; font-weight: 600; border: none; font-size: 11px; }
            QPushButton:hover { background-color: #ffa500; }
        """)
        minimize_btn.clicked.connect(self.on_minimize)
        cancel_btn = QPushButton("取消")
        cancel_btn.setFixedSize(60, 30)
        cancel_btn.setStyleSheet("""
            QPushButton { background-color: #e5e5e5; color: #333; border-radius: 6px;
                          padding: 2px 8px; font-weight: 600; border: none; font-size: 11px; }
            QPushButton:hover { background-color: #d4d4d4; }
        """)
        cancel_btn.clicked.connect(self.reject)
        buttons_layout.addWidget(exit_btn)
        buttons_layout.addWidget(minimize_btn)
        buttons_layout.addWidget(cancel_btn)
        layout.addLayout(buttons_layout)
        strip_focus_rect(self)

    def paintEvent(self, event):
        try:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            rect = self.rect()
            path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), 15, 15)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(255, 255, 255, 230)))
            painter.drawPath(path)
            super().paintEvent(event)
        except Exception as e:
            LOG.error(f"ConfirmDialog paintEvent error: {str(e)}")

    def on_exit(self):
        parent = self.parent()
        if parent and hasattr(parent, 'exit_application'):
            if parent.exit_application():
                self.accept()
            return
        self.accept()
        QApplication.quit()

    def on_minimize(self):
        self.accept()
        if self.parent() and hasattr(self.parent(), 'hide_to_tray'):
            self.parent().hide_to_tray()


class AppDialog(GradientDialog):
    """与界面统一的自绘消息弹窗，支持 info / warning / error / question / success 五种类型。"""
    _HOVER = {
        "info": "#2563eb", "warning": "#d97706", "error": "#dc2626",
        "question": "#7c3aed", "success": "#16a34a",
    }
    _ICON_COLOR = {
        "info": "#3b82f6", "warning": "#f59e0b", "error": "#ef4444",
        "question": "#8b5cf6", "success": "#22c55e",
    }
    _ICON_TEXT = {
        "info": "ℹ", "warning": "⚠", "error": "✕",
        "question": "?", "success": "✓",
    }

    def __init__(self, parent=None, title="提示", message="", dlg_type="info",
                 ok_text="确定", cancel_text="取消"):
        super().__init__(parent)
        self._dlg_type = dlg_type
        self._result = False
        self._title = title
        self._message = message
        self._ok_text = ok_text
        self._cancel_text = cancel_text
        self.setFixedWidth(520)          # 宽度固定，避免长文本把弹窗撑得极宽
        self.init_ui()
        self.adjustSize()                # 高度按内容自适应，长路径不再被截断
        scr = QApplication.primaryScreen().availableGeometry()
        if self.height() > int(scr.height() * 0.86):
            self.setFixedHeight(int(scr.height() * 0.86))

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 26, 32, 22)
        layout.setSpacing(16)

        top = QHBoxLayout()
        top.setSpacing(14)
        icon = QLabel(self._ICON_TEXT.get(self._dlg_type, "ℹ"))
        icon.setStyleSheet(
            f"QLabel {{ font-size: 26px; color: {self._ICON_COLOR.get(self._dlg_type, '#3b82f6')}; }}"
        )
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setFixedSize(46, 46)
        title_lbl = QLabel(self._title)
        title_lbl.setStyleSheet("QLabel { font-size: 19px; font-weight: bold; color: #333; }")
        top.addWidget(icon)
        top.addWidget(title_lbl, 1)
        layout.addLayout(top)

        msg = QLabel(self._message)
        msg.setWordWrap(True)
        msg.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        msg.setStyleSheet("QLabel { font-size: 14px; color: #555; line-height: 1.6; }")
        layout.addWidget(msg, 1)

        btns = QHBoxLayout()
        btns.setSpacing(12)
        btns.addStretch(1)
        if self._dlg_type == "question":
            cancel_btn = QPushButton(self._cancel_text)
            cancel_btn.setFixedSize(96, 36)
            cancel_btn.setStyleSheet(
                "QPushButton { background-color: rgba(255,255,255,200); color: #333; "
                "border: none; outline: none; border-radius: 9px; font-weight: 600; "
                "font-size: 13px; }"
                "QPushButton:hover { background-color: rgba(255,255,255,255); }"
                "QPushButton:focus { outline: none; border: none; }"
            )
            cancel_btn.clicked.connect(self.on_cancel)
            btns.addWidget(cancel_btn)
        ok_btn = QPushButton(self._ok_text)
        ok_btn.setFixedSize(96, 36)
        color = self._ICON_COLOR.get(self._dlg_type, "#3b82f6")
        hover = self._HOVER.get(self._dlg_type, color)
        ok_btn.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; border: none; "
            f"outline: none; border-radius: 9px; font-weight: 600; font-size: 13px; padding: 4px 12px; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
            f"QPushButton:focus {{ outline: none; border: none; background-color: {hover}; }}"
        )
        ok_btn.clicked.connect(self.on_ok)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)
        strip_focus_rect(self)

    def on_ok(self):
        self._result = True
        self.accept()

    def on_cancel(self):
        self._result = False
        self.reject()

    def result_ok(self):
        return self._result

    @staticmethod
    def show_info(parent, title, message):
        AppDialog(parent, title, message, "info").exec()
        return True

    @staticmethod
    def show_warning(parent, title, message):
        AppDialog(parent, title, message, "warning").exec()
        return True

    @staticmethod
    def show_error(parent, title, message):
        AppDialog(parent, title, message, "error").exec()
        return True

    @staticmethod
    def show_success(parent, title, message):
        AppDialog(parent, title, message, "success").exec()
        return True

    @staticmethod
    def ask_question(parent, title, message, ok_text="确定", cancel_text="取消"):
        d = AppDialog(parent, title, message, "question", ok_text, cancel_text)
        d.exec()
        return d.result_ok()


class ColorSwatch(QPushButton):
    colorChanged = pyqtSignal(int, QColor)
    def __init__(self, index: int, color: QColor, parent=None):
        super().__init__(parent)
        self.index = index
        self._color = color
        self.setFixedSize(44, 44)
        self._apply_style()

    def _apply_style(self):
        r, g, b = self._color.red(), self._color.green(), self._color.blue()
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: rgb({r},{g},{b});
                border-radius: 8px;
                border: 2px solid rgba(0,0,0,30);
            }}
            QPushButton:hover {{
                border: 2.5px solid rgba(0,0,0,100);
            }}
        """)

    def set_color(self, color: QColor):
        self._color = color
        self._apply_style()

    def get_color(self) -> QColor:
        return self._color

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            dlg = QColorDialog(self._color, self)
            dlg.setWindowTitle("选择颜色")
            dlg.setOption(QColorDialog.ColorDialogOption.ShowAlphaChannel)
            dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)
            dlg.setStyleSheet("""
                QColorDialog { background-color: #ffffff; }
                QColorDialog QWidget { background-color: #ffffff; color: #333333; }
                QColorDialog QPushButton {
                    background-color: #f0f0f0;
                    color: #333333;
                    border: 1px solid #cccccc;
                    border-radius: 4px;
                    padding: 4px 12px;
                }
                QColorDialog QPushButton:hover { background-color: #e0e0e0; }
                QColorDialog QLineEdit {
                    background-color: #ffffff;
                    color: #333333;
                    border: 1px solid #cccccc;
                }
                QColorDialog QSpinBox {
                    background-color: #ffffff;
                    color: #333333;
                    border: 1px solid #cccccc;
                }
            """)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                color = dlg.selectedColor()
                if color.isValid():
                    self._color = color
                    self._apply_style()
                    self.colorChanged.emit(self.index, color)
        super().mousePressEvent(event)


class MiniPreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(80, 50)
        self._mode = "dual"
        self._colors = BG_COLORS[:]
        self._direction = "diagonal"
        self._params = {}

    def update_preview(self, mode, colors, direction="diagonal", params=None):
        self._mode = mode
        self._colors = colors
        self._direction = direction
        self._params = params or {}
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0, 0, self.width(), self.height(), 10, 10)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setClipPath(path)
        paint_background(painter, 0, 0, self.width(), self.height(),
                         self._mode, self._colors, self._direction, self._params)
        painter.setClipping(False)


# ══════════════════════════════════════════════════════
#  备份设置对话框
# ══════════════════════════════════════════════════════
class BackupSettingsDialog(GradientDialog):
    settings_saved = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        scr = QApplication.primaryScreen().availableGeometry()
        width = 720
        self.cfg = load_backup_config()
        self.init_ui()
        # 窗口高度按内容自适应：完整显示所有设置项，不留下方大块空白
        # 165 = 标题栏 + 底部按钮行 + 路径提示行 + 边距
        h = self._content.sizeHint().height() + 165
        max_h = max(520, scr.height() - 90)
        height = max(520, min(h, max_h))
        self.setFixedSize(width, height)
        self._center_on(scr)

    def _center_on(self, scr):
        """显式居中到父窗口（无父则屏幕），并限制在可用区域内，避免窗口跑到屏幕外。"""
        try:
            p = self.parent()
            base = p.frameGeometry() if p is not None else scr
            x = base.center().x() - self.width() // 2
            y = base.center().y() - self.height() // 2
            x = max(scr.left() + 8, min(x, scr.right() - self.width() - 8))
            y = max(scr.top() + 8, min(y, scr.bottom() - self.height() - 8))
            self.move(x, y)
        except Exception as e:
            LOG.warning(f"设置窗口定位失败: {e}")

    def init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        title_bar = QHBoxLayout()
        title_bar.setContentsMargins(20, 16, 16, 10)
        title_bar.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        title_label = QLabel("设置")
        title_label.setStyleSheet("""
            QLabel { font-size: 16px; font-weight: bold; color: #333; background: transparent; }
        """)
        title_bar.addWidget(title_label)
        title_bar.addStretch()
        close_btn = QPushButton("×")
        close_btn.setFixedSize(30, 30)
        close_btn.setStyleSheet("""
            QPushButton {
                background-color: rgba(0, 0, 0, 25);
                color: rgba(0, 0, 0, 150);
                border-radius: 15px;
                border: none;
                font-size: 16px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: rgba(0, 0, 0, 50);
                color: rgba(0, 0, 0, 200);
            }
        """)
        close_btn.clicked.connect(self.reject)
        title_bar.addWidget(close_btn)
        root.addLayout(title_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical {
                background: transparent; width: 6px; margin: 0px; border-radius: 3px;
            }
            QScrollBar::handle:vertical {
                background: rgba(120,120,120,80); min-height: 30px; border-radius: 3px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
        """)

        content_widget = QWidget()
        content_widget.setStyleSheet("background: transparent;")
        self._content = content_widget
        content = QVBoxLayout(content_widget)
        content.setContentsMargins(24, 6, 24, 10)
        content.setSpacing(7)

        # ── 项目地址 + 检查更新 ──
        info_row = QHBoxLayout()
        info_row.setSpacing(8)
        link = QLabel(f'<a href="{PROJECT_URL}" style="color:#1a6fd4; text-decoration:none;">'
                      f'开源地址 · github.com/{REPO_OWNER}/{REPO_NAME}</a>')
        link.setOpenExternalLinks(True)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        link.setStyleSheet("QLabel { font-size: 12px; background: transparent; }")
        link.setMinimumWidth(1)          # 允许被压缩，绝不能把右侧按钮挤出窗口
        link.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_row.addWidget(link, 1)
        self.check_btn = QPushButton("检查更新")
        self.check_btn.setFixedHeight(30)
        self.check_btn.setFixedWidth(88)
        self.check_btn.setStyleSheet(self._btn_style(bg="rgba(255,255,255,180)", fg="#555"))
        self.check_btn.clicked.connect(self.on_check_update)
        info_row.addWidget(self.check_btn)
        content.addLayout(info_row)

        # ── 自动检测结果（点「重新检测」自动刷新到这个框里）──
        content.addWidget(self._section_label("自动检测结果（点「重新检测」自动更新到这里）"))
        detect_row = QHBoxLayout()
        detect_row.setSpacing(8)
        self.detect_box = QTextEdit()
        self.detect_box.setReadOnly(True)
        self.detect_box.setFixedHeight(92)
        self.detect_box.setStyleSheet(self._input_style() + " QTextEdit { font-size: 11px; }")
        self._fill_detect_box()
        detect_row.addWidget(self.detect_box, 1)
        self.detect_btn = QPushButton("重新检测")
        self.detect_btn.setFixedHeight(92)
        self.detect_btn.setFixedWidth(92)
        self.detect_btn.setStyleSheet(self._btn_style(bg="rgba(255,255,255,180)", fg="#555"))
        self.detect_btn.clicked.connect(self.on_redetect)
        detect_row.addWidget(self.detect_btn)
        content.addLayout(detect_row)
        self.detect_status = QLabel("")
        self.detect_status.setStyleSheet(
            "QLabel { font-size: 10px; color: #16a34a; background: transparent; }")
        self.detect_status.setVisible(True)   # 常驻占位，避免显示时布局跳动
        content.addWidget(self.detect_status)

        # ── 路径设置（一张卡片容纳三个路径，层次更清晰）──
        path_card = self._card()
        pc = QVBoxLayout(path_card)
        pc.setContentsMargins(14, 10, 14, 12)
        pc.setSpacing(6)
        pc.addWidget(self._section_label("路径设置"))

        self.save_edit = QLineEdit(self.cfg.get("save_root", "D:\\"))
        pc.addWidget(self._path_row("备份保存位置", self.save_edit, self.browse_save_root))
        pc.addWidget(self._hint_label(
            "备份包（zip，内含对话记录 + 源代码）存到这里，如 D:\\WorkBuddy备份\\。换电脑时把 zip 拷到新电脑即可。"))

        self.wb_edit = QLineEdit(self.cfg.get("workbuddy_dir", os.path.expanduser("~\\.workbuddy")))
        pc.addWidget(self._path_row("WorkBuddy 数据目录", self.wb_edit, self.browse_wb_dir))
        pc.addWidget(self._hint_label(
            "默认 C:\\Users\\你\\.workbuddy —— 对话索引、自动化任务、设置都在这里，恢复时写回这里。一般不用改。"))

        self.ws_edit = QLineEdit(self.cfg.get("workspaces_root", os.path.expanduser("~\\WorkBuddy")))
        pc.addWidget(self._path_row("项目工作空间", self.ws_edit, self.browse_ws_root))
        pc.addWidget(self._hint_label(
            "默认 C:\\Users\\你\\WorkBuddy —— 所有项目源代码都在这里，备份时一起打包。一般不用改。"))
        content.addWidget(path_card)

        # ── 内置缓存排除（2×2 并排）──
        content.addWidget(self._section_label("WorkBuddy 内置缓存排除（可再生的缓存）"))
        cb_grid = QGridLayout()
        cb_grid.setHorizontalSpacing(16)
        cb_grid.setVerticalSpacing(4)
        self.cb_app_session = QCheckBox("排除 app/session 运行时缓存")
        self.cb_app_session.setChecked(self.cfg.get("wb_exclude_app_session", True))
        self.cb_traces = QCheckBox("排除 traces 调试跟踪")
        self.cb_traces.setChecked(self.cfg.get("wb_exclude_traces", True))
        self.cb_appearance = QCheckBox("排除 appearance 外观缓存")
        self.cb_appearance.setChecked(self.cfg.get("wb_exclude_appearance", True))
        self.cb_connectors = QCheckBox("排除 connectors 市场缓存")
        self.cb_connectors.setChecked(self.cfg.get("wb_exclude_connectors_marketplace", True))
        for i, cb in enumerate([self.cb_app_session, self.cb_traces,
                                self.cb_appearance, self.cb_connectors]):
            cb.setStyleSheet("QCheckBox { color: #333; background: transparent; font-size: 12px; }")
            cb_grid.addWidget(cb, i // 2, i % 2)
        content.addLayout(cb_grid)
        content.addWidget(self._hint_label(
            "这四项都是 WorkBuddy 能自动重建的缓存，排除后备份包更小、速度更快，不影响对话和源代码的完整性。保持默认勾选即可。"))

        # ── 源代码备份跳过目录 ──
        content.addWidget(self._section_label("备份源代码时跳过的文件夹（每行一个）"))
        self.excludes_edit = QTextEdit()
        self.excludes_edit.setFixedHeight(104)
        self.excludes_edit.setStyleSheet(self._input_style())
        self.excludes_edit.setPlainText("\n".join(self.cfg.get("excludes", [])))
        content.addWidget(self.excludes_edit)
        content.addWidget(self._hint_label(
            "这些是依赖/构建产物目录（如 node_modules、build），可随时重新生成，跳过它们能大幅减小备份包。你自己写的源代码文件不受任何影响。"))

        content.addStretch()
        scroll.setWidget(content_widget)
        root.addWidget(scroll)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(
            "QLabel { font-size: 11px; color: #16a34a; font-weight: 600; background: transparent; }")
        self.status_label.setVisible(True)    # 常驻占位，保证按钮始终贴右对齐

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(24, 8, 24, 4)
        btn_row.setSpacing(12)
        btn_row.addWidget(self.status_label, 1)
        self.reset_btn = QPushButton("恢复默认")
        self.reset_btn.setFixedHeight(38)
        self.reset_btn.setFixedWidth(96)
        self.reset_btn.setStyleSheet(self._btn_style(bg="rgba(255,255,255,160)", fg="#555"))
        self.reset_btn.clicked.connect(self.on_reset)
        self.save_btn = QPushButton("保存")
        self.save_btn.setFixedHeight(38)
        self.save_btn.setFixedWidth(96)
        self.save_btn.setStyleSheet(self._btn_style(bg="rgba(31,41,55,235)", fg="white"))
        self.save_btn.clicked.connect(self.on_save)
        btn_row.addWidget(self.reset_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)
        path_hint = QLabel(f"设置保存在：{BACKUP_CONFIG_PATH}")
        path_hint.setStyleSheet(
            "QLabel { font-size: 9px; color: rgba(120,120,130,200); background: transparent;"
            " padding: 0 24px 10px 24px; }")
        path_hint.setWordWrap(True)
        root.addWidget(path_hint)
        strip_focus_rect(self)

    @staticmethod
    def _card():
        """统一风格的白色分组卡片。"""
        card = QFrame()
        card.setStyleSheet("""
            QFrame {
                background-color: rgba(255,255,255,140);
                border-radius: 12px;
                border: 1px solid rgba(255,255,255,175);
            }
        """)
        return card

    def _path_row(self, caption, edit, callback):
        """路径设置行：左侧固定标签 + 输入框 + 浏览按钮。"""
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        cap = QLabel(caption)
        cap.setFixedWidth(132)
        cap.setStyleSheet(
            "QLabel { color:#4b5563; font-size:12px; background:transparent; font-weight:600; }")
        edit.setStyleSheet(self._input_style())
        btn = QPushButton("浏览")
        btn.setFixedWidth(68)
        btn.setStyleSheet(self._btn_style())
        btn.clicked.connect(callback)
        lay.addWidget(cap)
        lay.addWidget(edit, 1)
        lay.addWidget(btn)
        return w

    def _hint_label(self, text):
        """设置项下方的灰色小字说明，避免看不懂选项含义。"""
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("""
            QLabel { font-size: 10px; color: rgba(120,120,130,220);
                     background: transparent; padding: 0 2px; line-height: 1.5; }
        """)
        return lbl

    def _fill_detect_box(self):
        """把自动检测到的路径填进检测结果框（点「重新检测」自动刷新）。"""
        install_p = self.cfg.get("install_path", "") or "未检测到"
        self.detect_box.setPlainText(
            f"WorkBuddy 程序：{install_p}\n"
            f"对话数据：{self.cfg.get('workbuddy_dir', '')}\n"
            f"源代码：{self.cfg.get('workspaces_root', '')}"
        )

    def on_check_update(self):
        """手动检查更新：请求 GitHub 最新 Release，与当前版本比较。"""
        self.check_btn.setEnabled(False)
        self.check_btn.setText("检查中…")
        self._checker = UpdateChecker(silent=False)
        self._checker.found.connect(self._on_update_found)
        self._checker.notfound.connect(self._on_update_notfound)
        self._checker.start()

    def _on_update_found(self, info):
        self.check_btn.setEnabled(True)
        self.check_btn.setText("检查更新")
        url = info.get('url') or PROJECT_URL
        try:
            from PyQt6.QtGui import QDesktopServices
            from PyQt6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            pass
        AppDialog.show_info(self, "发现新版本",
                            f"最新版本：v{info.get('tag')}\n当前版本：v{APP_VERSION}\n\n"
                            f"{info.get('name')}\n\n已为你打开下载页面。")

    def _on_update_notfound(self, msg):
        self.check_btn.setEnabled(True)
        self.check_btn.setText("检查更新")
        AppDialog.show_info(self, "检查更新", msg)

    def _section_label(self, text):
        lbl = QLabel(text)
        lbl.setStyleSheet("""
            QLabel { font-size: 12px; color: rgba(0,0,0,140); background: transparent;
                     font-weight: 600; letter-spacing: 0.3px; }
        """)
        return lbl

    def _input_style(self):
        return """
            QLineEdit, QTextEdit {
                background-color: rgba(255,255,255,180);
                color: #333;
                border: 1px solid rgba(0,0,0,40);
                border-radius: 8px;
                padding: 6px 10px;
                font-size: 13px;
            }
            QLineEdit:focus, QTextEdit:focus {
                background-color: rgba(255,255,255,220);
                border: 1px solid rgba(0,0,0,80);
            }
        """

    def _btn_style(self, bg="rgba(255,255,255,180)", fg="#333"):
        return f"""
            QPushButton {{
                background-color: {bg};
                color: {fg};
                border-radius: 8px;
                border: 1px solid rgba(0,0,0,40);
                font-size: 13px;
                font-weight: 600;
                padding: 6px 0;
            }}
            QPushButton:hover {{
                border: 1px solid rgba(0,0,0,90);
            }}
            QPushButton:pressed {{
                background-color: rgba(79,172,254,110);
                color: #0b74c4;
            }}
            QPushButton:disabled {{
                background-color: rgba(255,255,255,120);
                color: #9aa1ab;
            }}
        """

    def browse_save_root(self):
        d = QFileDialog.getExistingDirectory(self, "选择默认保存盘符/目录", self.save_edit.text())
        if d:
            self.save_edit.setText(d)

    def browse_wb_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择 WorkBuddy 数据目录", self.wb_edit.text())
        if d:
            self.wb_edit.setText(d)

    def browse_ws_root(self):
        d = QFileDialog.getExistingDirectory(self, "选择项目工作空间根目录", self.ws_edit.text())
        if d:
            self.ws_edit.setText(d)

    def on_reset(self):
        """恢复默认：立即复位所有输入框并给出可见反馈（点「保存」后才写入配置）。"""
        self.save_edit.setText(str(DEFAULT_BACKUP_CONFIG["save_root"]))
        self.wb_edit.setText(str(DEFAULT_BACKUP_CONFIG["workbuddy_dir"]))
        self.ws_edit.setText(str(DEFAULT_BACKUP_CONFIG["workspaces_root"]))
        self.cb_app_session.setChecked(True)
        self.cb_traces.setChecked(True)
        self.cb_appearance.setChecked(True)
        self.cb_connectors.setChecked(True)
        self.excludes_edit.setPlainText("\n".join(DEFAULT_BACKUP_CONFIG["excludes"]))
        self._flash(self.status_label, "已恢复默认值，点「保存」后生效")

    def _flash(self, label, text, ms=3200):
        """一次性状态提示：显示文字数秒后清空（标签常驻，不隐藏，避免布局跳动）。"""
        label.setText(text)
        QTimer.singleShot(ms, lambda: label.setText("") if label.text() == text else None)

    def on_save(self):
        new_cfg = {
            "save_root": self.save_edit.text().strip() or "D:\\",
            "workbuddy_dir": self.wb_edit.text().strip() or os.path.expanduser("~\\.workbuddy"),
            "workspaces_root": self.ws_edit.text().strip() or os.path.expanduser("~\\WorkBuddy"),
            "excludes": [e.strip() for e in self.excludes_edit.toPlainText().splitlines() if e.strip()],
            "wb_exclude_app_session": self.cb_app_session.isChecked(),
            "wb_exclude_traces": self.cb_traces.isChecked(),
            "wb_exclude_appearance": self.cb_appearance.isChecked(),
            "wb_exclude_connectors_marketplace": self.cb_connectors.isChecked(),
        }
        if not save_backup_config(new_cfg):
            AppDialog.show_error(
                self, "保存失败",
                f"无法写入配置文件：\n{BACKUP_CONFIG_PATH}\n\n请检查磁盘权限后重试。")
            return
        self.cfg = load_backup_config()
        self.settings_saved.emit()
        # 先给一个明确的「已保存」反馈，再关闭窗口
        self.save_btn.setText("已保存 ✓")
        self.save_btn.setEnabled(False)
        self.status_label.setText("设置已保存")
        QApplication.processEvents()
        QTimer.singleShot(340, self.accept)

    def on_redetect(self):
        """重新检测：按钮先显示「检测中…」，完成后结果填入检测框 + 输入框，并给出可见状态。"""
        self.detect_btn.setText("检测中…")
        self.detect_btn.setEnabled(False)
        self.detect_status.setText("")
        QApplication.processEvents()

        def _do():
            try:
                cfg = auto_adjust_config(dict(self.cfg))
                self.cfg = cfg
                save_backup_config(cfg)
                self.wb_edit.setText(cfg.get("workbuddy_dir", ""))
                self.ws_edit.setText(cfg.get("workspaces_root", ""))
                self._fill_detect_box()
                if cfg.get("install_path", ""):
                    self._flash(self.detect_status,
                                f"✓ 检测完成，已更新路径（{datetime.now().strftime('%H:%M:%S')}）")
                else:
                    self._flash(self.detect_status,
                                "✓ 检测完成：未找到 WorkBuddy 程序，已按默认路径填充")
            finally:
                self.detect_btn.setText("重新检测")
                self.detect_btn.setEnabled(True)

        QTimer.singleShot(140, _do)


# ══════════════════════════════════════════════════════
#  主窗口
# ══════════════════════════════════════════════════════
class TransparentMacWindow(QMainWindow):
    RESIZE_MARGIN = 7

    def __init__(self):
        super().__init__()
        self.gradient_frame = None
        self._resizing = False
        self._resize_edge = None
        self._resize_start_pos = QPoint()
        self._resize_start_geom = QRect()
        self.cfg = auto_adjust_config(load_backup_config())
        save_backup_config(self.cfg)
        self.engine = BackupEngine(self.cfg)
        self.worker = None
        self.restore_zip = ""
        self._current_page = 0
        self.setup_window()
        self.init_ui()
        self.setup_tray()
        self.setMouseTracking(True)

    @staticmethod
    def _make_emoji_icon(size: int = 256) -> QIcon:
        # 优先加载打包进 exe / 程序目录的正式图标
        for base in (getattr(sys, '_MEIPASS', ''), str(Path(__file__).resolve().parent.parent), get_app_dir()):
            if not base:
                continue
            ico = os.path.join(base, 'WorkBuddyBackup.ico')
            png = os.path.join(base, 'WorkBuddyBackup_icon.png')
            if os.path.exists(ico):
                return QIcon(ico)
            if os.path.exists(png):
                return QIcon(png)
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont("Segoe UI Emoji", int(size * 0.65))
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "💾")
        painter.end()
        return QIcon(pixmap)

    def setup_window(self):
        self.setWindowTitle("WorkBuddy一键备份")
        self.setMinimumSize(960, 700)
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowIcon(self._make_emoji_icon(256))

    def setup_tray(self):
        try:
            self.tray_icon = QSystemTrayIcon(self)
            self.tray_icon.setIcon(self._make_emoji_icon(256))
            self.tray_icon.setToolTip("WorkBuddy一键备份")
            tray_menu = QMenu()
            tray_menu.addAction("显示窗口", self.show_normal)
            tray_menu.addAction("设置", self.show_settings)   # 备用入口，保证一定能进设置
            tray_menu.addAction("退出程序", self.exit_application)
            self.tray_icon.setContextMenu(tray_menu)
            self.tray_icon.activated.connect(self.on_tray_activated)
            self.tray_icon.show()
        except Exception as e:
            LOG.error(f"托盘图标初始化错误: {e}")
            self.tray_icon = None

    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_normal()

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.gradient_frame = GradientFrame()
        frame_layout = QVBoxLayout(self.gradient_frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)

        # ── 标题栏：品牌区（图标 + 标题 + 版本） + 右侧窗口控制 ──
        title_bar = QHBoxLayout()
        title_bar.setContentsMargins(22, 14, 18, 0)
        title_bar.setSpacing(14)

        brand = QFrame()
        brand.setFixedSize(40, 40)
        brand.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #4facfe, stop:1 #00c6ff);
                border-radius: 12px;
            }
        """)
        brand_lay = QVBoxLayout(brand)
        brand_lay.setContentsMargins(0, 0, 0, 0)
        brand_icon = QLabel("💾")
        brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_icon.setStyleSheet("QLabel { font-size: 19px; background: transparent; }")
        brand_lay.addWidget(brand_icon)
        title_bar.addWidget(brand, 0, Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title_line = QHBoxLayout()
        title_line.setSpacing(8)
        title = QLabel("WorkBuddy 一键备份")
        title.setStyleSheet("""
            QLabel { font-size: 17px; color: #1f2937; background: transparent;
                     font-weight: bold; letter-spacing: 0.3px; }
        """)
        ver_chip = QLabel(f"v{APP_VERSION}")
        ver_chip.setStyleSheet("""
            QLabel {
                background-color: rgba(79,172,254,38); color: #0b74c4;
                border-radius: 8px; padding: 2px 8px;
                font-size: 10px; font-weight: 700;
            }
        """)
        title_line.addWidget(title)
        title_line.addWidget(ver_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addStretch()
        title_col.addLayout(title_line)
        subtitle = QLabel("勾选对话即可备份 / 恢复 · 换电脑登录同一账号即可无损还原")
        subtitle.setStyleSheet("""
            QLabel { font-size: 11px; color: #6b7280; background: transparent; }
        """)
        title_col.addWidget(subtitle)
        title_bar.addLayout(title_col, 1)
        title_bar.addStretch()

        controls_layout = QHBoxLayout()
        controls_layout.setSpacing(10)
        settings_btn = ControlButton("⚙️", "设置")
        settings_btn.clicked.connect(self.show_settings)
        minimize_btn = ControlButton("-", "最小化")
        minimize_btn.clicked.connect(self.showMinimized)
        close_btn = ControlButton("×", "关闭", danger=True)
        close_btn.clicked.connect(self.show_confirm_dialog)
        controls_layout.addWidget(settings_btn)
        controls_layout.addWidget(minimize_btn)
        controls_layout.addWidget(close_btn)
        title_bar.addLayout(controls_layout)
        title_bar.setAlignment(controls_layout, Qt.AlignmentFlag.AlignTop)
        frame_layout.addLayout(title_bar)

        # ── 内容区 ──
        content = QVBoxLayout()
        content.setContentsMargins(22, 12, 22, 16)
        content.setSpacing(10)

        # 信息条：三张等宽小卡片，路径过长自动省略（不换行，避免撑高）
        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        self.lbl_wb = self._info_card_value()
        self.lbl_ws = self._info_card_value()
        self.lbl_save = self._info_card_value()
        for _cap, _lbl, _ico in (("WorkBuddy 数据", self.lbl_wb, "🗂"),
                                 ("项目源代码", self.lbl_ws, "📦"),
                                 ("备份保存位置", self.lbl_save, "💾")):
            info_row.addWidget(self._info_card(_cap, _ico, _lbl), 1)
        self._sync_info_labels()
        content.addLayout(info_row)

        # 界面切换（备份 / 恢复）
        tab_row = QHBoxLayout()
        tab_row.setSpacing(4)
        tab_box = QFrame()
        tab_box.setFixedHeight(44)
        tab_box.setStyleSheet("""
            QFrame { background-color: rgba(255,255,255,145); border-radius: 12px;
                     border: 1px solid rgba(255,255,255,160); }
        """)
        tab_box_lay = QHBoxLayout(tab_box)
        tab_box_lay.setContentsMargins(5, 5, 5, 5)
        tab_box_lay.setSpacing(4)
        self.tab_backup_btn = QPushButton("  备份  ")
        self.tab_restore_btn = QPushButton("  恢复  ")
        for _b in (self.tab_backup_btn, self.tab_restore_btn):
            _b.setFixedHeight(34)
            _b.setMinimumWidth(104)
            _b.setCursor(Qt.CursorShape.PointingHandCursor)
            tab_box_lay.addWidget(_b)
        self.tab_backup_btn.clicked.connect(lambda: self.switch_page(0))
        self.tab_restore_btn.clicked.connect(lambda: self.switch_page(1))
        tab_row.addWidget(tab_box)
        tab_row.addStretch()
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet(
            "QLabel { color:#0b74c4; font-size:11px; font-weight:600; background:transparent; }")
        tab_row.addWidget(self.lbl_status)
        content.addLayout(tab_row)

        # 双界面容器
        self.stack = QStackedWidget()
        self.page_backup = self._build_backup_page()
        self.page_restore = self._build_restore_page()
        self.stack.addWidget(self.page_backup)
        self.stack.addWidget(self.page_restore)
        content.addWidget(self.stack, 1)

        frame_layout.addLayout(content)
        main_layout.addWidget(self.gradient_frame)

        strip_focus_rect(self)
        self.switch_page(0)
        # 延迟加载数据：窗口先显示出来，避免启动时长时间空白
        QTimer.singleShot(60, self.load_local_sessions)
        # 启动 2.5 秒后静默检查更新（有新版本才提示）
        QTimer.singleShot(2500, lambda: self.check_for_update(silent=True))

        self.dragging = False
        self.drag_start = QPoint()
        # 快捷键：Ctrl+, 打开设置
        self._shortcut_settings = QShortcut(
            QKeySequence("Ctrl+,"), self, activated=self.show_settings)
        # 调试开关：WB_AUTOTEST=1 时启动后自动打开设置（用于打包版自测）
        if os.environ.get("WB_AUTOTEST"):
            QTimer.singleShot(3000, self.show_settings)

    # ─────────── 通用小组件 ───────────
    def _info_card(self, caption, icon, value_label):
        """顶部信息卡：小标题 + 图标 + 路径（过长自动省略，不撑高布局）。"""
        card = QFrame()
        card.setStyleSheet("""
            QFrame {
                background-color: rgba(255,255,255,160);
                border-radius: 11px;
                border: 1px solid rgba(255,255,255,170);
            }
        """)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(11, 7, 11, 8)
        lay.setSpacing(3)
        cap = QLabel(f"{icon}  {caption}")
        cap.setStyleSheet(
            "QLabel { color:#7b8494; font-size:10px; background:transparent; font-weight:600; }")
        value_label.setStyleSheet(
            "QLabel { color:#374151; font-size:11px; background:transparent; }")
        lay.addWidget(cap)
        lay.addWidget(value_label)
        return card

    @staticmethod
    def _info_card_value():
        lbl = QLabel("")
        lbl.setMinimumWidth(60)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        return lbl

    def _sync_info_labels(self):
        """把信息卡文字同步为当前配置（路径过长时中间省略，保持单行）。"""
        fm = self.fontMetrics()
        for lbl, text in ((self.lbl_wb, self.engine.wb_dir),
                          (self.lbl_ws, self.engine.ws_root),
                          (self.lbl_save, self.engine.get_default_backup_folder())):
            lbl.setText(fm.elidedText(text, Qt.TextElideMode.ElideMiddle, 250))

    def flash_status(self, text, ms=2600):
        """在 Tab 行右侧显示一次性状态提示（替代侵入式弹窗）。"""
        self.lbl_status.setText(text)
        QTimer.singleShot(ms, lambda: self.lbl_status.setText("")
                          if self.lbl_status.text() == text else None)

    # ─────────── 双界面：样式与通用组件 ───────────
    def _tab_style(self, active):
        if active:
            return """
                QPushButton {
                    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                        stop:0 #4facfe, stop:1 #00c6ff);
                    color: white; border: none; border-radius: 10px;
                    font-size: 13px; font-weight: bold; padding: 0 16px;
                }
                QPushButton:hover { background-color: #3ea6f5; }
            """
        return """
            QPushButton {
                background-color: transparent; color: #6b7280; border: none;
                border-radius: 10px; font-size: 13px; font-weight: 600; padding: 0 16px;
            }
            QPushButton:hover { background-color: rgba(0,0,0,35); color: #374151; }
        """

    def switch_page(self, idx):
        self._current_page = idx
        self.stack.setCurrentIndex(idx)
        self.tab_backup_btn.setStyleSheet(self._tab_style(idx == 0))
        self.tab_restore_btn.setStyleSheet(self._tab_style(idx == 1))
        if idx == 1:
            self.refresh_zip_list()

    def _small_btn_style(self):
        """次要按钮：带明确下压反馈，避免「点了没反应」的错觉。"""
        return """
            QPushButton {
                background-color: rgba(255,255,255,195); color: #444; border: none;
                outline: none; border-radius: 9px; font-size: 12px; font-weight: 600;
                padding: 0 13px; min-width: 54px;
            }
            QPushButton:hover { background-color: rgba(255,255,255,245); color: #1f2937; }
            QPushButton:pressed { background-color: rgba(79,172,254,95); color: #0b74c4; }
            QPushButton:disabled { color: #aab0ba; background-color: rgba(255,255,255,110); }
            QPushButton:focus { outline: none; border: none; }
        """

    def _danger_btn_style(self):
        """危险操作按钮（删除备份包）。"""
        return """
            QPushButton {
                background-color: rgba(239,68,68,26); color: #dc2626;
                border: 1px solid rgba(239,68,68,90); outline: none; border-radius: 9px;
                font-size: 12px; font-weight: 600; padding: 0 13px; min-width: 54px;
            }
            QPushButton:hover { background-color: rgba(239,68,68,55); color: #b91c1c; }
            QPushButton:pressed { background-color: rgba(239,68,68,115); color: #7f1d1d; }
            QPushButton:disabled { color: #c9a0a0; background-color: rgba(239,68,68,15);
                                   border: 1px solid rgba(239,68,68,40); }
            QPushButton:focus { outline: none; }
        """

    def _primary_btn_style(self, c1, c2):
        return f"""
            QPushButton {{
                background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c1}, stop:1 {c2});
                color: white; border: none; outline: none; border-radius: 12px;
                font-size: 14px; font-weight: bold; padding: 0 18px;
            }}
            QPushButton:pressed {{ background-color: {c1}; }}
            QPushButton:focus {{ outline: none; border: none; background-color: {c1}; }}
        """

    def _make_progress(self):
        p = QProgressBar()
        p.setRange(0, 100)
        p.setValue(0)
        p.setTextVisible(True)
        p.setFixedHeight(18)
        p.setStyleSheet("""
            QProgressBar {
                background-color: rgba(255,255,255,120);
                border-radius: 7px; border: 1px solid rgba(0,0,0,30);
                text-align: center; color: #333; font-size: 10px;
            }
            QProgressBar::chunk {
                background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4facfe, stop:1 #00f2fe);
                border-radius: 7px;
            }
        """)
        return p

    def _make_log(self):
        box = QTextEdit()
        box.setReadOnly(True)
        box.setFixedHeight(64)
        box.setStyleSheet("""
            QTextEdit {
                background-color: rgba(255,255,255,180); color: #333;
                border-radius: 12px; border: 1px solid rgba(0,0,0,30);
                padding: 6px; font-size: 11px;
                font-family: 'Microsoft YaHei', Consolas, monospace;
            }
        """)
        return box

    def _session_tree(self):
        tree = SessionTree()
        tree.setHeaderLabels(["对话", "更新时间"])
        tree.setRootIsDecorated(True)   # 显示展开/收起箭头
        tree.setIndentation(14)
        tree.setExpandsOnDoubleClick(False)
        tree.setUniformRowHeights(True)
        tree.setAlternatingRowColors(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 列宽策略：标题列铺满剩余空间（超长自动省略号），时间列固定宽度。
        # 固定宽度可避免对话数量/标题长度变化时列宽跳动导致界面错位。
        tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        hh = tree.header()
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        tree.setColumnWidth(1, 200)
        tree.setStyleSheet("""
            QTreeWidget {
                background-color: rgba(255,255,255,185); border-radius: 12px;
                border: 1px solid rgba(0,0,0,30); font-size: 13px; color: #333;
                outline: none;
                alternate-background-color: rgba(255,255,255,110);
            }
            QTreeWidget::item {
                height: 26px; padding: 1px 6px; border: none;
            }
            QTreeWidget::item:hover {
                background-color: rgba(79,172,254,45); border-radius: 6px;
            }
            QTreeWidget::item:focus, QTreeWidget::item:selected {
                outline: none; border: none; background: transparent;
            }
            QTreeWidget::indicator {
                width: 15px; height: 15px; border-radius: 4px;
                border: 1px solid rgba(0,0,0,95); background-color: #ffffff;
            }
            QTreeWidget::indicator:hover { border: 1px solid rgba(47,143,232,180); }
            QTreeWidget::indicator:checked {
                background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #5bb8ff, stop:1 #2f8fe8);
                border: 1px solid #2377c8;
            }
            QTreeWidget::indicator:indeterminate {
                background-color: rgba(79,172,254,130);
                border: 1px solid #2f8fe8;
            }
            QTreeWidget::branch { background: transparent; }
            QTreeWidget::branch:hover {
                background: transparent;
            }
            QHeaderView::section {
                background-color: rgba(255,255,255,210); border: none;
                padding: 4px 6px; font-weight: 600; color: #444; font-size: 12px;
            }
        """)
        return tree

    def _fmt_time(self, v):
        """官方样式相对时间 + 括号内具体时间，如：24天前（2026年9月28日19:43:31）"""
        if v is None or v == '':
            return ''
        s = str(v)
        dt = None
        if s.isdigit():
            n = float(s)
            if n > 1000000000000:
                n = n / 1000.0
            try:
                dt = datetime.fromtimestamp(n)
            except Exception:
                return s
        else:
            try:
                dt = datetime.fromisoformat(s.replace('Z', '').replace('T', ' ')[:19])
            except Exception:
                return s
        if dt is None:
            return s
        detail = f"{dt.year}年{dt.month}月{dt.day}日{dt.hour}:{dt.minute:02d}:{dt.second:02d}"
        diff = datetime.now() - dt
        secs = diff.total_seconds()
        if secs < 60:
            return f"刚刚（{detail}）"
        if secs < 3600:
            return f"{int(secs // 60)}分钟前（{detail}）"
        if secs < 86400:
            return f"{int(secs // 3600)}小时前（{detail}）"
        days = diff.days
        if days < 30:
            return f"{days}天前（{detail}）"
        if days < 365:
            return f"{max(1, days // 30)}个月前（{detail}）"
        return detail

    def _ws_display_name(self, top):
        """空间显示名：官方把 automation-* 目录显示为「定时任务-*」。"""
        if not top:
            return ''
        if top.startswith('automation-'):
            return '定时任务-' + top[len('automation-'):]
        return top

    def _make_group_node(self, parent, text, kind, checkable, tooltip=''):
        """创建组节点（对齐官方侧边栏样式）：
        kind='top'：顶层「任务/空间」灰色小字标题，无复选框、无图标；
        kind='space'：空间组，📁 图标 + 常规字重深色文字，带复选框。"""
        it = QTreeWidgetItem(parent)
        if kind == 'space':
            it.setText(0, f"📁 {text}")
        else:
            it.setText(0, text)
        # 不设置 tooltip：系统 tooltip 在深色主题下会弹黑色提示框，影响观感
        if checkable:
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(0, Qt.CheckState.Checked)
        else:
            # QTreeWidgetItem 默认 flags 已含 UserCheckable，必须显式移除才不显示空框
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        f = it.font(0)
        if kind == 'top':
            f.setPixelSize(11)
            f.setBold(True)
            it.setForeground(0, QBrush(QColor(130, 138, 150)))
        else:
            f.setPixelSize(13)
            f.setBold(False)
            it.setForeground(0, QBrush(QColor(35, 45, 60)))
        it.setFont(0, f)
        it.setExpanded(True)
        return it

    def _fill_tree(self, tree, rows, ws_paths=None):
        """按 WorkBuddy 官方侧边栏方式两级分组：
        「任务 (N)」组（不属于任何登记空间的对话，含已删除过滤后）、「空间 (N)」组（下挂登记空间，空间内为对话）。"""
        tree.clear()
        task_root = self._make_group_node(tree, "任务", 'top', False)
        ws_root = self._make_group_node(tree, "空间", 'top', False)
        ws_groups = {}
        task_count = 0
        local_projects = None
        if tree is self.tree_backup:
            local_projects = {item["name"] for item in scan_local_workspaces(self.engine.ws_root)
                              if not self.engine._is_link(item["path"])
                              and not self.engine._workspace_path_excluded(item["name"])}
        for r in rows:
            cwd = str(r.get('cwd') or '')
            if local_projects is not None:
                project = _workspace_project(cwd, self.engine.ws_root)
                if project and project.name not in local_projects:
                    project = None
            else:
                project = r.get("_archive_project")
            name = project.name if project else ""
            # 分组仍只认已登记的项目；文件范围只认原始根目录内实际存在的项目。
            top = name
            if project and ws_paths is not None and os.path.normpath(str(project)).lower() not in ws_paths:
                top = ""
            it = QTreeWidgetItem()
            # 不手工截断：列宽固定后由 Qt 自动省略，更多文字能完整显示
            it.setText(0, str(r.get('title') or ''))
            it.setText(1, self._fmt_time(r.get('updated_at')))
            # 不设置 tooltip：系统 tooltip 在深色主题下会弹黑色提示框
            # 官方样式：时间紧跟对话名之后、灰色小字（左对齐，不贴最右）
            it.setForeground(1, QBrush(QColor(150, 155, 165)))
            f = it.font(1)
            f.setPixelSize(11)
            it.setFont(1, f)
            it.setData(0, Qt.ItemDataRole.UserRole, str(r.get('id') or ''))
            it.setData(0, Qt.ItemDataRole.UserRole + 1, name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(0, Qt.CheckState.Checked)
            if not top:
                task_root.addChild(it)
                task_count += 1
            else:
                disp = self._ws_display_name(top)
                if disp not in ws_groups:
                    # 项目（空间）行与官方一致：不带复选框；Ctrl+点名称可整组勾选
                    g = self._make_group_node(ws_root, disp, 'space', False, tooltip=top)
                    g.setData(0, Qt.ItemDataRole.UserRole + 2, top)  # 记录目录名供整组勾选
                    ws_groups[disp] = g
                ws_groups[disp].addChild(it)
        task_root.setText(0, f"任务 ({task_count})")
        ws_root.setText(0, f"空间 ({len(ws_groups)})")
        # 不再调用 resizeColumnToContents：列宽固定，避免恢复后因数据变化导致布局错乱

    def _iter_items(self, tree):
        """深度优先遍历树中所有节点（含组节点）。"""
        root = tree.invisibleRootItem()
        stack = [root]
        while stack:
            cur = stack.pop()
            for i in range(cur.childCount()):
                c = cur.child(i)
                yield c
                stack.append(c)

    def _set_all_check(self, tree, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        tree._updating = True
        try:
            for it in self._iter_items(tree):
                if it.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    it.setCheckState(0, state)
        finally:
            tree._updating = False

    def _checked_ids(self, tree):
        ids = []
        for it in self._iter_items(tree):
            sid = it.data(0, Qt.ItemDataRole.UserRole)
            if sid and it.checkState(0) == Qt.CheckState.Checked:
                ids.append(str(sid))
        return ids

    def _ws_names_for(self, tree):
        """只有已验证的项目目录可随选中的对话备份或恢复。"""
        names = set()
        for item in self._iter_items(tree):
            if item.checkState(0) == Qt.CheckState.Checked and item.data(0, Qt.ItemDataRole.UserRole):
                name = item.data(0, Qt.ItemDataRole.UserRole + 1)
                if name:
                    names.add(name)
        return sorted(names)

    def _page_head(self, text, buttons):
        """页面头部：左侧说明，右侧一排次要按钮。"""
        head = QHBoxLayout()
        head.setSpacing(8)
        tip = QLabel(text)
        tip.setStyleSheet(
            "QLabel { color:#4b5563; font-size:12px; font-weight:600; background:transparent; }")
        head.addWidget(tip)
        head.addStretch()
        for b in buttons:
            b.setFixedHeight(30)
            b.setStyleSheet(self._small_btn_style())
            head.addWidget(b)
        return head

    def _count_label(self):
        lbl = QLabel("共 0 个对话")
        lbl.setStyleSheet(
            "QLabel { color:#6b7280; font-size:11px; background:transparent; }")
        return lbl

    # ─────────── 备份页 ───────────
    def _build_backup_page(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(9)

        sel_all = QPushButton("全选")
        sel_none = QPushButton("全不选")
        refresh = QPushButton("刷新")
        open_dir = QPushButton("打开备份目录")
        sel_all.clicked.connect(lambda: self._set_all_check(self.tree_backup, True))
        sel_none.clicked.connect(lambda: self._set_all_check(self.tree_backup, False))
        refresh.clicked.connect(self.load_local_sessions)
        open_dir.clicked.connect(self.on_open_backup_folder)
        lay.addLayout(self._page_head(
            "勾选要备份的对话（分组与 WorkBuddy 侧边栏一致；Ctrl+点空间名可整组勾选）",
            [sel_all, sel_none, refresh, open_dir]))

        self.tree_backup = self._session_tree()
        lay.addWidget(self.tree_backup, 1)

        self.lbl_bk_count = self._count_label()
        lay.addWidget(self.lbl_bk_count)

        btn = QPushButton("备份所选对话")
        btn.setFixedHeight(44)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(self._primary_btn_style("#4facfe", "#00c6ff"))
        btn.clicked.connect(self.on_backup)
        lay.addWidget(btn)

        self.progress_backup = self._make_progress()
        lay.addWidget(self.progress_backup)
        self.log_box_backup = self._make_log()
        lay.addWidget(self.log_box_backup)
        return w

    # ─────────── 恢复页 ───────────
    def _build_restore_page(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(9)

        # 备份包选择 + 管理（浏览 / 刷新 / 打开目录 / 删除）
        pick_card = QFrame()
        pick_card.setStyleSheet("""
            QFrame { background-color: rgba(255,255,255,150); border-radius: 11px;
                     border: 1px solid rgba(255,255,255,165); }
        """)
        pick_lay = QVBoxLayout(pick_card)
        pick_lay.setContentsMargins(12, 9, 12, 10)
        pick_lay.setSpacing(7)

        pick_row = QHBoxLayout()
        pick_row.setSpacing(7)
        cap = QLabel("备份包")
        cap.setStyleSheet(
            "QLabel { color:#6b7280; font-size:11px; font-weight:700; background:transparent; }")
        cap.setFixedWidth(46)
        self.zip_combo = QComboBox()
        self.zip_combo.setFixedHeight(32)
        self.zip_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.zip_combo.setStyleSheet("""
            QComboBox {
                background-color: rgba(255,255,255,205); color: #374151;
                border: 1px solid rgba(0,0,0,35); border-radius: 9px;
                padding: 0 10px; font-size: 12px;
            }
            QComboBox:hover { background-color: rgba(255,255,255,240); }
            QComboBox:focus { outline: none; border: 1px solid rgba(79,172,254,150); }
            QComboBox::drop-down { border: none; width: 22px; }
            QComboBox QAbstractItemView {
                background-color: white; color: #333;
                border: 1px solid rgba(0,0,0,40);
                selection-background-color: rgba(79,172,254,70);
                selection-color: #222; outline: none;
            }
        """)
        self.zip_combo.currentIndexChanged.connect(self.on_zip_selected)
        pick_row.addWidget(cap)
        pick_row.addWidget(self.zip_combo, 1)

        self.btn_zip_browse = QPushButton("浏览")
        self.btn_zip_refresh = QPushButton("刷新")
        self.btn_zip_open = QPushButton("打开目录")
        self.btn_zip_delete = QPushButton("删除")
        self.btn_zip_browse.setFixedHeight(30)
        self.btn_zip_refresh.setFixedHeight(30)
        self.btn_zip_open.setFixedHeight(30)
        self.btn_zip_delete.setFixedHeight(30)
        self.btn_zip_browse.setStyleSheet(self._small_btn_style())
        self.btn_zip_refresh.setStyleSheet(self._small_btn_style())
        self.btn_zip_open.setStyleSheet(self._small_btn_style())
        self.btn_zip_delete.setStyleSheet(self._danger_btn_style())
        self.btn_zip_browse.clicked.connect(self.on_pick_zip)
        self.btn_zip_refresh.clicked.connect(self.on_refresh_zip_list)
        self.btn_zip_open.clicked.connect(self.on_open_backup_folder)
        self.btn_zip_delete.clicked.connect(self.on_delete_zip)
        for b in (self.btn_zip_browse, self.btn_zip_refresh,
                  self.btn_zip_open, self.btn_zip_delete):
            pick_row.addWidget(b)
        pick_lay.addLayout(pick_row)

        self.lbl_zip = QLabel("未选择备份包")
        self.lbl_zip.setStyleSheet(
            "QLabel { color:#6b7280; font-size:11px; background:transparent; }")
        self.lbl_zip.setWordWrap(True)
        pick_lay.addWidget(self.lbl_zip)
        lay.addWidget(pick_card)

        sel_all = QPushButton("全选")
        sel_none = QPushButton("全不选")
        sel_all.clicked.connect(lambda: self._set_all_check(self.tree_restore, True))
        sel_none.clicked.connect(lambda: self._set_all_check(self.tree_restore, False))
        lay.addLayout(self._page_head(
            "勾选要恢复的对话（分组与官方侧边栏一致；Ctrl+点空间名可整组勾选）",
            [sel_all, sel_none]))

        self.tree_restore = self._session_tree()
        lay.addWidget(self.tree_restore, 1)

        self.lbl_rs_count = self._count_label()
        lay.addWidget(self.lbl_rs_count)

        btn = QPushButton("恢复所选对话")
        btn.setFixedHeight(44)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(self._primary_btn_style("#a78bfa", "#f0abfc"))
        btn.clicked.connect(self.on_restore)
        lay.addWidget(btn)

        self.progress_restore = self._make_progress()
        lay.addWidget(self.progress_restore)
        self.log_box_restore = self._make_log()
        lay.addWidget(self.log_box_restore)
        return w

    # ─────────── 数据加载 ───────────
    def check_for_update(self, silent=True):
        """检查 GitHub 最新 Release 是否比当前版本更高（静默模式下仅发现新版本才提示）。"""
        try:
            self._update_checker = UpdateChecker(silent=silent)
            self._update_checker.found.connect(self._on_update_found)
            if not silent:
                self._update_checker.notfound.connect(
                    lambda msg: AppDialog.show_info(self, "检查更新", msg))
            self._update_checker.start()
        except Exception as e:
            LOG.warning(f"检查更新失败: {e}")

    def _on_update_found(self, info):
        tag = info.get('tag', '')
        url = info.get('url') or PROJECT_URL
        try:
            from PyQt6.QtGui import QDesktopServices
            from PyQt6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            pass
        AppDialog.show_info(self, "发现新版本",
                            f"发现新版本 v{tag}（当前 v{APP_VERSION}）。\n\n"
                            f"{info.get('name')}\n\n"
                            "已为你打开下载页面，下载后覆盖旧 exe 即可完成更新。")

    def load_local_sessions(self):
        try:
            rows = scan_local_sessions(self.engine.wb_dir)
            ws_paths = scan_workspace_map(os.path.join(self.engine.wb_dir, 'workbuddy.db'))
            self._fill_tree(self.tree_backup, rows, ws_paths)
            self.lbl_bk_count.setText(f"共 {len(rows)} 个对话（默认全选）")
            self.log(f"已扫描本机对话：{len(rows)} 个")
        except Exception as e:
            LOG.error(f"扫描本机会话失败: {e}")
            self.log(f"[错误] 扫描本机会话失败: {e}")

    @staticmethod
    def _human_size(n):
        """字节数转可读大小。"""
        try:
            n = float(n)
        except Exception:
            return "-"
        for unit in ("B", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024.0
        return f"{n:.1f} GB"

    def refresh_zip_list(self):
        """自动搜索默认备份目录下的所有备份包，按时间倒序填入下拉框并自动加载最新的一个。"""
        combo = getattr(self, 'zip_combo', None)
        if combo is None:
            return
        folder = self.engine.get_default_backup_folder()
        zips = []
        if os.path.isdir(folder):
            try:
                zips = [os.path.join(folder, f) for f in os.listdir(folder)
                        if f.lower().endswith('.zip')]
                zips.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            except Exception as e:
                LOG.warning(f"搜索备份包失败: {e}")
        prev = self.restore_zip if combo.count() > 1 else ""
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("— 请选择备份包 —")
        combo.setItemData(0, "")
        for z in zips:
            try:
                size = self._human_size(os.path.getsize(z))
                mtime = datetime.fromtimestamp(os.path.getmtime(z)).strftime("%Y-%m-%d %H:%M")
            except Exception:
                size, mtime = "-", ""
            combo.addItem(f"{os.path.basename(z)}    ·    {size}    ·    {mtime}",
                          userData=z)
        combo.blockSignals(False)
        if zips:
            idx = 1
            if prev:
                found = combo.findData(prev)
                if found > 0:
                    idx = found
            combo.setCurrentIndex(idx)
            self.load_backup_zip(combo.itemData(idx))
        else:
            combo.setCurrentIndex(0)
            self.restore_zip = ""
            self.lbl_zip.setText(
                f"备份目录 {folder} 下暂无备份包；可点「浏览」手动指定 zip 文件。")
            self.tree_restore.clear()
            self.lbl_rs_count.setText("共 0 个对话")
        self._update_zip_manage_buttons()

    def _update_zip_manage_buttons(self):
        """没有选中备份包时禁用「打开目录 / 删除」，避免出现无效点击。"""
        has = bool(getattr(self, 'restore_zip', '')) and os.path.exists(self.restore_zip)
        if hasattr(self, 'btn_zip_delete'):
            self.btn_zip_delete.setEnabled(has)
        if hasattr(self, 'btn_zip_open'):
            self.btn_zip_open.setEnabled(bool(
                self.engine and os.path.isdir(self.engine.get_default_backup_folder())))

    def on_refresh_zip_list(self):
        """刷新备份包列表（带可见反馈）。"""
        self.refresh_zip_list()
        folder = self.engine.get_default_backup_folder()
        n = max(0, self.zip_combo.count() - 1)
        self.flash_status(f"已刷新：{folder} 下共 {n} 个备份包")

    def on_open_backup_folder(self):
        """在系统资源管理器中打开备份目录，方便直接管理备份文件。"""
        folder = self.engine.get_default_backup_folder()
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:
            pass
        try:
            from PyQt6.QtGui import QDesktopServices
            from PyQt6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
            self.flash_status(f"已打开备份目录：{folder}")
        except Exception as e:
            LOG.warning(f"打开备份目录失败: {e}")
            AppDialog.show_error(self, "打开失败", f"无法打开目录：\n{folder}\n\n{e}")

    def on_delete_zip(self):
        """确认后移入系统回收站；失败时保留备份。"""
        zip_path = getattr(self, 'restore_zip', '')
        if not zip_path or not os.path.exists(zip_path):
            AppDialog.show_warning(self, "未选择备份包", "请先在上方下拉框选择要删除的备份包。")
            return
        name = os.path.basename(zip_path)
        size = self._human_size(os.path.getsize(zip_path)) if os.path.exists(zip_path) else "-"
        if not AppDialog.ask_question(
                self, "删除备份包",
                f"确定要删除这个备份包吗？\n\n{name}\n大小：{size}\n\n"
                f"将移入回收站；若该位置不支持回收站，会保留原文件。",
                ok_text="删除", cancel_text="取消"):
            return
        ok, err = self._move_to_recycle_bin(zip_path)
        if ok:
            self.log(f"[删除] 已删除备份包：{name}")
            self.flash_status(f"已删除备份包：{name}")
            self.restore_zip = ""
            self.refresh_zip_list()
        else:
            AppDialog.show_error(self, "删除失败", f"无法删除该备份包：\n{name}\n\n{err}")

    @staticmethod
    def _move_to_recycle_bin(path):
        """只调用可恢复的回收站操作，不回退为永久删除。"""
        try:
            from PyQt6.QtCore import QFile
            entry = QFile(os.path.abspath(path))
            if entry.moveToTrash():
                return True, ""
            return False, entry.errorString()
        except Exception as e:
            LOG.warning(f"移入回收站失败: {e}")
            return False, str(e)

    def on_zip_selected(self, index):
        if index <= 0:
            self.restore_zip = ""
            self.tree_restore.clear()
            self.lbl_rs_count.setText("共 0 个对话")
            self.lbl_zip.setText("未选择备份包")
            self._update_zip_manage_buttons()
            return
        zip_path = self.zip_combo.itemData(index)
        if zip_path:
            self.load_backup_zip(str(zip_path))
        else:
            self._update_zip_manage_buttons()

    def load_backup_zip(self, zip_path):
        if not zip_path or not os.path.exists(zip_path):
            self.restore_zip = ""
            self._update_zip_manage_buttons()
            return
        self.restore_zip = zip_path
        try:
            size = self._human_size(os.path.getsize(zip_path))
            mtime = datetime.fromtimestamp(os.path.getmtime(zip_path)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            size, mtime = "-", ""
        self.lbl_zip.setText(f"{zip_path}    ·    {size}    ·    备份于 {mtime}")
        try:
            rows, ws_paths = scan_backup_catalog(zip_path)
            self._fill_tree(self.tree_restore, rows, ws_paths)
            self.lbl_rs_count.setText(f"共 {len(rows)} 个对话（默认全选）")
            self.log(f"已读取备份包：{os.path.basename(zip_path)}，含 {len(rows)} 个对话")
        except Exception as e:
            LOG.error(f"读取备份包失败: {e}")
            self.restore_zip = ""
            self.tree_restore.clear()
            self.lbl_rs_count.setText("共 0 个对话")
            AppDialog.show_error(self, "读取失败", f"无法读取该备份包：\n{e}")
        self._update_zip_manage_buttons()

    def on_pick_zip(self):
        zip_path, _ = QFileDialog.getOpenFileName(
            self, "选择 WorkBuddy 备份包",
            self.engine.get_default_backup_folder(),
            "ZIP 文件 (*.zip)"
        )
        if not zip_path:
            # 取消选择：恢复下拉框到当前备份包状态
            self.refresh_zip_list()
            return
        # 若所选包在默认目录内，直接选中对应项；否则塞进下拉框
        idx = self.zip_combo.findData(zip_path)
        if idx < 0:
            self.zip_combo.blockSignals(True)
            self.zip_combo.addItem(os.path.basename(zip_path), userData=zip_path)
            idx = self.zip_combo.count() - 1
            self.zip_combo.blockSignals(False)
        self.zip_combo.setCurrentIndex(idx)
        self.load_backup_zip(zip_path)

    def _cur_progress(self, mode=None):
        restore = mode == "restore" if mode is not None else self._current_page == 1
        return self.progress_restore if restore else self.progress_backup

    def _cur_log(self, mode=None):
        restore = mode == "restore" if mode is not None else self._current_page == 1
        return self.log_box_restore if restore else self.log_box_backup

    def _detect_edge(self, pos):
        m = self.RESIZE_MARGIN
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()
        on_left = x < m
        on_right = x > w - m
        on_top = y < m
        on_bottom = y > h - m
        parts = []
        if on_top: parts.append("top")
        if on_bottom: parts.append("bottom")
        if on_left: parts.append("left")
        if on_right: parts.append("right")
        return "_".join(parts) if parts else None

    _CURSOR_MAP = {
        "left": Qt.CursorShape.SizeHorCursor,
        "right": Qt.CursorShape.SizeHorCursor,
        "top": Qt.CursorShape.SizeVerCursor,
        "bottom": Qt.CursorShape.SizeVerCursor,
        "top_left": Qt.CursorShape.SizeFDiagCursor,
        "bottom_right": Qt.CursorShape.SizeFDiagCursor,
        "top_right": Qt.CursorShape.SizeBDiagCursor,
        "bottom_left": Qt.CursorShape.SizeBDiagCursor,
    }

    def _apply_edge_cursor(self, edge):
        if edge and edge in self._CURSOR_MAP:
            self.setCursor(self._CURSOR_MAP[edge])
        else:
            self.unsetCursor()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            edge = self._detect_edge(event.position().toPoint())
            if edge:
                self._resizing = True
                self._resize_edge = edge
                self._resize_start_pos = event.globalPosition().toPoint()
                self._resize_start_geom = self.geometry()
            else:
                self.dragging = True
                self.drag_start = event.position().toPoint()

    def mouseMoveEvent(self, event):
        if self._resizing:
            self._do_resize(event.globalPosition().toPoint())
        elif self.dragging:
            movement = event.position().toPoint() - self.drag_start
            self.move(self.pos() + movement)
        else:
            edge = self._detect_edge(event.position().toPoint())
            self._apply_edge_cursor(edge)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._resizing:
                self._resizing = False
                self._resize_edge = None
                save_window_size(self.width(), self.height())
            self.dragging = False

    def _do_resize(self, global_pos):
        delta = global_pos - self._resize_start_pos
        geom = QRect(self._resize_start_geom)
        edge = self._resize_edge
        min_w, min_h = self.minimumWidth(), self.minimumHeight()
        if "left" in edge:
            new_left = self._resize_start_geom.left() + delta.x()
            if new_left > geom.right() - min_w + 1:
                new_left = geom.right() - min_w + 1
            geom.setLeft(new_left)
        if "right" in edge:
            new_right = self._resize_start_geom.right() + delta.x()
            if new_right < geom.left() + min_w - 1:
                new_right = geom.left() + min_w - 1
            geom.setRight(new_right)
        if "top" in edge:
            new_top = self._resize_start_geom.top() + delta.y()
            if new_top > geom.bottom() - min_h + 1:
                new_top = geom.bottom() - min_h + 1
            geom.setTop(new_top)
        if "bottom" in edge:
            new_bottom = self._resize_start_geom.bottom() + delta.y()
            if new_bottom < geom.top() + min_h - 1:
                new_bottom = geom.top() + min_h - 1
            geom.setBottom(new_bottom)
        self.setGeometry(geom)

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
            self.flash_status("备份或恢复正在进行，请等待完成后再关闭窗口。")
            return
        save_window_size(self.width(), self.height())
        super().closeEvent(event)

    def refresh_background(self):
        if self.gradient_frame:
            self.gradient_frame.update()

    def show_confirm_dialog(self):
        try:
            dialog = ConfirmDialog(self)
            dialog.exec()
        except Exception as e:
            LOG.error(f"显示确认对话框错误: {e}")
            self.flash_status("无法打开退出确认，窗口保持打开。")

    def hide_to_tray(self):
        if self.tray_icon:
            self.hide()
            self.tray_icon.showMessage(
                "WorkBuddy一键备份",
                "程序已最小化到系统托盘",
                QSystemTrayIcon.MessageIcon.Information,
                2000
            )
        else:
            self.showMinimized()

    def show_normal(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def exit_application(self):
        if self.worker is not None:
            AppDialog.show_warning(self, "任务进行中", "备份或恢复正在进行，请等待完成后再退出。")
            return False
        save_window_size(self.width(), self.height())
        if self.tray_icon:
            self.tray_icon.hide()
        QApplication.quit()
        return True

    def show_settings(self):
        """打开设置：异常必须显式告知用户（不能静默失败）。"""
        try:
            dialog = BackupSettingsDialog(self)
            dialog.settings_saved.connect(self.reload_config)
            dialog.exec()
            # 半透明弹窗关闭后强制重绘，避免主窗口留下残影
            self.repaint()
            QApplication.processEvents()
        except Exception as e:
            LOG.error(f"显示设置对话框错误: {e}", exc_info=True)
            try:
                QMessageBox.critical(
                    self, "设置打开失败",
                    f"无法打开设置窗口：\n{e}\n\n详细信息已写入日志文件。")
            except Exception:
                pass

    def reload_config(self):
        """设置保存后立即生效：刷新引擎、顶部信息卡与备份包列表。"""
        self.cfg = load_backup_config()
        self.engine = BackupEngine(self.cfg)
        self._sync_info_labels()
        self.flash_status(f"设置已生效 · 备份将保存到 {self.engine.get_default_backup_folder()}")
        self.log(f"设置已更新，默认保存位置: {self.engine.get_default_backup_folder()}")
        if self._current_page == 1:
            self.refresh_zip_list()

    def log(self, msg, mode=None):
        box = self._cur_log(mode)
        box.append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        box.verticalScrollBar().setValue(box.verticalScrollBar().maximum())

    def on_worker_log(self, msg):
        if self.worker is not None:
            self.log(msg, self.worker.mode)

    def on_progress(self, current, total):
        if self.worker is None:
            return
        bar = self._cur_progress(self.worker.mode)
        bar.setValue(min(100, int(current * 100 / total)) if total > 0 else 0)

    def on_worker_done(self, ok, msg):
        if self.worker is None:
            return
        mode = self.worker.mode
        self._cur_progress(mode).setValue(100 if ok else 0)
        if ok:
            self.log(f"[完成] {msg}", mode)
            AppDialog.show_success(self, "完成", msg)
            # 任务结束后强制重绘，避免半透明弹窗关闭后主窗口留下残影
            self.repaint()
            QApplication.processEvents()
            if mode == "restore":
                self.refresh_zip_list()     # 仅恢复流程需要刷新备份包列表
                self.flash_status("恢复完成，请重启 WorkBuddy 并登录同一账号")
            self.load_local_sessions()
        else:
            self.log(f"[失败] {msg}", mode)
            AppDialog.show_error(self, "失败", msg)
            self.repaint()

    def _worker_finished(self):
        # done_signal 可能先发出；直到原生 QThread 确实退出才释放引用。
        if self.sender() is self.worker:
            self.worker = None

    def _start_worker(self, worker):
        self.worker = worker
        worker.log_signal.connect(self.on_worker_log)
        worker.progress_signal.connect(self.on_progress)
        worker.done_signal.connect(self.on_worker_done)
        worker.finished.connect(self._worker_finished)
        worker.start()

    def on_backup(self):
        if self.worker is not None:
            AppDialog.show_warning(self, "进行中", "请等待当前任务完成")
            return
        if not os.path.isdir(self.engine.wb_dir) and not os.path.isdir(self.engine.ws_root):
            AppDialog.show_error(
                self, "路径错误",
                f"未找到 WorkBuddy 数据目录：\n{self.engine.wb_dir}\n{self.engine.ws_root}\n\n"
                f"请在「设置」中检查数据路径是否正确。"
            )
            return
        ids = self._checked_ids(self.tree_backup)
        ws = self._ws_names_for(self.tree_backup)
        if not ids:
            AppDialog.show_warning(self, "未选择对话", "请至少勾选一个要备份的对话。")
            return
        if is_workbuddy_running():
            cont = AppDialog.ask_question(
                self, "WorkBuddy 正在运行",
                "检测到 WorkBuddy 正在运行，部分文件可能被占用而跳过。\n\n"
                "建议先完全关闭 WorkBuddy 再备份。\n\n是否仍要继续备份？",
                ok_text="继续备份", cancel_text="取消"
            )
            if not cont:
                return
        folder = self.engine.get_default_backup_folder()
        os.makedirs(folder, exist_ok=True)
        out_path = self.engine.get_next_backup_path()
        tip = f"将备份 {len(ids)} 个对话"
        if ws:
            tip += f"、{len(ws)} 个项目空间"
        tip += f"\n\n输出文件：\n{out_path}\n\n仅筛选对话正文和工作空间。完整数据库索引及配置仍会备份，请勿公开分享 ZIP。\n\n是否继续？"
        if not AppDialog.ask_question(self, "确认备份", tip, ok_text="开始备份", cancel_text="取消"):
            return
        self.progress_backup.setValue(0)
        self.log_box_backup.clear()
        self.log("准备备份...")
        self._start_worker(BackupWorker("backup", self.engine, out_path, ids, ws))

    def on_restore(self):
        if self.worker is not None:
            AppDialog.show_warning(self, "进行中", "请等待当前任务完成")
            return
        if is_workbuddy_running():
            AppDialog.show_error(
                self, "WorkBuddy 正在运行",
                "检测到 WorkBuddy 正在运行，恢复会写入其数据并可能导致损坏。\n\n"
                "请先完全关闭 WorkBuddy，再执行恢复。"
            )
            return
        zip_path = getattr(self, 'restore_zip', '')
        if not zip_path or not os.path.exists(zip_path):
            AppDialog.show_warning(self, "未选择备份包",
                                   "请先点击「选择备份包」，选择一个之前备份的 zip 文件。")
            return
        ids = self._checked_ids(self.tree_restore)
        if not ids:
            AppDialog.show_warning(self, "未选择对话", "请至少勾选一个要恢复的对话。")
            return
        ws = self._ws_names_for(self.tree_restore)
        tip = f"将从备份包恢复 {len(ids)} 个对话"
        if ws:
            tip += f" 及关联的 {len(ws)} 个项目空间。所选项目内同一路径的文件会被替换"
        tip += "。\n\n写入新的对话索引前会保存 .bak 数据库快照。恢复后请重启 WorkBuddy。\n\n是否继续？"
        if not AppDialog.ask_question(self, "确认恢复", tip, ok_text="开始恢复", cancel_text="取消"):
            return
        self.progress_restore.setValue(0)
        self.log_box_restore.clear()
        self.log("准备恢复...")
        self._start_worker(BackupWorker("restore", self.engine, zip_path, ids, ws))


def save_window_size(width, height):
    global WINDOW_WIDTH, WINDOW_HEIGHT
    WINDOW_WIDTH = max(600, width)
    WINDOW_HEIGHT = max(450, height)
    save_config()


def install_chinese_translator(app: QApplication):
    translator = QTranslator()
    loaded = False
    translations_path = ""
    try:
        translations_path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if translator.load("qt_zh_CN", translations_path):
            app.installTranslator(translator)
            loaded = True
    except Exception:
        pass
    if not loaded and translations_path:
        try:
            locale = QLocale(QLocale.Language.Chinese, QLocale.Country.China)
            if translator.load(locale, "qt", "_", translations_path):
                app.installTranslator(translator)
                loaded = True
        except Exception:
            pass
    if not loaded:
        try:
            import PyQt6
            pyqt_dir = os.path.dirname(PyQt6.__file__)
            search_paths = [
                os.path.join(pyqt_dir, "Qt6", "translations"),
                os.path.join(pyqt_dir, "Qt", "translations"),
                os.path.join(os.path.dirname(pyqt_dir), "PyQt6-Qt6", "translations"),
            ]
            for spath in search_paths:
                qm_file = os.path.join(spath, "qt_zh_CN.qm")
                if os.path.exists(qm_file):
                    if translator.load(qm_file):
                        app.installTranslator(translator)
                        loaded = True
                        break
        except Exception:
            pass
    if not loaded:
        LOG.warning("未能加载 Qt 中文翻译文件，颜色对话框可能显示英文")


class UpdateChecker(QThread):
    """后台检查 GitHub 最新 Release，与当前版本比较后发出信号。"""
    found = pyqtSignal(dict)        # 发现新版本：{'tag','name','url'}
    notfound = pyqtSignal(str)      # 已是最新 / 检查失败原因

    def __init__(self, silent=True, parent=None):
        super().__init__(parent)
        self.silent = silent

    def run(self):
        try:
            req = urllib.request.Request(
                f'https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/releases/latest')
            req.add_header('Accept', 'application/vnd.github+json')
            req.add_header('User-Agent', 'WorkBuddyBackup-updater')
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode())
            tag = (d.get('tag_name') or '').lstrip('vV').strip()
            try:
                cur = tuple(int(x) for x in APP_VERSION.split('.'))
                new = tuple(int(x) for x in tag.split('.')) if tag else cur
            except ValueError:
                new, cur = (), tuple(int(x) for x in APP_VERSION.split('.'))
            if new > cur:
                asset_url = ''
                for a in d.get('assets', []):
                    if str(a.get('name', '')).endswith('.exe'):
                        asset_url = a.get('browser_download_url') or ''
                        break
                self.found.emit({
                    'tag': tag,
                    'name': d.get('name') or '',
                    'url': asset_url or d.get('html_url') or PROJECT_URL,
                })
            else:
                self.notfound.emit('当前已是最新版本。')
        except Exception as e:
            self.notfound.emit(f'检查失败（请检查网络）：{e}')


def main():
    try:
        load_config()
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        # 全局禁用焦点虚线框 + 浅色 tooltip（防止系统深色主题弹出黑色提示框）
        app.setStyleSheet("""
            * { outline: none; }
            QPushButton:focus, QCheckBox:focus, QComboBox:focus {
                outline: none; border: none;
            }
            QToolTip {
                background-color: #ffffff; color: #333333;
                border: 1px solid rgba(0,0,0,80); border-radius: 4px;
                padding: 3px 6px; font-size: 11px;
            }
        """)
        install_chinese_translator(app)
        font = QFont()
        font.setFamily("Microsoft YaHei")
        app.setFont(font)
        window = TransparentMacWindow()
        window.show()
        QApplication.processEvents()
        # 主窗口就绪后立即关闭启动画面（onefile 打包时有 splash，脚本模式无此模块）
        try:
            import pyi_splash
            pyi_splash.close()
        except Exception:
            pass
        sys.exit(app.exec())
    except Exception as e:
        LOG.error(f"程序崩溃: {e}", exc_info=True)
        AppDialog.show_error(None, "错误", f"程序发生错误：{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
