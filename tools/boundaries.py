"""Small source and Git policies for the offline skeleton."""

import ast
import re
import sys
from importlib.util import resolve_name
from pathlib import PurePosixPath

PACKAGE = "barlink_studio"
PUBLIC = {
    "dispatcher": {"accepted_inputs", "accounts", "closure", "execution", "host_checks", "lifecycle"},
    "secure_listener": {"https_entry"},
    "delivery": {"admission", "candidate_review", "candidate_store", "volume", "real_candidate"},
    "https_entry": {"accounts", "delivery_api", "workbench"},
    "delivery_api": {"admission", "auth_api", "accounts", "transfer"},
    "transfer": {"accounts", "admission", "delivery"},
    "accepted_inputs": {"admission", "delivery", "reclaim", "recovery"},
    "lifecycle": {"accepted_inputs", "transfer", "admission", "delivery", "reclaim", "recovery", "volume"},
    "janitor": {"accepted_inputs", "accounts", "admission", "auth_api", "delivery", "volume", "lifecycle"},
    "candidate_store": {"admission", "execution", "capacity", "volume", "candidate_review", "real_candidate"},
    "candidate_worker": {"volume", "candidate_qc"},
    "candidate_qc": {"frame_clock", "video_probe"},
    "candidate_review": {"candidate_qc"},
    "word_layout": {"cut_contract"},
    "caption_layer": {"cut_contract", "word_layout"},
    "real_frames": {"cut_contract", "word_layout"},
    "real_candidate": {"candidate_review", "cut_contract", "real_review"},
    "real_mix": {"cut_contract", "mix_contract", "mix_review"},
    "real_review": {"real_mix", "candidate_qc", "caption_layer", "cut_contract", "k2_media", "k2_trace"},
    "k2_media": {"candidate_qc", "cut_contract", "volume"},
    "k2_trace": {"cut_contract", "cut_render", "frame_clock"},
    "music_library": {"music_bridge", "mix_contract", "cut_contract"},
    "mix_contract": {"cut_contract"},
    "mix_render": {"cut_contract", "mix_contract", "accent_render"},
    "mix_review": {"cut_contract"},
    "music_bridge": {"admission", "execution", "fixed", "volume"},
    "accent_assets": {"fixed", "cut_contract"},
    "adornment": {"cut_contract"},
    "accent_paint": {"adornment", "cut_contract"},
    "accent_select": {"adornment", "cut_contract"},
    "accent_review": {"adornment", "cut_contract", "cut_render"},
    "accent_render": {"adornment", "cut_render", "cut_contract", "accent_review"},
    "fixed": {"volume"},
    "cut_contract": {"contracts"},
    "finecut": {"cut_contract", "visual_a"},
    "visual_a": {"cut_contract", "contracts"},
    "technical": {"cut_contract", "speech", "visual_a"},
    "cut_review": {"cut_contract", "contracts", "business", "visual_a"},
    "cut_render": {"cut_contract", "cut_review", "frame_clock"},
    "cut_bridge": {"admission", "execution", "cut_contract", "cut_review", "visual_a"},
    "core": {"business", "contracts", "infrastructure", "storage_db"},
    "schema": {"infrastructure", "contracts"},
    "accounts": {"storage_db"},
    "storage_db": {"contracts", "infrastructure", "schema", "queue_schema"},
    "queue_schema": set(),
    "host_checks": {"capacity", "delivery"},
    "manual": {"admission", "closure", "execution", "host_checks", "recovery", "storage_db"},
    "admission": {"accounts", "storage_db", "submission", "volume"},
    "preview": {"accounts", "admission", "auth_api", "delivery"},
    "preview_cpu": set(),
    "desk": {"preview", "accounts", "admission", "auth_api"},
    "workbench": {"preview", "desk", "accounts", "admission", "auth_api", "batch_api", "draft_api", "volume"},
    "batch_api": {"accounts", "auth_api", "admission", "volume", "closure"},
    "execution": {"admission"},
    "recovery": {"admission", "execution", "closure"},
    "closure": {"accounts", "admission", "execution"},
    "worker_api": {"admission", "accounts", "auth_api"},
    "capacity": {"accounts", "storage_db", "volume"},
    "drafts": {"capacity", "volume", "accounts"},
    "media_probe": {"volume"},
    "reclaim": {"volume"},
    "submission": {"volume", "capacity", "accounts", "storage_db"},
    "draft_api": {"auth_api", "accounts", "volume", "infrastructure", "submission"},
    "auth_api": {"accounts", "infrastructure"},
    "business": {"contracts"},
    "infrastructure": {"contracts"},
    "workers": {"contracts"},
}
LIGHT = {"__future__", "collections", "dataclasses", "enum", "typing", "uuid"}
DB = {"sqlite3", "_sqlite3", "psycopg", "psycopg2", "asyncpg", "sqlalchemy",
      "pg8000", "postgres", "database", "db", "orm", "pyodbc"}
PATH = re.compile(r"(?i)(?<!\w)[a-z]:/|^/|(?:^|/)experiments(?:/|$)|barlink-d81-prod|_barlink_p2b_|barlinkmediap3a9")
CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_)[\w]{22,}"
    r"|(?i:postgres(?:ql)?://[^/\s]+:[^/\s]+@"
    r"|(?:password|api_key|access_token|secret_key)\s*[:=]\s*['\"][^'\"]+['\"])"
)


def source_errors(path: PurePosixPath, source: str) -> list[str]:
    """Path is relative to src. Resolve relative imports before applying rules."""
    parts = path.parts
    if len(parts) < 2 or parts[0] != PACKAGE:
        return ["package"]
    area = parts[1].removesuffix(".py")
    package = ".".join(parts[:-1])
    errors = []

    def check(name: str, node: ast.AST) -> None:
        root, *tail = name.split(".")
        if area == "workers" and DB.intersection(name.lower().split(".")):
            reason = "worker-db"
        elif area == "workers" and root in {"hashlib", "_hashlib", "crypt", "_crypt"}:
            reason = "worker-password"
        elif "experiments" in name.lower().split("."):
            reason = "experiments"
        elif area == "contracts" and root not in LIGHT:
            reason = "contract"
        elif root == PACKAGE and parts[1:] == ("workers", "cleanup.py") and tail == ["volume"]:
            return
        elif root == PACKAGE:
            if len(tail) == 1 and tail[0] in PUBLIC.get(area, set()):
                return
            reason = "public-api"
        elif root == "importlib" or root not in sys.stdlib_module_names:
            reason = "dependency"
        else:
            return
        errors.append(f"{node.lineno}:{reason}")

    for node in ast.walk(ast.parse(source, filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                check(alias.name, node)
        elif isinstance(node, ast.ImportFrom):
            name = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                if alias.name.startswith("_") or alias.name == "*":
                    errors.append(f"{node.lineno}:private-import")
                check(f"{name}.{alias.name}" if name == PACKAGE else name, node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if PATH.search(node.value.replace("\\", "/")):
                errors.append(f"{node.lineno}:path")
            if area == "workers" and node.value.upper() in {
                "DATABASE_URL", "PGPASSWORD", "PGUSER", "PGSERVICE", "DB_PASSWORD"
            }:
                errors.append(f"{node.lineno}:worker-db")
        elif isinstance(node, ast.Call):
            func = node.func
            if getattr(func, "id", getattr(func, "attr", "")) in {
                "__import__", "import_module", "exec", "eval"
            }:
                errors.append(f"{node.lineno}:dynamic-import")
    return errors


def permitted_file(name: str) -> bool:
    """Apply an independent limit even to files force-added to the index."""
    if name in {".gitignore", ".gitattributes", "pyproject.toml", "README.md", "AGENTS.md"}:
        return True
    if name in {"web/studio.html", "web/studio.css", "web/studio.js", "web/transfer.js",
                "web/preview.js", "web/portal.js", "web/art.js", "web/tasks.js", "web/feedback.js", "web/outputs.js", "web/portal.css"}:
        return True
    path = PurePosixPath(name.lower())
    extensions = {"src": ".py", "tests": ".py", "tools": ".py", "docs": ".md"}
    return (len(path.parts) > 1 and path.suffix == extensions.get(path.parts[0])
            and not any(part.startswith(".") or part.split(".")[0] in {
                "secrets", "credentials", "runtime", "experiments", "media", "backups",
                "evidence", "venv", "data", "uploads", "output"
            } for part in path.parts))
