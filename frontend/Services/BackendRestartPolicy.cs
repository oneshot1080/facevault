using System;

namespace FaceVault.Services
{
    public sealed class BackendRestartPolicy
    {
        private const int MaxRestartAttempts = 2;
        private int _restartAttempts;
        private readonly object _sync = new();

        public bool TryAcquireRestart()
        {
            lock (_sync)
            {
                if (_restartAttempts >= MaxRestartAttempts)
                    return false;

                _restartAttempts++;
                return true;
            }
        }

        public void RecordHeartbeatSuccess()
        {
            lock (_sync)
            {
                _restartAttempts = 0;
            }
        }

        public void Reset() => RecordHeartbeatSuccess();
    }
}
