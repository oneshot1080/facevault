using System;

namespace FaceVault.Services;

public static class BackendLifecyclePolicy
{
    public static readonly TimeSpan ShutdownGracePeriod = TimeSpan.FromSeconds(5);
}
