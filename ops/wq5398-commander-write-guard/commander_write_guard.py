"""lumen_mcp_guard plugin for Desktop Commander (wq#5398).

RCA wq#5353 (fleet-intel/designs/fleet-ingest-rca-design-and-integration-2026-11-26.md): Commander
0.2.46 write_file accepts content '' and answers "Successfully wrote (1 lines)" for a 0-byte file,
builds that reply from its argument without reading the file, and its description orders agents to
write every file in 25-30 line chunks. Four research reports were lost to that on 2026-11-26.

What this adds in the guard, so an npm update of the package cannot undo it:
  1. write_file with empty content is refused unless allow_empty is true;
  2. the write_file reply is built from the file: bytes and SHA-256 read back from disk after the
     write. A claimed success with nothing readable on disk becomes an error;
  3. the chunking instruction is cut from the description the agent sees;
  4. write_file under fleet-intel/inbox is refused, and a write under fleet-intel/research carries
     a note pointing at fleet-ingest;
  5. ingest_file, list_inbox, verify_file, transfer_status and get_transfer_receipt run
     /home/lumen/bin/fleet-ingest. They take references and metadata, never document content.

FLEET_INGEST_ROOT and FLEET_INGEST_SERVER_BIN are fleet-ingest's own overrides; the tests use them.
"""
import asyncio
import hashlib
import os
import re
from typing import Literal

ROOT = os.environ.get("FLEET_INGEST_ROOT", "/home/lumen/fleet-intel")
FLEET_INGEST = os.environ.get("FLEET_INGEST_SERVER_BIN", "/home/lumen/bin/fleet-ingest")
INBOX = os.path.join(ROOT, "inbox")
RESEARCH = os.path.join(ROOT, "research")
PULL_TIMEOUT = 900  # one file over rsync; rsync's own --timeout=120 ends a stalled transfer sooner
QUERY_TIMEOUT = 60


class Refused(ValueError):
    def __init__(self, message, audit):
        super().__init__(message)
        self.audit = audit


# ---------------------------------------------------------------- write_file: definition
CHUNKING = re.compile(r"^[ \t]*CHUNKING IS STANDARD PRACTICE.*?(?=^[ \t]*FORMAT HANDLING)", re.S | re.M)
LINE_NOTE = re.compile(r"^[ \t]*Files over \d+ lines will generate performance notes[^\n]*\n", re.M)
# Shown instead when a future release rewords the chunking order so the cuts above miss it.
PLAIN = "Write or append to file contents. Only works within allowed directories. Always use absolute paths."
RULES = f"""

Lumen guard rules for this tool:
- Write the complete content in one call. The server enforces no line or size limit.
- Empty content is refused unless allow_empty is true.
- The reply gives the byte count and SHA-256 read back from the file on disk after the write. Check them.
- This tool is for text you are authoring. To bring in a document that already exists (a report, an
  export, an attachment, a file on another node) call ingest_file: it moves the original bytes and
  verifies them. write_file is refused under {INBOX}."""
ALLOW_EMPTY = {"type": "boolean", "default": False,
               "description": "Set true to write empty content on purpose (creates or truncates to 0 bytes)."}


def describe(name, description, schema):
    if name != "write_file":
        return None
    text = LINE_NOTE.sub("", CHUNKING.sub("", description))
    if "chunk" in text.lower():
        text = PLAIN
    properties = dict(schema.get("properties") or {}, allow_empty=ALLOW_EMPTY)
    return text.rstrip() + RULES, dict(schema, properties=properties)


# ---------------------------------------------------------------- write_file: call
def absolute(path):
    """Where Commander puts `path`: ~ is the home directory, the rest resolves against the cwd
    (dist/tools/filesystem.js expandHome + path.resolve). The guard and its backend share both."""
    if path == "~" or path.startswith("~/"):
        path = os.path.join(os.path.expanduser("~"), path[2:])
    return os.path.abspath(path)


def under(path, root):
    real, root = os.path.realpath(path), os.path.realpath(root)
    return real == root or real.startswith(root + os.sep)


def before_call(name, arguments):
    if name != "write_file":
        return None
    allow_empty = arguments.pop("allow_empty", False)
    # The backend gets the absolute path the checks below were made on, so both mean the same file.
    path = arguments["path"] = absolute(arguments["path"])
    if under(path, INBOX):
        raise Refused(f"write_file is refused under {INBOX}: the inbox only takes transfers that were verified "
                      "byte for byte. Call ingest_file(source_host, source_path) to bring a document in.",
                      "path under the ingest inbox")
    if arguments["content"] == "" and not allow_empty:
        raise Refused("content is empty, so this call would leave a 0-byte file and nothing was written. "
                      "Send the real content, or pass allow_empty=true if an empty file is what you want.",
                      "empty content")
    return arguments


def measure(path):
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def tail(path, count):
    with open(path, "rb") as fh:
        fh.seek(-count, os.SEEK_END)
        return fh.read()


def after_call(name, arguments, text):
    """The reply for a write the backend called successful, from the file and not from the backend."""
    if name != "write_file":
        return None
    path, sent, append = arguments["path"], arguments["content"].encode(), arguments.get("mode") == "append"
    try:
        size, digest = measure(path)
    except OSError as exc:
        raise Refused(f"the server reported success, but {path} cannot be read back ({exc.strerror}). "
                      "Treat the file as NOT written.", "read-back failed") from None
    if sent and size < (len(sent) if append else 1):
        raise Refused(f"the server reported success, but {path} is {size} bytes on disk after {len(sent)} bytes "
                      "of content were sent. Treat the file as NOT written.", "file shorter than the content sent")
    if append:
        same = not sent or tail(path, len(sent)) == sent
    else:
        same = digest == hashlib.sha256(sent).hexdigest()
    check = (f"the file {'ends with' if append else 'equals'} the content argument byte for byte" if same else
             "the file DIFFERS from the content argument. Expected only for formats Commander converts "
             "(.docx, .xlsx); for a text file, read it back before relying on it")
    lines = [f"{'Appended to' if append else 'Wrote'} {path}",
             f"On disk now: {size} bytes, sha256 {digest} (read back from the file after the write)",
             f"Content argument: {len(sent)} bytes; {check}."]
    if under(path, RESEARCH):
        lines.append(f"NOTE: {RESEARCH} holds source documents. If this text already exists somewhere (a report, "
                     "an export, an attachment), do not retype it through write_file: call ingest_file, which "
                     "moves the original bytes and verifies them.")
    return "\n".join(lines)


# ---------------------------------------------------------------- fleet-ingest tools
def reference(label, value):
    """A value handed to fleet-ingest as its own argv word: never empty, never an option."""
    if not value or value.startswith("-") or "\n" in value or "\0" in value:
        raise Refused(f"{label} must be a non-empty single-line value that does not start with '-'", f"{label} unsafe")
    return value


async def fleet_ingest(args, timeout):
    from fastmcp.exceptions import ToolError
    try:
        proc = await asyncio.create_subprocess_exec(
            FLEET_INGEST, *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        raise ToolError(f"cannot run {FLEET_INGEST}: {exc.strerror}") from None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        raise ToolError(f"fleet-ingest {args[0]} gave no result in {timeout}s and was stopped. A transfer keeps "
                        "its staging: run the same call again to resume it.") from None
    finally:
        if proc.returncode is None:  # timed out, or the guard cancelled the call
            proc.kill()
    text = "\n".join(part for part in (out.decode(errors="replace").strip(), err.decode(errors="replace").strip())
                     if part)
    if proc.returncode != 0:
        raise ToolError(f"fleet-ingest {args[0]} exit {proc.returncode} (not verified)\n{text}")
    return text


async def ingest_file(source_host: str, source_path: str, destination: str = "inbox",
                      on_conflict: Literal["fail", "version", "overwrite"] = "fail", project: str = "") -> str:
    """Bring a file that already exists on a fleet node into Lumen's fleet-intel, by reference.

    Lumen fetches the original bytes itself (rsync over SSH) and commits the file only after its
    SHA-256 matches the one taken at the source. Use this, not write_file, for any report, export,
    attachment or other document you did not just author: its content never passes through you.

    source_host: SSH target Lumen can reach, e.g. thor@100.112.151.100.
    source_path: absolute path of a regular file on that host.
    destination: directory under /home/lumen/fleet-intel (inbox, research, designs, ...).
    on_conflict: fail (default) refuses an existing name; version keeps both; overwrite replaces it
      and saves the previous file under .versions/.
    project: optional tag recorded in the receipt.

    Returns the JSON receipt. Success is status VERIFIED only; anything else is an error naming the
    reason. Running the same call again resumes or repairs an interrupted transfer.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.@][A-Za-z0-9_.@-]*", source_host):
        raise Refused("source_host must be an SSH target like user@host (letters, digits, _ . @ -)", "host unsafe")
    if not os.path.isabs(reference("source_path", source_path)):
        raise Refused("source_path must be an absolute path on source_host", "source path not absolute")
    args = ["pull", f"{source_host}:{source_path}", "--dest", reference("destination", destination),
            "--on-conflict", on_conflict, "--json"]
    if project:
        args += ["--project", reference("project", project)]
    return await fleet_ingest(args, PULL_TIMEOUT)


async def list_inbox(directory: str = "inbox") -> str:
    """List the documents committed under a fleet-intel directory (default: inbox), each with bytes,
    whether a VERIFIED receipt covers it, its SHA-256 and source host, plus transfers still in staging.
    directory is relative to /home/lumen/fleet-intel."""
    if os.path.isabs(reference("directory", directory)) or ".." in directory.split("/"):
        raise Refused("directory must be a path inside fleet-intel, like inbox or research/vendor", "directory unsafe")
    return await fleet_ingest(["list-inbox", directory], QUERY_TIMEOUT)


async def verify_file(path: str) -> str:
    """Re-hash a committed file and compare it with its transfer receipt. Succeeds only if the bytes
    on disk still match what was verified at ingest; otherwise an error with the status
    (FAILED_INTEGRITY, FAILED_EMPTY, UNVERIFIED_NO_MATCHING_RECEIPT, BLOCKED_SOURCE_UNAVAILABLE).
    path is absolute or relative to /home/lumen/fleet-intel."""
    return await fleet_ingest(["verify", reference("path", path)], QUERY_TIMEOUT)


async def transfer_status(filter: Literal["all", "failed", "verified"] = "all") -> str:
    """Recent fleet-ingest transfers (up to 50): time, status, bytes, SHA-256 prefix and path."""
    return await fleet_ingest(["status"] + ([] if filter == "all" else [f"--{filter}"]), QUERY_TIMEOUT)


async def get_transfer_receipt(receipt: str) -> str:
    """The JSON receipt of one transfer. receipt is a receipt id, the committed file's path or name,
    or the document's SHA-256. The newest matching receipt is returned."""
    return await fleet_ingest(["receipt", reference("receipt", receipt)], QUERY_TIMEOUT)


TOOLS = [ingest_file, list_inbox, verify_file, transfer_status, get_transfer_receipt]
