from facevault.service.backend_instance import BackendInstanceLock


class FakeApi:
    ERROR_ALREADY_EXISTS = 183

    def __init__(self):
        self.last_error = 0
        self.initial_owners = []
        self.released = []
        self.closed = []

    def CreateMutex(self, _security, initial_owner, _name):
        self.initial_owners.append(initial_owner)
        return "mutex-handle"

    def GetLastError(self):
        return self.last_error

    def ReleaseMutex(self, handle):
        self.released.append(handle)

    def CloseHandle(self, handle):
        self.closed.append(handle)


def test_first_mutex_acquisition_owns_and_releases_handle():
    api = FakeApi()

    lock = BackendInstanceLock.acquire(api=api)

    assert lock.acquired is True
    assert api.initial_owners == [True]
    lock.close()
    assert api.released == ["mutex-handle"]
    assert api.closed == ["mutex-handle"]


def test_duplicate_mutex_acquisition_does_not_release_existing_owner():
    api = FakeApi()
    api.last_error = api.ERROR_ALREADY_EXISTS

    lock = BackendInstanceLock.acquire(api=api)

    assert lock.acquired is False
    lock.close()
    assert api.released == []
    assert api.closed == ["mutex-handle"]
