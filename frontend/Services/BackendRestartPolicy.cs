namespace FaceVault.Services
{
    public sealed class BackendRestartPolicy
    {
        private const int MaxRestartAttempts = 2;
        private int _restartAttempts;

        public bool TryAcquireRestart()
        {
            if (_restartAttempts >= MaxRestartAttempts)
                return false;

            _restartAttempts++;
            return true;
        }

        public void RecordHeartbeatSuccess() => _restartAttempts = 0;
    }
}
