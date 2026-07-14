using System;
using System.Threading;
using System.Threading.Tasks;

namespace FaceVault.Services;

public sealed class BackendStartupCoordinator
{
    private readonly SemaphoreSlim _gate = new(1, 1);
    private readonly TimeSpan _pollInterval;
    private readonly TimeSpan _readyTimeout;

    public BackendStartupCoordinator(TimeSpan? pollInterval = null, TimeSpan? readyTimeout = null)
    {
        _pollInterval = pollInterval ?? TimeSpan.FromMilliseconds(250);
        _readyTimeout = readyTimeout ?? TimeSpan.FromSeconds(10);
    }

    public async Task<bool> EnsureReadyAsync(Func<Task<bool>> ping, Func<Task> spawn)
    {
        await _gate.WaitAsync();
        try
        {
            if (await ping())
                return true;

            await spawn();
            var deadline = DateTime.UtcNow.Add(_readyTimeout);
            while (DateTime.UtcNow < deadline)
            {
                await Task.Delay(_pollInterval);
                if (await ping())
                    return true;
            }

            return false;
        }
        finally
        {
            _gate.Release();
        }
    }
}
