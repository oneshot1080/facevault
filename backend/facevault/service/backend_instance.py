"""Single-instance guard for the per-session FaceVault backend."""

from __future__ import annotations

from dataclasses import dataclass


MUTEX_NAME = r"Local\FaceVault.Backend"


@dataclass
class BackendInstanceLock:
    acquired: bool
    _api: object | None = None
    _handle: object | None = None

    @classmethod
    def acquire(cls, name: str = MUTEX_NAME, api: object | None = None) -> "BackendInstanceLock":
        if api is None:
            if __import__("os").name != "nt":
                return cls(acquired=True)
            import win32api
            import win32event

            class WindowsMutexApi:
                ERROR_ALREADY_EXISTS = 183
                CreateMutex = staticmethod(win32event.CreateMutex)
                GetLastError = staticmethod(win32api.GetLastError)
                ReleaseMutex = staticmethod(win32event.ReleaseMutex)
                CloseHandle = staticmethod(win32api.CloseHandle)

            api = WindowsMutexApi()

        handle = api.CreateMutex(None, False, name)
        already_exists = api.GetLastError() == api.ERROR_ALREADY_EXISTS
        return cls(acquired=not already_exists, _api=api, _handle=handle)

    def close(self) -> None:
        if self._handle is None or self._api is None:
            return
        try:
            if self.acquired:
                self._api.ReleaseMutex(self._handle)
        finally:
            self._api.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self) -> "BackendInstanceLock":
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.close()
