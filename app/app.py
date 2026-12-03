"""丝印工坊墨桶配比核对 —— Flask 网页应用。

功能：
- 登记每桶容量（克）与目标配比（上机配方，各色百分比合计 100%）。
- 按整克登记加色浆、桶间转倒；转倒按源桶当时配比分出各色，分量不取整。
- 更正旧记录克数时，按原顺序用实称克数从头核对全部记录；
  若某一步因墨量不足或超容量做不成，拒绝更正并指出第一笔冲突，原记录照旧。
- 逐桶显示当前配比与合格结论；更正成功时标出由合格变为不合格、须撤下的桶。
"""

import os
import sqlite3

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
    flash("".join(parts), "warn" if pulled else "ok")
    return redirect(url_for("index"))


@app.route("/buckets/<int:bucket_id>/clear_pull", methods=["POST"])
def clear_pull(bucket_id):
    db = get_db()
    db.execute("UPDATE buckets SET must_pull=0 WHERE id=?", (bucket_id,))
    db.commit()
    flash("已取消撤下标记。", "ok")
    return redirect(url_for("index"))


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
