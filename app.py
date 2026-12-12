from flask import Flask, request, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
import secrets, hmac, hashlib, base64, json as _json
from werkzeug.security import generate_password_hash, check_password_hash
import secrets
import sqlite3, time, os, hashlib, secrets

app = Flask(__name__)
try:
    from flask_cors import CORS
    CORS(app)
except Exception:
    # flask-cors нет под рукой (например, AlwaysData) — те же CORS-заголовки вручную
    @app.after_request
    def _cors(resp):
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        return resp
DB = os.path.join(os.path.dirname(__file__), "chat.db")


def db():
    c = sqlite3.connect(DB)
    c.execute("CREATE TABLE IF NOT EXISTS msgs (id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT, nick TEXT, color TEXT, text TEXT, ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS online (nick TEXT, color TEXT, room TEXT, ts REAL, PRIMARY KEY (nick, room))")
    c.execute("CREATE TABLE IF NOT EXISTS birthdays (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, day INTEGER, month INTEGER, year INTEGER, status TEXT DEFAULT 'pending', public INTEGER DEFAULT 0, created_at REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS tokens (token TEXT PRIMARY KEY, expires REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS bans (nick TEXT PRIMARY KEY, ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS vrooms (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, host TEXT, created REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS vpresence (room_id INTEGER, nick TEXT, color TEXT, joined REAL, ts REAL, muted INTEGER DEFAULT 0, admin INTEGER DEFAULT 0, PRIMARY KEY (room_id, nick))")
    c.execute("CREATE TABLE IF NOT EXISTS vsignals (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER, from_nick TEXT, to_nick TEXT, kind TEXT, payload TEXT, ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS vmsgs (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER, nick TEXT, color TEXT, text TEXT, ts REAL, admin INTEGER DEFAULT 0)")
    c.execute("CREATE TABLE IF NOT EXISTS forum_topics (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, nick TEXT, color TEXT, avatar TEXT, admin INTEGER DEFAULT 0, created REAL, updated REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS forum_users (id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT UNIQUE NOT NULL, pass_hash TEXT NOT NULL, color TEXT, avatar TEXT, admin INTEGER DEFAULT 0, token TEXT, created REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS forum_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, topic_id INTEGER, nick TEXT, color TEXT, avatar TEXT, text TEXT, admin INTEGER DEFAULT 0, ts REAL)")
    try:
        c.execute("ALTER TABLE forum_users ADD COLUMN bio TEXT DEFAULT ''")
    except Exception:
        pass
    for col in ("category TEXT DEFAULT 'chat'", "views INTEGER DEFAULT 0", "pinned INTEGER DEFAULT 0"):
        try:
            c.execute(f"ALTER TABLE forum_topics ADD COLUMN {col}")
        except Exception:
            pass
    for tbl in ("msgs", "online"):
        try:
            c.execute(f"ALTER TABLE {tbl} ADD COLUMN admin INTEGER DEFAULT 0")
        except Exception:
            pass
    return c


def _is_banned(c, nick):
    # Сравнение в Python: SQLite LOWER() не умеет кириллицу
    target = (nick or "").strip().lower()
    rows = c.execute("SELECT nick FROM bans").fetchall()
    return any((r[0] or "").strip().lower() == target for r in rows)


def _pin_ok(c, pin):
    if not pin:
        return False
    stored = _get_config(c, "chat_pin")
    if not stored or ":" not in stored:
        return False
    salt, h = stored.split(":", 1)
    return secrets.compare_digest(_hash_pw(str(pin), salt), h)


# ---------- ErikTalk chat ----------

@app.route("/api/messages")
def get_msgs():
    room = request.args.get("room", "general")
    after = int(request.args.get("after", 0))
    c = db()
    rows = c.execute("SELECT id,nick,color,text,ts,admin FROM msgs WHERE room=? AND id>? ORDER BY id DESC LIMIT 50", (room, after)).fetchall()
    c.close()
    rows.reverse()
    return jsonify([{"id": r[0], "nick": r[1], "color": r[2], "text": r[3], "ts": r[4], "admin": r[5] or 0} for r in rows])


@app.route("/api/messages", methods=["POST"])
def post_msg():
    d = request.get_json(force=True)
    nick = (d.get("nick") or "Гость")[:20]
    color = (d.get("color") or "#4CAF50")[:10]
    text = (d.get("text") or "")[:500].strip()
    room = (d.get("room") or "general")[:30]
    if not text:
        return jsonify({"ok": False}), 400
    c = db()
    if _is_banned(c, nick):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    is_admin = 1 if (_pin_ok(c, d.get("pin")) or nick.lower() == "erik") else 0
    cur = c.execute("INSERT INTO msgs (room,nick,color,text,ts,admin) VALUES (?,?,?,?,?,?)", (room, nick, color, text, time.time(), is_admin))
    # keep last 500 per room
    c.execute("DELETE FROM msgs WHERE room=? AND id NOT IN (SELECT id FROM msgs WHERE room=? ORDER BY id DESC LIMIT 500)", (room, room))
    c.commit()
    mid = cur.lastrowid
    c.close()
    return jsonify({"ok": True, "id": mid})


@app.route("/api/rooms")
def rooms():
    c = db()
    rows = c.execute("SELECT room, COUNT(*) FROM msgs GROUP BY room").fetchall()
    c.close()
    return jsonify({r[0]: r[1] for r in rows})


@app.route("/api/ping", methods=["POST"])
def ping():
    d = request.get_json(force=True) or {}
    nick = (d.get("nick") or "Гость")[:20]
    color = (d.get("color") or "#4CAF50")[:10]
    room = (d.get("room") or "general")[:30]
    c = db()
    if _is_banned(c, nick):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    is_admin = 1 if _pin_ok(c, d.get("pin")) else 0
    c.execute("INSERT INTO online (nick,color,room,ts,admin) VALUES (?,?,?,?,?) "
              "ON CONFLICT(nick,room) DO UPDATE SET color=excluded.color, ts=excluded.ts, admin=excluded.admin",
              (nick, color, room, time.time(), is_admin))
    c.execute("DELETE FROM online WHERE ts < ?", (time.time() - 300,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/online")
def online():
    room = request.args.get("room", "general")
    c = db()
    rows = c.execute("SELECT nick,color,admin FROM online WHERE room=? AND ts>? ORDER BY nick",
                     (room, time.time() - 90)).fetchall()
    c.close()
    return jsonify([{"nick": r[0], "color": r[1], "admin": r[2] or 0} for r in rows])


# ---------- Birthdays ----------

def _valid_bday(d):
    try:
        day = int(d.get("day"))
        month = int(d.get("month"))
    except (TypeError, ValueError):
        return None
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    year = d.get("year")
    if year in (None, "", 0):
        year = None
    else:
        try:
            year = int(year)
        except (TypeError, ValueError):
            return None
        if not (1900 <= year <= 2100):
            return None
    name = str(d.get("name") or "").strip()[:40]
    if not name:
        return None
    return name, day, month, year


@app.route("/api/birthdays", methods=["POST"])
def submit_birthday():
    d = request.get_json(force=True) or {}
    v = _valid_bday(d)
    if not v:
        return jsonify({"ok": False, "error": "bad data"}), 400
    name, day, month, year = v
    c = db()
    c.execute("INSERT INTO birthdays (name,day,month,year,status,public,created_at) VALUES (?,?,?,?,'pending',0,?)",
              (name, day, month, year, time.time()))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/birthdays")
def public_birthdays():
    c = db()
    rows = c.execute("SELECT name,day,month,year FROM birthdays WHERE status='approved' AND public=1 ORDER BY month,day").fetchall()
    c.close()
    return jsonify([{"name": r[0], "day": r[1], "month": r[2], "year": r[3]} for r in rows])


# ---------- Admin (New Year site) ----------

def _get_config(c, key):
    row = c.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _hash_pw(password, salt):
    return hashlib.sha256((salt + "|" + password).encode("utf-8")).hexdigest()


def _is_admin():
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return False
    token = auth[7:].strip()
    if not token:
        return False
    c = db()
    row = c.execute("SELECT expires FROM tokens WHERE token=?", (token,)).fetchone()
    c.close()
    return bool(row and row[0] > time.time())


@app.route("/api/admin/setup-status")
def setup_status():
    c = db()
    done = _get_config(c, "admin_pass") is not None
    c.close()
    return jsonify({"setup_done": done})


@app.route("/api/admin/setup", methods=["POST"])
def admin_setup():
    d = request.get_json(force=True) or {}
    password = str(d.get("password") or "")
    if len(password) < 4:
        return jsonify({"ok": False, "error": "password too short"}), 400
    c = db()
    if _get_config(c, "admin_pass") is not None:
        c.close()
        return jsonify({"ok": False, "error": "already set"}), 403
    salt = secrets.token_hex(8)
    c.execute("INSERT INTO config (key,value) VALUES ('admin_pass',?)", (salt + ":" + _hash_pw(password, salt),))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    d = request.get_json(force=True) or {}
    password = str(d.get("password") or "")
    c = db()
    stored = _get_config(c, "admin_pass")
    if not stored or ":" not in stored:
        c.close()
        return jsonify({"ok": False, "error": "not set up"}), 403
    salt, h = stored.split(":", 1)
    if not secrets.compare_digest(_hash_pw(password, salt), h):
        c.close()
        return jsonify({"ok": False, "error": "wrong password"}), 401
    token = secrets.token_hex(24)
    c.execute("INSERT INTO tokens (token,expires) VALUES (?,?)", (token, time.time() + 7 * 24 * 3600))
    c.execute("DELETE FROM tokens WHERE expires < ?", (time.time(),))
    c.commit()
    c.close()
    return jsonify({"ok": True, "token": token})


@app.route("/api/admin/birthdays")
def admin_birthdays():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    c = db()
    rows = c.execute("SELECT id,name,day,month,year,status,public FROM birthdays ORDER BY month,day").fetchall()
    c.close()
    return jsonify([{"id": r[0], "name": r[1], "day": r[2], "month": r[3], "year": r[4],
                     "status": r[5], "public": r[6]} for r in rows])


@app.route("/api/admin/birthdays", methods=["POST"])
def admin_add_birthday():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    v = _valid_bday(d)
    if not v:
        return jsonify({"ok": False, "error": "bad data"}), 400
    name, day, month, year = v
    c = db()
    cur = c.execute("INSERT INTO birthdays (name,day,month,year,status,public,created_at) VALUES (?,?,?,?,'approved',0,?)",
                    (name, day, month, year, time.time()))
    c.commit()
    mid = cur.lastrowid
    c.close()
    return jsonify({"ok": True, "id": mid})


@app.route("/api/admin/birthdays/<int:bid>/approve", methods=["POST"])
def admin_approve(bid):
    if not _is_admin():
        return jsonify({"ok": False}), 401
    c = db()
    c.execute("UPDATE birthdays SET status='approved' WHERE id=?", (bid,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/birthdays/<int:bid>/public", methods=["POST"])
def admin_public(bid):
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    c = db()
    c.execute("UPDATE birthdays SET public=? WHERE id=?", (1 if d.get("public") else 0, bid))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/birthdays/<int:bid>/delete", methods=["POST"])
def admin_delete(bid):
    if not _is_admin():
        return jsonify({"ok": False}), 401
    c = db()
    c.execute("DELETE FROM birthdays WHERE id=?", (bid,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/announcement")
def announcement():
    c = db()
    text = _get_config(c, "announcement") or ""
    c.close()
    return jsonify({"text": text})


@app.route("/api/admin/announcement", methods=["POST"])
def admin_announcement():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    text = str(d.get("text") or "").strip()[:300]
    c = db()
    c.execute("INSERT INTO config (key,value) VALUES ('announcement',?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (text,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


# ---------- Admin: управление чатом ErikTalk ----------

@app.route("/api/admin/chat/overview")
def admin_chat_overview():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    c = db()
    rows = c.execute("SELECT nick,color,room,admin FROM online WHERE ts>? ORDER BY room,nick",
                     (time.time() - 120,)).fetchall()
    bans = [r[0] for r in c.execute("SELECT nick FROM bans ORDER BY nick").fetchall()]
    pin_set = _get_config(c, "chat_pin") is not None
    c.close()
    return jsonify({"online": [{"nick": r[0], "color": r[1], "room": r[2], "admin": r[3] or 0} for r in rows],
                    "bans": bans, "pin_set": pin_set})


@app.route("/api/admin/chat/ban", methods=["POST"])
def admin_chat_ban():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    nick = str(d.get("nick") or "").strip()[:20]
    if not nick:
        return jsonify({"ok": False, "error": "no nick"}), 400
    c = db()
    c.execute("INSERT INTO bans (nick,ts) VALUES (?,?) ON CONFLICT(nick) DO UPDATE SET ts=excluded.ts",
              (nick, time.time()))
    for (onick, oroom) in c.execute("SELECT nick,room FROM online").fetchall():
        if (onick or "").strip().lower() == nick.strip().lower():
            c.execute("DELETE FROM online WHERE nick=? AND room=?", (onick, oroom))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/chat/unban", methods=["POST"])
def admin_chat_unban():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    nick = str(d.get("nick") or "").strip()[:20]
    c = db()
    for (bnick,) in c.execute("SELECT nick FROM bans").fetchall():
        if (bnick or "").strip().lower() == nick.strip().lower():
            c.execute("DELETE FROM bans WHERE nick=?", (bnick,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


@app.route("/api/admin/chat/pin", methods=["POST"])
def admin_chat_pin():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    pin = str(d.get("pin") or "")
    if len(pin) < 4:
        return jsonify({"ok": False, "error": "pin too short"}), 400
    salt = secrets.token_hex(8)
    c = db()
    c.execute("INSERT INTO config (key,value) VALUES ('chat_pin',?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (salt + ":" + _hash_pw(pin, salt),))
    c.commit()
    c.close()
    return jsonify({"ok": True})


# ---------- Цвет часов (Отсчёты + главная) ----------

@app.route("/api/clock-color")
def clock_color():
    c = db()
    color = _get_config(c, "clock_color") or ""
    c.close()
    return jsonify({"color": color})


@app.route("/api/admin/clock-color", methods=["POST"])
def admin_clock_color():
    if not _is_admin():
        return jsonify({"ok": False}), 401
    d = request.get_json(force=True) or {}
    color = str(d.get("color") or "").strip()
    if color and not (len(color) == 7 and color[0] == "#" and all(ch in "0123456789abcdefABCDEF" for ch in color[1:])):
        return jsonify({"ok": False, "error": "bad color"}), 400
    c = db()
    c.execute("INSERT INTO config (key,value) VALUES ('clock_color',?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (color,))
    c.commit()
    c.close()
    return jsonify({"ok": True})


# ---------- Голосовые комнаты (рядом с ErikTalk, чат не тронут) ----------
# Присутствие — как в чате: heartbeat-пинг + TTL. Сигналинг WebRTC — почтовый
# ящик в БД (offer/answer/ice), клиент опрашивает inbox — как в комнатах E.Y.L.

VOICE_FRESH = 12        # секунд без пинга — участник считается вышедшим
VOICE_KEEP = 180        # старше этого presence/сигналы чистятся


def _voice_room(c, room_id):
    return c.execute("SELECT id,name,host,created FROM vrooms WHERE id=?", (room_id,)).fetchone()


def _voice_touch(c, room_id, nick, color, pin, muted):
    """Создать/обновить presence. Возвращает (канонический ник, joined) или None при бане."""
    if _is_banned(c, nick):
        return None
    now = time.time()
    is_admin = 1 if _pin_ok(c, pin) else 0
    rows = c.execute("SELECT nick,joined FROM vpresence WHERE room_id=?", (room_id,)).fetchall()
    canon, joined = nick, now
    for (onick, ojoined) in rows:
        if (onick or "").strip().lower() == nick.strip().lower():
            canon, joined = onick, ojoined
            break
    c.execute("INSERT INTO vpresence (room_id,nick,color,joined,ts,muted,admin) VALUES (?,?,?,?,?,?,?) "
              "ON CONFLICT(room_id,nick) DO UPDATE SET color=excluded.color, ts=excluded.ts, "
              "muted=excluded.muted, admin=excluded.admin",
              (room_id, canon, color, joined, now, 1 if muted else 0, is_admin))
    c.execute("DELETE FROM vpresence WHERE ts < ?", (now - VOICE_KEEP,))
    c.execute("DELETE FROM vsignals WHERE ts < ?", (now - VOICE_KEEP,))
    return canon, joined


def _voice_peers(c, room):
    room_id, _name, host, _created = room
    rows = c.execute("SELECT nick,color,joined,muted,admin FROM vpresence WHERE room_id=? AND ts>? ORDER BY joined",
                     (room_id, time.time() - VOICE_FRESH)).fetchall()
    return [{"nick": r[0], "color": r[1], "joined": r[2], "muted": r[3] or 0, "admin": r[4] or 0,
             "host": 1 if (r[0] or "").strip().lower() == (host or "").strip().lower() else 0} for r in rows]


@app.route("/api/voice/rooms")
def voice_rooms_list():
    c = db()
    # пустые сутки — долой, чтобы список не зарастал
    c.execute("DELETE FROM vrooms WHERE created < ? AND id NOT IN "
              "(SELECT DISTINCT room_id FROM vpresence WHERE ts > ?)",
              (time.time() - 86400, time.time() - VOICE_KEEP))
    c.commit()
    out = []
    for (rid, name, host, created) in c.execute("SELECT id,name,host,created FROM vrooms ORDER BY created DESC LIMIT 50").fetchall():
        cnt = c.execute("SELECT COUNT(*) FROM vpresence WHERE room_id=? AND ts>?",
                        (rid, time.time() - VOICE_FRESH)).fetchone()[0]
        out.append({"id": rid, "name": name, "host": host, "count": cnt, "created": created})
    c.close()
    return jsonify(out)


@app.route("/api/voice/rooms", methods=["POST"])
def voice_room_create():
    d = request.get_json(force=True) or {}
    name = (d.get("name") or "Комната")[:40].strip() or "Комната"
    nick = (d.get("nick") or "Гость")[:20]
    c = db()
    if _is_banned(c, nick):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    if c.execute("SELECT COUNT(*) FROM vrooms").fetchone()[0] >= 100:
        c.close()
        return jsonify({"ok": False, "error": "too many rooms"}), 400
    cur = c.execute("INSERT INTO vrooms (name,host,created) VALUES (?,?,?)", (name, nick, time.time()))
    c.commit()
    rid = cur.lastrowid
    c.close()
    return jsonify({"ok": True, "id": rid})


@app.route("/api/voice/join", methods=["POST"])
def voice_join():
    d = request.get_json(force=True) or {}
    try:
        room_id = int(d.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad room"}), 400
    nick = (d.get("nick") or "Гость")[:20]
    color = (d.get("color") or "#4CAF50")[:10]
    c = db()
    room = _voice_room(c, room_id)
    if not room:
        c.close()
        return jsonify({"ok": False, "error": "no room"}), 404
    t = _voice_touch(c, room_id, nick, color, d.get("pin"), d.get("muted"))
    if t is None:
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    canon, joined = t
    c.commit()
    peers = _voice_peers(c, room)
    c.close()
    return jsonify({"ok": True, "nick": canon, "joined": joined, "peers": peers,
                    "room": {"id": room[0], "name": room[1], "host": room[2]}})


@app.route("/api/voice/ping", methods=["POST"])
def voice_ping():
    d = request.get_json(force=True) or {}
    try:
        room_id = int(d.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad room"}), 400
    nick = (d.get("nick") or "Гость")[:20]
    color = (d.get("color") or "#4CAF50")[:10]
    c = db()
    room = _voice_room(c, room_id)
    if not room:
        c.close()
        return jsonify({"ok": False, "error": "no room"}), 404
    t = _voice_touch(c, room_id, nick, color, d.get("pin"), d.get("muted"))
    if t is None:
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    c.commit()
    peers = _voice_peers(c, room)
    c.close()
    return jsonify({"ok": True, "peers": peers})


@app.route("/api/voice/leave", methods=["POST"])
def voice_leave():
    d = request.get_json(force=True, silent=True) or {}
    try:
        room_id = int(d.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False}), 400
    nick = (d.get("nick") or "")[:20]
    c = db()
    for (onick,) in c.execute("SELECT nick FROM vpresence WHERE room_id=?", (room_id,)).fetchall():
        if (onick or "").strip().lower() == nick.strip().lower():
            c.execute("DELETE FROM vpresence WHERE room_id=? AND nick=?", (room_id, onick))
    c.commit()
    c.close()
    return jsonify({"ok": True})


def _voice_signal(kind):
    d = request.get_json(force=True) or {}
    try:
        room_id = int(d.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad room"}), 400
    frm = (d.get("from") or "Гость")[:20]
    to = (d.get("to") or "")[:20]
    payload = d.get("data")
    if not to or payload is None:
        return jsonify({"ok": False, "error": "bad signal"}), 400
    if not isinstance(payload, str):
        payload = str(payload)
    if len(payload) > 120000:
        return jsonify({"ok": False, "error": "too big"}), 400
    c = db()
    if _is_banned(c, frm):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    if not _voice_room(c, room_id):
        c.close()
        return jsonify({"ok": False, "error": "no room"}), 404
    cur = c.execute("INSERT INTO vsignals (room_id,from_nick,to_nick,kind,payload,ts) VALUES (?,?,?,?,?,?)",
                    (room_id, frm, to, kind, payload, time.time()))
    c.execute("DELETE FROM vsignals WHERE room_id=? AND id NOT IN "
              "(SELECT id FROM vsignals WHERE room_id=? ORDER BY id DESC LIMIT 500)", (room_id, room_id))
    c.commit()
    mid = cur.lastrowid
    c.close()
    return jsonify({"ok": True, "id": mid})


@app.route("/api/voice/offer", methods=["POST"])
def voice_offer():
    return _voice_signal("offer")


@app.route("/api/voice/answer", methods=["POST"])
def voice_answer():
    return _voice_signal("answer")


@app.route("/api/voice/ice", methods=["POST"])
def voice_ice():
    return _voice_signal("ice")


@app.route("/api/voice/inbox")
def voice_inbox():
    try:
        room_id = int(request.args.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad room"}), 400
    nick = (request.args.get("nick") or "")[:20]
    after = int(request.args.get("after", 0))
    # адресата сверяем в Python: SQLite LOWER() не умеет кириллицу в никах
    c = db()
    rows = c.execute("SELECT id,from_nick,to_nick,kind,payload FROM vsignals WHERE room_id=? AND id>? ORDER BY id LIMIT 100",
                     (room_id, after)).fetchall()
    c.close()
    out = [{"id": r[0], "from": r[1], "kind": r[3], "data": r[4]} for r in rows
           if (r[2] or "").strip().lower() == nick.strip().lower()]
    return jsonify(out)


@app.route("/api/voice/messages")
def voice_msgs_get():
    try:
        room_id = int(request.args.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad room"}), 400
    after = int(request.args.get("after", 0))
    c = db()
    rows = c.execute("SELECT id,nick,color,text,ts,admin FROM vmsgs WHERE room_id=? AND id>? ORDER BY id DESC LIMIT 50",
                     (room_id, after)).fetchall()
    c.close()
    rows.reverse()
    return jsonify([{"id": r[0], "nick": r[1], "color": r[2], "text": r[3], "ts": r[4], "admin": r[5] or 0} for r in rows])


@app.route("/api/voice/messages", methods=["POST"])
def voice_msg_post():
    d = request.get_json(force=True) or {}
    try:
        room_id = int(d.get("room_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad room"}), 400
    nick = (d.get("nick") or "Гость")[:20]
    color = (d.get("color") or "#4CAF50")[:10]
    text = (d.get("text") or "")[:500].strip()
    if not text:
        return jsonify({"ok": False}), 400
    c = db()
    if _is_banned(c, nick):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    if not _voice_room(c, room_id):
        c.close()
        return jsonify({"ok": False, "error": "no room"}), 404
    is_admin = 1 if _pin_ok(c, d.get("pin")) else 0
    cur = c.execute("INSERT INTO vmsgs (room_id,nick,color,text,ts,admin) VALUES (?,?,?,?,?,?)",
                    (room_id, nick, color, text, time.time(), is_admin))
    c.execute("DELETE FROM vmsgs WHERE room_id=? AND id NOT IN "
              "(SELECT id FROM vmsgs WHERE room_id=? ORDER BY id DESC LIMIT 200)", (room_id, room_id))
    c.commit()
    mid = cur.lastrowid
    c.close()
    return jsonify({"ok": True, "id": mid})


# ---------- Мини-форум без регистрации (вместо ErikTalk) ----------
# Ник, цвет и фото-аватарка живут у гостя в браузере и присылаются с сообщением.
# Галочка ✓ — только с PIN админа (тот же, что в админке), чтобы никто не
# притворялся Erik. Смайлики-колобки из аськи в тексте: [kb:smile.gif]

def _forum_avatar(v):
    v = str(v or "").strip()
    if v in ("erik1", "erik2"):
        return v
    if v and len(v) <= 8 and "<" not in v and ">" not in v:
        return v
    return "🎅"
    for pref in ("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,"):
        if v.startswith(pref):
            return v
    return ""


def _forum_seed(c):
    c.execute("UPDATE forum_topics SET title='🎄 Добро пожаловать на E.Y.L Forum!' WHERE title='🎄 Добро пожаловать на мини-форум!'")
    c.execute("UPDATE forum_topics SET pinned=1, category='newyear' WHERE id=1")
    c.execute("UPDATE forum_topics SET category='newyear' WHERE id=2")
    c.execute("UPDATE forum_topics SET category='games' WHERE id=3")
    c.commit()
    if c.execute("SELECT COUNT(*) FROM forum_topics").fetchone()[0]:
        return
    now = time.time()
    seeds = [
        ("🎄 Добро пожаловать на E.Y.L Forum!", "Mita", "#ff5a8a",
         "Привет! Это наш новогодний E.Y.L Forum, регистрация не нужна — просто напиши свой ник, поставь фото, если хочешь, и общайся [kb:ded_moroz.gif] Смайлики-колобки из аськи — кнопкой под сообщением!"),
        ("🎅 Что попросите у Деда Мороза?", "Mita", "#ff5a8a",
         "Расскажите, что загадали на Новый год [kb:santa.gif]"),
        ("🎮 Старые игры: Денди, Сега, GTA", "Mita", "#ff5a8a",
         "Кто во что играл в детстве? Я люблю старые игры [kb:gamer.gif]"),
    ]
    for title, nick, color, text in seeds:
        cur = c.execute("INSERT INTO forum_topics (title,nick,color,avatar,admin,created,updated) VALUES (?,?,?,?,0,?,?)",
                        (title, nick, color, "", now, now))
        c.execute("INSERT INTO forum_posts (topic_id,nick,color,avatar,text,admin,ts) VALUES (?,?,?,?,?,0,?)",
                  (cur.lastrowid, nick, color, "", text, now))
    c.commit()




def _forum_token(u):
    payload = base64.urlsafe_b64encode(_json.dumps(u, ensure_ascii=False).encode()).decode().rstrip("=")
    sig = hmac.new(b"eyl-forum-erik-secret", payload.encode(), hashlib.sha256).hexdigest()[:32]
    return payload + "." + sig

def _forum_from_token(token):
    try:
        payload, sig = str(token).rsplit(".", 1)
        good = hmac.new(b"eyl-forum-erik-secret", payload.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, good):
            return None
        u = _json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return (u["nick"], u.get("color"), u.get("avatar"), u.get("admin") or 0, u.get("bio") or "")
    except Exception:
        return None

def _forum_user(c, d):
    token = str((d or {}).get("token") or "")
    if not token:
        return None
    return _forum_from_token(token) or c.execute("SELECT nick,color,avatar,admin,bio FROM forum_users WHERE token=?", (token,)).fetchone()

@app.route("/api/forum/register", methods=["POST"])
def forum_register():
    d = request.get_json(force=True, silent=True) or {}
    nick = str(d.get("nick") or "").strip()[:20]
    password = str(d.get("password") or "")
    if len(nick) < 2 or len(password) < 4:
        return jsonify({"error": "Ник от 2 букв, пароль от 4 символов"}), 400
    c = db()
    if _is_banned(c, nick):
        c.close(); return jsonify({"error": "Этот ник заблокирован"}), 403
    color = (str(d.get("color") or "#4CAF50"))[:10]
    avatar = _forum_avatar(d.get("avatar"))
    is_admin = 1 if _pin_ok(c, d.get("pin")) else 0
    token = _forum_token({"nick": nick, "color": color, "avatar": avatar, "admin": is_admin, "bio": ""})
    try:
        c.execute("INSERT INTO forum_users (nick,pass_hash,color,avatar,admin,token,created) VALUES (?,?,?,?,?,?,?)",
                  (nick, generate_password_hash(password), color, avatar, is_admin, token, time.time()))
        c.commit()
    except Exception:
        c.close(); return jsonify({"error": "Такой ник уже занят"}), 409
    c.close()
    return jsonify({"ok": True, "token": token, "nick": nick, "color": color, "avatar": avatar, "admin": is_admin})

@app.route("/api/forum/login", methods=["POST"])
def forum_login():
    d = request.get_json(force=True, silent=True) or {}
    nick = str(d.get("nick") or "").strip()[:20]
    password = str(d.get("password") or "")
    c = db()
    u = c.execute("SELECT nick,pass_hash,color,avatar,admin,bio FROM forum_users WHERE nick=?", (nick,)).fetchone()
    if not u or not check_password_hash(u[1], password):
        c.close(); return jsonify({"error": "Неверный ник или пароль"}), 401
    _av = (u[3] if u[3] in ("erik1", "erik2") else "erik1") if u[0].lower() == "erik" else u[3]
    token = _forum_token({"nick": u[0], "color": u[2], "avatar": _av, "admin": 1 if u[0].lower() == "erik" else u[4] or 0, "bio": u[5] or ""})
    c.execute("UPDATE forum_users SET token=?, admin=CASE WHEN lower(nick)='erik' THEN 1 ELSE admin END, avatar=CASE WHEN lower(nick)='erik' AND avatar NOT IN ('erik1','erik2') THEN 'erik1' ELSE avatar END WHERE nick=?", (token, nick)); c.commit(); c.close()
    return jsonify({"ok": True, "token": token, "nick": u[0], "color": u[2], "avatar": (u[3] if u[3] in ("erik1","erik2") else "erik1") if u[0].lower()=="erik" else u[3], "admin": (1 if u[0].lower()=="erik" else u[4] or 0), "bio": u[5] or ""})

@app.route("/api/forum/profile", methods=["POST"])  # forum bio
def forum_profile():
    d = request.get_json(force=True, silent=True) or {}
    c = db(); user = _forum_user(c, d)
    if not user:
        c.close(); return jsonify({"error": "Сначала войди"}), 401
    bio = str(d.get("bio") or "").strip()[:160]
    avatar = _forum_avatar(d.get("avatar")) if d.get("avatar") else user[2]
    if avatar in ("erik1", "erik2") and user[0].lower() != "erik":
        avatar = "🎅"
    c.execute("UPDATE forum_users SET bio=?, avatar=? WHERE token=?", (bio, avatar, str(d.get("token"))))
    c.commit(); c.close()
    return jsonify({"ok": True, "bio": bio, "avatar": avatar, "token": _forum_token({"nick": user[0], "color": user[1], "avatar": avatar, "admin": user[3] or 0, "bio": bio})})

@app.route("/api/forum/topics")
def forum_topics():
    c = db()
    _forum_seed(c)
    rows = c.execute(
        "SELECT t.id,t.title,t.nick,t.color,t.avatar,t.admin,t.created,t.updated,t.category,t.views,t.pinned,"
        "(SELECT COUNT(*) FROM forum_posts p WHERE p.topic_id=t.id),"
        "(SELECT nick FROM forum_posts p WHERE p.topic_id=t.id ORDER BY p.id DESC LIMIT 1) "
        "FROM forum_topics t ORDER BY t.pinned DESC, t.updated DESC LIMIT 200").fetchall()
    c.close()
    return jsonify([{"id": r[0], "title": r[1], "nick": r[2], "color": r[3], "avatar": r[4] or "",
                     "admin": r[5] or 0, "created": r[6], "updated": r[7], "category": r[8] or "chat",
                     "views": r[9] or 0, "pinned": r[10] or 0, "posts": r[11],
                     "last_nick": r[12] or r[2]} for r in rows])


@app.route("/api/forum/topics", methods=["POST"])
def forum_topic_create():
    d = request.get_json(force=True) or {}
    c0 = db(); user = _forum_user(c0, d); c0.close()
    if not user:
        return jsonify({"error": "Сначала зарегистрируйся или войди"}), 401
    nick, color = user[0], user[1]
    title = str(d.get("title") or "").strip()[:90]
    category = str(d.get("category") or "chat")
    if category not in ("newyear", "chat", "games", "tech", "movies", "help"):
        category = "chat"
    text = str(d.get("text") or "").strip()[:1500]
    if not title or not text:
        return jsonify({"ok": False, "error": "empty"}), 400
    c = db()
    if _is_banned(c, nick):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    if c.execute("SELECT COUNT(*) FROM forum_topics").fetchone()[0] >= 500:
        c.close()
        return jsonify({"ok": False, "error": "too many"}), 400
    is_admin = user[3] or 0
    avatar = user[2]
    now = time.time()
    cur = c.execute("INSERT INTO forum_topics (title,nick,color,avatar,admin,created,updated,category) VALUES (?,?,?,?,?,?,?,?)",
                    (title, nick, color, avatar, is_admin, now, now, category))
    tid = cur.lastrowid
    c.execute("INSERT INTO forum_posts (topic_id,nick,color,avatar,text,admin,ts) VALUES (?,?,?,?,?,?,?)",
              (tid, nick, color, avatar, text, is_admin, now))
    c.commit()
    c.close()
    return jsonify({"ok": True, "id": tid, "admin": is_admin})


@app.route("/api/forum/topics/<int:tid>")
def forum_topic_get(tid):
    c = db()
    _forum_seed(c)
    c.execute("UPDATE forum_topics SET views=COALESCE(views,0)+1 WHERE id=?", (tid,))
    c.commit()
    t = c.execute("SELECT id,title,nick,color,avatar,admin,created,updated,category,views,pinned FROM forum_topics WHERE id=?", (tid,)).fetchone()
    if not t:
        c.close()
        return jsonify({"ok": False, "error": "no topic"}), 404
    rows = c.execute("SELECT id,nick,color,avatar,text,admin,ts FROM forum_posts WHERE topic_id=? ORDER BY id LIMIT 300",
                     (tid,)).fetchall()
    c.close()
    return jsonify({"topic": {"id": t[0], "title": t[1], "nick": t[2], "color": t[3], "avatar": t[4] or "",
                              "admin": t[5] or 0, "created": t[6], "updated": t[7], "category": t[8] or "chat", "views": t[9] or 0, "pinned": t[10] or 0},
                    "posts": [{"id": r[0], "nick": r[1], "color": r[2], "avatar": r[3] or "", "text": r[4],
                               "admin": r[5] or 0, "ts": r[6]} for r in rows]})


@app.route("/api/forum/topics/<int:tid>/posts", methods=["POST"])
def forum_post_create(tid):
    d = request.get_json(force=True) or {}
    c0 = db(); user = _forum_user(c0, d); c0.close()
    if not user:
        return jsonify({"error": "Сначала зарегистрируйся или войди"}), 401
    nick, color = user[0], user[1]
    text = str(d.get("text") or "").strip()[:1500]
    if not text:
        return jsonify({"ok": False, "error": "empty"}), 400
    c = db()
    if _is_banned(c, nick):
        c.close()
        return jsonify({"ok": False, "error": "banned"}), 403
    if not c.execute("SELECT id FROM forum_topics WHERE id=?", (tid,)).fetchone():
        c.close()
        return jsonify({"ok": False, "error": "no topic"}), 404
    is_admin = user[3] or 0
    avatar = user[2]
    now = time.time()
    cur = c.execute("INSERT INTO forum_posts (topic_id,nick,color,avatar,text,admin,ts) VALUES (?,?,?,?,?,?,?)",
                    (tid, nick, color, avatar, text, is_admin, now))
    c.execute("UPDATE forum_topics SET updated=? WHERE id=?", (now, tid))
    c.commit()
    pid = cur.lastrowid
    c.close()
    return jsonify({"ok": True, "id": pid, "admin": is_admin})



@app.route("/")
def index():
    return "Erik New Year API is running 🎄"


application = app  # для uWSGI (AlwaysData)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
