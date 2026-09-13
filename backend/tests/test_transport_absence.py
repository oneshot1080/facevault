from pathlib import Path
import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
FACEVAULT_SRC_DIR = BACKEND_DIR / "facevault"
TESTS_DIR = BACKEND_DIR / "tests"


def test_no_proto_or_pipe_artifacts_in_backend_source():
    forbidden_files = list(FACEVAULT_SRC_DIR.rglob("*.proto"))
    forbidden_files.extend(FACEVAULT_SRC_DIR.rglob("*_pb2.py"))
    forbidden_files.extend(FACEVAULT_SRC_DIR.rglob("*_pb2_grpc.py"))
    forbidden_files.extend(FACEVAULT_SRC_DIR.rglob("named_pipe_proxy.py"))

    assert not forbidden_files, f"Legacy transport artifacts found in backend source: {[str(p) for p in forbidden_files]}"


def test_no_legacy_named_pipe_test_exists():
    pipe_test = TESTS_DIR / "test_named_pipe_transport.py"
    assert not pipe_test.exists(), f"Legacy named pipe test must be removed: {pipe_test}"


def test_no_grpc_or_proto_or_pipe_imports_in_production_code():
    py_files = [p for p in FACEVAULT_SRC_DIR.rglob("*.py") if "__pycache__" not in str(p)]

    violations = []
    forbidden_tokens = ["import grpc", "from grpc", "photomgmt_pb2", "named_pipe_proxy", "50051", "run-grpc"]

    for file_path in py_files:
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        for token in forbidden_tokens:
            if token in content:
                violations.append(f"{file_path.name} contains forbidden token: {token}")

    assert not violations, f"Production code violates transport absence:\n" + "\n".join(violations)
