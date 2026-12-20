#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Драйвер: джойстик Game Stick (Betop BFM Gamepad, HID 20BC:5500) -> клавиатура и мышь
для Dark Souls Remastered (запуск без Steam).

Что делает программа:
  * читает HID-отчёты донгла 20BC:5500 напрямую (интерфейсы MI_00 и MI_01 — два канала);
  * переводит нажатия кнопок и движение стиков в клавиши/мышь ровно по той раскладке,
    которая сохранена в DarkSoulsKeys.ini игры (%LOCALAPPDATA%\\FromSoftware\\NBGI\\DarkSouls);
  * учитывает переключатель Steam «Использовать раскладку Nintendo» (A<->B, X<->Y);
  * отправляет ввод только когда активно окно DarkSoulsRemastered.exe (настраивается).

Зависимостей нет — только стандартная библиотека Python 3.8+ и ctypes (Windows).
Запуск:  Драйвер.bat   либо   python driver.py
Проверка: python driver.py --check | --test-emit | --selftest | --list
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes as wt
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

APP_NAME = "Драйвер: Betop BFM (Game Stick) -> Dark Souls Remastered"
APP_VERSION = "1.2"

FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
EVENT_LOG_PATH = os.path.join(BASE_DIR, "драйвер.log")

# ---------------------------------------------------------------------------
# Конфигурация по умолчанию
# ---------------------------------------------------------------------------

DEFAULT_CONFIG: Dict[str, Any] = {
    # Режим вывода:
    #   "xinput"   — виртуальный Xbox 360-контроллер: игра видит Betop BFM как обычный XInput-геймпад
    #                (нужен xinput1_3.dll-прокси из папки драйвера; устанавливается в папку игры автоматически);
    #   "keyboard" — эмуляция клавиатуры и мыши по DarkSoulsKeys.ini (прежний режим).
    "mode": "xinput",

    # Steam: «Использовать раскладку Nintendo» (preferences_20bc-5500-78b560b.vdf:
    # reverse_button_diamond_layout_v2 = 1). Меняет местами A<->B и X<->Y.
    "nintendo_layout": True,

    # Отправлять ввод только когда в фокусе окно игры (защита от нажатий на рабочем столе).
    "only_when_target_active": True,
    "target_processes": ["DarkSoulsRemastered.exe"],

    # Режим --with-game (ярлык «с драйвером»): драйвер сам запускает игру после задержки
    # и автоматически завершается, когда игра закрывается.
    "game_exe": "D:\\Game\\DARK SOULS REMASTERED\\DarkSoulsRemastered.exe",
    "game_launch_delay_ms": 2500,

    # Донгл Betop: два HID-интерфейса-геймпада (MI_00 и MI_01 — два канала/джойстика).
    "devices": {"vid": "20BC", "pid": "5500", "interfaces": ["MI_00", "MI_01"]},

    "movement": {
        "deadzone": 0.22,        # мёртвая зона левого стика (0..1)
        # Бег по прямой: боковое отклонение стика игнорируется, пока оно не превысит порог.
        # diagonal_enter = sin(угла): 0.26 ≈ 15° (при большем уклоне включается диагональ);
        # diagonal_keep — порог, при котором уже включённая диагональ ещё держится (0.17 ≈ 10°).
        "diagonal_enter": 0.26,
        "diagonal_keep": 0.17,
    },

    "camera": {
        "deadzone": 0.16,
        "exponent": 1.8,         # >1 — плавнее около центра
        "max_speed_x": 850.0,    # пикселей/с при полном отклонении стика в режиме прицеливания (L2)
        "max_speed_y": 850.0,
        "normal_speed_multiplier": 2.7,  # обычный вид: множитель к скоростям прицеливания (×2.7 = 2295/2295)
        "aim_button": "lt",      # кнопка прицеливания: "lt" (L2), "lb" (L1) или "none" (не менять скорость)
        # Смена цели двойным быстрым «дёргом» правого стика влево/вправо (как правый стик Xbox).
        # Одиночное отклонение стика камеру не дёргает — камера работает плавно, как обычно.
        # Если стик дважды за короткое время быстро отклоняется в одну сторону (с возвратом к центру
        # между дёргами), драйвер один раз добавляет короткий импульс движения мыши.
        "flick_enabled": True,
        "flick_threshold": 0.72,           # |X| правого стика, при котором дёрг считается «быстрым отклонением»
        "flick_burst_px": 340.0,           # импульс движения мыши для переключения цели (за 2 тика ~16 мс)
        "double_flick_window_ms": 500.0,   # окно между двумя дёргами в одну сторону, мс
        "double_flick_quick_ms": 200.0,    # за сколько мс стик должен отклониться от центра до порога, мс
        "smoothing": 0.25,       # сглаживание 0..0.9 (0 — без сглаживания)
        "invert_x": False,
        "invert_y": False,
    },

    # L3 (нажатие левого стика): "walk" — удерживать Alt (медленная ходьба) | "none".
    "l3_action": "walk",

    # Крестовина в меню: "always" — всегда слать ещё и стрелки (в игре они не назначены);
    # "guide" — стрелки только при зажатой кнопке Guide; "off" — не слать.
    "dpad_arrows_mode": "always",

    # Слой меню на кнопке Guide (кнопка с логотипом): Guide+крест = «Назад» (Q),
    # Guide+крестовина = только стрелки, Guide+L1/R1 = Home/End, Guide+L2/R2 = PgUp/PgDn.
    "guide_menu_layer": True,

    "wheel_mod_hold_ms": 60,   # сколько держать Shift после импульса колеса (Shift+колесо)
    "wheel_repeat_ms": 0,      # 0 — одно событие на нажатие; иначе автоповтор при удержании

    # Читать привязки клавиш прямо из DarkSoulsKeys.ini игры.
    "use_darksouls_keyfile": True,
    "darksouls_keys_ini": "",  # пусто = автоопределение

    "log_events": False,       # дублировать события в файл драйвер.log
}

# ---------------------------------------------------------------------------
# Справочники клавиш (DirectInput DIK) и мыши (коды, как в DarkSoulsKeys.ini)
# ---------------------------------------------------------------------------

UNBOUND = 300
MOUSE_LEFT, MOUSE_RIGHT, MOUSE_MIDDLE, MOUSE_X1, MOUSE_X2 = 256, 257, 258, 259, 260
AXIS_LEFT, AXIS_RIGHT, AXIS_UP, AXIS_DOWN = 264, 265, 266, 267
WHEEL_UP, WHEEL_DOWN = 268, 269
MODIFIER_DIKS = {29, 42, 54, 56, 157, 184, 285}  # Ctrl/Shift/Alt (L/R) — для сортировки

DIK_NAMES: Dict[int, str] = {
    1: "Esc", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9", 11: "0",
    12: "-", 13: "=", 14: "Backspace", 15: "Tab", 16: "Q", 17: "W", 18: "E", 19: "R", 20: "T",
    21: "Y", 22: "U", 23: "I", 24: "O", 25: "P", 28: "Enter", 29: "Ctrl", 30: "A", 31: "S",
    32: "D", 33: "F", 34: "G", 35: "H", 36: "J", 37: "K", 38: "L", 42: "Shift", 44: "Z", 45: "X",
    46: "C", 47: "V", 48: "B", 49: "N", 50: "M", 54: "Правый Shift", 56: "Alt", 57: "Пробел",
    58: "CapsLock", 60: "F1", 61: "F2", 62: "F3", 63: "F4", 64: "F5", 65: "F6", 66: "F7",
    67: "F8", 68: "F9", 69: "F10", 70: "F11", 71: "F12",
    157: "Правый Ctrl", 184: "Правый Alt",
    199: "Home", 200: "Стрелка вверх", 201: "PgUp", 203: "Стрелка влево", 205: "Стрелка вправо",
    207: "End", 208: "Стрелка вниз", 209: "PgDn", 210: "Insert", 211: "Delete",
    256: "ЛКМ", 257: "ПКМ", 258: "СКМ", 259: "Mouse4", 260: "Mouse5",
    264: "Мышь влево", 265: "Мышь вправо", 266: "Мышь вверх", 267: "Мышь вниз",
    268: "Колесо вверх", 269: "Колесо вниз",
    300: "—",
}

MOUSE_BUTTON_CODES = {MOUSE_LEFT, MOUSE_RIGHT, MOUSE_MIDDLE, MOUSE_X1, MOUSE_X2}


def key_name(code: Optional[int]) -> str:
    if code is None or code == UNBOUND:
        return "—"
    return DIK_NAMES.get(code, f"DIK_{code}")


# Запасная раскладка (совпадает с текущим DarkSoulsKeys.ini пользователя).
# Используется, только если файл игры не найден: {действие: (код, модификатор)}.
FALLBACK_BINDINGS: Dict[str, Tuple[int, int]] = {
    "ACTION_Move_Forward": (17, 300),
    "ACTION_Move_Back": (31, 300),
    "ACTION_Move_Right": (32, 300),
    "ACTION_Move_Left": (30, 300),
    "ACTION_Move_Shift": (56, 300),
    "ACTION_Camera_Up": (266, 300),
    "ACTION_Camera_Down": (267, 300),
    "ACTION_Camera_Right": (265, 300),
    "ACTION_Camera_Left": (264, 300),
    "ACTION_Camera_Lockon": (16, 300),
    "ACTION_Equip_ChangeRightWep": (268, 42),
    "ACTION_Equip_ChangeLeftWep": (269, 42),
    "ACTION_Equip_ChangeGoods": (269, 300),
    "ACTION_Equip_ChangeMagic": (268, 300),
    "ACTION_Action_RightAction": (256, 300),
    "ACTION_Action_RightSubAction": (256, 42),
    "ACTION_Action_LeftAction": (257, 300),
    "ACTION_Action_LeftSubAction": (257, 42),
    "ACTION_Action_UseGoods": (19, 300),
    "ACTION_Action_BackStep": (57, 300),
    "ACTION_Action_Jump": (57, 300),
    "ACTION_Action_Action": (18, 300),
    "ACTION_Action_ChangeArmStyle": (33, 300),
    "ACTION_MenuDisp_MenuDisp": (1, 300),
    "ACTION_MenuDisp_Gesture": (34, 300),
    "ACTION_MenuCtrl_Up": (200, 300),
    "ACTION_MenuCtrl_Down": (208, 300),
    "ACTION_MenuCtrl_Left": (203, 300),
    "ACTION_MenuCtrl_Right": (205, 300),
    "ACTION_MenuCtrl_Enterv": (18, 300),
    "ACTION_MenuCtrl_Cancel": (16, 300),
    "ACTION_MenuCtrl_Func1": (19, 300),
    "ACTION_MenuCtrl_Func2": (33, 300),
    "ACTION_MenuCtrl_NextMenu": (207, 300),
    "ACTION_MenuCtrl_PrevMenu": (199, 300),
    "ACTION_MenuCtrl_ScrollUp": (201, 300),
    "ACTION_MenuCtrl_ScrollDown": (209, 300),
    "ACTION_MenuCtrl_Explanation": (34, 300),
}


def default_keys_ini_path() -> str:
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "FromSoftware", "NBGI", "DarkSouls", "DarkSoulsKeys.ini")


def parse_darksouls_keys(path: str) -> Dict[str, Tuple[int, int]]:
    """Читает секцию [KEYBOARD_AND_MOUSE] из DarkSoulsKeys.ini -> {ACTION_*: (код, мод)}."""
    raw: Dict[str, int] = {}
    section = ""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith(";") or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip().upper()
                continue
            if section != "KEYBOARD_AND_MOUSE" or "=" not in line:
                continue
            name, value = line.split("=", 1)
            try:
                raw[name.strip()] = int(value.strip())
            except ValueError:
                pass
    out: Dict[str, Tuple[int, int]] = {}
    for name, code in raw.items():
        if name.endswith("_mod") or not name.startswith("ACTION_"):
            continue
        out[name] = (code, raw.get(name + "_mod", UNBOUND))
    return out


# ---------------------------------------------------------------------------
# Привязка: во что превращается действие игры
# ---------------------------------------------------------------------------

@dataclass
class Binding:
    kind: str                 # key | mouse_button | wheel | axis | none
    code: int                 # DIK клавиши / код кнопки мыши / код колеса
    mod: Optional[int] = None  # DIK удерживаемого модификатора (например Shift)
    wheel_delta: int = 0      # +120 / -120

    def text(self) -> str:
        if self.kind == "none":
            return "—"
        if self.kind == "axis":
            return "мышь (камера)"
        if self.kind == "wheel":
            base = "Колесо вверх" if self.wheel_delta > 0 else "Колесо вниз"
        else:
            base = key_name(self.code)
        if self.mod is not None:
            return f"{key_name(self.mod)} + {base}"
        return base


def make_binding(code: int, mod: int) -> Binding:
    m = None if (mod is None or mod in (UNBOUND, 0)) else int(mod)
    code = int(code)
    if code == UNBOUND:
        return Binding("none", code, None)
    if code in MOUSE_BUTTON_CODES:
        return Binding("mouse_button", code, m)
    if code in (WHEEL_UP, WHEEL_DOWN):
        return Binding("wheel", code, m, +120 if code == WHEEL_UP else -120)
    if code in (AXIS_LEFT, AXIS_RIGHT, AXIS_UP, AXIS_DOWN):
        return Binding("axis", code, None)
    if 1 <= code <= 221:
        return Binding("key", code, m)
    return Binding("none", code, None)


# ---------------------------------------------------------------------------
# WinAPI: SendInput, окно в фокусе, горячие клавиши
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120
XBUTTON1 = 0x0001
XBUTTON2 = 0x0002


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.SetConsoleTitleW.argtypes = [wt.LPCWSTR]
kernel32.SetConsoleTitleW.restype = wt.BOOL

user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.MessageBoxW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
user32.MessageBoxW.restype = ctypes.c_int
kernel32.GetConsoleWindow.restype = ctypes.c_void_p
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = ctypes.c_void_p
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
kernel32.Process32FirstW.restype = wt.BOOL
kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
kernel32.Process32NextW.restype = wt.BOOL

TH32CS_SNAPPROCESS = 0x00000002
SW_MINIMIZE = 6
SW_RESTORE = 9
ERROR_ALREADY_EXISTS = 183
SINGLE_INSTANCE_MUTEX = "Local\\DarkSoulsBetopBfmDriver"


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260)]


def running_process_names() -> Set[str]:
    """Множество имён (в нижнем регистре) всех запущенных процессов Windows."""
    names: Set[str] = set()
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return names
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile:
                    names.add(pe.szExeFile.lower())
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return names


def acquire_single_instance() -> Optional[int]:
    """Именованный мьютекс: не даёт запустить два экземпляра драйвера (иначе ввод бы удвоился)."""
    h = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
    if not h:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(h)
        return None
    return h


def show_message(text: str, title: str = "Драйвер Dark Souls", error: bool = False) -> None:
    try:
        user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
    except Exception:
        pass


def minimize_console() -> None:
    try:
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, SW_MINIMIZE)
    except Exception:
        pass


def restore_console() -> None:
    try:
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, SW_RESTORE)
    except Exception:
        pass


kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = ctypes.c_void_p
kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = wt.BOOL

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

BTN_FLAGS = {
    MOUSE_LEFT: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    MOUSE_RIGHT: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    MOUSE_MIDDLE: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    MOUSE_X1: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    MOUSE_X2: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}


def dik_to_scan_ext(dik: int) -> Tuple[int, bool]:
    """DirectInput DIK -> (скан-код AT set 1, расширенный E0)."""
    return (dik & 0x7F, dik >= 0x80)


def input_key(scan: int, ext: bool, up: bool) -> INPUT:
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if ext else 0) | (KEYEVENTF_KEYUP if up else 0)
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(0, scan & 0xFF, flags, 0, 0)
    return inp


def input_mouse(dx: int = 0, dy: int = 0, data: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(int(dx), int(dy), int(data) & 0xFFFFFFFF, flags, 0, 0)
    return inp


def make_press_input(code: int, down: bool) -> INPUT:
    if code in BTN_FLAGS:
        f_down, f_up, data = BTN_FLAGS[code]
        return input_mouse(0, 0, data, f_down if down else f_up)
    scan, ext = dik_to_scan_ext(code)
    return input_key(scan, ext, not down)


class InputSender:
    """Отправляет события в Windows через SendInput."""

    def send(self, events: Sequence[INPUT]) -> int:
        if not events:
            return 0
        arr = (INPUT * len(events))(*events)
        sent = user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
        return int(sent)


# ---------------------------------------------------------------------------
# HID: перечисление и чтение Betop BFM (20BC:5500)
# ---------------------------------------------------------------------------

class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


def _make_guid(text: str) -> GUID:
    import uuid
    u = uuid.UUID(text)
    g = GUID()
    g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
    for i in range(8):
        g.Data4[i] = u.bytes[8 + i]
    return g


GUID_DEVINTERFACE_HID = _make_guid("{4D1E55B2-F16F-11CF-88CB-001111000030}")
DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", GUID), ("Flags", wt.DWORD), ("Reserved", ctypes.c_void_p)]


setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wt.DWORD,
                                                 ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
setupapi.SetupDiEnumDeviceInterfaces.restype = wt.BOOL
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                      ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                                      ctypes.c_void_p]
setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wt.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.restype = wt.BOOL


def enumerate_hid_paths() -> List[str]:
    """Все присутствующие HID-интерфейсы (пути вида \\\\?\\hid#vid_...)."""
    paths: List[str] = []
    devinfo = setupapi.SetupDiGetClassDevsW(ctypes.byref(GUID_DEVINTERFACE_HID), None, None,
                                            DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if not devinfo or devinfo == ctypes.c_void_p(-1).value:
        return paths
    try:
        idx = 0
        is64 = ctypes.sizeof(ctypes.c_void_p) == 8
        while True:
            did = SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(did)
            if not setupapi.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(GUID_DEVINTERFACE_HID), idx,
                                                        ctypes.byref(did)):
                break
            idx += 1
            need = wt.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(did), None, 0, ctypes.byref(need), None)
            if need.value <= 0:
                continue
            buf = ctypes.create_string_buffer(need.value)
            ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0] = 8 if is64 else 6
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(did), buf, need.value,
                                                             ctypes.byref(need), None):
                continue
            paths.append(ctypes.wstring_at(ctypes.addressof(buf) + (4 if is64 else 6)))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(devinfo)
    return paths


def find_gamepad_paths(vid: str, pid: str, interfaces: Sequence[str]) -> List[str]:
    """Пути HID-интерфейсов геймпадов нужного донгла (MI_00 / MI_01, без коллекций MI_02)."""
    needle = f"vid_{vid.lower()}&pid_{pid.lower()}"
    wanted = {"&" + i.lower() + "#" for i in interfaces}
    out: List[str] = []
    for path in enumerate_hid_paths():
        low = path.lower()
        if needle not in low or "&col" in low:
            continue
        if wanted and not any(w in low for w in wanted):
            continue
        out.append(path)
    return out


GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_IO_PENDING = 997


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                ("Offset", wt.DWORD), ("OffsetHigh", wt.DWORD), ("hEvent", ctypes.c_void_p)]


kernel32.CreateFileW.restype = ctypes.c_void_p
kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
kernel32.CreateEventW.restype = ctypes.c_void_p
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
kernel32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED)]
kernel32.ReadFile.restype = wt.BOOL
kernel32.GetOverlappedResult.argtypes = [ctypes.c_void_p, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(wt.DWORD), wt.BOOL]
kernel32.GetOverlappedResult.restype = wt.BOOL
kernel32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.POINTER(OVERLAPPED)]
kernel32.CancelIoEx.restype = wt.BOOL
kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wt.DWORD]
kernel32.WaitForSingleObject.restype = wt.DWORD
kernel32.WaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.POINTER(ctypes.c_void_p), wt.BOOL, wt.DWORD]
kernel32.WaitForMultipleObjects.restype = wt.DWORD


@dataclass
class DeviceState:
    buttons: int = 0   # 15 бит: b0..b14 (физические индексы SDL/Steam)
    hat: int = 15      # 0=вверх, 2=вправо, 4=вниз, 6=влево, 15=центр
    lx: int = 128      # левый стик X: 0=влево .. 128 .. 255=вправо
    ly: int = 128      # левый стик Y: 0=вверх .. 128 .. 255=вниз
    rx: int = 128      # правый стик X: 0=влево .. 128 .. 255=вправо
    ry: int = 128      # правый стик Y: 0=вверх .. 128 .. 255=вниз


def decode_report(report: bytes) -> Optional[DeviceState]:
    """
    Разбор 10-байтового HID-отчёта Betop BFM (20BC:5500), проверено на живом устройстве:
      [0] Report ID (0)
      [1] биты 0..7  — кнопки b0..b7  (b0=крест, b1=круг, b3=квадрат, b4=треугольник,
                                        b6=L1, b7=R1)
      [2] биты 0..6  — кнопки b8..b14 (b8=L2, b9=R2, b10=Select, b11=Start, b12=Guide,
                                        b13=L3, b14=R3)
      [3] Hat (0=вверх, 2=вправо, 4=вниз, 6=влево, 15=центр)
      [4] левый стик X   [5] левый стик Y   [6] правый стик X   [7] правый стик Y
      [8],[9] — служебные оси HID (0xC5/0xC4), всегда 0
    """
    if len(report) == 10:
        payload = report[1:10]
    elif len(report) == 9:
        payload = report[0:9]
    else:
        return None
    buttons = payload[0] | ((payload[1] & 0x7F) << 8)
    return DeviceState(buttons=buttons, hat=payload[2] & 0x0F,
                       lx=payload[3], ly=payload[4], rx=payload[5], ry=payload[6])


class HidGamepad:
    """Один HID-интерфейс геймпада (MI_00 или MI_01), асинхронное чтение."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.tag = "?"
        low = path.lower()
        for part in ("mi_00", "mi_01", "mi_02"):
            if "&" + part + "#" in low:
                self.tag = part.upper()
                break
        self.handle: Optional[int] = None
        self.event: Optional[int] = None
        self.overlapped: Optional[OVERLAPPED] = None
        self.buf: Optional[Any] = None
        self.pending = False
        self.state = DeviceState()
        self.failed = False
        self.last_data_time = 0.0
        self.report_count = 0

    def open(self) -> bool:
        h = kernel32.CreateFileW(self.path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                                 OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if h == INVALID_HANDLE_VALUE or not h:
            return False
        ev = kernel32.CreateEventW(None, True, False, None)
        if not ev:
            kernel32.CloseHandle(h)
            return False
        self.handle = h
        self.event = ev
        self.overlapped = OVERLAPPED()
        self.overlapped.hEvent = ev
        self.buf = (ctypes.c_ubyte * 64)()
        self.pending = False
        self.failed = False
        self.state = DeviceState()
        return self._arm()

    def _arm(self) -> bool:
        if not self.handle:
            return False
        for _ in range(4):
            ok = kernel32.ReadFile(self.handle, self.buf, 64, None, ctypes.byref(self.overlapped))
            if ok:
                # Операция завершилась синхронно: событие может не сигнализироваться.
                n = wt.DWORD(0)
                kernel32.GetOverlappedResult(self.handle, ctypes.byref(self.overlapped), ctypes.byref(n), False)
                if not self._accept(n.value):
                    self.failed = True
                    return False
                continue
            err = ctypes.get_last_error()
            if err == ERROR_IO_PENDING:
                self.pending = True
                return True
            self.failed = True
            return False
        # Устройство сыплет отчётами без остановки — оставляем ожидание асинхронным.
        self.pending = True
        return True

    def _accept(self, nbytes: int) -> bool:
        if nbytes < 9:
            return False
        st = decode_report(bytes(self.buf[:nbytes]))
        if st is None:
            return False
        self.state = st
        self.report_count += 1
        self.last_data_time = time.perf_counter()
        return True

    def poll(self) -> bool:
        """Если отчёт готов — разобрать и перевооружить чтение. Возвращает True при новом отчёте."""
        if not self.handle or not self.pending or self.failed:
            return False
        if kernel32.WaitForSingleObject(self.event, 0) != 0:
            return False
        n = wt.DWORD(0)
        ok = kernel32.GetOverlappedResult(self.handle, ctypes.byref(self.overlapped), ctypes.byref(n), False)
        self.pending = False
        if not ok or not self._accept(n.value):
            self.failed = True
            return False
        if not self._arm():
            self.failed = True
        return True

    def close(self) -> None:
        try:
            if self.handle:
                if self.overlapped is not None:
                    kernel32.CancelIoEx(self.handle, ctypes.byref(self.overlapped))
                kernel32.CloseHandle(self.handle)
        except Exception:
            pass
        try:
            if self.event:
                kernel32.CloseHandle(self.event)
        except Exception:
            pass
        self.handle = None
        self.event = None
        self.overlapped = None
        self.pending = False


class HidManager:
    """Следит за интерфейсами донгла, читает отчёты и объединяет состояние двух каналов."""

    def __init__(self, vid: str, pid: str, interfaces: Sequence[str]) -> None:
        self.vid = vid
        self.pid = pid
        self.interfaces = list(interfaces)
        self.devices: Dict[str, HidGamepad] = {}
        self.next_rescan = 0.0

    def rescan(self) -> None:
        paths = find_gamepad_paths(self.vid, self.pid, self.interfaces)
        present = set(paths)
        for path in list(self.devices.keys()):
            if path not in present:
                self.devices.pop(path).close()
        for path in paths:
            if path in self.devices:
                continue
            dev = HidGamepad(path)
            if dev.open():
                self.devices[path] = dev
        self.next_rescan = time.perf_counter() + 1.0

    def pump(self, timeout_s: float) -> None:
        now = time.perf_counter()
        if now >= self.next_rescan:
            self.rescan()
            now = time.perf_counter()
        devices = [d for d in self.devices.values() if d.handle and not d.failed]
        if not devices:
            time.sleep(max(0.0, min(timeout_s, 0.02)))
            return
        handles = (ctypes.c_void_p * len(devices))(*[d.event for d in devices])
        ms = int(max(0.0, min(timeout_s, 0.05)) * 1000)
        kernel32.WaitForMultipleObjects(len(devices), handles, False, ms)
        for path, dev in list(self.devices.items()):
            dev.poll()
            if dev.failed:
                dev.close()
                self.devices.pop(path, None)
                self.next_rescan = min(self.next_rescan, time.perf_counter() + 0.25)

    @property
    def connected(self) -> int:
        return sum(1 for d in self.devices.values() if d.handle and not d.failed)

    def combined_state(self) -> DeviceState:
        # Сторож: если интерфейс молчит дольше HID_STALE_S (потеря связи с беспроводным джойстиком),
        # его последнее состояние не удерживаем — иначе стик/кнопка могут «залипнуть» (например,
        # бесконечная прокрутка вниз в меню). Такие данные считаются нейтральными до новых отчётов.
        now = time.perf_counter()
        live = [d.state for d in self.devices.values()
                if d.handle and not d.failed and (now - d.last_data_time) <= HID_STALE_S]
        if not live:
            return DeviceState()
        if len(live) == 1:
            return live[0]
        buttons = 0
        hat = 15
        out = DeviceState()
        for st in live:
            buttons |= st.buttons
            if hat in (8, 15) and st.hat not in (8, 15):
                hat = st.hat
        out.buttons = buttons
        out.hat = hat
        for axis in ("lx", "ly", "rx", "ry"):
            best = 128
            for st in live:
                v = getattr(st, axis)
                if abs(v - 128) > abs(best - 128):
                    best = v
            setattr(out, axis, best)
        return out

    def close(self) -> None:
        for dev in self.devices.values():
            dev.close()
        self.devices.clear()


# ---------------------------------------------------------------------------
# Ввод с джойстика: физические кнопки -> логические (Xbox/DS) с учётом Nintendo layout
# ---------------------------------------------------------------------------

# Физические индексы кнопок из SDL-маппинга Steam (config.vdf):
#   a:b0, b:b1, x:b3, y:b4, leftshoulder:b6, rightshoulder:b7, lefttrigger:b8,
#   righttrigger:b9, back:b10, start:b11, guide:b12, leftstick:b13, rightstick:b14
PHYS_BITS: Dict[str, int] = {
    "a": 0, "b": 1, "x": 3, "y": 4, "lb": 6, "rb": 7, "lt": 8, "rt": 9,
    "back": 10, "start": 11, "guide": 12, "ls": 13, "rs": 14,
}

PHYS_BYTE0_NAMES = {0: "Крест (низ, b0)", 1: "Круг (право, b1)", 3: "Квадрат (лево, b3)", 4: "Треугольник (верх, b4)",
                    6: "L1 (b6)", 7: "R1 (b7)"}
PHYS_BYTE1_NAMES = {0: "L2 (b8)", 1: "R2 (b9)", 2: "Select (b10)", 3: "Start (b11)", 4: "Guide (b12)",
                    5: "L3 (b13)", 6: "R3 (b14)"}


def physical_button_names(buttons: int) -> List[str]:
    names: List[str] = []
    for bit, name in PHYS_BYTE0_NAMES.items():
        if buttons & (1 << bit):
            names.append(name)
    for bit, name in PHYS_BYTE1_NAMES.items():
        if buttons & (1 << (bit + 8)):
            names.append(name)
    return names


def logical_controls(pad: DeviceState, nintendo_layout: bool) -> Tuple[Dict[str, bool], Dict[str, str]]:
    """Возвращает логические кнопки (A/B/X/Y как в Steam с учётом Nintendo layout) и подписи физ. кнопок."""
    phys = {name: bool(pad.buttons & (1 << bit)) for name, bit in PHYS_BITS.items()}
    if nintendo_layout:
        # Steam: «Использовать раскладку Nintendo» меняет местами A<->B и X<->Y.
        # Физ. крест (b0) становится B, круг (b1) — A, квадрат (b3) — Y, треугольник (b4) — X.
        ctrl = {"a": phys["b"], "b": phys["a"], "x": phys["y"], "y": phys["x"]}
        src = {"a": "Круг", "b": "Крест", "x": "Треугольник", "y": "Квадрат"}
    else:
        ctrl = {"a": phys["a"], "b": phys["b"], "x": phys["x"], "y": phys["y"]}
        src = {"a": "Крест", "b": "Круг", "x": "Квадрат", "y": "Треугольник"}
    for name in ("lb", "rb", "lt", "rt", "back", "start", "guide", "ls", "rs"):
        ctrl[name] = phys[name]
    labels = {"a": "A", "b": "B", "x": "X", "y": "Y", "lb": "L1", "rb": "R1", "lt": "L2", "rt": "R2",
              "back": "Select", "start": "Start", "guide": "Guide", "ls": "L3", "rs": "R3"}
    display = {name: (src[name] if name in src else labels[name]) for name in ctrl}
    return ctrl, display


def hat_directions(hat: int) -> Tuple[bool, bool, bool, bool]:
    """(вверх, вниз, влево, вправо) по значению Hat."""
    if hat > 7:
        return (False, False, False, False)
    return (hat in (0, 1, 7), hat in (3, 4, 5), hat in (5, 6, 7), hat in (1, 2, 3))


# ---------------------------------------------------------------------------
# Основная логика драйвера
# ---------------------------------------------------------------------------

def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


class Driver:
    """Преобразует состояние джойстика в события клавиатуры/мыши."""

    def __init__(self, cfg: Dict[str, Any], bindings: Dict[str, Tuple[int, int]],
                 sender: Optional[InputSender] = None, logger: Optional[Any] = None) -> None:
        self.cfg = cfg
        self.sender = sender or InputSender()
        self.logger = logger
        self.set_bindings(bindings)
        self.active_pressables: Set[int] = set()   # DIK-коды, которые сейчас "зажаты" драйвером
        self.active_mods: Set[int] = set()         # какие из них — модификаторы (Shift/Alt из _mod)
        self.mod_hold_until: Dict[int, float] = {}
        self.action_prev: Dict[str, bool] = {}
        self.wheel_last_pulse: Dict[str, float] = {}
        self.move_dirs = [False, False, False, False]  # up, down, left, right (с гистерезисом)
        self.cam_sx = 0.0
        self.cam_sy = 0.0
        self.cam_acc_x = 0.0
        self.cam_acc_y = 0.0
        self.flick_pending = 0.0            # остаток импульса «взмаха» мышью, пиксели
        self.flick_low_time: Optional[float] = None  # когда правый стик последний раз был у центра
        self.flick_armed = True             # готов ли стик к новому дёргу (нужно вернуть к центру)
        self.flick_last_dir = 0             # направление первого дёрга в паре (+1 вправо / -1 влево / 0 нет)
        self.flick_last_time = -1e9         # время первого дёрга в паре
        self.log_state: Dict[str, bool] = {}
        self.guide_layer_active = False

    def set_bindings(self, bindings: Dict[str, Tuple[int, int]]) -> None:
        self.raw_bindings = dict(bindings)
        self.bindings: Dict[str, Binding] = {k: make_binding(c, m) for k, (c, m) in bindings.items()}

    def binding(self, action: str) -> Binding:
        return self.bindings.get(action, Binding("none", UNBOUND, None))

    def binding_text(self, action: str) -> str:
        return self.binding(action).text()

    # ----- вывод -----

    def send_inputs(self, events: List[INPUT]) -> None:
        if events:
            self.sender.send(events)

    def release_all(self) -> None:
        """Отпустить всё, что было зажато драйвером (при выходе/потере фокуса/паузе)."""
        events: List[INPUT] = []
        up_nonmods = sorted(c for c in self.active_pressables if c not in self.active_mods)
        up_mods = sorted(c for c in self.active_pressables if c in self.active_mods)
        for code in up_nonmods:
            events.append(make_press_input(code, False))
        for code in reversed(up_mods):
            events.append(make_press_input(code, False))
        self.send_inputs(events)
        self.active_pressables.clear()
        self.active_mods.clear()
        self.mod_hold_until.clear()

    def _reset_dynamic(self) -> None:
        self.action_prev.clear()
        self.wheel_last_pulse.clear()
        self.move_dirs = [False, False, False, False]
        self.cam_sx = self.cam_sy = 0.0
        self.cam_acc_x = self.cam_acc_y = 0.0
        self.flick_pending = 0.0
        self.flick_low_time = None
        self.flick_armed = True
        self.flick_last_dir = 0
        self.flick_last_time = -1e9

    # ----- стики -----

    def _movement_directions(self, pad: DeviceState) -> Tuple[bool, bool, bool, bool]:
        """
        8 направлений с защитой от случайного подруливания при беге по прямой.
        Основное направление (по большей оси) включается сразу; второе (боковое) — только если
        стик заметно отклонён в сторону (|компонента| > diagonal_enter). Если диагональ уже
        включена, она держится до diagonal_keep (гистерезис), поэтому не «дребезжит».
        """
        mcfg = self.cfg.get("movement", {})
        dz = float(mcfg.get("deadzone", 0.22))
        enter = clamp(float(mcfg.get("diagonal_enter", 0.58)), 0.05, 0.99)
        keep = clamp(float(mcfg.get("diagonal_keep", 0.42)), 0.0, enter)
        nx = clamp((pad.lx - 128) / 127.0, -1.0, 1.0)
        ny = clamp((pad.ly - 128) / 127.0, -1.0, 1.0)  # +1 = вниз
        mag = math.hypot(nx, ny)
        if mag <= dz:
            return (False, False, False, False)
        ux, uy = nx / mag, ny / mag
        prev_up, prev_down, prev_left, prev_right = self.move_dirs
        ax, ay = abs(ux), abs(uy)
        up = down = left = right = False
        if ax >= ay:
            # Горизонталь — основное направление; вертикаль добавляется только при явном уклоне.
            right = ux > 0
            left = not right
            if uy < 0:
                up = (ay > enter) or (prev_up and ay > keep)
            else:
                down = (ay > enter) or (prev_down and ay > keep)
        else:
            # Вертикаль — основное направление (бег вперёд/назад); вбок — только при явном уклоне.
            up = uy < 0
            down = not up
            if ux > 0:
                right = (ax > enter) or (prev_right and ax > keep)
            else:
                left = (ax > enter) or (prev_left and ax > keep)
        return (up, down, left, right)

    def _aim_button(self) -> str:
        """Кнопка, удержание которой включает режим прицеливания: lt (L2), lb (L1) или none."""
        raw = str(self.cfg.get("camera", {}).get("aim_button", "lt") or "").strip().lower()
        if raw in ("lt", "l2"):
            return "lt"
        if raw in ("lb", "l1"):
            return "lb"
        return "none"

    def _is_aiming(self, ctrl: Dict[str, bool]) -> bool:
        btn = self._aim_button()
        return bool(ctrl.get(btn, False)) if btn != "none" else False

    def _camera_delta(self, pad: DeviceState, dt: float, aiming: bool = False,
                      now: Optional[float] = None) -> Tuple[int, int]:
        ccfg = self.cfg.get("camera", {})
        dz = float(ccfg.get("deadzone", 0.16))
        exponent = float(ccfg.get("exponent", 1.8))
        max_x = float(ccfg.get("max_speed_x", 1100.0))
        max_y = float(ccfg.get("max_speed_y", 750.0))
        # В обычном виде камера быстрее; при прицеливании (удерживается L2) — базовые скорости.
        if not aiming:
            mult = max(0.1, float(ccfg.get("normal_speed_multiplier", 2.0)))
            max_x *= mult
            max_y *= mult
        smoothing = clamp(float(ccfg.get("smoothing", 0.25)), 0.0, 0.95)
        nx = clamp((pad.rx - 128) / 127.0, -1.0, 1.0)   # +1 = вправо
        ny = clamp((pad.ry - 128) / 127.0, -1.0, 1.0)   # +1 = вниз

        # --- смена цели двойным быстрым «дёргом» правого стика влево/вправо ---
        # Одиночное отклонение стика камеру не дёргает: она работает плавно, как обычно.
        # Если стик дважды за короткое время быстро отклоняется в одну и ту же сторону
        # (между дёргами возвращаясь к центру), драйвер один раз добавляет короткий импульс
        # движения мыши — в захвате цели Dark Souls переключает цель (как правый стик Xbox).
        flick_thr = clamp(float(ccfg.get("flick_threshold", 0.72)), 0.2, 0.99)
        flick_burst = max(0.0, float(ccfg.get("flick_burst_px", 340.0)))
        df_window = max(0.05, float(ccfg.get("double_flick_window_ms", 500.0)) / 1000.0)
        df_quick = max(0.02, float(ccfg.get("double_flick_quick_ms", 200.0)) / 1000.0)
        center_eps = 0.25
        flick_triggered = False
        if ccfg.get("flick_enabled", True) and flick_burst > 0.0 and now is not None:
            if self.flick_last_dir != 0 and now - self.flick_last_time > df_window:
                self.flick_last_dir = 0
            if abs(nx) < center_eps:
                self.flick_armed = True
                self.flick_low_time = now
            elif aiming:
                self.flick_armed = False          # в прицеливании смена цели не нужна
            elif (self.flick_armed and abs(nx) >= flick_thr and abs(nx) > abs(ny)
                  and self.flick_low_time is not None
                  and 0.0 <= now - self.flick_low_time <= df_quick):
                direction = 1 if nx > 0 else -1
                self.flick_armed = False
                self.flick_low_time = None
                if self.flick_last_dir == direction and now - self.flick_last_time <= df_window:
                    # второй быстрый дёрг в ту же сторону — переключаем цель
                    self.flick_pending += flick_burst * direction
                    self.flick_last_dir = 0
                    self.flick_last_time = now
                    flick_triggered = True
                else:
                    self.flick_last_dir = direction
                    self.flick_last_time = now
        else:
            self.flick_pending = 0.0

        mag = math.hypot(nx, ny)
        if mag <= dz:
            tx = ty = 0.0
        else:
            m2 = min(1.0, (mag - dz) / (1.0 - dz))
            scale = (m2 ** max(exponent, 0.1)) / mag
            tx, ty = nx * scale, ny * scale
        if ccfg.get("invert_x", False):
            tx = -tx
        if ccfg.get("invert_y", False):
            ty = -ty
        self.cam_sx = self.cam_sx * smoothing + tx * (1.0 - smoothing)
        self.cam_sy = self.cam_sy * smoothing + ty * (1.0 - smoothing)
        self.cam_acc_x += self.cam_sx * max_x * dt
        self.cam_acc_y += self.cam_sy * max_y * dt
        if self.flick_pending:
            # Импульс растягивается ровно на 2 тика (~16 мс): половина в тике срабатывания,
            # половина — в следующем.
            chunk = self.flick_pending * 0.5 if flick_triggered else self.flick_pending
            self.cam_acc_x += chunk
            self.flick_pending -= chunk
        dx = int(self.cam_acc_x)
        dy = int(self.cam_acc_y)
        self.cam_acc_x -= dx
        self.cam_acc_y -= dy
        return (dx, dy)

    # ----- основной тик -----

    def tick(self, pad: DeviceState, active: bool, now: float, dt: float) -> List[INPUT]:
        desired_keys: Set[int] = set()
        desired_mouse: Set[int] = set()
        desired_mods: Set[int] = set()
        wheel_pulses: List[int] = []
        current_actions: Dict[str, bool] = {}

        if active:
            cfg = self.cfg
            nintendo = bool(cfg.get("nintendo_layout", True))
            ctrl, display = logical_controls(pad, nintendo)
            hat_u, hat_d, hat_l, hat_r = hat_directions(pad.hat)
            guide_layer = bool(cfg.get("guide_menu_layer", True)) and ctrl["guide"]
            self.guide_layer_active = guide_layer
            hold_s = max(0, int(cfg.get("wheel_mod_hold_ms", 60))) / 1000.0
            repeat_s = max(0, int(cfg.get("wheel_repeat_ms", 0))) / 1000.0

            # Если игрок уже нажал обычную атаку/блок (без Shift), не даём «хвосту» Shift
            # от колеса превратить её в тяжёлую атаку/парирование.
            if (ctrl["rb"] and not ctrl["rt"]) or (ctrl["lb"] and not ctrl["lt"]):
                for mod in {self.binding("ACTION_Action_RightSubAction").mod,
                            self.binding("ACTION_Action_LeftSubAction").mod}:
                    if mod is not None:
                        self.mod_hold_until.pop(mod, None)

            def apply(action: str, held: bool) -> None:
                if held:
                    current_actions[action] = True
                b = self.binding(action)
                if not held or b.kind == "none" or b.kind == "axis":
                    return
                if b.kind == "key":
                    desired_keys.add(b.code)
                    if b.mod is not None:
                        desired_mods.add(b.mod)
                elif b.kind == "mouse_button":
                    desired_mouse.add(b.code)
                    if b.mod is not None:
                        desired_mods.add(b.mod)
                elif b.kind == "wheel":
                    was = self.action_prev.get(action, False)
                    if not was:
                        wheel_pulses.append(b.wheel_delta)
                        self.wheel_last_pulse[action] = now
                        if b.mod is not None:
                            self.mod_hold_until[b.mod] = max(self.mod_hold_until.get(b.mod, 0.0), now + hold_s)
                    elif repeat_s > 0 and now - self.wheel_last_pulse.get(action, 0.0) >= repeat_s:
                        wheel_pulses.append(b.wheel_delta)
                        self.wheel_last_pulse[action] = now
                        if b.mod is not None:
                            self.mod_hold_until[b.mod] = max(self.mod_hold_until.get(b.mod, 0.0), now + hold_s)
                    if b.mod is not None and now < self.mod_hold_until.get(b.mod, 0.0):
                        desired_mods.add(b.mod)

            # --- движение (левый стик) ---
            dirs = self._movement_directions(pad)
            self.move_dirs = list(dirs)
            for flag, action in zip(dirs, ("ACTION_Move_Forward", "ACTION_Move_Back",
                                           "ACTION_Move_Left", "ACTION_Move_Right")):
                apply(action, flag)

            # --- L3: удерживать Alt (медленная ходьба) ---
            if cfg.get("l3_action", "walk") == "walk":
                apply("ACTION_Move_Shift", ctrl["ls"])

            if guide_layer:
                # Слой меню на кнопке Guide (логотип)
                apply("ACTION_MenuCtrl_Up", hat_u)
                apply("ACTION_MenuCtrl_Down", hat_d)
                apply("ACTION_MenuCtrl_Left", hat_l)
                apply("ACTION_MenuCtrl_Right", hat_r)
                apply("ACTION_MenuCtrl_Enterv", ctrl["a"])
                apply("ACTION_MenuCtrl_Cancel", ctrl["b"] or ctrl["rs"])
                apply("ACTION_MenuCtrl_Func1", ctrl["x"])
                apply("ACTION_MenuCtrl_Func2", ctrl["y"])
                apply("ACTION_MenuCtrl_PrevMenu", ctrl["lb"])
                apply("ACTION_MenuCtrl_NextMenu", ctrl["rb"])
                apply("ACTION_MenuCtrl_ScrollUp", ctrl["lt"])
                apply("ACTION_MenuCtrl_ScrollDown", ctrl["rt"])
                apply("ACTION_MenuCtrl_Explanation", ctrl["back"])
                apply("ACTION_MenuDisp_MenuDisp", ctrl["start"])
            else:
                # --- лицо и бамперы (логика Xbox-контроллера в Dark Souls) ---
                apply("ACTION_Action_Action", ctrl["a"])            # A: взаимодействие / подтвердить
                apply("ACTION_Action_BackStep", ctrl["b"])          # B: кувырок/бег/шаг назад
                apply("ACTION_Action_UseGoods", ctrl["x"])          # X: использовать предмет
                apply("ACTION_Action_ChangeArmStyle", ctrl["y"])    # Y: двуручный хват
                apply("ACTION_Action_LeftAction", ctrl["lb"])       # LB: блок (левая рука)
                apply("ACTION_Action_RightAction", ctrl["rb"])      # RB: быстрая атака
                apply("ACTION_Action_LeftSubAction", ctrl["lt"])    # LT: парирование
                apply("ACTION_Action_RightSubAction", ctrl["rt"])   # RT: тяжёлая атака
                apply("ACTION_MenuDisp_Gesture", ctrl["back"])      # Select: жесты
                apply("ACTION_MenuDisp_MenuDisp", ctrl["start"])    # Start: меню
                apply("ACTION_Camera_Lockon", ctrl["rs"])           # R3: захват цели
                # --- крестовина: смена заклинания/предмета/оружия ---
                apply("ACTION_Equip_ChangeMagic", hat_u)
                apply("ACTION_Equip_ChangeGoods", hat_d)
                apply("ACTION_Equip_ChangeLeftWep", hat_l)
                apply("ACTION_Equip_ChangeRightWep", hat_r)
                if cfg.get("dpad_arrows_mode", "always") == "always":
                    apply("ACTION_MenuCtrl_Up", hat_u)
                    apply("ACTION_MenuCtrl_Down", hat_d)
                    # Влево/вправо: если смена оружия использует модификатор (Shift+колесо),
                    # стрелку шлём только после отпускания Shift — иначе в меню сочетание
                    # Shift+стрелка не совпадёт с привязкой «стрелка без модификатора».
                    for held, game_action, arrow_action in (
                            (hat_l, "ACTION_Equip_ChangeLeftWep", "ACTION_MenuCtrl_Left"),
                            (hat_r, "ACTION_Equip_ChangeRightWep", "ACTION_MenuCtrl_Right")):
                        b = self.binding(game_action)
                        if b.kind == "wheel" and b.mod is not None:
                            if held and now >= self.mod_hold_until.get(b.mod, 0.0):
                                apply(arrow_action, True)
                        else:
                            apply(arrow_action, held)

            # --- удерживаем модификаторы после импульса колеса ---
            for mod, expiry in list(self.mod_hold_until.items()):
                if now < expiry:
                    desired_mods.add(mod)
                else:
                    del self.mod_hold_until[mod]

            # --- сбрасываем действия, которые больше не удерживаются ---
            for action in list(self.action_prev.keys()):
                if action not in current_actions:
                    self.action_prev[action] = False
            self.action_prev.update(current_actions)

            dx, dy = self._camera_delta(pad, dt, self._is_aiming(ctrl), now)
        else:
            self.guide_layer_active = False
            self._reset_dynamic()
            dx = dy = 0

        events = self._emit(desired_keys, desired_mouse, desired_mods, wheel_pulses, dx, dy)
        if self.logger is not None and active:
            self._log_transitions(pad, ctrl, display, dirs)
        return events

    def _emit(self, desired_keys: Set[int], desired_mouse: Set[int], desired_mods: Set[int],
              wheel_pulses: Sequence[int], dx: int, dy: int) -> List[INPUT]:
        mods = set(desired_mods)
        keys = set(desired_keys) - mods
        mouse = set(desired_mouse) - mods
        desired = mods | keys | mouse
        active = self.active_pressables

        down_mods = sorted(mods - active)
        down_keys = sorted((keys | mouse) - active)
        up_all = active - desired
        up_mods = sorted((self.active_mods - mods) & up_all)
        up_nonmods = sorted(up_all - set(up_mods))

        events: List[INPUT] = []
        # Если в одном тике модификатор отпускается, а обычная клавиша/кнопка мыши нажимается
        # (например, после Shift+колесо сразу нажали R1 или пришла отложенная стрелка),
        # сначала отпускаем модификатор — иначе игра увидит Shift+ЛКМ (тяжёлая атака)
        # или Shift+стрелку вместо обычных действий.
        if down_keys and up_mods:
            for code in sorted(up_mods):
                events.append(make_press_input(code, False))
            up_mods_last: List[int] = []
        else:
            up_mods_last = sorted(up_mods, reverse=True)
        for code in down_mods:
            events.append(make_press_input(code, True))
        for code in down_keys:
            events.append(make_press_input(code, True))
        for delta in wheel_pulses:
            events.append(input_mouse(0, 0, delta, MOUSEEVENTF_WHEEL))
        for code in up_nonmods:
            events.append(make_press_input(code, False))
        for code in up_mods_last:
            events.append(make_press_input(code, False))
        if dx or dy:
            events.append(input_mouse(dx, dy, 0, MOUSEEVENTF_MOVE))

        self.send_inputs(events)
        self.active_pressables = desired
        self.active_mods = mods
        return events

    # ----- журнал событий -----

    def _log_transitions(self, pad: DeviceState, ctrl: Dict[str, bool], display: Dict[str, str],
                         dirs: Tuple[bool, bool, bool, bool]) -> None:
        gl = self.guide_layer_active

        def msg(name: str) -> str:
            if name == "a":
                return (f"{display['a']} -> {self.binding_text('ACTION_MenuCtrl_Enterv')}" if gl
                        else f"{display['a']} -> {self.binding_text('ACTION_Action_Action')} (действие / подтвердить)")
            if name == "b":
                return (f"{display['b']} -> {self.binding_text('ACTION_MenuCtrl_Cancel')} (назад)" if gl
                        else f"{display['b']} -> {self.binding_text('ACTION_Action_BackStep')} (кувырок / бег)")
            if name == "x":
                return (f"{display['x']} -> {self.binding_text('ACTION_MenuCtrl_Func1')}" if gl
                        else f"{display['x']} -> {self.binding_text('ACTION_Action_UseGoods')} (использовать предмет)")
            if name == "y":
                return (f"{display['y']} -> {self.binding_text('ACTION_MenuCtrl_Func2')}" if gl
                        else f"{display['y']} -> {self.binding_text('ACTION_Action_ChangeArmStyle')} (двуручный хват)")
            table = {
                "lb": ("ACTION_MenuCtrl_PrevMenu", "ACTION_Action_LeftAction", "блок"),
                "rb": ("ACTION_MenuCtrl_NextMenu", "ACTION_Action_RightAction", "быстрая атака"),
                "lt": ("ACTION_MenuCtrl_ScrollUp", "ACTION_Action_LeftSubAction", "парирование / прицеливание (лук, арбалет)"),
                "rt": ("ACTION_MenuCtrl_ScrollDown", "ACTION_Action_RightSubAction", "тяжёлая атака"),
                "rs": ("ACTION_MenuCtrl_Cancel", "ACTION_Camera_Lockon", "захват цели"),
                "back": ("ACTION_MenuCtrl_Explanation", "ACTION_MenuDisp_Gesture", "жесты"),
                "start": ("ACTION_MenuDisp_MenuDisp", "ACTION_MenuDisp_MenuDisp", "меню"),
            }
            if name in table:
                a_gl, a_game, desc = table[name]
                act = a_gl if gl else a_game
                return f"{display[name]} -> {self.binding_text(act)} ({desc})"
            if name == "ls":
                return f"L3 -> {self.binding_text('ACTION_Move_Shift')} (медленная ходьба, удерживать)"
            return display[name]

        for name in ("a", "b", "x", "y", "lb", "rb", "lt", "rt", "back", "start", "rs", "ls"):
            cur = bool(ctrl[name])
            key = "btn:" + name
            prev = self.log_state.get(key, False)
            if cur != prev:
                self.log_state[key] = cur
                if cur:
                    self.logger(f"  {msg(name)}")
                else:
                    self.logger(f"  {display[name]} отпущено")

        # Крестовина
        dpad_names = {0: "Крестовина вверх", 1: "Крестовина вниз", 2: "Крестовина влево", 3: "Крестовина вправо"}
        dpad_actions_gl = ("ACTION_MenuCtrl_Up", "ACTION_MenuCtrl_Down", "ACTION_MenuCtrl_Left", "ACTION_MenuCtrl_Right")
        dpad_actions_game = ("ACTION_Equip_ChangeMagic", "ACTION_Equip_ChangeGoods",
                             "ACTION_Equip_ChangeLeftWep", "ACTION_Equip_ChangeRightWep")
        for i, cur in enumerate(dirs):
            key = "dpad:%d" % i
            prev = self.log_state.get(key, False)
            if cur != prev:
                self.log_state[key] = cur
                if cur:
                    act = dpad_actions_gl[i] if gl else dpad_actions_game[i]
                    extra = ""
                    if (not gl) and self.cfg.get("dpad_arrows_mode", "always") == "always":
                        extra = f" + {self.binding_text(dpad_actions_gl[i])}"
                    self.logger(f"  {dpad_names[i]} -> {self.binding_text(act)}{extra}")
                else:
                    self.logger(f"  {dpad_names[i]} отпущено")

        # Направления движения
        move_names = ("Вперёд (W)", "Назад (S)", "Влево (A)", "Вправо (D)")
        move_actions = ("ACTION_Move_Forward", "ACTION_Move_Back", "ACTION_Move_Left", "ACTION_Move_Right")
        for i, cur in enumerate(dirs):
            key = "move:%d" % i
            prev = self.log_state.get(key, False)
            if cur != prev:
                self.log_state[key] = cur
                if cur:
                    self.logger(f"  Движение: {self.binding_text(move_actions[i])} ({move_names[i]})")
                else:
                    self.logger(f"  Движение: {move_names[i]} — отпущено")

        # Слой Guide
        key = "guide_layer"
        if self.log_state.get(key, False) != gl:
            self.log_state[key] = gl
            self.logger("  [Слой меню Guide включён]" if gl else "  [Слой меню Guide выключен]")

        # Режим камеры: прицеливание (медленнее) / обычный вид (быстрее)
        if self._aim_button() != "none":
            mult = max(0.1, float(self.cfg.get("camera", {}).get("normal_speed_multiplier", 2.0)))
            if abs(mult - 1.0) > 1e-6:
                aiming = self._is_aiming(ctrl)
                key = "aim_mode"
                if self.log_state.get(key, False) != aiming:
                    self.log_state[key] = aiming
                    if aiming:
                        self.logger("  [Прицеливание: камера медленнее, ×1]")
                    else:
                        self.logger(f"  [Обычный вид: камера быстрее, ×{mult:g}]")


# ---------------------------------------------------------------------------
# Определение активного окна
# ---------------------------------------------------------------------------

class FocusWatcher:
    def __init__(self, target_processes: Sequence[str], target_titles: Sequence[str]) -> None:
        self.targets = [p.lower() for p in target_processes if p]
        self.titles = [t.lower() for t in target_titles if t]
        self._cache_time = 0.0
        self._cache: Tuple[Optional[str], str, bool] = (None, "", False)

    @staticmethod
    def foreground() -> Tuple[Optional[str], str]:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return (None, "")
        title = ""
        n = user32.GetWindowTextLengthW(hwnd)
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name: Optional[str] = None
        if pid.value:
            hp = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if hp:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wt.DWORD(1024)
                    if kernel32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
                        name = os.path.basename(buf.value)
                finally:
                    kernel32.CloseHandle(hp)
        return (name, title)

    def is_target_active(self, now: float) -> bool:
        if now - self._cache_time < 0.1:
            return self._cache[2]
        name, title = self.foreground()
        if name is not None:
            active = name.lower() in self.targets
        else:
            low = title.lower()
            active = any(t in low for t in self.titles)
        self._cache_time = now
        self._cache = (name, title, active)
        return active

    def current(self, now: float) -> Tuple[Optional[str], str]:
        self.is_target_active(now)
        return self._cache[0], self._cache[1]


# ---------------------------------------------------------------------------
# Настройки: загрузка/сохранение
# ---------------------------------------------------------------------------

def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = json.loads(json.dumps(base, ensure_ascii=False))
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str, create: bool = True) -> Dict[str, Any]:
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                user = json.load(fh)
            if not isinstance(user, dict):
                raise ValueError("корень config.json должен быть объектом")
            return deep_merge(DEFAULT_CONFIG, user)
        except Exception as exc:
            print(f"[!] Не удалось прочитать {path}: {exc}. Используются настройки по умолчанию.")
            return json.loads(json.dumps(DEFAULT_CONFIG, ensure_ascii=False))
    if create:
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(DEFAULT_CONFIG, fh, indent=2, ensure_ascii=False)
            print(f"[i] Создан файл настроек: {path}")
        except Exception as exc:
            print(f"[!] Не удалось создать {path}: {exc}")
    return json.loads(json.dumps(DEFAULT_CONFIG, ensure_ascii=False))


class BindingsProvider:
    """Хранит привязки клавиш; перечитывает DarkSoulsKeys.ini при изменении файла."""

    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = cfg
        self.path: Optional[str] = self._resolve_path()
        self.mtime: Optional[float] = None
        self.bindings: Dict[str, Tuple[int, int]] = {}
        self.source = "встроенная раскладка"
        self._next_check = 0.0
        self.reload(initial=True)

    def _resolve_path(self) -> Optional[str]:
        if not self.cfg.get("use_darksouls_keyfile", True):
            return None
        custom = str(self.cfg.get("darksouls_keys_ini") or "").strip()
        path = custom or default_keys_ini_path()
        return path if os.path.isfile(path) else None

    def reload(self, initial: bool = False) -> bool:
        path = self._resolve_path()
        if path is None:
            if initial or self.source != "встроенная раскладка":
                self.bindings = dict(FALLBACK_BINDINGS)
                self.source = "встроенная раскладка"
                self.path = None
                self.mtime = None
            return True
        try:
            mtime = os.path.getmtime(path)
            if not initial and self.path == path and self.mtime == mtime:
                return False
            parsed = parse_darksouls_keys(path)
            merged = dict(FALLBACK_BINDINGS)
            merged.update(parsed)
            self.bindings = merged
            self.path = path
            self.mtime = mtime
            self.source = path
            return True
        except Exception as exc:
            if initial:
                print(f"[!] Не удалось прочитать {path}: {exc}. Используется встроенная раскладка.")
                self.bindings = dict(FALLBACK_BINDINGS)
                self.source = "встроенная раскладка"
                self.path = None
            return False

    def poll(self, now: float) -> bool:
        if now < self._next_check:
            return False
        self._next_check = now + 1.0
        try:
            return self.reload(initial=False)
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Консольный вывод
# ---------------------------------------------------------------------------

def enable_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


class ConsoleLogger:
    def __init__(self, log_to_file: bool) -> None:
        self.log_to_file = log_to_file
        self.fh = None
        if log_to_file:
            try:
                self.fh = open(EVENT_LOG_PATH, "a", encoding="utf-8", buffering=1)
                self.fh.write(f"\n===== {time.strftime('%d.%m.%Y %H:%M:%S')} =====\n")
            except Exception:
                self.fh = None

    def __call__(self, text: str, force: bool = True) -> None:
        if force:
            try:
                print(text, flush=True)
            except Exception:
                pass
        if self.fh:
            try:
                self.fh.write(time.strftime("[%H:%M:%S] ") + text.strip() + "\n")
            except Exception:
                pass

    def close(self) -> None:
        if self.fh:
            try:
                self.fh.close()
            except Exception:
                pass
            self.fh = None


def set_console_title(text: str) -> None:
    try:
        kernel32.SetConsoleTitleW(text)
    except Exception:
        pass


def describe_state_change(prev: Optional[DeviceState], cur: DeviceState, nintendo: bool) -> str:
    parts: List[str] = []
    if prev is None or prev.buttons != cur.buttons:
        parts.append("Кнопки: " + (", ".join(physical_button_names(cur.buttons)) or "—"))
    hat_names = {0: "вверх", 1: "вверх+вправо", 2: "вправо", 3: "вниз+вправо", 4: "вниз",
                 5: "вниз+влево", 6: "влево", 7: "вверх+влево"}
    if prev is None or prev.hat != cur.hat:
        parts.append("D-pad: " + hat_names.get(cur.hat, "—"))

    def ax_text(x: int, y: int) -> str:
        def one(v: int, neg: str, pos: str) -> str:
            d = v - 128
            if abs(d) < 20:
                return "0"
            return f"{'+' if d > 0 else '-'}{abs(d)}"
        return f"X={one(x, 'л', 'п')} ({x})  Y={one(y, 'в', 'н')} ({y})"

    if prev is None or (prev.lx, prev.ly) != (cur.lx, cur.ly):
        parts.append("Левый стик: " + ax_text(cur.lx, cur.ly))
    if prev is None or (prev.rx, prev.ry) != (cur.rx, cur.ry):
        parts.append("Правый стик: " + ax_text(cur.rx, cur.ry))
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# XInput: виртуальный Xbox 360-контроллер (режим "xinput")
#
# Драйвер читает HID-отчёты Betop BFM и пишет состояние геймпада в разделяемую память
# Local\DS_Betop_XInput_v1. В папке игры лежит xinput1_3.dll-прокси: он прозрачно
# передаёт вызовы в системный xinput1_3.dll, а для слота 0 отдаёт это состояние.
# Игра (Dark Souls Remastered импортирует XINPUT1_3.dll) видит обычный Xbox 360-контроллер.
# ---------------------------------------------------------------------------

SHARED_MEMORY_NAME = "Local\\DS_Betop_XInput_v1"
SHARED_MAGIC = 0x44534958          # 'X' 'I' 'S' 'D' (little-endian)
SHARED_VERSION = 1
HID_STALE_S = 0.4                  # если от HID-интерфейса нет отчётов дольше — его состояние нейтрально
PROXY_FILENAME = "xinput1_3.dll"
PROXY_BACKUP_SUFFIX = ".orig"
PROXY_MARKER = b"DS_BETOP_XINPUT_PROXY_V1"

XINPUT_BTN: Dict[str, int] = {
    "dpad_up": 0x0001, "dpad_down": 0x0002, "dpad_left": 0x0004, "dpad_right": 0x0008,
    "start": 0x0010, "back": 0x0020, "ls": 0x0040, "rs": 0x0080,
    "lb": 0x0100, "rb": 0x0200, "guide": 0x0400,
    "a": 0x1000, "b": 0x2000, "x": 0x4000, "y": 0x8000,
}


class SharedXInputState(ctypes.Structure):
    """Layout разделяемой памяти — должен совпадать с SharedXInput в proxy/xinput_proxy.c."""
    _pack_ = 1
    _fields_ = [
        ("magic", wt.DWORD), ("version", wt.DWORD), ("seq", wt.DWORD), ("connected", wt.DWORD),
        ("packet", wt.DWORD), ("buttons", wt.DWORD),
        ("lt", ctypes.c_ubyte), ("rt", ctypes.c_ubyte), ("pad", ctypes.c_ubyte * 2),
        ("lx", wt.LONG), ("ly", wt.LONG), ("rx", wt.LONG), ("ry", wt.LONG),
        ("pid", wt.DWORD), ("heartbeat", wt.DWORD), ("reserved", wt.DWORD * 3),
    ]


assert ctypes.sizeof(SharedXInputState) == 64


def axis_hid_to_xinput(raw: int, invert: bool = False) -> int:
    """Сырая ось Betop 0..255 (центр 128) -> XInput SHORT -32768..32767."""
    d = int(raw) - 128
    if invert:
        d = -d
    if d >= 0:
        v = int(round(d * 32767.0 / 127.0))
    else:
        v = int(round(d * 32768.0 / 128.0))
    return int(clamp(v, -32768, 32767))


def hid_to_xinput(pad: DeviceState, nintendo_layout: bool = True) -> Tuple[int, int, int, int, int, int, int]:
    """Состояние Betop BFM -> (buttons, lt, rt, lx, ly, rx, ry) для XInput."""
    ctrl, _ = logical_controls(pad, nintendo_layout)
    hat_u, hat_d, hat_l, hat_r = hat_directions(pad.hat)
    buttons = 0
    if hat_u:
        buttons |= XINPUT_BTN["dpad_up"]
    if hat_d:
        buttons |= XINPUT_BTN["dpad_down"]
    if hat_l:
        buttons |= XINPUT_BTN["dpad_left"]
    if hat_r:
        buttons |= XINPUT_BTN["dpad_right"]
    for name in ("a", "b", "x", "y", "lb", "rb", "back", "start", "ls", "rs", "guide"):
        if ctrl.get(name):
            buttons |= XINPUT_BTN[name]
    lt = 255 if ctrl.get("lt") else 0
    rt = 255 if ctrl.get("rt") else 0
    lx = axis_hid_to_xinput(pad.lx)
    ly = axis_hid_to_xinput(pad.ly, invert=True)   # в HID Y растёт вниз, в XInput — вверх
    rx = axis_hid_to_xinput(pad.rx)
    ry = axis_hid_to_xinput(pad.ry, invert=True)
    return (buttons, lt, rt, lx, ly, rx, ry)


# --- WinAPI для разделяемой памяти ---
kernel32.CreateFileMappingW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR]
kernel32.CreateFileMappingW.restype = ctypes.c_void_p
kernel32.MapViewOfFile.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
kernel32.MapViewOfFile.restype = ctypes.c_void_p
kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
kernel32.UnmapViewOfFile.restype = wt.BOOL
kernel32.GetTickCount.restype = wt.DWORD


class XInputSharedWriter:
    """Пишет состояние виртуального Xbox 360-контроллера в разделяемую память для прокси xinput1_3.dll."""

    def __init__(self, nintendo_layout: bool = True, name: str = SHARED_MEMORY_NAME) -> None:
        self.nintendo_layout = bool(nintendo_layout)
        self.name = name
        self._last_sig: Optional[Tuple[int, ...]] = None
        self._packet = 0
        self.handle: Optional[int] = None
        self.ptr: Optional[int] = None
        self.state: Optional[SharedXInputState] = None
        self._open()

    def _open(self) -> None:
        PAGE_READWRITE = 0x04
        FILE_MAP_READ_WRITE = 0x0002 | 0x0004
        self.handle = kernel32.CreateFileMappingW(INVALID_HANDLE_VALUE, None, PAGE_READWRITE, 0, 4096, self.name)
        if not self.handle:
            raise OSError(f"CreateFileMappingW({self.name}): ошибка {ctypes.get_last_error()}")
        self.ptr = kernel32.MapViewOfFile(self.handle, FILE_MAP_READ_WRITE, 0, 0, ctypes.sizeof(SharedXInputState))
        if not self.ptr:
            err = ctypes.get_last_error()
            kernel32.CloseHandle(self.handle)
            self.handle = None
            raise OSError(f"MapViewOfFile: ошибка {err}")
        ctypes.memset(self.ptr, 0, ctypes.sizeof(SharedXInputState))
        self.state = SharedXInputState.from_address(self.ptr)
        self.state.magic = SHARED_MAGIC
        self.state.version = SHARED_VERSION
        self.state.pid = os.getpid()
        self.state.seq = 0
        self.state.connected = 0
        self.state.heartbeat = 0

    def update(self, pad: DeviceState, connected: bool = True, active: bool = True) -> None:
        if self.state is None:
            return
        total = hid_to_xinput(pad, self.nintendo_layout) if (connected and active) else (0, 0, 0, 0, 0, 0, 0)
        if connected and total != self._last_sig:
            self._last_sig = total
            self._packet = (self._packet + 1) & 0xFFFFFFFF
        buttons, lt, rt, lx, ly, rx, ry = total
        seq = self.state.seq
        self.state.seq = (seq + 1) & 0xFFFFFFFF     # нечётное — идёт запись (seqlock)
        self.state.connected = 1 if connected else 0
        self.state.packet = self._packet
        self.state.buttons = buttons
        self.state.lt = lt
        self.state.rt = rt
        self.state.lx = lx
        self.state.ly = ly
        self.state.rx = rx
        self.state.ry = ry
        self.state.pid = os.getpid()
        self.state.heartbeat = int(kernel32.GetTickCount()) & 0xFFFFFFFF
        self.state.seq = (seq + 2) & 0xFFFFFFFF

    def close(self) -> None:
        try:
            if self.state is not None:
                seq = self.state.seq
                self.state.seq = (seq + 1) & 0xFFFFFFFF
                self.state.connected = 0
                self.state.heartbeat = 0
                self.state.seq = (seq + 2) & 0xFFFFFFFF
            if self.ptr:
                kernel32.UnmapViewOfFile(self.ptr)
        except Exception:
            pass
        self.ptr = None
        self.state = None
        try:
            if self.handle:
                kernel32.CloseHandle(self.handle)
        except Exception:
            pass
        self.handle = None


# --- Установка / удаление прокси xinput1_3.dll в папке игры ---

def proxy_source_path() -> str:
    return os.path.join(BASE_DIR, PROXY_FILENAME)


def file_has_marker(path: str, marker: bytes = PROXY_MARKER) -> bool:
    try:
        with open(path, "rb") as fh:
            return marker in fh.read()
    except Exception:
        return False


def install_xinput_proxy(game_exe: str) -> Tuple[bool, str]:
    """Копирует наш xinput1_3.dll-прокси в папку игры; оригинал сохраняет как xinput1_3.dll.orig."""
    src = proxy_source_path()
    if not os.path.isfile(src) or not file_has_marker(src):
        return (False, f"Не найден файл прокси {src} (он должен лежать рядом с драйвером).")
    if not game_exe or not os.path.isfile(game_exe):
        return (False, f"Не найден файл игры: {game_exe}")
    game_dir = os.path.dirname(os.path.abspath(game_exe))
    dest = os.path.join(game_dir, PROXY_FILENAME)
    backup = dest + PROXY_BACKUP_SUFFIX
    try:
        if os.path.isfile(dest) and file_has_marker(dest):
            # Прокси уже наш; если рядом лежит более новая версия (после обновления драйвера) — обновляем.
            try:
                same = open(src, "rb").read() == open(dest, "rb").read()
            except Exception:
                same = True
            if same:
                return (True, f"XInput-прокси уже установлен: {dest}")
            shutil.copy2(src, dest)
            return (True, f"XInput-прокси обновлён: {dest}")
        if os.path.isfile(dest) and not os.path.exists(backup):
            shutil.copy2(dest, backup)
        shutil.copy2(src, dest)
        return (True, f"XInput-прокси установлен: {dest} (оригинал сохранён как {os.path.basename(backup)})")
    except Exception as exc:
        return (False, f"Не удалось установить XInput-прокси в {dest}: {exc}")


def uninstall_xinput_proxy(game_exe: str) -> Tuple[bool, str]:
    """Восстанавливает оригинальный xinput1_3.dll из резервной копии xinput1_3.dll.orig."""
    if not game_exe:
        return (False, "Не указан путь к игре.")
    game_dir = os.path.dirname(os.path.abspath(game_exe))
    dest = os.path.join(game_dir, PROXY_FILENAME)
    backup = dest + PROXY_BACKUP_SUFFIX
    try:
        if not os.path.isfile(dest) or not file_has_marker(dest):
            return (True, "XInput-прокси в папке игры не найден — восстанавливать нечего.")
        if os.path.isfile(backup):
            os.replace(backup, dest)
            return (True, f"Оригинальный xinput1_3.dll восстановлен из {os.path.basename(backup)}.")
        os.remove(dest)
        return (True, "XInput-прокси удалён (резервной копии оригинала не было).")
    except Exception as exc:
        return (False, f"Не удалось удалить XInput-прокси: {exc}")


# ---------------------------------------------------------------------------
# Режимы запуска
# ---------------------------------------------------------------------------

def cmd_list(cfg: Dict[str, Any]) -> int:
    dev = cfg["devices"]
    paths = find_gamepad_paths(dev["vid"], dev["pid"], dev["interfaces"])
    print(f"Донгл Betop BFM (VID {dev['vid']} / PID {dev['pid']}): найдено интерфейсов геймпада: {len(paths)}")
    for p in paths:
        tag = "?"
        low = p.lower()
        for part in ("mi_00", "mi_01", "mi_02"):
            if "&" + part + "#" in low:
                tag = part.upper()
        extra = ""
        if "&mi_00#" in low:
            extra = " — канал 1 (обычно джойстик игрока 1)"
        elif "&mi_01#" in low:
            extra = " — канал 2 (второй беспроводной джойстик)"
        print(f"  {tag}: {p}{extra}")
    if not paths:
        print("  Устройство не найдено. Подключите USB-приёмник Game Stick.")
    return 0 if paths else 1


def cmd_check(cfg: Dict[str, Any], seconds: float = 0.0) -> int:
    dev = cfg["devices"]
    mgr = HidManager(dev["vid"], dev["pid"], dev["interfaces"])
    mgr.rescan()
    print("=" * 78)
    print("Проверка джойстика (режим --check: ввод в игру НЕ отправляется)")
    print("=" * 78)
    if not mgr.devices:
        print("Донгл Betop BFM не найден. Подключите USB-приёмник и запустите снова.")
        return 1
    for path, d in mgr.devices.items():
        print(f"  Открыт HID-интерфейс {d.tag}: {path}")
    print("Нажимайте кнопки и двигайте стики. Ctrl+C — выход.\n")
    prev: Optional[DeviceState] = None
    started = time.perf_counter()
    try:
        while True:
            mgr.pump(0.01)
            if seconds > 0 and time.perf_counter() - started >= seconds:
                break
            cur = mgr.combined_state()
            if prev is None or (cur.buttons, cur.hat, cur.lx, cur.ly, cur.rx, cur.ry) != \
                    (prev.buttons, prev.hat, prev.lx, prev.ly, prev.rx, prev.ry):
                print(f"[{time.strftime('%H:%M:%S')}] {describe_state_change(prev, cur, bool(cfg.get('nintendo_layout', True)))}",
                      flush=True)
                prev = cur
    except KeyboardInterrupt:
        pass
    finally:
        mgr.close()
    print("\nВыход.")
    return 0


def run_driver(cfg: Dict[str, Any], config_path: str, force_global: bool = False,
               verbose: bool = False, with_game: bool = False, minimize: bool = False,
               game_override: Optional[str] = None, delay_override: Optional[float] = None) -> int:
    mutex = acquire_single_instance()
    if mutex is None:
        msg = ("Драйвер Dark Souls уже запущен.\n\n"
               "Второй экземпляр не нужен: закройте уже работающий драйвер "
               "(Ctrl+Alt+Q в его окне) и запустите ярлык снова.")
        if with_game or minimize:
            show_message(msg, error=True)
        else:
            print("[i] " + msg.replace("\n\n", " ").replace("\n", " "))
        return 0

    logger = ConsoleLogger(bool(cfg.get("log_events", False)))
    xinput_mode = str(cfg.get("mode", "xinput")).strip().lower() == "xinput"
    game_exe = str(game_override or cfg.get("game_exe") or "")

    provider: Optional[BindingsProvider] = None
    driver: Optional[Driver] = None
    if not xinput_mode:
        provider = BindingsProvider(cfg)
        driver = Driver(cfg, provider.bindings, sender=InputSender(), logger=logger)

    only_target = (not xinput_mode) and bool(cfg.get("only_when_target_active", True)) and not force_global
    watcher = FocusWatcher(cfg.get("target_processes", []), cfg.get("target_window_titles", ["DARK SOULS"]))
    dev = cfg["devices"]
    mgr = HidManager(dev["vid"], dev["pid"], dev["interfaces"])
    mgr.rescan()

    logger("=" * 78)
    logger(f"{APP_NAME}  v{APP_VERSION}")
    logger("=" * 78)
    logger(f"Настройки: {config_path}")
    if xinput_mode:
        logger("Режим: XInput — виртуальный Xbox 360-контроллер (слот 0) через xinput1_3.dll-прокси")
        logger("  Betop BFM (HID) -> драйвер -> общая память -> xinput1_3.dll в папке игры -> Dark Souls")
        logger("  Кнопки (Nintendo layout " + ("вкл" if cfg.get("nintendo_layout", True) else "выкл") + "): "
               "Круг -> A, Крест -> B, Треугольник -> X, Квадрат -> Y")
        logger("  L1/R1 -> LB/RB, L2/R2 -> LT/RT, R3 -> клик правого стика, Start/Select -> Start/Back")
        logger("  Стики и триггеры — аналоговые, как у обычного Xbox 360-контроллера.")
    else:
        logger(f"Раскладка клавиш: {provider.source}")
        if provider.path:
            b = driver.bindings
            logger("  Крест/Круг (с учётом Nintendo layout=" + ("вкл" if cfg.get("nintendo_layout", True) else "выкл") + "):")
            logger(f"    Круг [A]  -> {driver.binding_text('ACTION_Action_Action')}   (действие / подтвердить)")
            logger(f"    Крест [B] -> {driver.binding_text('ACTION_Action_BackStep')}   (кувырок / бег)")
            logger(f"    Треуг.[X] -> {driver.binding_text('ACTION_Action_UseGoods')}   (предмет)")
            logger(f"    Квадр.[Y] -> {driver.binding_text('ACTION_Action_ChangeArmStyle')}   (двуручный хват)")
            logger(f"    R1 -> {driver.binding_text('ACTION_Action_RightAction')} | R2 -> {driver.binding_text('ACTION_Action_RightSubAction')} | "
                   f"L1 -> {driver.binding_text('ACTION_Action_LeftAction')} | L2 -> {driver.binding_text('ACTION_Action_LeftSubAction')}")
            logger(f"    R3 -> {driver.binding_text('ACTION_Camera_Lockon')} | Start -> {driver.binding_text('ACTION_MenuDisp_MenuDisp')} | "
                   f"Select -> {driver.binding_text('ACTION_MenuDisp_Gesture')} | L3 -> {driver.binding_text('ACTION_Move_Shift')} (ходьба)")
            logger(f"    Крестовина: вверх {driver.binding_text('ACTION_Equip_ChangeMagic')}, вниз {driver.binding_text('ACTION_Equip_ChangeGoods')}, "
                   f"влево {driver.binding_text('ACTION_Equip_ChangeLeftWep')}, вправо {driver.binding_text('ACTION_Equip_ChangeRightWep')}")
    if mgr.devices:
        logger(f"Донгл найден: HID-интерфейсы {', '.join(sorted(d.tag for d in mgr.devices.values()))}")
    else:
        logger("Донгл Betop BFM (20BC:5500) пока не найден — жду подключения...")

    bridge: Optional[XInputSharedWriter] = None
    if xinput_mode:
        try:
            bridge = XInputSharedWriter(nintendo_layout=bool(cfg.get("nintendo_layout", True)))
        except Exception as exc:
            logger(f"[!] Не удалось создать разделяемую память XInput: {exc}")
            mgr.close()
            logger.close()
            kernel32.CloseHandle(mutex)
            return 2
        if game_exe:
            ok_proxy, msg_proxy = install_xinput_proxy(game_exe)
            logger(("[i] " if ok_proxy else "[!] ") + msg_proxy)
        else:
            logger("[!] В config.json не задан game_exe — XInput-прокси установить некуда.")
    else:
        if only_target:
            logger(f"Ввод отправляется только когда активно окно: {', '.join(cfg.get('target_processes', []))}")
        else:
            logger("Ввод отправляется всегда (проверка фокуса отключена).")
    logger("Горячие клавиши: Ctrl+Alt+P — пауза/продолжить, Ctrl+Alt+Q — выход.")
    logger("Свернуть окно можно, закрывать во время игры — нет.\n")

    # --- режим --with-game: запустить игру после задержки и выйти после её закрытия ---
    try:
        game_delay = float(delay_override) if delay_override is not None else float(cfg.get("game_launch_delay_ms", 2500)) / 1000.0
    except (TypeError, ValueError):
        game_delay = 2.5
    game_delay = max(0.0, game_delay)
    game_names: Set[str] = {str(n).lower() for n in cfg.get("target_processes", []) if n}
    if game_exe:
        game_names.add(os.path.basename(game_exe).lower())
    game_proc: Optional[subprocess.Popen] = None
    game_launch_at: Optional[float] = None
    game_launched = False
    game_seen = False
    game_launch_time = 0.0
    next_game_check = 0.0
    if with_game:
        if not game_exe or not os.path.isfile(game_exe):
            msg = (f"Не найден файл игры:\n{game_exe}\n\n"
                   "Проверьте путь в config.json (параметр game_exe).")
            logger("[!] " + msg.replace("\n", " "))
            restore_console()
            show_message(msg, error=True)
            if bridge is not None:
                bridge.close()
            mgr.close()
            logger.close()
            kernel32.CloseHandle(mutex)
            return 1
        game_launch_at = time.perf_counter() + game_delay
        logger(f"Режим «с игрой»: через {game_delay:g} с будет запущено:\n  {game_exe}")
        logger("После выхода из игры драйвер завершится автоматически.")
        if minimize:
            minimize_console()

    paused = False
    prev_pause_hotkey = False
    prev_exit_hotkey = False
    xinput_last_seen = 0.0   # последний момент, когда донгл был на связи (короткий grace-период)
    last_tick = time.perf_counter()
    period = 1.0 / 125.0
    last_status = ""
    last_status_time = 0.0
    last_state: Optional[DeviceState] = None
    title_status = ""

    def hotkey_state() -> Tuple[bool, bool]:
        ctrl = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
        alt = bool(user32.GetAsyncKeyState(0x12) & 0x8000)
        if not (ctrl and alt):
            return (False, False)
        return (bool(user32.GetAsyncKeyState(0x50) & 0x8000), bool(user32.GetAsyncKeyState(0x51) & 0x8000))

    try:
        while True:
            now = time.perf_counter()

            # --- --with-game: запуск игры после задержки ---
            if with_game and not game_launched and game_launch_at is not None and now >= game_launch_at:
                game_launched = True
                game_launch_time = now
                running = running_process_names()
                if any(n in running for n in game_names):
                    game_seen = True
                    logger("Dark Souls уже запущен — второй экземпляр не запускаю, жду выхода из игры.")
                else:
                    try:
                        game_proc = subprocess.Popen([game_exe], cwd=os.path.dirname(game_exe) or None)
                        logger(f"Игра запущена (PID {game_proc.pid}): {game_exe}")
                        logger("Жду выхода из игры — после него драйвер закроется сам...")
                    except Exception as exc:
                        logger(f"[!] Не удалось запустить игру: {exc}")
                        restore_console()
                        show_message(f"Не удалось запустить игру:\n{game_exe}\n\n{exc}", error=True)
                        break
                next_game_check = now + 0.5

            # --- --with-game: выход драйвера после закрытия игры ---
            if with_game and game_launched and now >= next_game_check:
                next_game_check = now + 0.5
                running = running_process_names()
                alive = any(n in running for n in game_names)
                if alive:
                    game_seen = True
                elif game_seen:
                    logger("\nИгра завершена — драйвер выключается.")
                    break
                elif game_proc is not None and game_proc.poll() is not None and now - game_launch_time > 5.0:
                    logger("\nПроцесс игры завершился — драйвер выключается.")
                    break

            remaining = period - (now - last_tick)
            mgr.pump(max(0.0, min(remaining, 0.02)))

            pause_hk, exit_hk = hotkey_state()
            if exit_hk and not prev_exit_hotkey:
                logger("\nCtrl+Alt+Q — выход.")
                break
            if pause_hk and not prev_pause_hotkey:
                paused = not paused
                logger("\n[ПАУЗА] Ввод приостановлен." if paused else "\n[ПАУЗА СНЯТА] Ввод возобновлён.")
            prev_pause_hotkey, prev_exit_hotkey = pause_hk, exit_hk

            now = time.perf_counter()
            if now - last_tick < period:
                continue
            dt = clamp(now - last_tick, 0.001, 0.05)
            last_tick = now

            if (not xinput_mode) and provider is not None and provider.poll(now) and driver is not None:
                driver.set_bindings(provider.bindings)
                logger(f"[i] Раскладка клавиш перечитана из {provider.source}")

            pad = mgr.combined_state()
            connected = mgr.connected
            if xinput_mode:
                if connected > 0:
                    xinput_last_seen = now
                # Короткие пропадания HID (например, при старте игры) не должны «отключать» виртуальный
                # геймпад: держим connected ещё 3 секунды после последнего успешного чтения донгла.
                xs_connected = (connected > 0) or ((now - xinput_last_seen) < 3.0)
                if bridge is not None:
                    bridge.update(pad, connected=xs_connected, active=not paused)
                focused = True
                active = (connected > 0) and not paused
            else:
                if only_target:
                    focused = watcher.is_target_active(now)
                else:
                    focused = True
                active = focused and not paused and connected > 0
                if connected == 0:
                    active = False
                if driver is not None:
                    driver.tick(pad, active, now, dt)

            # --- статус в заголовке окна и консоли ---
            if now - last_status_time >= 0.25:
                last_status_time = now
                if connected == 0:
                    status = "Джойстик не найден (подключите USB-приёмник)"
                    title_status = "Драйвер DS — нет джойстика"
                elif paused:
                    status = "ПАУЗА (Ctrl+Alt+P — продолжить)"
                    title_status = "Драйвер DS — ПАУЗА"
                elif xinput_mode:
                    status = "АКТИВНО — XInput-геймпад (слот 0), ввод идёт в игру"
                    title_status = "Драйвер DS — XInput активен"
                elif not focused:
                    pname, ptitle = watcher.current(now)
                    what = pname or ptitle or "другое окно"
                    status = f"Ожидание окна DarkSoulsRemastered.exe (сейчас: {what})"
                    title_status = "Драйвер DS — ожидание игры"
                else:
                    status = "АКТИВНО — ввод идёт в игру"
                    title_status = "Драйвер DS — АКТИВНО"
                if status != last_status:
                    last_status = status
                    if verbose or status.startswith("АКТИВНО") or status.startswith("ПАУЗА") or "найден" in status or "Ожидание" in status:
                        logger(f"[{time.strftime('%H:%M:%S')}] {status}")
                set_console_title(title_status)

            # --- подробный лог состояния джойстика (--verbose) ---
            if verbose and (last_state is None or (pad.buttons, pad.hat, pad.lx, pad.ly, pad.rx, pad.ry) !=
                            (last_state.buttons, last_state.hat, last_state.lx, last_state.ly, last_state.rx, last_state.ry)):
                logger(f"[{time.strftime('%H:%M:%S')}] {describe_state_change(last_state, pad, bool(cfg.get('nintendo_layout', True)))}")
                last_state = pad
    except KeyboardInterrupt:
        logger("\nCtrl+C — выход.")
    finally:
        try:
            if driver is not None:
                driver.release_all()
        except Exception:
            pass
        try:
            if bridge is not None:
                bridge.close()
        except Exception:
            pass
        mgr.close()
        logger.close()
        set_console_title("Драйвер DS — остановлен")
        try:
            kernel32.CloseHandle(mutex)
        except Exception:
            pass
    return 0


# ---------------------------------------------------------------------------
# Самопроверка логики (без реального устройства): python driver.py --selftest
# ---------------------------------------------------------------------------

class _StubSender:
    def __init__(self) -> None:
        self.events: List[INPUT] = []

    def send(self, events: Sequence[INPUT]) -> int:
        self.events.extend(events)
        return len(events)


def _ev_desc(ev: INPUT) -> Tuple[Any, ...]:
    if ev.type == INPUT_KEYBOARD:
        ext = bool(ev.ki.dwFlags & KEYEVENTF_EXTENDEDKEY)
        up = bool(ev.ki.dwFlags & KEYEVENTF_KEYUP)
        return ("key", ev.ki.wScan, ext, "up" if up else "down")
    flags = ev.mi.dwFlags
    if flags == MOUSEEVENTF_WHEEL:
        delta = ctypes.c_long(ev.mi.mouseData).value
        return ("wheel", delta)
    if flags == MOUSEEVENTF_MOVE:
        return ("move", ev.mi.dx, ev.mi.dy)
    for code, (fd, fu, data) in BTN_FLAGS.items():
        if flags == fd:
            return ("mouse", code, data, "down")
        if flags == fu:
            return ("mouse", code, data, "up")
    return ("mouse?", flags, ev.mi.mouseData)


def _dik_key(dik: int, up: bool) -> Tuple[Any, ...]:
    scan, ext = dik_to_scan_ext(dik)
    return ("key", scan, ext, "up" if up else "down")


def cmd_selftest() -> int:
    print("Самопроверка логики драйвера...")
    assert ctypes.sizeof(INPUT) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28), ctypes.sizeof(INPUT)

    # --- проверка парсера DarkSoulsKeys.ini (реальный файл, если есть) ---
    default_path = default_keys_ini_path()
    if os.path.isfile(default_path):
        parsed = parse_darksouls_keys(default_path)
        assert parsed.get("ACTION_Action_Action") == (18, 300), parsed.get("ACTION_Action_Action")
        assert parsed.get("ACTION_Action_RightSubAction") == (256, 42), parsed.get("ACTION_Action_RightSubAction")
        assert parsed.get("ACTION_Equip_ChangeRightWep") == (268, 42), parsed.get("ACTION_Equip_ChangeRightWep")
        assert parsed.get("ACTION_Camera_Lockon") == (16, 300), parsed.get("ACTION_Camera_Lockon")
        assert parsed.get("ACTION_MenuCtrl_Up") == (200, 300), parsed.get("ACTION_MenuCtrl_Up")
        assert parsed.get("ACTION_MenuCtrl_Cancel") == (16, 300), parsed.get("ACTION_MenuCtrl_Cancel")
        print(f"  [ok] DarkSoulsKeys.ini прочитан: {default_path} (действий: {len(parsed)})")
    else:
        print(f"  [i] DarkSoulsKeys.ini не найден ({default_path}) — используется встроенная раскладка")

    cfg = json.loads(json.dumps(DEFAULT_CONFIG, ensure_ascii=False))
    cfg["darksouls_keys_ini"] = ""  # встроенная раскладка = текущая раскладка пользователя
    cfg["use_darksouls_keyfile"] = False
    # Фиксируем параметры стиков/камеры для воспроизводимых проверок (независимо от значений по умолчанию).
    cfg["movement"].update({"deadzone": 0.22, "diagonal_enter": 0.26, "diagonal_keep": 0.17})
    cfg["camera"].update({"deadzone": 0.16, "exponent": 1.8, "max_speed_x": 1100.0, "max_speed_y": 750.0,
                          "normal_speed_multiplier": 2.0, "smoothing": 0.25, "flick_enabled": True,
                          "flick_threshold": 0.72, "flick_burst_px": 340.0,
                          "double_flick_window_ms": 500.0, "double_flick_quick_ms": 200.0})
    bindings = dict(FALLBACK_BINDINGS)

    def new_driver() -> Tuple[Driver, _StubSender]:
        s = _StubSender()
        return Driver(cfg, bindings, sender=s), s

    t = [100.0]

    def step(drv: Driver, pad: DeviceState, active: bool = True, dt: float = 0.008) -> List[Tuple[Any, ...]]:
        t[0] += dt
        evs = drv.tick(pad, active, t[0], dt)
        return [_ev_desc(e) for e in evs]

    # 1. Nintendo layout: физ. круг (b1) -> A -> E (DIK 18, scan 0x12)
    d, s = new_driver()
    assert cfg["nintendo_layout"] is True
    ev = step(d, DeviceState(buttons=1 << 1))
    assert ev == [_dik_key(18, False)], ev
    ev = step(d, DeviceState(buttons=0))
    assert ev == [_dik_key(18, True)], ev
    print("  [ok] Круг (с Nintendo layout) -> E (действие/подтвердить)")

    # 2. Физ. крест (b0) -> B -> Пробел (DIK 57, scan 0x39)
    d, s = new_driver()
    ev = step(d, DeviceState(buttons=1 << 0))
    assert ev == [_dik_key(57, False)], ev
    ev = step(d, DeviceState(buttons=0))
    assert ev == [_dik_key(57, True)], ev
    print("  [ok] Крест (с Nintendo layout) -> Пробел (кувырок/бег)")

    # 3. Треугольник (b4) -> X -> R (DIK 19); квадрат (b3) -> Y -> F (DIK 33)
    d, s = new_driver()
    ev = step(d, DeviceState(buttons=1 << 4))
    assert ev == [_dik_key(19, False)], ev
    ev = step(d, DeviceState(buttons=0))
    assert ev == [_dik_key(19, True)], ev
    ev = step(d, DeviceState(buttons=1 << 3))
    assert ev == [_dik_key(33, False)], ev
    print("  [ok] Треугольник -> R (предмет), Квадрат -> F (двуручный хват)")

    # 4. R1 -> ЛКМ; L1 -> ПКМ
    d, s = new_driver()
    ev = step(d, DeviceState(buttons=1 << 7))
    assert ev == [("mouse", MOUSE_LEFT, 0, "down")], ev
    ev = step(d, DeviceState(buttons=0))
    assert ev == [("mouse", MOUSE_LEFT, 0, "up")], ev
    ev = step(d, DeviceState(buttons=1 << 6))
    assert ev == [("mouse", MOUSE_RIGHT, 0, "down")], ev
    print("  [ok] R1 -> ЛКМ (быстрая атака), L1 -> ПКМ (блок)")

    # 5. R2 -> Shift + ЛКМ (порядок: Shift вниз, затем ЛКМ; отпускание: ЛКМ вверх, затем Shift)
    d, s = new_driver()
    ev = step(d, DeviceState(buttons=1 << 9))
    assert ev == [_dik_key(42, False), ("mouse", MOUSE_LEFT, 0, "down")], ev
    ev = step(d, DeviceState(buttons=0))
    assert ev == [("mouse", MOUSE_LEFT, 0, "up"), _dik_key(42, True)], ev
    # L2 -> Shift + ПКМ
    ev = step(d, DeviceState(buttons=1 << 8))
    assert ev == [_dik_key(42, False), ("mouse", MOUSE_RIGHT, 0, "down")], ev
    print("  [ok] R2 -> Shift+ЛКМ (тяжёлая атака), L2 -> Shift+ПКМ (парирование)")

    # 6. Крестовина: вверх -> колесо вверх (+120) + стрелка вверх; вправо -> Shift + колесо вверх,
    #    а стрелка вправо — только после отпускания Shift (чтобы в меню не было Shift+стрелки)
    d, s = new_driver()
    ev = step(d, DeviceState(hat=0))
    assert ("wheel", 120) in ev and _dik_key(200, False) in ev, ev
    assert len(ev) == 2, ev
    ev = step(d, DeviceState(hat=15))
    assert ev == [_dik_key(200, True)], ev
    ev = step(d, DeviceState(hat=2))
    assert ev == [_dik_key(42, False), ("wheel", 120)], ev
    # пока Shift удерживается (60 мс), стрелка ещё не нажата
    ev = step(d, DeviceState(hat=2), dt=0.02)
    assert ev == [], ev
    # после отпускания Shift: сначала Shift up, затем стрелка вправо без Shift
    ev = step(d, DeviceState(hat=2), dt=0.05)
    assert ev == [_dik_key(42, True), _dik_key(205, False)], ev
    ev = step(d, DeviceState(hat=15))
    assert ev == [_dik_key(205, True)], ev
    # влево -> Shift + колесо вниз, затем стрелка влево; вниз -> колесо вниз + стрелка вниз
    ev = step(d, DeviceState(hat=6))
    assert ev == [_dik_key(42, False), ("wheel", -120)], ev
    ev = step(d, DeviceState(hat=6), dt=0.07)
    assert ev == [_dik_key(42, True), _dik_key(203, False)], ev
    ev = step(d, DeviceState(hat=15))
    assert ev == [_dik_key(203, True)], ev
    d2, _ = new_driver()
    ev = step(d2, DeviceState(hat=4))
    assert ("wheel", -120) in ev and _dik_key(208, False) in ev, ev
    print("  [ok] Крестовина: заклинание/предмет/оружие (колесо, Shift+колесо) + стрелки меню")

    # 6b. Shift от колеса не должен превращать быструю атаку (R1) в тяжёлую:
    #     если R1 нажат, пока Shift ещё удерживается после Shift+колеса, сначала Shift up, потом ЛКМ down
    d, s = new_driver()
    ev = step(d, DeviceState(hat=2))
    assert ev == [_dik_key(42, False), ("wheel", 120)], ev
    ev = step(d, DeviceState(hat=2, buttons=1 << 7), dt=0.01)
    assert ev == [_dik_key(42, True), _dik_key(205, False), ("mouse", MOUSE_LEFT, 0, "down")], ev
    ev = step(d, DeviceState(buttons=0), dt=0.02)
    assert sorted(ev, key=str) == sorted([("mouse", MOUSE_LEFT, 0, "up"), _dik_key(205, True)], key=str), ev
    print("  [ok] Shift после колеса отменяется при быстрой атаке R1 (не превращает её в тяжёлую)")

    # 7. R3 -> Q (захват цели), Start -> Esc, Select -> G, L3 -> Alt, Guide игнорируется
    d, s = new_driver()
    assert step(d, DeviceState(buttons=1 << 14)) == [_dik_key(16, False)]
    assert step(d, DeviceState(buttons=0)) == [_dik_key(16, True)]
    assert step(d, DeviceState(buttons=1 << 11)) == [_dik_key(1, False)]
    assert step(d, DeviceState(buttons=0)) == [_dik_key(1, True)]
    assert step(d, DeviceState(buttons=1 << 10)) == [_dik_key(34, False)]
    assert step(d, DeviceState(buttons=0)) == [_dik_key(34, True)]
    assert step(d, DeviceState(buttons=1 << 13)) == [_dik_key(56, False)]
    assert step(d, DeviceState(buttons=0)) == [_dik_key(56, True)]
    assert step(d, DeviceState(buttons=1 << 12)) == []
    print("  [ok] R3 -> Q, Start -> Esc, Select -> G, L3 -> Alt (ходьба)")

    # 8. Левый стик: вверх -> W; вверх-вправо -> W+D; отпустить -> оба вверх
    d, s = new_driver()
    ev = step(d, DeviceState(lx=128, ly=0))
    assert ev == [_dik_key(17, False)], ev
    ev = step(d, DeviceState(lx=255, ly=0))
    assert sorted(ev, key=str) == sorted([_dik_key(32, False)], key=str), ev  # D добавляется, W уже зажат
    ev = step(d, DeviceState(lx=128, ly=128))
    assert sorted(ev, key=str) == sorted([_dik_key(17, True), _dik_key(32, True)], key=str), ev
    print("  [ok] Левый стик -> W/A/S/D (8 направлений, гистерезис)")

    # 8b. Бег по прямой: боковой уклон до ~15° игнорируется, диагональ — при уклоне больше ~15°
    d, s = new_driver()
    ev = step(d, DeviceState(lx=128, ly=0))      # чистый бег вперёд
    assert ev == [_dik_key(17, False)], ev
    ev = step(d, DeviceState(lx=150, ly=3))      # уклон ~10° вправо при беге вперёд: должен остаться только W
    assert ev == [], ev
    ev = step(d, DeviceState(lx=171, ly=9))      # уклон ~20° вправо: включается диагональ W+D
    assert ev == [_dik_key(32, False)], ev
    ev = step(d, DeviceState(lx=154, ly=4))      # вернулись к ~12°: гистерезис — диагональ ещё держится
    assert ev == [], ev
    ev = step(d, DeviceState(lx=141, ly=2))      # ~6°: диагональ выключается, остаётся прямой бег
    assert ev == [_dik_key(32, True)], ev
    print("  [ok] Бег по прямой: боковой уклон до ~15° игнорируется, диагональ включается при ~20° и держится до ~12°")

    # 9. Правый стик -> движение мыши с нужным знаком
    d, s = new_driver()
    ev = step(d, DeviceState(rx=255, ry=128), dt=0.05)
    moves = [e for e in ev if e[0] == "move"]
    assert moves and moves[0][1] > 0 and moves[0][2] == 0, ev
    d, s = new_driver()
    ev = step(d, DeviceState(rx=128, ry=0), dt=0.05)
    moves = [e for e in ev if e[0] == "move"]
    assert moves and moves[0][1] == 0 and moves[0][2] < 0, ev
    d, s = new_driver()
    assert step(d, DeviceState(rx=128, ry=128), dt=0.05) == []
    print("  [ok] Правый стик -> относительное движение мыши (камера)")

    # 9b. Камера: обычный вид быстрее, в прицеливании (удерживается L2) — базовые скорости
    d, s = new_driver()
    ev_n = step(d, DeviceState(rx=255, ry=128), dt=0.05)
    dx_normal = sum(e[1] for e in ev_n if e[0] == "move")
    d, s = new_driver()
    ev_a = step(d, DeviceState(rx=255, ry=128, buttons=1 << 8), dt=0.05)
    dx_aim = sum(e[1] for e in ev_a if e[0] == "move")
    assert dx_aim > 0 and dx_normal == 2 * dx_aim, (dx_aim, dx_normal, ev_n, ev_a)
    # L2 при прицеливании продолжает эмулировать Shift+ПКМ (парирование / прицеливание из лука)
    assert _dik_key(42, False) in ev_a and ("mouse", MOUSE_RIGHT, 0, "down") in ev_a, ev_a
    # при aim_button = "none" скорость не меняется
    cfg3 = json.loads(json.dumps(cfg, ensure_ascii=False))
    cfg3["camera"]["aim_button"] = "none"
    d3 = Driver(cfg3, bindings, sender=_StubSender())
    ev_n2 = [_ev_desc(e) for e in d3.tick(DeviceState(rx=255, ry=128, buttons=1 << 8), True, 200.0, 0.05)]
    dx_same = sum(e[1] for e in ev_n2 if e[0] == "move")
    assert dx_same == dx_normal, (dx_same, dx_normal)
    print(f"  [ok] Камера: обычный вид ×2 ({dx_normal} px/тик), прицеливание ×1 ({dx_aim} px/тик)")

    # 9c. Смена цели двойным быстрым «дёргом» правого стика: одиночный дёрг камеру не дёргает,
    #     второй быстрый дёрг в ту же сторону (с возвратом к центру) добавляет импульс +340 px.
    cx = DeviceState(rx=128, ry=128)
    rx_full = DeviceState(rx=255, ry=128)

    def move_dx(evs: List[Tuple[Any, ...]]) -> int:
        return sum(e[1] for e in evs if e[0] == "move")

    # одиночный быстрый дёрг вправо — только обычное плавное движение, без импульса
    d, s = new_driver()
    assert [_ev_desc(e) for e in d.tick(cx, True, 1.00, 0.01)] == []
    dx_one = move_dx([_ev_desc(e) for e in d.tick(rx_full, True, 1.05, 0.02)])
    assert 25 <= dx_one <= 40, dx_one
    # возврат к центру, затем второй быстрый дёрг вправо в пределах окна 500 мс → импульс
    d.tick(cx, True, 1.12, 0.02)
    dx_two = move_dx([_ev_desc(e) for e in d.tick(rx_full, True, 1.30, 0.02)])
    assert 195 <= dx_two <= 220, dx_two                      # ~35 обычного хода + 170 (половина импульса 340)
    dx_two2 = move_dx([_ev_desc(e) for e in d.tick(rx_full, True, 1.31, 0.01)])
    assert 180 <= dx_two2 <= 205, dx_two2                    # вторая половина импульса
    dx_two3 = move_dx([_ev_desc(e) for e in d.tick(rx_full, True, 1.33, 0.02)])
    assert dx_two3 < 70, dx_two3                             # стик всё ещё отклонён — новых импульсов нет

    # дёрги в разные стороны не считаются парой
    d, s = new_driver()
    d.tick(cx, True, 1.00, 0.01)
    d.tick(DeviceState(rx=255, ry=128), True, 1.05, 0.02)    # вправо
    d.tick(cx, True, 1.10, 0.02)
    dx_left = move_dx([_ev_desc(e) for e in d.tick(DeviceState(rx=0, ry=128), True, 1.15, 0.02)])
    assert -45 <= dx_left <= -25, dx_left                    # влево — без импульса

    # медленное отклонение (дольше 200 мс от центра) не считается быстрым дёргом
    d, s = new_driver()
    d.tick(cx, True, 1.00, 0.01)
    d.tick(DeviceState(rx=179, ry=128), True, 1.15, 0.02)    # плавно отклонили наполовину
    dx_slow = move_dx([_ev_desc(e) for e in d.tick(rx_full, True, 1.30, 0.02)])  # дошли до края спустя 300 мс
    assert dx_slow < 70, dx_slow

    # в прицеливании (L2) двойные дёрги не дают импульса
    d, s = new_driver()
    aim_on = DeviceState(rx=128, ry=128, buttons=1 << 8)
    aim_r = DeviceState(rx=255, ry=128, buttons=1 << 8)
    d.tick(aim_on, True, 1.00, 0.01)
    d.tick(aim_r, True, 1.05, 0.02)
    d.tick(aim_on, True, 1.10, 0.02)
    dx_aim_flick = move_dx([_ev_desc(e) for e in d.tick(aim_r, True, 1.15, 0.02)])
    assert 10 <= dx_aim_flick <= 25, dx_aim_flick            # только медленное движение прицела (~17 px)
    print("  [ok] Смена цели: двойной быстрый дёрг правого стика в одну сторону (+340 px), одиночный — плавная камера")

    # 10. Слой меню Guide: Guide+крест -> Q (назад), Guide+крестовина -> только стрелка (без колеса и Shift)
    d, s = new_driver()
    ev = step(d, DeviceState(buttons=1 << 12))
    assert ev == [], ev
    ev = step(d, DeviceState(buttons=(1 << 12) | (1 << 0)))
    assert ev == [_dik_key(16, False)], ev
    ev = step(d, DeviceState(buttons=(1 << 12), hat=2))  # отпустили крест, держим Guide+вправо
    assert sorted(ev, key=str) == sorted([_dik_key(16, True), _dik_key(205, False)], key=str), ev
    assert ("wheel", 120) not in ev and _dik_key(42, False) not in ev, ev
    ev = step(d, DeviceState(buttons=(1 << 12), hat=2))
    assert ev == [], ev
    # возврат из слоя меню: Guide отпущен, крест снова = кувырок (Пробел), а не Q
    ev = step(d, DeviceState(buttons=0, hat=15))
    assert ev == [_dik_key(205, True)], ev
    print("  [ok] Слой меню Guide: Guide+крест -> Q, Guide+крестовина -> стрелки без колеса")

    # 11. Потеря фокуса: зажатая клавиша отпускается, новые нажатия не уходят
    d, s = new_driver()
    assert step(d, DeviceState(buttons=1 << 1)) == [_dik_key(18, False)]
    ev = step(d, DeviceState(buttons=1 << 1), active=False)
    assert ev == [_dik_key(18, True)], ev
    ev = step(d, DeviceState(buttons=1 << 1), active=False)
    assert ev == [], ev
    print("  [ok] Потеря фокуса: все клавиши отпускаются, ввод блокируется")

    # 12. nintendo_layout = false: крест -> A -> E, круг -> B -> Пробел
    cfg2 = json.loads(json.dumps(cfg, ensure_ascii=False))
    cfg2["nintendo_layout"] = False
    s2 = _StubSender()
    d2 = Driver(cfg2, bindings, sender=s2)
    e1 = [_ev_desc(e) for e in d2.tick(DeviceState(buttons=1 << 0), True, 1.0, 0.008)]
    e2 = [_ev_desc(e) for e in d2.tick(DeviceState(buttons=0, lx=128, ly=128), True, 1.01, 0.008)]
    assert e1 == [_dik_key(18, False)] and e2 == [_dik_key(18, True)], (e1, e2)
    print("  [ok] Nintendo layout = false: Крест -> E, Круг -> Пробел")

    # 12b. XInput: преобразование HID -> состояние Xbox 360-контроллера
    xi = hid_to_xinput(DeviceState(buttons=(1 << 1), hat=2, lx=255, ly=0, rx=0, ry=255), True)
    buttons, lt, rt, lx, ly, rx, ry = xi
    assert (buttons & XINPUT_BTN["a"]) and not (buttons & XINPUT_BTN["b"]), hex(buttons)   # круг -> A (Nintendo layout)
    assert buttons & XINPUT_BTN["dpad_right"], hex(buttons)
    assert (lt, rt) == (0, 0)
    assert (lx, ly, rx, ry) == (32767, 32767, -32768, -32512), xi
    xi2 = hid_to_xinput(DeviceState(buttons=(1 << 0) | (1 << 3) | (1 << 4) | (1 << 8) | (1 << 9) | (1 << 11)), True)
    b2 = xi2[0]
    assert (b2 & XINPUT_BTN["b"]) and (b2 & XINPUT_BTN["y"]) and (b2 & XINPUT_BTN["x"]) and not (b2 & XINPUT_BTN["a"]), hex(b2)
    assert xi2[1] == 255 and xi2[2] == 255 and (b2 & XINPUT_BTN["start"])
    assert hid_to_xinput(DeviceState(), True) == (0, 0, 0, 0, 0, 0, 0)
    print("  [ok] XInput: HID -> Xbox 360-контроллер (кнопки, D-pad, триггеры, аналоговые стики)")

    # 12c. XInput: разделяемая память + прокси xinput1_3.dll
    proxy_path = proxy_source_path()
    if os.path.isfile(proxy_path):
        class _XG(ctypes.Structure):
            _fields_ = [("wButtons", wt.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                        ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                        ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]

        class _XS(ctypes.Structure):
            _fields_ = [("dwPacketNumber", wt.DWORD), ("Gamepad", _XG)]

        w = XInputSharedWriter(True)
        xdll = ctypes.WinDLL(proxy_path)
        xdll.XInputGetState.argtypes = [wt.DWORD, ctypes.POINTER(_XS)]
        xdll.XInputGetState.restype = wt.DWORD
        st = _XS()
        w.update(DeviceState(buttons=1 << 1, lx=255, ly=0, rx=128, ry=128), connected=True, active=True)
        rc = xdll.XInputGetState(0, ctypes.byref(st))
        assert rc == 0 and (st.Gamepad.wButtons & XINPUT_BTN["a"]) and st.Gamepad.sThumbLX == 32767 \
            and st.Gamepad.sThumbLY == 32767, (rc, st.Gamepad.wButtons, st.Gamepad.sThumbLX, st.Gamepad.sThumbLY)
        rc_real = xdll.XInputGetState(1, ctypes.byref(st))
        assert rc_real == 1167, rc_real            # реального второго контроллера нет — уходит в системный XInput
        # XInputGetKeystroke: виртуальный слот не должен писать в буфер больше 8 байт (sizeof(XINPUT_KEYSTROKE))
        xdll.XInputGetKeystroke.argtypes = [wt.DWORD, wt.DWORD, ctypes.c_void_p]
        xdll.XInputGetKeystroke.restype = wt.DWORD
        ks_buf = (ctypes.c_ubyte * 16)(*([0xAA] * 16))
        rc_ks = xdll.XInputGetKeystroke(0, 0, ctypes.cast(ks_buf, ctypes.c_void_p))
        assert rc_ks == 271 and bytes(ks_buf[:8]) == b"\x00" * 8 and bytes(ks_buf[8:]) == b"\xaa" * 8, \
            (rc_ks, bytes(ks_buf))
        # Коллизия seqlock (seq нечётный — драйвер как раз пишет) не должна давать ложное «отключение»:
        # прокси обязан вернуть последнее удачное состояние, а не 1167.
        w.state.seq = w.state.seq | 1
        st_cached = _XS()
        rc_cached = xdll.XInputGetState(0, ctypes.byref(st_cached))
        assert rc_cached == 0 and st_cached.Gamepad.wButtons == st.Gamepad.wButtons \
            and st_cached.Gamepad.sThumbLX == 32767, (rc_cached, st_cached.Gamepad.wButtons)
        w.state.seq = 0
        w.update(DeviceState(), connected=False, active=False)
        rc_off = xdll.XInputGetState(0, ctypes.byref(st))
        assert rc_off == 1167, rc_off              # без драйвера прокси прозрачно отдаёт системный XInput
        w.close()
        print("  [ok] XInput-прокси xinput1_3.dll: слот 0 — виртуальный геймпад, коллизия чтения не даёт "
              "ложного отключения, без драйвера — откат к системному XInput")
    else:
        print("  [i] xinput1_3.dll-прокси не найден рядом с драйвером — проверка прокси пропущена")

    # 12d. HID-сторож: «замолчавший» интерфейс не удерживает залипшее состояние (стик/кнопки)
    hm = HidManager("20BC", "5500", [])
    now_h = time.perf_counter()
    hd1 = HidGamepad("\\\\?\\hid#vid_20bc&pid_5500&mi_00#test1")
    hd2 = HidGamepad("\\\\?\\hid#vid_20bc&pid_5500&mi_01#test2")
    hd1.handle = 1
    hd1.state = DeviceState(buttons=1, lx=255, ly=128, rx=128, ry=128)
    hd1.last_data_time = now_h
    hd2.handle = 1
    hd2.state = DeviceState(buttons=0, lx=0, ly=0, rx=128, ry=128)   # «застрявший вниз» стик
    hd2.last_data_time = now_h - 5.0                                 # но отчётов нет уже 5 секунд
    hm.devices = {hd1.path: hd1, hd2.path: hd2}
    st_h = hm.combined_state()
    assert st_h.buttons == 1 and st_h.lx == 255 and st_h.ly == 128, st_h
    hd1.last_data_time = now_h - 5.0
    assert hm.combined_state() == DeviceState()
    print("  [ok] HID-сторож: интерфейс без отчётов > 0.4 с считается нейтральным (нет «залипшего» стика)")

    # 13. Служебные функции запуска с игрой: список процессов и защита от второго экземпляра
    names = running_process_names()
    assert len(names) > 0 and all(n == n.lower() for n in names), "не удалось получить список процессов"
    print(f"  [ok] Список процессов Windows доступен (процессов: {len(names)})")
    h1 = acquire_single_instance()
    if h1 is not None:
        h2 = acquire_single_instance()
        assert h2 is None, "мьютекс не защищает от второго экземпляра"
        kernel32.CloseHandle(h1)
        print("  [ok] Защита от второго экземпляра драйвера (мьютекс) работает")
    else:
        print("  [i] Драйвер уже запущен — проверка мьютекса пропущена")

    print("Все проверки пройдены.")
    return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    enable_utf8_stdout()
    parser = argparse.ArgumentParser(
        description="Драйвер: Betop BFM Gamepad (Game Stick, 20BC:5500) -> клавиатура/мышь для Dark Souls Remastered")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="путь к config.json")
    parser.add_argument("--list", action="store_true", help="показать найденные HID-интерфейсы донгла и выйти")
    parser.add_argument("--check", action="store_true", help="проверка джойстика (без эмуляции ввода)")
    parser.add_argument("--test-emit", action="store_true",
                        help="обычный режим, но без проверки активного окна (для теста в Блокноте)")
    parser.add_argument("--no-focus", action="store_true", help="то же, что --test-emit")
    parser.add_argument("--verbose", action="store_true", help="печатать все изменения состояния джойстика")
    parser.add_argument("--selftest", action="store_true", help="самопроверка логики без устройства")
    parser.add_argument("--seconds", type=float, default=0.0, help="для --check: сколько секунд наблюдать (0 = до Ctrl+C)")
    parser.add_argument("--with-game", action="store_true",
                        help="запустить Dark Souls после небольшой задержки и выйти после её закрытия (для ярлыка)")
    parser.add_argument("--game", default="", help="путь к DarkSoulsRemastered.exe для --with-game (по умолчанию из config.json)")
    parser.add_argument("--game-delay", type=float, default=-1.0,
                        help="задержка перед запуском игры, сек (по умолчанию из config.json)")
    parser.add_argument("--minimize", action="store_true", help="свернуть окно драйвера (для ярлыка)")
    parser.add_argument("--xinput", action="store_true",
                        help="режим виртуального Xbox 360-контроллера (XInput, по умолчанию)")
    parser.add_argument("--keyboard", action="store_true",
                        help="режим эмуляции клавиатуры и мыши по DarkSoulsKeys.ini (прежний режим)")
    parser.add_argument("--install-proxy", action="store_true",
                        help="установить xinput1_3.dll-прокси в папку игры (оригинал сохраняется как xinput1_3.dll.orig) и выйти")
    parser.add_argument("--uninstall-proxy", action="store_true",
                        help="восстановить оригинальный xinput1_3.dll в папке игры и выйти")
    parser.add_argument("--version", action="store_true", help="версия")
    args = parser.parse_args(argv)

    if args.version:
        print(APP_NAME, APP_VERSION)
        return 0
    if args.selftest:
        return cmd_selftest()

    cfg = load_config(args.config, create=not (args.list or args.check or args.seconds > 0))
    if args.list:
        return cmd_list(cfg)
    if args.check:
        return cmd_check(cfg, args.seconds)
    if args.keyboard:
        cfg["mode"] = "keyboard"
    elif args.xinput:
        cfg["mode"] = "xinput"
    game_exe = str(args.game or cfg.get("game_exe") or "")
    if args.install_proxy or args.uninstall_proxy:
        ok, msg = install_xinput_proxy(game_exe) if args.install_proxy else uninstall_xinput_proxy(game_exe)
        print(("[ok] " if ok else "[!] ") + msg)
        return 0 if ok else 1
    force_global = bool(args.test_emit or args.no_focus)
    if force_global:
        cfg["only_when_target_active"] = False
    delay_override = args.game_delay if (args.game_delay is not None and args.game_delay >= 0) else None
    return run_driver(cfg, args.config, force_global=force_global, verbose=bool(args.verbose),
                      with_game=bool(args.with_game), minimize=bool(args.minimize),
                      game_override=(args.game or None), delay_override=delay_override)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
