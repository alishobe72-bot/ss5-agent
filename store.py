import contextvars
import json
import os
import sqlite3
import time
import uuid

SCHEMA = """
create table if not exists chats(id text primary key, title text, created real, project_id text);
create table if not exists messages(
    id integer primary key autoincrement,
    chat_id text not null, role text not null, content text not null, created real
);
create table if not exists kv(k text primary key, v text);
create table if not exists memory(id integer primary key autoincrement, note text not null);
create table if not exists feedback(id integer primary key autoincrement, chat_id text, value text, snippet text, created real);
create table if not exists projects(id text primary key, name text not null, instructions text, created real);
create table if not exists files(id integer primary key autoincrement, kind text, name text, data text, created real);
create table if not exists videos(id text primary key, title text, status text, detail text, path text, created real);
create table if not exists pending(id text primary key, tool text, args text, status text, created real);
create table if not exists schedules(id text primary key, title text, prompt text, next_run real, repeat integer, enabled integer default 1);
"""

current_user = contextvars.ContextVar("current_user", default="default")
_conns: dict[str, sqlite3.Connection] = {}


def db_path(user: str) -> str:
    return "agent.db" if user == "default" else f"data/{user}.db"


def _connect(user: str) -> sqlite3.Connection:
    if user not in _conns:
        os.makedirs("data", exist_ok=True)
        conn = sqlite3.connect(db_path(user), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        try:
            conn.execute("alter table chats add column project_id text")
        except sqlite3.OperationalError:
            pass  # older database already has it, or it was just created with it
        _conns[user] = conn
    return _conns[user]


class _CurrentDB:
    """Looks like one connection, but always talks to the signed-in account's own file."""

    def execute(self, *args):
        return _connect(current_user.get()).execute(*args)

    def commit(self):
        _connect(current_user.get()).commit()


db = _CurrentDB()


def all_users() -> list[str]:
    names = [f[:-3] for f in os.listdir("data") if f.endswith(".db") and f != "users.db"] if os.path.isdir("data") else []
    return (["default"] if os.path.exists("agent.db") else []) + names


DEFAULT_SETTINGS = {
    "model": "demo",
    "system_prompt": "तुम एक मददगार और सीधी बात करने वाले सहायक हो। यूज़र जिस भाषा में लिखे, उसी में जवाब दो।",
    "temperature": 0.7,
    "max_tokens": 2048,
    "context_messages": 30,
    "memory_on": True,
    "safe_mode": True,
    "fast_model": "",
    "auto_route": False,
    "tool_rounds": 6,
}


def get_settings() -> dict:
    row = db.execute("select v from kv where k='settings'").fetchone()
    return {**DEFAULT_SETTINGS, **(json.loads(row["v"]) if row else {})}


def put_settings(patch: dict) -> dict:
    merged = get_settings()
    merged.update({k: v for k, v in patch.items() if k in DEFAULT_SETTINGS})
    db.execute("insert or replace into kv values('settings', ?)", (json.dumps(merged),))
    db.commit()
    return merged


def new_chat(title: str = "नई चैट", project_id: str | None = None) -> dict:
    chat = {"id": uuid.uuid4().hex[:12], "title": title, "created": time.time(), "project_id": project_id}
    db.execute("insert into chats(id, title, created, project_id) values(:id, :title, :created, :project_id)", chat)
    db.commit()
    return chat


def list_chats() -> list[dict]:
    return [dict(r) for r in db.execute("select * from chats order by created desc")]


def get_chat(cid: str):
    row = db.execute("select * from chats where id=?", (cid,)).fetchone()
    if not row:
        return None
    msgs = db.execute(
        "select role, content from messages where chat_id=? order by id", (cid,)
    ).fetchall()
    return {**dict(row), "messages": [dict(m) for m in msgs]}


def delete_chat(cid: str) -> None:
    db.execute("delete from messages where chat_id=?", (cid,))
    db.execute("delete from chats where id=?", (cid,))
    db.commit()


def add_message(cid: str, role: str, content: str) -> None:
    db.execute(
        "insert into messages(chat_id, role, content, created) values(?,?,?,?)",
        (cid, role, content, time.time()),
    )
    db.commit()


def rename_chat(cid: str, title: str) -> None:
    db.execute("update chats set title=? where id=?", (title[:60], cid))
    db.commit()


def list_memory() -> list[dict]:
    return [dict(r) for r in db.execute("select id, note from memory order by id")]


def add_memory(note: str) -> None:
    db.execute("insert into memory(note) values(?)", (note.strip(),))
    db.commit()


def delete_memory(mid: int) -> None:
    db.execute("delete from memory where id=?", (mid,))
    db.commit()


def add_feedback(chat_id: str, value: str, snippet: str) -> None:
    db.execute(
        "insert into feedback(chat_id, value, snippet, created) values(?,?,?,?)",
        (chat_id, value, snippet, time.time()),
    )
    db.commit()


def stats() -> dict:
    count = lambda table: db.execute(f"select count(*) from {table}").fetchone()[0]
    return {"chats": count("chats"), "messages": count("messages"),
            "notes": count("memory"), "bytes": os.path.getsize(db_path(current_user.get()))}


def list_projects() -> list[dict]:
    return [dict(r) for r in db.execute("select id, name, instructions from projects order by created desc")]


def add_project(name: str, instructions: str) -> None:
    db.execute("insert into projects values(?,?,?,?)", (uuid.uuid4().hex[:12], name.strip(), instructions or "", time.time()))
    db.commit()


def delete_project(pid: str) -> None:
    db.execute("update chats set project_id=null where project_id=?", (pid,))
    db.execute("delete from projects where id=?", (pid,))
    db.commit()


def project_instructions(cid: str) -> str:
    row = db.execute(
        "select p.instructions from chats c join projects p on p.id=c.project_id where c.id=?", (cid,)
    ).fetchone()
    return row["instructions"] if row else ""


def add_file(kind: str, name: str, data: str) -> None:
    db.execute("insert into files(kind, name, data, created) values(?,?,?,?)", (kind, name, data, time.time()))
    db.commit()


def list_files(limit: int = 60) -> list[dict]:
    return [dict(r) for r in db.execute("select id, kind, name, data from files order by id desc limit ?", (limit,))]


def installed_plugins() -> list[str]:
    row = db.execute("select v from kv where k='plugins'").fetchone()
    return json.loads(row["v"]) if row else []


def set_plugin(pid: str, on: bool) -> None:
    ids = [i for i in installed_plugins() if i != pid] + ([pid] if on else [])
    db.execute("insert or replace into kv values('plugins', ?)", (json.dumps(ids),))
    db.commit()


def list_schedules() -> list[dict]:
    rows = db.execute("select id, title, prompt, next_run, repeat from schedules where enabled=1 order by next_run")
    return [dict(r) for r in rows]


def add_schedule(title: str, prompt: str, next_run: float, repeat: int) -> None:
    db.execute("insert into schedules(id, title, prompt, next_run, repeat) values(?,?,?,?,?)",
               (uuid.uuid4().hex[:12], title.strip(), prompt.strip(), next_run, repeat if repeat >= 60 else 0))
    db.commit()


def delete_schedule(sid: str) -> None:
    db.execute("delete from schedules where id=?", (sid,))
    db.commit()


def due_schedules(now: float) -> list[dict]:
    return [dict(r) for r in db.execute("select * from schedules where enabled=1 and next_run<=?", (now,))]


def advance_schedule(s: dict, now: float) -> None:
    if s["repeat"]:
        nxt = s["next_run"]
        while nxt <= now:
            nxt += s["repeat"]
        db.execute("update schedules set next_run=? where id=?", (nxt, s["id"]))
    else:
        db.execute("update schedules set enabled=0 where id=?", (s["id"],))
    db.commit()


def get_secret(name: str) -> str | None:
    row = db.execute("select v from kv where k=?", ("secret:" + name,)).fetchone()
    return row["v"] if row else None


def set_secret(name: str, value: str) -> None:
    db.execute("insert or replace into kv values(?, ?)", ("secret:" + name, value))
    db.commit()


def delete_secret(name: str) -> None:
    db.execute("delete from kv where k=?", ("secret:" + name,))
    db.commit()


def add_video(vid: str, title: str) -> None:
    db.execute("insert into videos values(?,?,?,?,?,?)", (vid, title, "rendering", "शुरू हो रहा है", "", time.time()))
    db.commit()


def set_video(vid: str, status: str, detail: str, path: str = "") -> None:
    db.execute("update videos set status=?, detail=?, path=coalesce(nullif(?, ''), path) where id=?", (status, detail, path, vid))
    db.commit()


def get_video(vid: str) -> dict | None:
    row = db.execute("select * from videos where id=?", (vid,)).fetchone()
    return dict(row) if row else None


def list_videos() -> list[dict]:
    return [dict(r) for r in db.execute("select id, title, status, detail from videos order by created desc limit 50")]


def add_pending(tool: str, args: dict) -> str:
    aid = uuid.uuid4().hex[:12]
    db.execute("insert into pending values(?,?,?,?,?)", (aid, tool, json.dumps(args, ensure_ascii=False), "waiting", time.time()))
    db.commit()
    return aid


def take_pending(aid: str) -> dict | None:
    """Returns a waiting request once; a second call (or a replay) gets None."""
    row = db.execute("select * from pending where id=? and status='waiting'", (aid,)).fetchone()
    if not row:
        return None
    db.execute("update pending set status='done' where id=?", (aid,))
    db.commit()
    return {"tool": row["tool"], "args": json.loads(row["args"])}


def get_file(fid: int) -> dict | None:
    row = db.execute("select id, kind, name, data from files where id=?", (fid,)).fetchone()
    return dict(row) if row else None
