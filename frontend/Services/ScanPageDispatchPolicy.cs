namespace FaceVault.Services;

public static class ScanPageDispatchPolicy
{
    public static bool ShouldEnqueue(bool hasThreadAccess) => !hasThreadAccess;
}
