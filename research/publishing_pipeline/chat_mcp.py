import json, re, tempfile
from pathlib import Path
from fastmcp import FastMCP
import mask

INBOX, DENY = Path.home() / "publish/inbox", Path.home() / ".config/publish-gate/deny.txt"
mcp = FastMCP("chat-export")

@mcp.tool
def masked_evidence(uuid: str) -> str:
    """Masked JSONL evidence for one exported session. No tool returns raw text."""
    if not re.fullmatch(r"[0-9a-f-]{36}", uuid):
        raise ValueError("bad uuid")
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "evidence.jsonl"
        mask.main(INBOX / uuid / "conversation.json", out, DENY)
        return out.read_text()

if __name__ == "__main__":
    mcp.run()          # stdio: no listening port
