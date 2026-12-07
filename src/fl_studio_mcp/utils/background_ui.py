"""Operate FL Studio windows without moving the pointer or taking focus.

Captures use PrintWindow, so a covered (but not minimized) FL window still renders.
Input is posted as window messages to FL's own windows; the user's mouse, keyboard
and foreground application stay untouched.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
PW_RENDERFULLCONTENT = 2


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BackgroundUI:
    """Background helpers bound to an FLWindows(activate=False) context."""

    def __init__(self, window):
        self.window = window
        u = window.user
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        g = self.gdi
        u.IsIconic.argtypes = [wintypes.HWND]
        u.GetWindowDC.argtypes = [wintypes.HWND]
        u.GetWindowDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        u.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
        u.ChildWindowFromPointEx.restype = wintypes.HWND
        u.MapVirtualKeyW.restype = wintypes.UINT
        u.IsWindow.argtypes = [wintypes.HWND]
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteDC.argtypes = [wintypes.HDC]

    def require_restored(self):
        if self.window.user.IsIconic(self.window.root):
            raise RuntimeError(
                "FL Studio is minimized; restore it (it may stay behind other windows)"
            )

    def _owned(self, hwnd):
        if not self.window.user.IsWindow(hwnd) or self.window._pid(hwnd) != self.window.process_id:
            raise RuntimeError("The FL Studio window closed or changed owner")

    def capture(self, hwnd):
        """Render one FL window into a PIL image, even when other windows cover it."""
        from PIL import Image

        self._owned(hwnd)
        left, top, right, bottom = self.window.rect(hwnd)
        width, height = right - left, bottom - top
        if not (0 < width <= 8000 and 0 < height <= 8000):
            raise RuntimeError("Unexpected FL window dimensions")
        u, g = self.window.user, self.gdi
        source = u.GetWindowDC(hwnd)
        if not source:
            raise RuntimeError("Cannot read the FL window")
        memory = g.CreateCompatibleDC(source)
        bitmap = g.CreateCompatibleBitmap(source, width, height)
        try:
            g.SelectObject(memory, bitmap)
            if not u.PrintWindow(hwnd, memory, PW_RENDERFULLCONTENT):
                raise RuntimeError("FL Studio did not render the window")
            header = _BitmapInfoHeader(
                ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0, 0, 0, 0, 0, 0
            )
            buffer = ctypes.create_string_buffer(width * height * 4)
            if not g.GetDIBits(memory, bitmap, 0, height, buffer, ctypes.byref(header), 0):
                raise RuntimeError("Cannot copy the FL window pixels")
        finally:
            g.DeleteObject(bitmap)
            g.DeleteDC(memory)
            u.ReleaseDC(hwnd, source)
        image = Image.frombuffer("RGBA", (width, height), buffer, "raw", "BGRA", 0, 1)
        return image.convert("RGB")

    def post_key(self, hwnd, virtual_key):
        self._owned(hwnd)
        u = self.window.user
        scan = u.MapVirtualKeyW(virtual_key, 0)
        u.PostMessageW(hwnd, WM_KEYDOWN, virtual_key, 1 | scan << 16)
        time.sleep(0.03)
        u.PostMessageW(hwnd, WM_KEYUP, virtual_key, 1 | scan << 16 | 0xC0000000)

    def post_click(self, hwnd, offset, button="left"):
        """Click at an offset inside hwnd (window coordinates) via messages only."""
        self._owned(hwnd)
        u = self.window.user
        left, top, right, bottom = self.window.rect(hwnd)
        x, y = round(left + offset[0]), round(top + offset[1])
        if not (left <= x < right and top <= y < bottom):
            raise RuntimeError("Click target lies outside the FL window")
        target = hwnd
        for _ in range(16):  # deepest visible, enabled child under the point
            point = wintypes.POINT(x, y)
            u.ScreenToClient(target, ctypes.byref(point))
            child = u.ChildWindowFromPointEx(target, point, 1 | 2)
            if not child or child == target:
                break
            target = child
        self._owned(target)
        point = wintypes.POINT(x, y)
        u.ScreenToClient(target, ctypes.byref(point))
        position = (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF)
        u.PostMessageW(target, WM_MOUSEMOVE, 0, position)
        down, up, held = (
            (WM_RBUTTONDOWN, WM_RBUTTONUP, 0x0002) if button == "right"
            else (WM_LBUTTONDOWN, WM_LBUTTONUP, 0x0001)
        )
        u.PostMessageW(target, down, held, position)
        time.sleep(0.05)
        u.PostMessageW(target, up, 0, position)

    def wait_windows(self, class_name, count=1, title=None, timeout=3.0, exclude=()):
        deadline = time.monotonic() + timeout
        found = []
        while time.monotonic() < deadline:
            found = [h for h in self.window.windows(class_name, title) if h not in exclude]
            if len(found) == count:
                return found
            time.sleep(0.05)
        raise RuntimeError(
            "Expected %d FL %s window(s), found %d" % (count, title or class_name, len(found))
        )

    def wait_closed(self, hwnd, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.window.user.IsWindow(hwnd) or not self.window.user.IsWindowVisible(hwnd):
                return
            time.sleep(0.05)
        raise RuntimeError("FL window did not close")
