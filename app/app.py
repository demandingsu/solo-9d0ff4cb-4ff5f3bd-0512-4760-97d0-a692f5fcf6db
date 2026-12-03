"""丝印工坊墨桶配比核对 —— Flask 网页应用。

功能：
- 登记每桶容量（克）与目标配比（上机配方，各色百分比合计 100%）。
- 按整克登记加色浆、桶间转倒；转倒按源桶当时配比分出各色，分量不取整。
- 更正旧记录克数时，按原顺序用实称克数从头核对全部记录；
  若某一步因墨量不足或超容量做不成，拒绝更正并指出第一笔冲突，原记录照旧。
- 逐桶显示当前配比与合格结论；更正成功时标出由合格变为不合格、须撤下的桶。
- 签样页（/signoff）：选当前有墨的桶开取样单（单号 + 取样快照 + 流水锚点），
  按单号回填试印通过/不通过；一次跟踪一张单，新单替换旧单后旧单不可回填。
  通过的签样按 lineage 追踪锚点之后的分装/转倒：只有仍纯装取样那份墨
  （未混新色浆/别份墨；分开再汇回亦可）的桶可沿用；
  更正改变取样锚点处桶内任一色克数时原单自动作废，更正被退回则签样照旧。
"""

import json
import os
import sqlite3
from datetime import datetime

from flask import Flask, flash, g, redirect, render_template, request, url_for

import logic

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "printshop.db"))
DEFAULT_TOL = 0.5  # 合格允差默认值，单位：百分点

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "printshop-dev-secret")

SCHEMA = """
CREATE TABLE IF NOT EXISTS buckets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    capacity REAL NOT NULL,
    must_pull INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recipe (
    color TEXT PRIMARY KEY,
    percent REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL CHECK (type IN ('add', 'transfer')),
    bucket_id INTEGER,
    color TEXT,
    src_id INTEGER,
    dst_id INTEGER,
    grams REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sample_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL UNIQUE,
    bucket_id INTEGER NOT NULL,
    anchor_op_id INTEGER,
    snapshot TEXT NOT NULL,
    snapshot_total REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'passed', 'failed', 'void', 'replaced')),
    result TEXT CHECK (result IN ('pass', 'fail')),
    note TEXT,
    created_at TEXT NOT NULL,
    filled_at TEXT,
    void_reason TEXT
);
"""


def init_db():
    d = os.path.dirname(DB_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def load_state(db):
    buckets = {}
    for r in db.execute("SELECT * FROM buckets ORDER BY id"):
        buckets[r["id"]] = {"id": r["id"], "name": r["name"],
                            "capacity": r["capacity"], "must_pull": r["must_pull"]}
    ops = [dict(r) for r in db.execute("SELECT * FROM ops ORDER BY id")]
    recipe = {r["color"]: r["percent"]
              for r in db.execute("SELECT * FROM recipe ORDER BY color")}
    row = db.execute("SELECT value FROM settings WHERE key='tol'").fetchone()
    tol = float(row["value"]) if row else DEFAULT_TOL
    return buckets, ops, recipe, tol


def parse_whole_grams(raw):
    """按整克登记：合法返回 float 克数，非法返回 None。"""
    try:
        v = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if v < 1 or abs(v - round(v)) > 1e-9:
        return None
    return float(round(v))


# ---------------------------------------------------------------------------
# 签样单（取样单）
# ---------------------------------------------------------------------------

ORDER_STATUS_LABELS = {
    "pending": "待回填",
    "passed": "试印通过·已签样",
    "failed": "试印不通过",
    "void": "已作废",
    "replaced": "已被新单替换",
}
# 开新单时，上一张仍在跟踪流程中的单被替换；作废/已替换的终态单保留历史。
ACTIVE_STATUSES = ("pending", "passed", "failed")


def latest_order(db):
    """当前跟踪的取样单：最新一张（一次只跟踪一张）。"""
    row = db.execute("SELECT * FROM sample_orders ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def evaluate_order_void(db, buckets, modified_ops):
    """更正成功入账后调用。

    若当前跟踪单在取样锚点处、取样桶内任一色的克数因本次更正而改变，
    则原单作废（须重新取样），返回作废单号列表。
    不影响取样时克数的更正不动单据，适用桶由签样页按新流水重算。
    """
    order = latest_order(db)
    if order is None or order["status"] not in ACTIVE_STATUSES:
        return []
    anchor_id = order["anchor_op_id"]
    if anchor_id is None:
        prefix = []
    else:
        idx = next((i for i, op in enumerate(modified_ops) if op["id"] == anchor_id), None)
        if idx is None:
            return []  # 锚点记录不存在（正常不会发生），不据此作废
        prefix = modified_ops[:idx + 1]
    try:
        anchor_contents = logic.simulate(buckets, prefix)
    except logic.Conflict:
        return []  # 更正已通过全量核对，这里不应冲突；页面另有兜底
    now_ct = anchor_contents.get(order["bucket_id"], {})
    snap = json.loads(order["snapshot"])
    if not logic.snapshot_changed(snap, now_ct):
        return []
    changed = []
    for color in sorted(set(snap) | set(now_ct)):
        old = float(snap.get(color, 0.0))
        new = float(now_ct.get(color, 0.0))
        if abs(old - new) > logic.SNAP_EPS:
            changed.append(f"「{color}」{old:g}→{new:.2f} 克")
    reason = ("称量更正改变了取样时桶内 " + "、".join(changed)
              + " 的克数，原取样单作废，须重新取样开单。")
    db.execute("UPDATE sample_orders SET status='void', void_reason=? WHERE id=?",
               (reason, order["id"]))
    return [order["order_no"]]


def build_signoff_view(db):
    """组装签样页数据：历史单、当前单、通过单的可沿用桶核对表。"""
    buckets, ops, recipe, tol = load_state(db)
    orders = [dict(r) for r in db.execute(
        "SELECT * FROM sample_orders ORDER BY id DESC")]
    try:
        contents = logic.simulate(buckets, ops)
        sim_error = None
    except logic.Conflict as c:  # 兜底
        contents = {bid: {} for bid in buckets}
        sim_error = c.message

    ink_buckets = [dict(b, total=logic.total(contents.get(b["id"], {})))
                   for b in buckets.values()
                   if logic.total(contents.get(b["id"], {})) > logic.EPS]
    bucket_map = {bid: b["name"] for bid, b in buckets.items()}

    current = orders[0] if orders else None
    cur = None
    if current is not None:
        snap = json.loads(current["snapshot"])
        snap_total = float(current["snapshot_total"] or logic.total(snap))
        cur = {
            "order": current,
            "status_label": ORDER_STATUS_LABELS.get(current["status"], current["status"]),
            "bucket_name": bucket_map.get(current["bucket_id"], f"#{current['bucket_id']}"),
            "snapshot_rows": [
                {"color": c, "grams": float(g),
                 "percent": float(g) / snap_total * 100.0 if snap_total > logic.EPS else 0.0}
                for c, g in sorted(snap.items())
            ],
            "snapshot_total": snap_total,
            "rows": [],
            "trace_error": None,
            "eligible_count": 0,
        }
        if current["status"] == "passed" and sim_error is None:
            anchor_id = current["anchor_op_id"]
            if anchor_id is None:
                prefix, after = [], ops
            else:
                idx = next((i for i, op in enumerate(ops) if op["id"] == anchor_id), None)
                if idx is None:
                    prefix, after = ops, []
                else:
                    prefix, after = ops[:idx + 1], ops[idx + 1:]
            try:
                anchor_contents = logic.simulate(buckets, prefix)
                final_contents, s_mass = logic.trace_sample(
                    buckets, anchor_contents, after, current["bucket_id"])
            except logic.Conflict as c:
                cur["trace_error"] = c.message
                final_contents, s_mass = contents, {bid: 0.0 for bid in buckets}
            for b in buckets.values():
                bid = b["id"]
                ct = final_contents.get(bid, {})
                t = logic.total(ct)
                s = s_mass.get(bid, 0.0)
                state, frac = logic.classify_lineage(t, s)
                s_colors = {c: (s * g / snap_total if snap_total > logic.EPS else 0.0)
                           for c, g in snap.items()}
                contaminants = [(c, g - s_colors.get(c, 0.0))
                                for c, g in sorted(ct.items())
                                if g - s_colors.get(c, 0.0) > logic.LINEAGE_EPS]
                cur["rows"].append({
                    **b,
                    "total": t,
                    "s_mass": min(s, t) if t > logic.EPS else 0.0,
                    "s_frac": frac * 100.0,
                    "state": state,
                    "contaminants": contaminants,
                })
                if state == "eligible":
                    cur["eligible_count"] += 1

    history = []
    for o in orders:
        history.append({
            **o,
            "status_label": ORDER_STATUS_LABELS.get(o["status"], o["status"]),
            "bucket_name": bucket_map.get(o["bucket_id"], f"#{o['bucket_id']}"),
        })
    return {"buckets": buckets, "ops": ops, "recipe": recipe, "tol": tol,
            "orders": history, "current": cur, "ink_buckets": ink_buckets,
            "sim_error": sim_error}


@app.route("/")
def index():
    db = get_db()
    buckets, ops, recipe, tol = load_state(db)
    error = None
    try:
        contents = logic.simulate(buckets, ops)
    except logic.Conflict as c:  # 正常流程不会发生，兜底展示
        contents = {bid: {} for bid in buckets}
        error = c.message
    bucket_views = []
    for b in buckets.values():
        ct = contents.get(b["id"], {})
        qualified, reason = logic.judge_bucket(ct, recipe, tol)
        bucket_views.append({
            **b,
            "total": logic.total(ct),
            "rows": logic.bucket_rows(ct, recipe, tol),
            "qualified": qualified,
            "reason": reason,
        })
    op_views = [{"id": op["id"], "seq": i,
                 "desc": logic.describe(op, buckets), "grams": op["grams"]}
                for i, op in enumerate(ops, start=1)]
    known_colors = sorted(set(recipe) | {c for ct in contents.values() for c in ct})
    return render_template("index.html",
                           buckets=bucket_views, ops=op_views,
                           recipe=recipe, tol=tol, known_colors=known_colors,
                           recipe_rows=list(recipe.items()) + [("", "")] * 3,
                           error=error)


@app.route("/recipe", methods=["POST"])
def save_recipe():
    colors = request.form.getlist("color")
    percents = request.form.getlist("percent")
    recipe = {}
    for c, p in zip(colors, percents):
        c, p = c.strip(), p.strip()
        if not c and not p:
            continue
        if not c:
            flash("配方未保存：存在只填了百分比、没填色名的行。", "error")
            return redirect(url_for("index"))
        try:
            v = float(p)
        except ValueError:
            flash(f"配方未保存：「{c}」的百分比不是数字。", "error")
            return redirect(url_for("index"))
        if v <= 0:
            flash(f"配方未保存：「{c}」的百分比必须大于 0。", "error")
            return redirect(url_for("index"))
        if c in recipe:
            flash(f"配方未保存：色名「{c}」重复。", "error")
            return redirect(url_for("index"))
        recipe[c] = v
    try:
        tol = float(request.form.get("tol", ""))
        if tol < 0:
            raise ValueError
    except ValueError:
        flash("配方未保存：允差必须是不小于 0 的数字。", "error")
        return redirect(url_for("index"))
    if not recipe:
        flash("配方未保存：至少填写一种色浆。", "error")
        return redirect(url_for("index"))
    s = sum(recipe.values())
    if abs(s - 100.0) > 0.01:
        flash(f"配方未保存：各项百分比合计为 {s:g}%，必须等于 100%。", "error")
        return redirect(url_for("index"))
    db = get_db()
    db.execute("DELETE FROM recipe")
    db.executemany("INSERT INTO recipe (color, percent) VALUES (?, ?)",
                   recipe.items())
    db.execute("INSERT INTO settings (key, value) VALUES ('tol', ?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (repr(tol),))
    db.commit()
    desc = "、".join(f"{c} {p:g}%" for c, p in recipe.items())
    flash(f"配方已保存：{desc}，允差 ±{tol:g} 个百分点。", "ok")
    return redirect(url_for("index"))


@app.route("/buckets", methods=["POST"])
def add_bucket():
    name = request.form.get("name", "").strip()
    try:
        capacity = float(request.form.get("capacity", ""))
    except ValueError:
        capacity = -1
    if not name:
        flash("桶未保存：名称不能为空。", "error")
    elif capacity <= 0:
        flash("桶未保存：容量必须是大于 0 的数字（克）。", "error")
    else:
        db = get_db()
        db.execute("INSERT INTO buckets (name, capacity) VALUES (?, ?)",
                   (name, capacity))
        db.commit()
        flash(f"已添加桶「{name}」，容量 {capacity:g} 克。", "ok")
    return redirect(url_for("index"))


@app.route("/ops/add", methods=["POST"])
def op_add():
    db = get_db()
    buckets, ops, _recipe, _tol = load_state(db)
    try:
        bucket_id = int(request.form.get("bucket_id", ""))
    except ValueError:
        bucket_id = -1
    color = request.form.get("color", "").strip()
    grams = parse_whole_grams(request.form.get("grams", ""))
    if bucket_id not in buckets:
        flash("登记被拒绝：请选择目标桶。", "error")
    elif not color:
        flash("登记被拒绝：色浆名称不能为空。", "error")
    elif grams is None:
        flash("登记被拒绝：克数必须是不小于 1 的整数（按整克登记）。", "error")
    else:
        candidate = ops + [{"type": "add", "bucket_id": bucket_id,
                            "color": color, "grams": grams}]
        try:
            logic.simulate(buckets, candidate)
        except logic.Conflict as c:
            flash(f"登记被拒绝：{c.message}。记录未保存。", "error")
        else:
            db.execute("INSERT INTO ops (type, bucket_id, color, grams) "
                       "VALUES ('add', ?, ?, ?)", (bucket_id, color, grams))
            db.commit()
            flash(f"已登记：向「{buckets[bucket_id]['name']}」"
                  f"加入「{color}」色浆 {grams:g} 克。", "ok")
    return redirect(url_for("index"))


@app.route("/ops/transfer", methods=["POST"])
def op_transfer():
    db = get_db()
    buckets, ops, _recipe, _tol = load_state(db)
    try:
        src_id = int(request.form.get("src_id", ""))
        dst_id = int(request.form.get("dst_id", ""))
    except ValueError:
        src_id = dst_id = -1
    grams = parse_whole_grams(request.form.get("grams", ""))
    if src_id not in buckets or dst_id not in buckets:
        flash("登记被拒绝：请选择源桶和目标桶。", "error")
    elif src_id == dst_id:
        flash("登记被拒绝：源桶和目标桶不能相同。", "error")
    elif grams is None:
        flash("登记被拒绝：克数必须是不小于 1 的整数（按整克登记）。", "error")
    else:
        candidate = ops + [{"type": "transfer", "src_id": src_id,
                            "dst_id": dst_id, "grams": grams}]
        try:
            logic.simulate(buckets, candidate)
        except logic.Conflict as c:
            flash(f"登记被拒绝：{c.message}。记录未保存。", "error")
        else:
            db.execute("INSERT INTO ops (type, src_id, dst_id, grams) "
                       "VALUES ('transfer', ?, ?, ?)", (src_id, dst_id, grams))
            db.commit()
            flash(f"已登记：从「{buckets[src_id]['name']}」转倒 {grams:g} 克"
                  f"到「{buckets[dst_id]['name']}」。", "ok")
    return redirect(url_for("index"))


@app.route("/ops/<int:op_id>/correct", methods=["POST"])
def op_correct(op_id):
    db = get_db()
    buckets, ops, recipe, tol = load_state(db)
    target = next((op for op in ops if op["id"] == op_id), None)
    if target is None:
        flash("更正未保存：找不到该条记录。", "error")
        return redirect(url_for("index"))
    grams = parse_whole_grams(request.form.get("grams", ""))
    if grams is None:
        flash("更正未保存：克数必须是不小于 1 的整数（按整克登记）。", "error")
        return redirect(url_for("index"))
    seq = ops.index(target) + 1
    try:
        before_contents = logic.simulate(buckets, ops)
    except logic.Conflict as c:
        flash(f"更正未保存：原记录核对出现异常（{c.message}）。", "error")
        return redirect(url_for("index"))
    before_ok = {bid: logic.judge_bucket(before_contents[bid], recipe, tol)[0]
                 for bid in buckets}
    modified = [dict(op) for op in ops]
    modified[seq - 1]["grams"] = grams
    try:
        after_contents = logic.simulate(buckets, modified)
    except logic.Conflict as c:
        flash(f"更正未保存：按更正后的实称克数从头核对，{c.message}。"
              f"原记录和配方判断照旧。", "error")
        return redirect(url_for("index"))
    after_ok = {bid: logic.judge_bucket(after_contents[bid], recipe, tol)[0]
                for bid in buckets}
    db.execute("UPDATE ops SET grams=? WHERE id=?", (grams, op_id))
    pulled, restored = [], []
    for bid, b in buckets.items():
        if before_ok[bid] is True and after_ok[bid] is False:
            db.execute("UPDATE buckets SET must_pull=1 WHERE id=?", (bid,))
            pulled.append(b["name"])
        elif after_ok[bid] is True and b["must_pull"]:
            db.execute("UPDATE buckets SET must_pull=0 WHERE id=?", (bid,))
            restored.append(b["name"])
    # 更正入账：检查当前签样单是否因取样时克数改变而作废
    voided_orders = evaluate_order_void(db, buckets, modified)
    db.commit()
    parts = [f"第{seq}步克数已更正为 {grams:g} 克，全部记录按原顺序核对通过。"]
    if pulled:
        parts.append("以下桶由合格变为不合格，须撤下："
                     + "、".join(f"「{n}」" for n in pulled) + "。")
    else:
        parts.append("没有桶由合格变为不合格。")
    if restored:
        parts.append("以下桶恢复合格，已取消撤下标记："
                     + "、".join(f"「{n}」" for n in restored) + "。")
    if voided_orders:
        parts.append("签样单 " + "、".join(voided_orders)
                     + " 因取样时桶内色浆克数被更正改变已作废，须重新取样开单。")
    flash("".join(parts), "warn" if (pulled or voided_orders) else "ok")
    return redirect(url_for("index"))


@app.route("/buckets/<int:bucket_id>/clear_pull", methods=["POST"])
def clear_pull(bucket_id):
    db = get_db()
    db.execute("UPDATE buckets SET must_pull=0 WHERE id=?", (bucket_id,))
    db.commit()
    flash("已取消撤下标记。", "ok")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# 签样页：开取样单、按单号回填试印结果、核对可沿用桶
# ---------------------------------------------------------------------------

@app.route("/signoff")
def signoff_page():
    ctx = build_signoff_view(get_db())
    return render_template("signoff.html", **ctx)


@app.route("/signoff/orders", methods=["POST"])
def signoff_create():
    """选一个当前有墨的桶开取样单；新单替换上一张仍在跟踪的单。"""
    db = get_db()
    buckets, ops, _recipe, _tol = load_state(db)
    try:
        bucket_id = int(request.form.get("bucket_id", ""))
    except (TypeError, ValueError):
        bucket_id = -1
    if bucket_id not in buckets:
        flash("取样单未开：请选择一个有墨的桶。", "error")
        return redirect(url_for("signoff_page"))
    try:
        contents = logic.simulate(buckets, ops)
    except logic.Conflict as c:
        flash(f"取样单未开：当前记录核对异常（{c.message}）。", "error")
        return redirect(url_for("signoff_page"))
    ct = contents.get(bucket_id, {})
    if logic.total(ct) <= logic.EPS:
        flash(f"取样单未开：「{buckets[bucket_id]['name']}」当前是空桶，没有可取样的墨。",
              "error")
        return redirect(url_for("signoff_page"))

    prev = latest_order(db)
    if prev is not None and prev["status"] in ACTIVE_STATUSES:
        db.execute("UPDATE sample_orders SET status='replaced' WHERE id=?",
                   (prev["id"],))
        replaced_no = prev["order_no"]
    else:
        replaced_no = None

    anchor_op_id = ops[-1]["id"] if ops else None
    snapshot = {c: float(g) for c, g in ct.items()}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = db.execute(
        "INSERT INTO sample_orders (order_no, bucket_id, anchor_op_id, snapshot, "
        "snapshot_total, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
        ("", bucket_id, anchor_op_id, json.dumps(snapshot, ensure_ascii=False),
         logic.total(ct), now))
    order_id = cur.lastrowid
    order_no = f"QY{order_id:04d}"
    db.execute("UPDATE sample_orders SET order_no=? WHERE id=?", (order_no, order_id))
    db.commit()
    msg = (f"取样单 {order_no} 已开：取样桶「{buckets[bucket_id]['name']}」，"
           f"取样时墨量 {logic.total(ct):.2f} 克。机长试印回来后，请按单号回填结果。")
    if replaced_no:
        msg += f" 旧单 {replaced_no} 已被替换，不能再回填。"
    flash(msg, "ok")
    return redirect(url_for("signoff_page"))


@app.route("/signoff/backfill", methods=["POST"])
def signoff_backfill():
    """按单号回填试印是否通过；只有待回填的当前单可填，旧单/作废单一律拒绝。"""
    db = get_db()
    order_no = request.form.get("order_no", "").strip()
    result = request.form.get("result", "").strip()
    note = request.form.get("note", "").strip()
    order = db.execute("SELECT * FROM sample_orders WHERE order_no=?",
                       (order_no,)).fetchone()
    if not order_no:
        flash("回填未保存：请填写取样单号。", "error")
    elif order is None:
        flash(f"回填未保存：找不到单号「{order_no}」。", "error")
    elif result not in ("pass", "fail"):
        flash("回填未保存：请选择试印结果（通过或不通过）。", "error")
    elif order["status"] != "pending":
        reason = {
            "replaced": f"单号 {order_no} 已被新的取样单替换，不能再回填。",
            "void": f"单号 {order_no} 已因称量更正改变取样克数而作废，须重新取样，不能回填。",
            "passed": f"单号 {order_no} 已回填为「试印通过」，不能重复回填。",
            "failed": f"单号 {order_no} 已回填为「试印不通过」，不能重复回填。",
        }.get(order["status"], f"单号 {order_no} 当前状态不能回填。")
        flash("回填未保存：" + reason, "error")
    else:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.execute("UPDATE sample_orders SET status=?, result=?, note=?, filled_at=? "
                   "WHERE id=?",
                   ("passed" if result == "pass" else "failed", result, note, now,
                    order["id"]))
        db.commit()
        if result == "pass":
            flash(f"签样已回填：单号 {order_no} 试印通过。下方「可沿用桶」表按当前流水"
                  f"列出仍装着取样那份墨、未混新色浆或别份墨的桶（分开再汇回同样沿用）。",
                  "ok")
        else:
            flash(f"试印结果已回填：单号 {order_no} 试印不通过，任何桶都不能沿用该签样。",
                  "warn")
    return redirect(url_for("signoff_page"))


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
