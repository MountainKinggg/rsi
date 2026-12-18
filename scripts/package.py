"""Build the self-contained evidence archive from an allowlist. Never read live credentials."""

import argparse
import hashlib
import json
import re
import stat
import tempfile
from collections import Counter
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
DOCS = ("slides.pptx", "slides.pdf", "讲解.html", "RESULTS.md", "metrics.json", "README.md", "GUIDE.md")
SOURCE = (
    "rsi",
    "setup_data.sh",
    "config.json",
    ".env.example",
    ".gitignore",
    "make_explain.py",
    "core/*.py",
    "diagnostics/*.py",
    "scripts/*.py",
    "scripts/*.mjs",
    "tests/*.py",
    "tests/harnesses/*/*.py",
    "improver/prompts/*.md",
    "improver/recipes/*/*.py",
    "harnesses/*/*/*.py",
    "harnesses/*/*/*.json",
    "harnesses/*/*/*.md",
    "splits/*.json",
    "history/*.json",
    "history/*.md",
    "history/*/*.md",
    "history/*/*.json",
    "history/*/*.jsonl",
    "history/*/screens/*.json",
    "history/*/policies/*.json",
    "history/*/improver_logs/*.jsonl",
    "provenance/*.txt",
    "provenance/*.json",
    "guide/*.html",
    "guide/*.js",
    "guide/*.css",
    "runs/final-*.json",
)
ENCODE = {"ensure_ascii": False, "separators": (",", ":"), "allow_nan": False}
DENY = re.compile(
    r"/(?:Users|home)/[a-z0-9._-]+/|(?:sk-or-v1-|sk-proj-|sk-)[A-Za-z0-9_-]{15,}|"
    r"\bBearer\s+[a-zA-Z0-9\/+_.=-]{18,}|<think(?:ing)?>|"
    r'"reasoning(?:_details|_content)?"\s*:\s*(?!"?\s*\\?\{)',
    re.I,
)


def sanitize(text):
    home = Path.home()
    text = text.replace(str(ROOT), "<project>")
    if ROOT.is_relative_to(home) and ROOT.parent != home:
        # A size-limited traceback can begin partway into a local path.
        # Match even an incomplete home directory before the project folder.
        subpath = "/" + ROOT.relative_to(home).as_posix() + "/"
        if subpath in text:
            text = re.sub(r"(?<![\w./-])[\w./-]*" + re.escape(subpath), "<project>/", text)
        text = text.replace(str(ROOT.parent), "<workspace>")
    text = text.replace(str(home), "<home>")
    return re.sub(r"/(?:Users|home)/[\w.-]+/", "<home>/", text)


def sha(b):
    return hashlib.sha256(b).hexdigest()


REVIEW_TOOLS = {
    "audit_query",
    "resolve_query",
    "independent_answer",
    "resolve_disagreement",
    "specify_request",
    "reconcile",
    "challenge_result",
    "resolve_challenge",
}


def public_arguments(name, arguments):
    if name not in REVIEW_TOOLS:
        return arguments
    # Review actions can contain long free-form justifications. Preserve only
    # executable SQL, the decision labels and a digest of malformed arguments.
    try:
        parsed = json.loads(arguments)
        if not isinstance(parsed, dict):
            raise TypeError()
    except (ValueError, TypeError):
        data = arguments.encode() if isinstance(arguments, str) else json.dumps(arguments).encode()
        return json.dumps({"invalid_json_sha256": sha(data)}, **ENCODE)
    export = {
        k: v
        for k, v in parsed.items()
        if k
        in (
            "sql",
            "correction",
            "probes",
            "probe",
            "decision",
            "verdict",
            "choice",
            "finding",
            "issue",
            "invalid_json_sha256",
        )
    }
    return json.dumps(export, **ENCODE)


def trace(line):
    """Retain costs and tool calls. Strip model prose, tool output and original request messages."""
    row = json.loads(line)
    generated = row.get("response") or {}
    calls = []
    for i, c in enumerate(generated.get("tool_calls") or []):
        f = c.get("function") or {}
        if not f.get("name"):
            continue
        calls.append(
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {
                    "name": f["name"],
                    "arguments": public_arguments(f["name"], f.get("arguments", "")),
                },
            }
        )
    response = {"role": "assistant", "content": "", "tool_calls": calls}
    usage = {
        k: v
        for k, v in row["usage"].items()
        if k in ("prompt_tokens", "completion_tokens", "cost", "seconds", "finish_reason")
    }
    result = {"new_messages": [], "response": response, "usage": usage}
    if row.get("cached_from"):
        result["cached_from"] = row["cached_from"]
    if row.get("column_docs_sha256"):
        result["column_docs_sha256"] = row["column_docs_sha256"]
    for message in row.get("new_messages", []):
        prompt = message.get("content") or ""
        if (
            message.get("role") == "user"
            and "\n\nColumn meanings (what each column contains):\n" in prompt
        ):
            docs = prompt.partition("\n\nColumn meanings (what each column contains):\n")[2].partition(
                "\n\nQuestion: "
            )[0]
            result["column_docs_sha256"] = sha(docs.encode())
    return result


def improver(line):
    row = json.loads(line)
    if "calls" in row:
        return {"calls": [[name, args if name == "finish" else ""] for name, args in row["calls"]]}
    if "forced_finish" in row:
        return {"forced_finish": row["forced_finish"]}
    return {"tool": row.get("tool", "unknown")}


def ledger(line):
    row = json.loads(line)
    status = row["status"]
    row["status"] = status.split(":")[0] if status != "ok" else status
    return {
        k: row[k]
        for k in (
            "ts",
            "role",
            "tag",
            "model",
            "provider",
            "prompt_tokens",
            "completion_tokens",
            "cost",
            "seconds",
            "status",
        )
    }


def encoded(stream, convert):
    return sanitize(
        "".join(json.dumps(convert(line), **ENCODE) + "\n" for line in stream if line.strip())
    ).encode()


def load(path, name):
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
        raise ValueError(f"Expected project file for {name}")
    if name.endswith((".pptx", ".pdf")):
        return path.read_bytes()
    with path.open() as stream:
        if "/traj/" in name:
            data = encoded(stream, trace)
        elif "/improver_logs/" in name:
            data = encoded(stream, improver)
        elif name == "provenance/ledger.jsonl":
            data = encoded(stream, ledger)
        elif name.startswith("runs/") and name.endswith("/results.jsonl"):
            data = encoded(stream, json.loads)
        elif name.startswith("runs/") and name.endswith("/summary.json"):
            summary = json.load(stream)
            if "harness" in summary:
                summary["harness"] = Path(summary["harness"]).name
            data = (json.dumps(summary, indent=1) + "\n").encode()
        elif name.startswith("runs/") or (name.startswith("history/") and "/policies/" in name):
            data = sanitize(stream.read()).encode()
        else:
            data = stream.read().encode()
    text = data.decode()
    if path.suffix not in (".py", ".js", ".mjs") and DENY.search(text):
        raise ValueError(f"Review redactions for {name}")
    if str(ROOT) in text or str(Path.home()) + "/" in text:
        raise ValueError(f"Local path in {name}")
    if name == ".env.example" and any(
        line.strip() and not line.startswith("#") and line.partition("=")[2].strip()
        for line in text.splitlines()
    ):
        raise ValueError("The example must not provide a key")
    if name == "讲解.html" and '"preview":true' in text:
        raise ValueError("Draft page")
    return data


def selected(evidence_only):
    files = {}
    for pattern in SOURCE + (() if evidence_only else DOCS):
        for p in ROOT.glob(pattern):
            files[p.relative_to(ROOT).as_posix()] = p
    if not evidence_only:
        for item in DOCS:
            if item not in files:
                raise FileNotFoundError(item)
    previous = ROOT / "provenance/ledger.jsonl"
    files["provenance/ledger.jsonl"] = previous if previous.exists() else ROOT / "runs/ledger.jsonl"
    for p in (ROOT / "runs").glob("*/summary.json"):
        folder = p.parent
        if not re.fullmatch(r"(?:perf|bird|study-bird)-[a-zA-Z0-9_-]+", folder.name):
            continue
        for name in ("summary.json", "results.jsonl", "manifest.json"):
            entry = folder / name
            if name == "manifest.json" and not entry.exists():
                continue
            files[entry.relative_to(ROOT).as_posix()] = entry
        for f in (folder / "traj").glob("*.jsonl"):
            if re.fullmatch(r"\d+(?:\.partial-\d+)?\.jsonl", f.name):
                files[f.relative_to(ROOT).as_posix()] = f
    for pat in ("*/interrupted.json", "*/summary.json", "*/results.jsonl", "*/traj/*.jsonl"):
        for f in (ROOT / "runs/_discarded").glob(pat):
            files[f.relative_to(ROOT).as_posix()] = f
    return files


def write_member(archive, name, data):
    info = ZipInfo("rsi/" + name, date_time=(2026, 12, 16, 0, 0, 0))
    info.create_system = 3
    permissions = 0o755 if name in ("rsi", "setup_data.sh") else 0o644
    info.external_attr = (stat.S_IFREG | permissions) << 16
    info.compress_type = ZIP_DEFLATED
    archive.writestr(info, data, compresslevel=6)


def build(output, evidence_only=False):
    if output.exists():
        raise FileExistsError(output)
    paths = selected(evidence_only)
    checksums = {}
    counts = Counter()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        candidate = Path(tmp) / "result.zip"
        with ZipFile(candidate, "x") as out:
            for name, p in sorted(paths.items()):
                b = load(p, name)
                checksums[name] = sha(b)
                write_member(out, name, b)
                if "/traj/" in name:
                    counts["requests"] += b.count(b"\n")
                if name.endswith("results.jsonl") and "/_discarded/" not in name:
                    counts["scored_rows"] += b.count(b"\n")
                    counts["runs"] += 1
            manifest = "".join(f"{h}  {name}\n" for name, h in sorted(checksums.items()))
            write_member(out, "SHA256SUMS", manifest.encode())
        with ZipFile(candidate) as check:
            if len(check.namelist()) != len(checksums) + 1:
                raise ValueError("Archive member count changed")
            for name, h in checksums.items():
                if sha(check.read("rsi/" + name)) != h:
                    raise ValueError(f"Digest mismatch for {name}")
        candidate.rename(output)
    print(f"Checked {len(paths)} files and their SHA-256 hashes. {dict(counts)}")
    print(f"{output.name}   {output.stat().st_size:,} bytes   SHA-256 {sha(output.read_bytes())}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--evidence-only",
        action="store_true",
        help="Omit the finished documents when testing the evidence export.",
    )
    args = parser.parse_args()
    build(args.output.resolve(), args.evidence_only)
