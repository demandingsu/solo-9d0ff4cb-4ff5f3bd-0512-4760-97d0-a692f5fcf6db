"""墨量推演与配比判定。

纯函数模块：不依赖 Flask 和数据库，方便单元测试。
所有内部分量一律不取整（float），仅在展示时保留两位小数。
"""

EPS = 1e-9


class Conflict(Exception):
    """按原顺序核对时，某一步因墨量不足或超容量做不成。"""

    def __init__(self, seq, message):
        super().__init__(message)
        self.seq = seq  # 第一笔冲突的步号（从 1 开始，按登记顺序）
        self.message = message


def total(contents):
    return sum(contents.values())


def simulate(buckets, ops):
    """按登记顺序重放全部操作，返回每桶最终各色克数。

    buckets: {id: {"name": str, "capacity": float}}
    ops:     按登记顺序排列的 dict：
             加色浆 {"type": "add", "bucket_id": int, "color": str, "grams": float}
             转倒   {"type": "transfer", "src_id": int, "dst_id": int, "grams": float}
    任一步做不成时抛出 Conflict，携带第一笔冲突的步号与原因。
    """
    contents = {bid: {} for bid in buckets}
    for seq, op in enumerate(ops, start=1):
        grams = op["grams"]
        if op["type"] == "add":
            bid = op["bucket_id"]
            cur = total(contents[bid])
            cap = buckets[bid]["capacity"]
            new = cur + grams
            if new > cap + EPS:
                raise Conflict(seq, (
                    f"第{seq}步：向「{buckets[bid]['name']}」加入 {grams:g} 克"
                    f"「{op['color']}」色浆后将为 {new:.2f} 克，超过桶容量 {cap:g} 克"
                    f"（当时已有 {cur:.2f} 克，超出 {new - cap:.2f} 克）"
                ))
            contents[bid][op["color"]] = contents[bid].get(op["color"], 0.0) + grams
        else:
            sid, did = op["src_id"], op["dst_id"]
            stot = total(contents[sid])
            if grams > stot + EPS:
                raise Conflict(seq, (
                    f"第{seq}步：从「{buckets[sid]['name']}」转倒 {grams:g} 克，"
                    f"但桶内当时仅有 {stot:.2f} 克，墨量不足（差 {grams - stot:.2f} 克）"
                ))
            dtot = total(contents[did])
            dcap = buckets[did]["capacity"]
            if dtot + grams > dcap + EPS:
                raise Conflict(seq, (
                    f"第{seq}步：向「{buckets[did]['name']}」倒入 {grams:g} 克后将为 "
                    f"{dtot + grams:.2f} 克，超过桶容量 {dcap:g} 克"
                    f"（当时已有 {dtot:.2f} 克，超出 {dtot + grams - dcap:.2f} 克）"
                ))
            # 转倒按源桶当时的配比分出各色，分量不取整
            for color, amt in list(contents[sid].items()):
                moved = grams * amt / stot
                contents[did][color] = contents[did].get(color, 0.0) + moved
                left = amt - moved
                if left < EPS:
                    del contents[sid][color]
                else:
                    contents[sid][color] = left
    return contents


def judge_bucket(bucket_contents, recipe, tol):
    """判定一桶是否合格，返回 (qualified, reason)。

    qualified: True 合格 / False 不合格 / None 未设置配方无法判定。
    tol 单位为百分点。
    """
    if not recipe:
        return None, "未设置配方"
    t = total(bucket_contents)
    if t <= EPS:
        return False, "空桶，无上机墨"
    for color, target in recipe.items():
        actual = bucket_contents.get(color, 0.0) / t * 100.0
        if abs(actual - target) > tol + 1e-9:
            return False, (f"「{color}」实际 {actual:.2f}%，目标 {target:g}%，"
                           f"超出允差 ±{tol:g} 个百分点")
    for color, amt in bucket_contents.items():
        if color not in recipe and amt / t * 100.0 > tol + 1e-9:
            return False, (f"「{color}」实际 {amt / t * 100.0:.2f}%，"
                           f"不在配方内，超出允差 ±{tol:g} 个百分点")
    return True, "合格"


def bucket_rows(bucket_contents, recipe, tol):
    """每桶各色的展示行：实际克数、实际百分比、目标百分比、该色是否达标。"""
    t = total(bucket_contents)
    if t <= EPS:
        return []
    rows = []
    for color in sorted(set(recipe) | set(bucket_contents)):
        grams = bucket_contents.get(color, 0.0)
        actual = grams / t * 100.0
        target = recipe.get(color)
        if target is None:
            ok = actual <= tol + 1e-9
        else:
            ok = abs(actual - target) <= tol + 1e-9
        rows.append({"color": color, "grams": grams, "actual": actual,
                     "target": target, "ok": ok})
    return rows


def describe(op, buckets):
    """操作记录的文字描述。"""
    if op["type"] == "add":
        return (f"向「{buckets[op['bucket_id']]['name']}」"
                f"加入「{op['color']}」色浆 {op['grams']:g} 克")
    return (f"从「{buckets[op['src_id']]['name']}」转倒 {op['grams']:g} 克"
            f"到「{buckets[op['dst_id']]['name']}」")
