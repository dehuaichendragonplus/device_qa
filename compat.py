"""Windows / macOS 双平台兼容层（只用标准库）。

- 文件锁：macOS / Linux 用 fcntl.flock，Windows 用 msvcrt.locking（锁文件首字节，阻塞重试）。
- 进程存活：POSIX 用 os.kill(pid, 0)；Windows 上 os.kill(pid, 0) 会直接 TerminateProcess 结束目标进程，
  所以改用 OpenProcess + GetExitCodeProcess 判断。
- 子进程文本：Windows 默认按本地代码页（中文系统是 cp936）解码，adb / git 输出 UTF-8 会乱码或抛异常，
  统一用 TEXT（UTF-8 + errors=replace）。
"""
import os
import shutil
import sys
import time

IS_WIN = sys.platform.startswith("win")
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}

if IS_WIN:
    import msvcrt

    def lock_file(f):
        f.seek(0)
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)   # LK_LOCK 自己会重试 10 次（约 10 秒）后失败
                return
            except OSError:
                time.sleep(0.05)

    def unlock_file(f):
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def lock_file(f):
        fcntl.flock(f, fcntl.LOCK_EX)

    def unlock_file(f):
        fcntl.flock(f, fcntl.LOCK_UN)


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5   # ERROR_ACCESS_DENIED：进程存在但无权查询
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == 259             # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def exe(name):
    """命令的可执行路径：Windows 上 claude / npm 之类是 .cmd，subprocess 不带 shell 时要给完整路径才找得到。"""
    return shutil.which(name) or name
