"""Current-user Windows DPAPI storage outside the repository; never plaintext."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import tempfile

PATH = Path(tempfile.gettempdir()) / "ai-saas-expense-test-credentials.dpapi"


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def transform(value, decrypt=False):
    buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    output = Blob()
    library = ctypes.windll.crypt32
    function = library.CryptUnprotectData if decrypt else library.CryptProtectData
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise RuntimeError("DPAPI operation failed")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree(output.data)


def save(password):
    PATH.write_bytes(transform(password.encode("utf-8")))


def load():
    return transform(PATH.read_bytes(), decrypt=True).decode("utf-8")
