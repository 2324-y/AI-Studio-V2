"""Offline R1 checks. Run with the workspace Python, -I -B -X utf8."""

import hashlib
import importlib
import subprocess
import sys
import unittest
from pathlib import Path, PurePosixPath

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
WORKSPACE = ROOT.parent
SRC = ROOT / "src"
sys.path.insert(0, str(TOOLS))

from boundaries import CREDENTIAL, PACKAGE, permitted_file, source_errors

BASELINE = "docs/V2_ARCHITECTURE_BASELINE_v0.2.md"
SHA256 = "d5832975259ea6224207f116c5a527cb6c226dcafb612d7195bdb022cf910dd7"
REQUIRED = {
    "README.md", "AGENTS.md", ".gitignore", ".gitattributes", "pyproject.toml",
    BASELINE, "docs/decisions.md", "tools/check.py", "tools/boundaries.py",
    "tests/test_boundaries.py", "tests/test_package.py",
}
IGNORED = {
    ".env", ".env.local", "local.env", "credentials.json", "secrets/db.txt",
    "auth.pem", "cert.pfx", "private.key", ".venv/pyvenv.cfg", "runtime/config.toml",
    "experiments/trial.py", "evidence/report.md", "backups/state.dump", "data/a.bin",
    "media/source.bin", "outputs/film.mp4", "voice.wav", "title.srt", "state.sqlite",
    "src/__pycache__/core.pyc", "worker.log", "models/a.onnx", "settings.local.toml",
}


def git(*args: str, stdin: bytes = b"") -> bytes:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args], input=stdin, stdout=subprocess.PIPE,
        check=True, timeout=15,
    ).stdout


def paths(data: bytes) -> set[str]:
    return set(data.decode("utf-8").split("\0")) - {""}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def inspect_file(name: str, raw: bytes) -> None:
    require(permitted_file(name), "Unexpected file type or location in Git scope")
    require(b"\0" not in raw and not CREDENTIAL.search(raw.decode("utf-8")),
            "Binary or possible credential in Git scope")
    if name == BASELINE:
        require(hashlib.sha256(raw).hexdigest() == SHA256, "Baseline digest mismatch")
    if name.startswith("src/"):
        problems = source_errors(PurePosixPath(name).relative_to("src"), raw.decode("utf-8"))
        require(not problems, f"{name} {problems}")


def check_workspace() -> None:
    require(sys.version_info[:2] == (3, 12) and sys.flags.isolated
            and Path(sys.prefix) == WORKSPACE / "runtime" / ".venv"
            and sys.prefix != sys.base_prefix, "Use the isolated Python 3.12 as documented")
    require(ROOT.name == "System_studio_v2" and (ROOT / ".git").is_dir()
            and Path(git("rev-parse", "--show-toplevel").decode().strip()) == ROOT,
            "Unexpected Git root")
    for directory in (WORKSPACE, ROOT, ROOT / ".git", SRC, ROOT / "docs", TOOLS,
                      ROOT / "tests", *(WORKSPACE / item for item in
                                       ("experiments", "runtime", "evidence", "backups"))):
        require(directory.is_dir() and not directory.is_symlink() and not directory.is_junction(),
                "Missing or redirected directory")
        if directory != ROOT:
            require(not (directory / ".git").exists(), "Unexpected Git boundary")
    print("PASS workspace and environment")


def check_files() -> list[str]:
    web = ROOT / "web"
    require(web.is_dir() and not web.is_symlink() and not web.is_junction(), "Redirected web directory")
    index = paths(git("ls-files", "--cached", "-z"))
    visible = index | paths(git("ls-files", "--others", "--exclude-standard", "-z"))
    require({"web/studio.html", "web/studio.css", "web/studio.js", "web/transfer.js"} <= visible,
            "Missing workbench source")
    require(REQUIRED <= visible, "Missing or hidden project files")
    probe = "\0".join(sorted(visible | IGNORED)).encode() + b"\0"
    ignored = paths(git("check-ignore", "--no-index", "-z", "--stdin", stdin=probe))
    require(ignored == IGNORED and not ignored & visible, "Ignore policy mismatch")
    modules = []
    for name in sorted(visible):
        path = ROOT / name
        require(permitted_file(name) and not path.is_symlink() and path.is_file(),
                "Unapproved file or link in Git scope")
        raw = path.read_bytes()
        inspect_file(name, raw)
        if name in index:
            staged = git("show", ":" + name)
            if staged != raw:
                inspect_file(name, staged)
        if name.startswith("src/"):
            parts = PurePosixPath(name).relative_to("src").with_suffix("").parts
            modules.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    for path in SRC.rglob("*"):
        require(not path.is_symlink() and not path.is_junction(), "Redirected source")
        if path.suffix == ".py":
            require(path.relative_to(ROOT).as_posix() in visible, "Hidden Python module")
    print(f"PASS baseline, {len(IGNORED)} ignore probes, {len(visible)} files, "
          f"{len(index)} indexed, AST boundaries")
    return modules


def main() -> int:
    check_workspace()
    modules = check_files()
    sys.path.insert(0, str(SRC))
    for name in modules:
        module = importlib.import_module(name)
        require(Path(module.__file__).resolve().is_relative_to(SRC), "Wrong import origin")
    require(PACKAGE in modules, "Package missing")
    print(f"PASS {len(modules)} local imports")
    tests = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    require(tests.countTestCases() > 0, "No tests discovered")
    return 0 if unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(tests).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
