import random
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import os

from flask import Flask, flash, redirect, render_template, request, session, url_for

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "pingsafe.db"

app = Flask(__name__, static_folder=".", static_url_path="")
app.secret_key = "change-me-in-production"


def get_db_connection() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with get_db_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL UNIQUE,
                username TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                last_status TEXT,
                last_status_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS locations (
                user_id TEXT PRIMARY KEY,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS friendships (
                user_id TEXT NOT NULL,
                friend_user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, friend_user_id),
                FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE,
                FOREIGN KEY(friend_user_id) REFERENCES users(user_id) ON DELETE CASCADE
            )
            """
        )
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(users)").fetchall()
        }
        # Keep backward compatibility with older DB files that had location columns.
        if "last_latitude" in columns and "last_longitude" in columns:
            connection.execute(
                """
                INSERT INTO locations (user_id, latitude, longitude, updated_at)
                SELECT user_id, last_latitude, last_longitude, COALESCE(last_status_at, created_at)
                FROM users
                WHERE last_latitude IS NOT NULL AND last_longitude IS NOT NULL
                ON CONFLICT(user_id) DO UPDATE SET
                    latitude=excluded.latitude,
                    longitude=excluded.longitude,
                    updated_at=excluded.updated_at
                """
            )
        # Remove duplicate usernames (case-insensitive), keep newest id.
        connection.execute(
            """
            DELETE FROM users
            WHERE id NOT IN (
                SELECT MAX(id)
                FROM users
                GROUP BY lower(username)
            )
            """
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_unique ON users(username)"
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_unique_nocase
            ON users(username COLLATE NOCASE)
            """
        )
        connection.commit()


def generate_unique_user_id(connection: sqlite3.Connection) -> str:
    while True:
        candidate = f"{random.randint(0, 999999):06d}"
        existing = connection.execute(
            "SELECT 1 FROM users WHERE user_id = ? LIMIT 1", (candidate,)
        ).fetchone()
        if existing is None:
            return candidate


def row_to_user(row: sqlite3.Row) -> dict:
    latitude = row["location_latitude"] if "location_latitude" in row.keys() else row["last_latitude"]
    longitude = row["location_longitude"] if "location_longitude" in row.keys() else row["last_longitude"]
    location_updated_at = (
        row["location_updated_at"] if "location_updated_at" in row.keys() else row["last_status_at"]
    )
    return {
        "user_id": row["user_id"],
        "username": row["username"],
        "created_at": row["created_at"],
        "last_status": row["last_status"],
        "last_status_at": row["last_status_at"],
        "last_latitude": latitude,
        "last_longitude": longitude,
        "location_updated_at": location_updated_at,
    }


def get_user_by_id(user_id: str):
    with get_db_connection() as connection:
        row = connection.execute(
            """
            SELECT
                u.user_id,
                u.username,
                u.created_at,
                u.last_status,
                u.last_status_at,
                l.latitude AS location_latitude,
                l.longitude AS location_longitude,
                l.updated_at AS location_updated_at
            FROM users u
            LEFT JOIN locations l ON l.user_id = u.user_id
            WHERE u.user_id = ?
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
    return row_to_user(row) if row else None


def get_user_by_username(username: str):
    with get_db_connection() as connection:
        row = connection.execute(
            """
            SELECT
                u.user_id,
                u.username,
                u.created_at,
                u.last_status,
                u.last_status_at,
                l.latitude AS location_latitude,
                l.longitude AS location_longitude,
                l.updated_at AS location_updated_at
            FROM users u
            LEFT JOIN locations l ON l.user_id = u.user_id
            WHERE u.username = ? COLLATE NOCASE
            LIMIT 1
            """,
            (username,),
        ).fetchone()
    return row_to_user(row) if row else None


def get_current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = get_user_by_id(user_id)
    if user is None:
        session.pop("user_id", None)
    return user


def get_friends_for_user(user_id: str):
    with get_db_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                u.user_id,
                u.username,
                u.created_at,
                u.last_status,
                u.last_status_at,
                l.latitude AS location_latitude,
                l.longitude AS location_longitude,
                l.updated_at AS location_updated_at
            FROM friendships f
            JOIN users u ON u.user_id = f.friend_user_id
            LEFT JOIN locations l ON l.user_id = u.user_id
            WHERE f.user_id = ?
            ORDER BY f.created_at DESC
            """,
            (user_id,),
        ).fetchall()
    return [row_to_user(row) for row in rows]


def get_all_users_with_locations():
    with get_db_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                u.user_id,
                u.username,
                u.created_at,
                u.last_status,
                u.last_status_at,
                l.latitude AS location_latitude,
                l.longitude AS location_longitude,
                l.updated_at AS location_updated_at
            FROM users u
            LEFT JOIN locations l ON l.user_id = u.user_id
            ORDER BY u.created_at DESC
            """
        ).fetchall()
    return [row_to_user(row) for row in rows]


@app.route("/", methods=["GET", "POST"])
def registration():
    user = get_current_user()
    if user:
        return redirect(url_for("main_screen"))

    register_error = None
    login_error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if not username:
            register_error = "Username is required."
        else:
            if get_user_by_username(username):
                register_error = "This username already exists. Please log in."
            else:
                with get_db_connection() as connection:
                    user_id = generate_unique_user_id(connection)
                    created_at = datetime.now(timezone.utc).isoformat()
                    connection.execute(
                        """
                        INSERT INTO users (user_id, username, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (user_id, username, created_at),
                    )
                    connection.commit()
                session["user_id"] = user_id
                return redirect(url_for("main_screen"))

    return render_template(
        "registration.html",
        register_error=register_error,
        login_error=login_error,
    )


@app.route("/login", methods=["POST"])
def login():
    user = get_current_user()
    if user:
        return redirect(url_for("main_screen"))

    username = request.form.get("username", "").strip()
    if not username:
        return render_template(
            "registration.html",
            register_error=None,
            login_error="Username is required.",
        )

    existing_user = get_user_by_username(username)
    if not existing_user:
        return render_template(
            "registration.html",
            register_error=None,
            login_error="User not found. Please register first.",
        )

    session["user_id"] = existing_user["user_id"]
    return redirect(url_for("main_screen"))


@app.route("/main", methods=["GET"])
def main_screen():
    user = get_current_user()
    if not user:
        return redirect(url_for("registration"))
    friends = get_friends_for_user(user["user_id"])
    return render_template("main_screen.html", user=user, friends=friends)


@app.route("/friends/add", methods=["POST"])
def add_friend():
    user = get_current_user()
    if not user:
        return redirect(url_for("registration"))

    friend_user_id = request.form.get("friend_user_id", "").strip()
    if not friend_user_id:
        flash("Friend user ID is required.")
        return redirect(url_for("main_screen"))
    if friend_user_id == user["user_id"]:
        flash("You cannot add yourself as a friend.")
        return redirect(url_for("main_screen"))

    friend = get_user_by_id(friend_user_id)
    if not friend:
        flash("Friend user ID was not found.")
        return redirect(url_for("main_screen"))

    created_at = datetime.now(timezone.utc).isoformat()
    with get_db_connection() as connection:
        connection.execute(
            """
            INSERT OR IGNORE INTO friendships (user_id, friend_user_id, created_at)
            VALUES (?, ?, ?)
            """,
            (user["user_id"], friend_user_id, created_at),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO friendships (user_id, friend_user_id, created_at)
            VALUES (?, ?, ?)
            """,
            (friend_user_id, user["user_id"], created_at),
        )
        connection.commit()

    flash(f"Added {friend['username']} as a friend.")
    return redirect(url_for("main_screen"))


@app.route("/safe", methods=["POST"])
def mark_safe():
    user = get_current_user()
    if not user:
        return redirect(url_for("registration"))

    raw_latitude = request.form.get("latitude", "").strip()
    raw_longitude = request.form.get("longitude", "").strip()
    latitude = None
    longitude = None
    try:
        if raw_latitude and raw_longitude:
            latitude = float(raw_latitude)
            longitude = float(raw_longitude)
    except ValueError:
        latitude = None
        longitude = None

    now = datetime.now(timezone.utc).isoformat()
    with get_db_connection() as connection:
        connection.execute(
            """
            UPDATE users
            SET last_status = ?, last_status_at = ?
            WHERE user_id = ?
            """,
            ("safe", now, user["user_id"]),
        )
        if latitude is not None and longitude is not None:
            connection.execute(
                """
                INSERT INTO locations (user_id, latitude, longitude, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    latitude=excluded.latitude,
                    longitude=excluded.longitude,
                    updated_at=excluded.updated_at
                """,
                (user["user_id"], latitude, longitude, now),
            )
        connection.commit()
    return redirect(url_for("main_screen"))


@app.route("/map", methods=["GET"])
def map_screen():
    user = get_current_user()
    if user:
        people = [user] + get_friends_for_user(user["user_id"])
    else:
        # Public map mode: show all users' last known locations even without login.
        people = get_all_users_with_locations()

    # Keep side panel naming consistent with existing template.
    friends = []
    seen_user_ids = set()
    for person in people:
        if person["user_id"] in seen_user_ids:
            continue
        seen_user_ids.add(person["user_id"])
        friends.append(person)

    map_points = []
    if user and user["last_latitude"] is not None and user["last_longitude"] is not None:
        map_points.append(
            {
                "username": user["username"],
                "user_id": user["user_id"],
                "latitude": user["last_latitude"],
                "longitude": user["last_longitude"],
                "is_current_user": True,
            }
        )
    now_utc = datetime.now(timezone.utc)
    for friend in friends:
        if user and friend["user_id"] == user["user_id"]:
            continue
        if friend["last_latitude"] is None or friend["last_longitude"] is None:
            continue
        is_recent_update = False
        updated_at = friend.get("location_updated_at")
        if updated_at:
            try:
                updated_dt = datetime.fromisoformat(updated_at)
                is_recent_update = (now_utc - updated_dt).total_seconds() <= 120
            except ValueError:
                is_recent_update = False
        map_points.append(
            {
                "username": friend["username"],
                "user_id": friend["user_id"],
                "latitude": friend["last_latitude"],
                "longitude": friend["last_longitude"],
                "is_current_user": False,
                "is_recent_update": is_recent_update,
            }
        )
    return render_template(
        "map_screen.html",
        user=user,
        friends=friends,
        map_points=map_points,
        is_public_map=(user is None),
    )


@app.route("/logout", methods=["POST"])
def logout():
    session.pop("user_id", None)
    return redirect(url_for("registration"))


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)