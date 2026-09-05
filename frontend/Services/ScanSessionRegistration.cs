using System;

namespace FaceVault.Services;

public static class ScanSessionRegistration
{
    public static IScanSessionCoordinator Create(IBackendClient backend, Action completed) =>
        new ScanSessionCoordinator(backend, completed);

    public static IScanSessionCoordinator Create(
        IBackendClient backend,
        Action completed,
        IScanNotificationScheduler notificationScheduler) =>
        new ScanSessionCoordinator(backend, completed, notificationScheduler);
}
