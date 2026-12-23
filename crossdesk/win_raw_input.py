"""Windows relative mouse input on an owned, message-only window.

The low-level hook in native.py suppresses legacy events during remote control;
this independent WM_INPUT stream supplies motion without moving the local cursor.
Only source mode registers it. No drivers, cursor clipping, or global settings.
"""

import ctypes as C
import os
import threading


U16, U32, I32 = C.c_uint16, C.c_uint32, C.c_int32
HANDLE, WPARAM, LPARAM = C.c_void_p, C.c_size_t, C.c_ssize_t
WM_INPUT, WM_CLOSE, WM_DESTROY = 0xFF, 0x10, 0x02
RID_INPUT, RIDEV_INPUTSINK, RIDEV_REMOVE = 0x10000003, 0x100, 0x01
UINT_ERROR = 0xFFFFFFFF


class RAWINPUTHEADER(C.Structure):
    _fields_ = [("dwType", U32), ("dwSize", U32), ("hDevice", HANDLE), ("wParam", WPARAM)]


class RAWMOUSE(C.Structure):
    _fields_ = [("usFlags", U16), ("ulButtons", U32), ("ulRawButtons", U32),
                ("lLastX", I32), ("lLastY", I32), ("ulExtraInformation", U32)]


class RAWINPUT(C.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


class RAWINPUTDEVICE(C.Structure):
    _fields_ = [("usUsagePage", U16), ("usUsage", U16), ("dwFlags", U32), ("hwndTarget", HANDLE)]


class MSG(C.Structure):
    _fields_ = [("hwnd", HANDLE), ("message", U32), ("wParam", WPARAM), ("lParam", LPARAM),
                ("time", U32), ("x", I32), ("y", I32), ("lPrivate", U32)]


class Win32:
    def __init__(self):
        user = C.WinDLL("user32", use_last_error=True)
        kernel = C.WinDLL("kernel32", use_last_error=True)
        self.WNDPROC = C.WINFUNCTYPE(LPARAM, HANDLE, U32, WPARAM, LPARAM)
        class WNDCLASSEX(C.Structure):
            _fields_ = [("cbSize", U32), ("style", U32), ("lpfnWndProc", self.WNDPROC),
                        ("cbClsExtra", I32), ("cbWndExtra", I32), ("hInstance", HANDLE),
                        ("hIcon", HANDLE), ("hCursor", HANDLE), ("hbrBackground", HANDLE),
                        ("lpszMenuName", C.c_wchar_p), ("lpszClassName", C.c_wchar_p), ("hIconSm", HANDLE)]
        self.WindowClass = WNDCLASSEX
        def bind(dll, name, result, *arguments):
            function = getattr(dll, name)
            function.restype, function.argtypes = result, arguments
            return function
        self.GetModuleHandleW = bind(kernel, "GetModuleHandleW", HANDLE, C.c_wchar_p)
        self.RegisterClassExW = bind(user, "RegisterClassExW", U16, C.POINTER(WNDCLASSEX))
        self.UnregisterClassW = bind(user, "UnregisterClassW", I32, C.c_wchar_p, HANDLE)
        self.CreateWindowExW = bind(user, "CreateWindowExW", HANDLE, U32, C.c_wchar_p, C.c_wchar_p,
                                    U32, I32, I32, I32, I32, HANDLE, HANDLE, HANDLE, HANDLE)
        self.DefWindowProcW = bind(user, "DefWindowProcW", LPARAM, HANDLE, U32, WPARAM, LPARAM)
        self.DestroyWindow = bind(user, "DestroyWindow", I32, HANDLE)
        self.PostMessageW = bind(user, "PostMessageW", I32, HANDLE, U32, WPARAM, LPARAM)
        self.PostQuitMessage = bind(user, "PostQuitMessage", None, I32)
        self.GetMessageW = bind(user, "GetMessageW", I32, C.POINTER(MSG), HANDLE, U32, U32)
        self.DispatchMessageW = bind(user, "DispatchMessageW", LPARAM, C.POINTER(MSG))
        self.RegisterRawInputDevices = bind(user, "RegisterRawInputDevices", I32,
                                            C.POINTER(RAWINPUTDEVICE), U32, U32)
        self.GetRawInputData = bind(user, "GetRawInputData", U32, HANDLE, U32, HANDLE,
                                    C.POINTER(U32), U32)

    @staticmethod
    def error(operation):
        return OSError(f"{operation}: {C.WinError(C.get_last_error())}")


class WindowsRawMouse:
    def __init__(self, on_mouse, api=None):
        self.on_mouse, self.api = on_mouse, api
        self.thread = None
        self.hwnd = None
        self.error = None
        self.ready, self.startup, self.stopping = threading.Event(), threading.Event(), threading.Event()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="crossdesk-raw-mouse")
        self.thread.start()
        if not self.startup.wait(3) or not self.alive():
            self.stop()
            raise RuntimeError(f"Windows 상대 마우스 입력을 시작할 수 없습니다: {self.error or '시작 시간 초과'}")

    def alive(self):
        return bool(self.thread and self.thread.is_alive() and self.ready.is_set()
                    and not self.stopping.is_set() and self.error is None)

    def stop(self):
        self.stopping.set()
        self.ready.clear()
        hwnd = self.hwnd
        if hwnd and self.api:
            self.api.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)

    def _read(self, handle):
        packet = RAWINPUT()
        size = U32(C.sizeof(packet))
        count = self.api.GetRawInputData(handle, RID_INPUT, C.byref(packet), C.byref(size), C.sizeof(RAWINPUTHEADER))
        if count == UINT_ERROR:
            raise self.api.error("GetRawInputData")
        if count < C.sizeof(RAWINPUTHEADER):
            raise RuntimeError("Windows 마우스 입력 헤더가 잘렸습니다.")
        if packet.header.dwType != 0:  # RIM_TYPEMOUSE only
            return
        if count < C.sizeof(RAWINPUT) or packet.header.dwSize != count:
            raise RuntimeError("Windows 마우스 입력 크기가 올바르지 않습니다.")
        mouse = packet.mouse
        self.on_mouse(mouse.usFlags, mouse.lLastX, mouse.lLastY)

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == WM_INPUT:
            try:
                if not self.stopping.is_set():
                    self._read(lparam)
            except Exception as exc:
                # Never let a Python exception escape a native WNDPROC. The
                # watchdog observes this failure and restores local ownership.
                self.error = exc
                self.ready.clear()
                self.api.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            # Required for foreground WM_INPUT cleanup, even on read failure.
            self.api.DefWindowProcW(hwnd, message, wparam, lparam)
            return 0
        if message == WM_CLOSE:
            self.api.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            self.hwnd = None
            self.api.PostQuitMessage(0)
            return 0
        return self.api.DefWindowProcW(hwnd, message, wparam, lparam)

    def _run(self):
        registered = class_registered = False
        instance = None
        name = f"CrossDeskRawMouse_{os.getpid()}_{id(self)}"
        try:
            if self.api is None:
                self.api = Win32()
            api = self.api
            instance = api.GetModuleHandleW(None)
            self._callback = api.WNDPROC(self._window_proc)  # Retain until window is destroyed.
            window_class = api.WindowClass()
            window_class.cbSize = C.sizeof(window_class)
            window_class.lpfnWndProc = self._callback
            window_class.hInstance, window_class.lpszClassName = instance, name
            if not api.RegisterClassExW(C.byref(window_class)):
                raise api.error("RegisterClassExW")
            class_registered = True
            self.hwnd = api.CreateWindowExW(0, name, "CrossDesk input", 0, 0, 0, 0, 0,
                                             HANDLE(-3), None, instance, None)  # HWND_MESSAGE
            if not self.hwnd:
                raise api.error("CreateWindowExW")
            device = RAWINPUTDEVICE(1, 2, RIDEV_INPUTSINK, self.hwnd)
            if not api.RegisterRawInputDevices(C.byref(device), 1, C.sizeof(device)):
                raise api.error("RegisterRawInputDevices")
            registered = True
            if self.stopping.is_set():
                return
            self.ready.set()
            self.startup.set()
            message = MSG()
            while not self.stopping.is_set():
                result = api.GetMessageW(C.byref(message), None, 0, 0)
                if result == -1:
                    raise api.error("GetMessageW")
                if result == 0:
                    break
                api.DispatchMessageW(C.byref(message))
        except Exception as exc:
            self.error = exc
        finally:
            self.ready.clear()
            self.startup.set()
            if registered:
                device = RAWINPUTDEVICE(1, 2, RIDEV_REMOVE, None)
                self.api.RegisterRawInputDevices(C.byref(device), 1, C.sizeof(device))
            if self.hwnd:
                self.api.DestroyWindow(self.hwnd)
                self.hwnd = None
            if class_registered:
                self.api.UnregisterClassW(name, instance)
