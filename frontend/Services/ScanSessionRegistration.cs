namespace FaceVault.Services;

public static class ScanSessionRegistration
{
    public static IScanSessionCoordinator Create(IGrpcService grpc, Action completed) =>
        new ScanSessionCoordinator(grpc, completed);

    public static IScanSessionCoordinator Create(
        IGrpcService grpc,
        Action completed,
        IScanNotificationScheduler notificationScheduler) =>
        new ScanSessionCoordinator(grpc, completed, notificationScheduler);
}
