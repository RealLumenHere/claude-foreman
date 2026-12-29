#!/usr/bin/env python3
"""chat-archive: LibreChat / Open WebUI / LiteLLM Chat -> Postgres + Markdown (git).

Reads and writes through `<runtime> exec`, so no DB password is ever on a command line
and there are no Python dependencies. Masking is reused from foreman/bin/chat-export and
fails closed: if it cannot be loaded, nothing is written.

  chat-archive librechat            # or: openwebui, litellm (repeatable)
"""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shlex
import subprocess
import sys

E = os.environ.get
MASK_PY = E("CHAT_MASK_PY", "/home/lumen/foreman/bin/chat-export")
LC_MONGO = E("LC_MONGO", "podman exec chat-mongo mongosh --quiet LibreChat")
OWUI_PSQL = E("OWUI_PSQL", "podman exec openwebui-db psql -U openwebui -d openwebui")
LITELLM_PSQL = E("LITELLM_PSQL", "docker exec lumen-pgvector psql -U lumen -d litellm")
ARCHIVE_PSQL = E("ARCHIVE_PSQL", "docker exec -i lumen-pgvector psql -U lumen -d chat_archive")
REPO = pathlib.Path(E("CHAT_REPO", "/home/lumen/chat-archive"))


def run(cmd, stdin=None):
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"{' '.join(cmd[:3])}: rc={p.returncode}: {p.stderr.strip()[-300:]}")
    return p.stdout


def load_mask():
    loader = importlib.machinery.SourceFileLoader("chat_export", MASK_PY)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("chat_export", loader))
    loader.exec_module(mod)
    return mod.mask


def deep(x, mask):
    if isinstance(x, str):
        return mask(x.replace("\x00", ""))  # jsonb rejects NUL
    if isinstance(x, list):
        return [deep(i, mask) for i in x]
    if isinstance(x, dict):
        return {k: deep(v, mask) for k, v in x.items()}
    return x


def iso(v):
    if isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v / (1e9 if v > 1e14 else 1), dt.timezone.utc).isoformat()
    return v  # already ISO text (Mongo) or timestamp text (LiteLLM, stored UTC)


def texts(parts, kinds=("text", "output_text", "input_text")):
    out = []
    for p in parts or []:
        if isinstance(p, dict) and p.get("type") in kinds:
            t = p.get("text")
            out.append(t.get("value", "") if isinstance(t, dict) else (t or ""))
    return "\n".join(out)


def librechat():
    js = """db.conversations.find({isTemporary:{$ne:true}},{_id:0,conversationId:1,title:1,endpoint:1,createdAt:1,updatedAt:1})
      .forEach(d=>print(JSON.stringify({k:'c',d})));
      db.messages.find({isTemporary:{$ne:true}},{_id:0,conversationId:1,messageId:1,parentMessageId:1,isCreatedByUser:1,model:1,text:1,content:1,tokenCount:1,createdAt:1})
      .forEach(d=>print(JSON.stringify({k:'m',d})))"""
    for line in run(shlex.split(LC_MONGO) + ["--eval", js]).splitlines():
        if not line.startswith("{"):
            continue
        r = json.loads(line)
        d = r["d"]
        if r["k"] == "c":
            yield "c", dict(conv_id=d["conversationId"], title=d.get("title"), endpoint=d.get("endpoint"),
                            created_at=iso(d.get("createdAt")), updated_at=iso(d.get("updatedAt")))
        else:
            blocks = d.get("content") or []
            user = d.get("isCreatedByUser")
            # Native assistant replies have text="" and everything in content[].
            yield "m", dict(conv_id=d["conversationId"], msg_id=d["messageId"], parent_id=d.get("parentMessageId"),
                            role="user" if user else "assistant", model=d.get("model"),
                            content=texts(blocks) or d.get("text") or "", blocks=blocks,
                            prompt_tokens=None, completion_tokens=None if user else d.get("tokenCount"),
                            created_at=iso(d.get("createdAt")))


def psql_json(psql, sql):
    # RS-separated: a `json` column may hold literal newlines.
    for rec in run(shlex.split(psql) + ["-v", "ON_ERROR_STOP=1", "-R", "\x1e", "-tAc", sql]).split("\x1e"):
        if rec.strip().startswith("{"):
            yield json.loads(rec)


def openwebui():
    # Since 0.10+ history lives in chat_message, NOT in chat.chat->'history'.
    for d in psql_json(OWUI_PSQL, "select row_to_json(t) from (select id,title,created_at,updated_at from chat "
                                  "where user_id not like 'shared-%') t"):
        yield "c", dict(conv_id=d["id"], title=d["title"], endpoint="openwebui",
                        created_at=iso(d["created_at"]), updated_at=iso(d["updated_at"]))
    for d in psql_json(OWUI_PSQL, "select row_to_json(t) from (select m.id,m.chat_id,m.parent_id,m.role,m.model_id,"
                                  "m.content,m.output,m.usage,m.created_at from chat_message m join chat c on c.id=m.chat_id "
                                  "where c.user_id not like 'shared-%') t"):
        c, out, u = d.get("content"), d.get("output") or [], d.get("usage") or {}
        text = c if isinstance(c, str) else texts(c)
        if not text:
            text = "\n".join(texts(i.get("content")) for i in out if i.get("type") == "message")
        yield "m", dict(conv_id=d["chat_id"], msg_id=d["id"].removeprefix(d["chat_id"] + "-"),
                        parent_id=d.get("parent_id"), role=d["role"], model=d.get("model_id"), content=text,
                        blocks=out, prompt_tokens=u.get("prompt_tokens"),
                        completion_tokens=u.get("completion_tokens"), created_at=iso(d["created_at"]))


def litellm():
    for d in psql_json(LITELLM_PSQL, 'select row_to_json(t) from (select id,title,created_at,updated_at '
                                     'from "LiteLLM_ChatUIConversation") t'):
        yield "c", dict(conv_id=d["id"], title=d["title"], endpoint="litellm-chat",
                        created_at=d["created_at"] + "+00:00", updated_at=d["updated_at"] + "+00:00")
    for d in psql_json(LITELLM_PSQL, 'select row_to_json(t) from (select conversation_id,id,role,parts,model,created_at '
                                     'from "LiteLLM_ChatUIMessage" order by conversation_id,seq) t'):
        m = d.get("model")
        yield "m", dict(conv_id=d["conversation_id"], msg_id=d["id"], parent_id=None, role=d["role"],
                        model=m if isinstance(m, str) or m is None else json.dumps(m),
                        content=texts(d.get("parts")), blocks=d.get("parts"), prompt_tokens=None,
                        completion_tokens=None, created_at=d["created_at"] + "+00:00")


SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_conversation(source text, conv_id text, title text, endpoint text,
  created_at timestamptz, updated_at timestamptz, PRIMARY KEY(source,conv_id));
CREATE TABLE IF NOT EXISTS chat_message(source text, conv_id text, msg_id text, parent_id text, role text,
  model text, content text, blocks jsonb, prompt_tokens int, completion_tokens int, created_at timestamptz,
  PRIMARY KEY(source,conv_id,msg_id));
"""


def upsert(convs, msgs):
    rows = [json.dumps({"k": "c", **c}) for c in convs] + [json.dumps({"k": "m", **m}) for m in msgs]
    conv_cols = "source,conv_id,title,endpoint,created_at,updated_at"
    msg_cols = "source,conv_id,msg_id,parent_id,role,model,content,blocks,prompt_tokens,completion_tokens,created_at"
    sql = [SCHEMA, "BEGIN;", "CREATE TEMP TABLE s(doc jsonb) ON COMMIT DROP;",
           "COPY s FROM STDIN WITH (FORMAT csv, DELIMITER E'\\x01', QUOTE E'\\x02');", *rows, "\\."]
    for table, cols, kind, key in (("chat_conversation", conv_cols, "c", "source,conv_id"),
                                   ("chat_message", msg_cols, "m", "source,conv_id,msg_id")):
        sets = ",".join(f"{c}=excluded.{c}" for c in cols.split(",") if c not in key.split(","))
        sql.append(f"INSERT INTO {table}({cols}) SELECT {cols} FROM s, jsonb_populate_record(NULL::{table}, s.doc) r "
                   f"WHERE s.doc->>'k'='{kind}' ON CONFLICT ({key}) DO UPDATE SET {sets};")
    sql.append("COMMIT;")
    run(shlex.split(ARCHIVE_PSQL) + ["-q", "-v", "ON_ERROR_STOP=1"], "\n".join(sql) + "\n")


def markdown(source, convs, msgs):
    by = {}
    for m in msgs:
        by.setdefault(m["conv_id"], []).append(m)
    changed = 0
    for c in convs:
        day = (c.get("created_at") or "1970-01-01")[:10]
        path = REPO / source / day[:7] / f"{day}-{c['conv_id'][:8]}.md"
        out = ["---", f"source: {source}", f"id: {c['conv_id']}", f"title: {json.dumps(c.get('title') or '')}",
               f"created: {c.get('created_at')}", f"updated: {c.get('updated_at')}", "---", ""]
        for m in sorted(by.get(c["conv_id"], []), key=lambda m: m.get("created_at") or ""):
            who = "User" if m["role"] == "user" else f"Assistant ({m.get('model') or 'unknown'})"
            out += [f"## {who}", "", m.get("content") or "_(no text)_", ""]
        body = "\n".join(out)
        if not path.exists() or path.read_text() != body:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
            changed += 1
    return changed


def main(sources):
    readers = {"librechat": librechat, "openwebui": openwebui, "litellm": litellm}
    if not sources or set(sources) - set(readers):
        sys.exit(__doc__)
    os.umask(0o077)
    mask = load_mask()
    changed = 0
    for src in sources:
        convs, msgs = [], []
        for kind, row in readers[src]():
            # Mask free text only. IDs stay raw: OWUI's ids are long enough to trip the token regex.
            for f in ("title", "content", "blocks"):
                if f in row:
                    row[f] = deep(row[f], mask)
            row["source"] = src
            (convs if kind == "c" else msgs).append(row)
        upsert(convs, msgs)
        n = markdown(src, convs, msgs)
        changed += n
        print(f"{src}: conversations={len(convs)} messages={len(msgs)} md_changed={n}")
    git = ["git", "-C", str(REPO)]
    if changed and (REPO / ".git").is_dir():
        run(git + ["add", "-A"])
        run(git + ["commit", "-qm", f"chore: sync {changed} chats"])
        if E("CHAT_PUSH") == "1":
            run(git + ["push", "-q"])


if __name__ == "__main__":
    main(sys.argv[1:])
