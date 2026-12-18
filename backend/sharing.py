"""
Sharing the laptop's GPU with friends: roles, invite codes, limits and privacy.

Roles
-----
* owner  - the person whose laptop this is. Created on first run. Can see the
           host dashboard, make invites, pause sharing and manage models.
* member - a full account the owner trusts (created with open sign-up). Same
           as the owner for chatting, but no host controls.
* guest  - someone who joined with an invite code. Gets a daily message limit,
           optional file uploads and optional code execution, chosen by the
           owner on the invite. Their jobs wait behind the owner's.

Privacy
-------
The owner picks one mode for the whole server and every guest is told which
one before they join:

* private - the owner sees usage (how many messages, when) but not content.
* team    - the owner can also read guests' conversations. Guests who joined
            under "private" must accept again before they can keep chatting,
            and their old chats stay private until they do.

Everything lives in the same SQLite file as the rest of the app, in tables
this module creates itself.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

ROLES = {"owner", "member", "guest"}
PRIVACY_MODES = {"private", "team"}

# Unambiguous characters (no 0/O, 1/I/L). 12 characters = 60 bits, enough for
# a code that may live for days, combined with the join throttle.
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

DEFAULT_SETTINGS = {
    "sharing_paused": False,
    "privacy_mode": "private",
    "guest_default_daily_limit": 40,
}

PRIVACY_TEXT = {
    "private": (
        "Your messages and files are processed on the host's own laptop, not in the cloud. "
        "The host can see how many messages you send and when, but not what they say. "
        "The host can turn this server off at any time. Do not upload anything you would not "
        "want stored on someone else's computer."
    ),
    "team": (
        "Your messages and files are processed on the host's own laptop, not in the cloud. "
        "In team mode the host CAN read your conversations and uploaded documents, for example "
        "to help or to keep the server safe. The host can turn this server off at any time. "
        "Do not upload anything you would not want the host to read."
    ),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(code: str) -> str:
    return hashlib.sha256(normalise_code(code).encode()).hexdigest()


def normalise_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _format_code(raw: str) -> str:
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


class Sharing:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS members (
                    username        TEXT PRIMARY KEY,
                    role            TEXT NOT NULL,
                    invite_id       TEXT,
                    daily_limit     INTEGER,
                    allow_files     INTEGER NOT NULL DEFAULT 1,
                    allow_code      INTEGER NOT NULL DEFAULT 1,
                    disabled        INTEGER NOT NULL DEFAULT 0,
                    consented_mode  TEXT,
                    consented_at    TEXT,
                    created_at      TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invites (
                    invite_id    TEXT PRIMARY KEY,
                    code_hash    TEXT NOT NULL UNIQUE,
                    code_hint    TEXT NOT NULL,
                    label        TEXT NOT NULL,
                    created_by   TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    expires_at   TEXT NOT NULL,
                    max_uses     INTEGER NOT NULL,
                    uses         INTEGER NOT NULL DEFAULT 0,
                    daily_limit  INTEGER NOT NULL,
                    allow_files  INTEGER NOT NULL,
                    allow_code   INTEGER NOT NULL,
                    revoked      INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS server_settings (
                    key    TEXT PRIMARY KEY,
                    value  TEXT NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------ roles

    def member(self, username: str) -> dict:
        """The member row, creating one for accounts made before roles existed."""
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM members WHERE username = ?", (username,)).fetchone()
            if row:
                return self._member_dict(row)
            # Older installs: the earliest account is the owner, later ones are members.
            (has_owner,) = connection.execute("SELECT COUNT(*) FROM members WHERE role = 'owner'").fetchone()
            role = "member"
            if not has_owner:
                first = connection.execute(
                    "SELECT username FROM users ORDER BY created_at IS NULL, created_at, rowid LIMIT 1"
                ).fetchone()
                if first is None or first["username"] == username:
                    role = "owner"
            connection.execute(
                "INSERT OR IGNORE INTO members (username, role, created_at) VALUES (?, ?, ?)",
                (username, role, _now().isoformat()),
            )
            row = connection.execute("SELECT * FROM members WHERE username = ?", (username,)).fetchone()
        return self._member_dict(row)

    @staticmethod
    def _member_dict(row: sqlite3.Row) -> dict:
        member = dict(row)
        for flag in ("allow_files", "allow_code", "disabled"):
            member[flag] = bool(member[flag])
        return member

    def set_role(self, username: str, role: str, **limits: Any) -> dict:
        if role not in ROLES:
            raise ValueError(f"Unknown role {role}")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO members (username, role, invite_id, daily_limit, allow_files, allow_code,
                                     consented_mode, consented_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET role = excluded.role
                """,
                (
                    username, role, limits.get("invite_id"), limits.get("daily_limit"),
                    int(limits.get("allow_files", True)), int(limits.get("allow_code", True)),
                    limits.get("consented_mode"), limits.get("consented_at"), _now().isoformat(),
                ),
            )
        return self.member(username)

    def is_owner(self, username: str) -> bool:
        return self.member(username)["role"] == "owner"

    def update_member(self, username: str, **changes: Any) -> dict:
        allowed = {"daily_limit", "allow_files", "allow_code", "disabled"}
        values = {key: value for key, value in changes.items() if key in allowed and value is not None}
        if values:
            for flag in ("allow_files", "allow_code", "disabled"):
                if flag in values:
                    values[flag] = int(bool(values[flag]))
            columns = ", ".join(f"{name} = ?" for name in values)
            with self._connect() as connection:
                connection.execute(f"UPDATE members SET {columns} WHERE username = ?", (*values.values(), username))
        return self.member(username)

    def list_members(self) -> list[dict]:
        today = _now().strftime("%Y-%m-%d")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT u.username, u.name, u.created_at AS joined_at, m.*,
                       (SELECT MAX(last_seen_at) FROM auth_sessions a WHERE a.username = u.username) AS last_seen_at,
                       (SELECT COUNT(*) FROM jobs j WHERE j.user_id = u.username AND substr(j.created_at, 1, 10) = ?)
                           AS used_today,
                       (SELECT COUNT(*) FROM jobs j WHERE j.user_id = u.username) AS used_total
                FROM users u LEFT JOIN members m ON m.username = u.username
                ORDER BY u.created_at
                """,
                (today,),
            ).fetchall()
        members = []
        for row in rows:
            item = dict(row)
            if item.get("role") is None:
                item.update(self.member(item["username"]))
            for flag in ("allow_files", "allow_code", "disabled"):
                item[flag] = bool(item[flag])
            members.append(item)
        return members

    # ----------------------------------------------------------------- limits

    def used_today(self, username: str) -> int:
        today = _now().strftime("%Y-%m-%d")
        with self._connect() as connection:
            try:
                (count,) = connection.execute(
                    "SELECT COUNT(*) FROM jobs WHERE user_id = ? AND substr(created_at, 1, 10) = ? "
                    "AND status != 'cancelled'",
                    (username, today),
                ).fetchone()
            except sqlite3.OperationalError:  # jobs table not created yet
                return 0
        return count

    def access(self, username: str) -> dict:
        """What this user may do right now, for both the API checks and the app."""
        member = self.member(username)
        settings = self.settings()
        guest = member["role"] == "guest"
        limit = member["daily_limit"] if guest else None
        if guest and limit is None:
            limit = settings["guest_default_daily_limit"]
        used = self.used_today(username)
        needs_consent = guest and member.get("consented_mode") != settings["privacy_mode"]
        blocked_reason = None
        if member["disabled"]:
            blocked_reason = "The host has turned off your access."
        elif guest and settings["sharing_paused"]:
            blocked_reason = "The host has paused sharing for now. Try again later."
        elif needs_consent:
            blocked_reason = "Please read and accept the host's privacy notice first."
        elif limit is not None and used >= limit:
            blocked_reason = f"You have used all {limit} messages for today. The limit resets at midnight UTC."
        return {
            "role": member["role"],
            "daily_limit": limit,
            "used_today": used,
            "allow_files": member["allow_files"] if guest else True,
            "allow_code": member["allow_code"] if guest else True,
            "is_owner": member["role"] == "owner",
            "sharing_paused": settings["sharing_paused"],
            "privacy_mode": settings["privacy_mode"],
            "privacy_text": PRIVACY_TEXT[settings["privacy_mode"]],
            "needs_consent": needs_consent,
            "can_send": blocked_reason is None,
            "blocked_reason": blocked_reason,
        }

    def record_consent(self, username: str) -> dict:
        mode = self.settings()["privacy_mode"]
        with self._connect() as connection:
            connection.execute(
                "UPDATE members SET consented_mode = ?, consented_at = ? WHERE username = ?",
                (mode, _now().isoformat(), username),
            )
        return self.access(username)

    def owner_can_read(self, username: str) -> bool:
        """The owner may read a guest's content only in team mode, with that guest's consent."""
        member = self.member(username)
        if member["role"] != "guest":
            return False
        return self.settings()["privacy_mode"] == "team" and member.get("consented_mode") == "team"

    # --------------------------------------------------------------- settings

    def settings(self) -> dict:
        values = dict(DEFAULT_SETTINGS)
        with self._connect() as connection:
            for row in connection.execute("SELECT key, value FROM server_settings"):
                values[row["key"]] = json.loads(row["value"])
        return values

    def update_settings(self, **changes: Any) -> dict:
        if "privacy_mode" in changes and changes["privacy_mode"] not in PRIVACY_MODES:
            raise ValueError("privacy_mode must be 'private' or 'team'")
        if "guest_default_daily_limit" in changes and not 1 <= int(changes["guest_default_daily_limit"]) <= 10000:
            raise ValueError("Daily limit must be between 1 and 10000")
        with self._connect() as connection:
            for key, value in changes.items():
                if key in DEFAULT_SETTINGS and value is not None:
                    connection.execute(
                        "INSERT INTO server_settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value)),
                    )
        return self.settings()

    def paused_lanes(self) -> set[str]:
        return {"guest"} if self.settings()["sharing_paused"] else set()

    # ---------------------------------------------------------------- invites

    def create_invite(
        self,
        created_by: str,
        label: str = "",
        expires_in_hours: float = 72,
        max_uses: int = 5,
        daily_limit: int | None = None,
        allow_files: bool = True,
        allow_code: bool = False,
    ) -> dict:
        if not 0 < expires_in_hours <= 24 * 30:
            raise ValueError("An invite can last between a few minutes and 30 days")
        if not 1 <= max_uses <= 100:
            raise ValueError("An invite can be used between 1 and 100 times")
        if daily_limit is None:
            daily_limit = self.settings()["guest_default_daily_limit"]
        if not 1 <= daily_limit <= 10000:
            raise ValueError("Daily limit must be between 1 and 10000")
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
        invite_id = secrets.token_hex(8)
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO invites (invite_id, code_hash, code_hint, label, created_by, created_at, expires_at,
                                     max_uses, daily_limit, allow_files, allow_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    invite_id, _hash(raw), raw[-4:], (label or "Invite").strip()[:60], created_by,
                    now.isoformat(), (now + timedelta(hours=expires_in_hours)).isoformat(),
                    max_uses, daily_limit, int(allow_files), int(allow_code),
                ),
            )
        invite = self.get_invite(invite_id)
        invite["code"] = _format_code(raw)  # shown once; only the hash is stored
        return invite

    def get_invite(self, invite_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM invites WHERE invite_id = ?", (invite_id,)).fetchone()
        return self._invite_dict(row) if row else None

    def list_invites(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
        return [self._invite_dict(row) for row in rows]

    @staticmethod
    def _invite_dict(row: sqlite3.Row) -> dict:
        invite = dict(row)
        invite.pop("code_hash", None)
        invite["allow_files"] = bool(invite["allow_files"])
        invite["allow_code"] = bool(invite["allow_code"])
        invite["revoked"] = bool(invite["revoked"])
        expired = datetime.fromisoformat(invite["expires_at"]) <= _now()
        used_up = invite["uses"] >= invite["max_uses"]
        invite["active"] = not (invite["revoked"] or expired or used_up)
        invite["status"] = (
            "revoked" if invite["revoked"] else "expired" if expired else "used up" if used_up else "active"
        )
        return invite

    def revoke_invite(self, invite_id: str) -> bool:
        with self._connect() as connection:
            return bool(
                connection.execute("UPDATE invites SET revoked = 1 WHERE invite_id = ?", (invite_id,)).rowcount
            )

    def check_invite(self, code: str) -> dict | None:
        """Return the invite if the code can be used right now (without using it)."""
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM invites WHERE code_hash = ?", (_hash(code),)).fetchone()
        if not row:
            return None
        invite = self._invite_dict(row)
        return invite if invite["active"] else None

    def use_invite(self, code: str) -> dict | None:
        """Atomically count one use. Returns the invite, or None if it cannot be used."""
        now = _now().isoformat()
        with self._connect() as connection:
            changed = connection.execute(
                "UPDATE invites SET uses = uses + 1 WHERE code_hash = ? AND revoked = 0 "
                "AND uses < max_uses AND expires_at > ?",
                (_hash(code), now),
            ).rowcount
            if not changed:
                return None
            row = connection.execute("SELECT * FROM invites WHERE code_hash = ?", (_hash(code),)).fetchone()
        return self._invite_dict(row)

    # ------------------------------------------------------------ data removal

    def delete_account(self, username: str) -> dict:
        """Remove a user and everything they stored: chats, files list, jobs, devices."""
        with self._connect() as connection:
            session_ids = [
                row["session_id"]
                for row in connection.execute("SELECT session_id FROM sessions WHERE user_id = ?", (username,))
            ]
            for session_id in session_ids:
                connection.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
                connection.execute("DELETE FROM artifacts WHERE session_id = ?", (session_id,))
            connection.execute("DELETE FROM sessions WHERE user_id = ?", (username,))
            connection.execute("DELETE FROM auth_sessions WHERE username = ?", (username,))
            try:
                connection.execute("DELETE FROM jobs WHERE user_id = ?", (username,))
            except sqlite3.OperationalError:
                pass
            connection.execute("DELETE FROM members WHERE username = ?", (username,))
            connection.execute("DELETE FROM users WHERE username = ?", (username,))
        return {"session_ids": session_ids}

    def end_sessions(self, username: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM auth_sessions WHERE username = ?", (username,))
