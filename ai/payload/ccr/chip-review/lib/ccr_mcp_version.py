"""Dependency versions shared by the release, isolated setup, and host checks."""

import hashlib

PYSLANG_VERSION = "12.2.0"
PYSLANG_MCP_VERSION = "0.1.0+ccr8"
MCP_VERSION = "1.29.0"
NANOBIND_BACKEND_VERSION = "1.0.0"
PYSLANG_MCP_WHEEL = f"pyslang_mcp-{PYSLANG_MCP_VERSION}-py3-none-any.whl"

# x86_64 keeps the CentOS-compatible SVX build; arm64 uses upstream PyPI wheels.
# No substitution by package version alone on either architecture.
COMPILER_WHEELS = {
    "linux-x86_64": {
        "pyslang-12.2.0-cp311-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl":
            "d4be59dede031f0388020274d12b1cef6ca78adce5835270accf46a7390389d1",
        "nanobind_backend-1.0.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl":
            "a9fbfe75661ffe702ef1de81f6f2e741ea76d3c1f3cc0ea8f0544b819a485a2f",
    },
    "linux-aarch64": {
        "pyslang-12.2.0-cp311-abi3-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl":
            "389e846c6ce56c5d38ce298243e3998e64f5789fd52d82387bca1d34a6bcc321",
        "nanobind_backend-1.0.0-cp312-cp312-manylinux_2_26_aarch64.manylinux_2_28_aarch64.whl":
            "4a42503f65cd595f97a31f24d21c6ddbd017ffcb808626d0134e475e0db25f3d",
    },
}


def verify_compiler_wheels(wheelhouse):
    expected = COMPILER_WHEELS.get(wheelhouse.name)
    if not expected:
        raise ValueError(f"No approved compiler wheels for {wheelhouse.name}")
    for name, digest in expected.items():
        wheel = wheelhouse / name
        if wheel.is_symlink() or not wheel.is_file() or hashlib.sha256(wheel.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Missing or mismatched compiler wheel: {wheel}")
    return tuple(expected)


if __name__ == "__main__":
    from importlib.metadata import PackageNotFoundError, version
    import runpy

    for package, expected in (("pyslang", PYSLANG_VERSION), ("pyslang-mcp", PYSLANG_MCP_VERSION),
                              ("mcp", MCP_VERSION),
                              ("nanobind-backend", NANOBIND_BACKEND_VERSION)):
        try:
            installed = version(package)
        except PackageNotFoundError:
            installed = "missing"
        if installed != expected:
            raise SystemExit(f"CCR MCP requires {package}=={expected}, found {installed}; "
                             "run setup-isolated-pyslang-mcp in a fresh CCR installation")
    runpy.run_module("pyslang_mcp", run_name="__main__", alter_sys=True)
