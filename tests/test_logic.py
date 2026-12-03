"""核心推演逻辑 unit test：转倒不取整、第一笔冲突、合格判定。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import logic  # noqa: E402

RECIPE = {"白": 70.0, "蓝": 20.0, "黄": 10.0}


def make_buckets():
    return {
        1: {"name": "A桶", "capacity": 1000.0},
        2: {"name": "B桶", "capacity": 500.0},
        3: {"name": "C桶", "capacity": 2000.0},
    }


def add(bid, color, grams):
    return {"type": "add", "bucket_id": bid, "color": color, "grams": float(grams)}


def transfer(src, dst, grams):
    return {"type": "transfer", "src_id": src, "dst_id": dst, "grams": float(grams)}


class SimulateTest(unittest.TestCase):
    def test_add_accumulates(self):
        contents = logic.simulate(make_buckets(),
                                  [add(1, "白", 700), add(1, "蓝", 200), add(1, "黄", 100)])
        self.assertEqual(contents[1], {"白": 700.0, "蓝": 200.0, "黄": 100.0})
        self.assertEqual(contents[2], {})

    def test_transfer_splits_by_source_ratio_without_rounding(self):
        # 源桶 700/200/100，先转 100 克，再转 1 克：分量应为 70.7/20.2/10.1，不取整
        ops = [add(1, "白", 700), add(1, "蓝", 200), add(1, "黄", 100),
               transfer(1, 2, 100), transfer(1, 2, 1)]
        contents = logic.simulate(make_buckets(), ops)
        self.assertAlmostEqual(contents[2]["白"], 70.7)
        self.assertAlmostEqual(contents[2]["蓝"], 20.2)
        self.assertAlmostEqual(contents[2]["黄"], 10.1)
        self.assertAlmostEqual(logic.total(contents[2]), 101.0)
        self.assertAlmostEqual(logic.total(contents[1]), 899.0)

    def test_transfer_chain_keeps_total(self):
        ops = [add(1, "白", 700), add(1, "蓝", 200), add(1, "黄", 100),
               transfer(1, 2, 400), transfer(2, 3, 150)]
        contents = logic.simulate(make_buckets(), ops)
        self.assertAlmostEqual(sum(logic.total(c) for c in contents.values()), 1000.0)

    def test_first_conflict_insufficient(self):
        ops = [add(1, "白", 100), transfer(1, 2, 150), transfer(2, 3, 999)]
        with self.assertRaises(logic.Conflict) as cm:
            logic.simulate(make_buckets(), ops)
        self.assertEqual(cm.exception.seq, 2)  # 第一笔冲突是第 2 步，而非第 3 步
        self.assertIn("墨量不足", cm.exception.message)
        self.assertIn("A桶", cm.exception.message)

    def test_first_conflict_over_capacity(self):
        ops = [add(1, "白", 900), transfer(1, 2, 400), add(2, "蓝", 200)]
        with self.assertRaises(logic.Conflict) as cm:
            logic.simulate(make_buckets(), ops)
        self.assertEqual(cm.exception.seq, 3)  # B桶 400+200 > 500
        self.assertIn("超过桶容量", cm.exception.message)
        self.assertIn("B桶", cm.exception.message)

    def test_add_over_capacity(self):
        with self.assertRaises(logic.Conflict) as cm:
            logic.simulate(make_buckets(), [add(2, "白", 600)])
        self.assertEqual(cm.exception.seq, 1)
        self.assertIn("超过桶容量", cm.exception.message)


class JudgeTest(unittest.TestCase):
    def test_qualified(self):
        ok, _ = logic.judge_bucket({"白": 350.0, "蓝": 100.0, "黄": 50.0}, RECIPE, 0.5)
        self.assertTrue(ok)

    def test_within_tolerance(self):
        ok, _ = logic.judge_bucket({"白": 70.4, "蓝": 20.0, "黄": 9.6}, RECIPE, 0.5)
        self.assertTrue(ok)

    def test_out_of_tolerance(self):
        ok, reason = logic.judge_bucket({"白": 71.0, "蓝": 19.0, "黄": 10.0}, RECIPE, 0.5)
        self.assertFalse(ok)
        self.assertIn("白", reason)

    def test_color_not_in_recipe(self):
        # 配方内三色都在允差内，只有配方外的「黑」超标
        contents = {"白": 69.8, "蓝": 19.8, "黄": 9.8, "黑": 0.6}
        ok, reason = logic.judge_bucket(contents, RECIPE, 0.5)
        self.assertFalse(ok)
        self.assertIn("不在配方内", reason)

    def test_empty_bucket_unqualified(self):
        ok, reason = logic.judge_bucket({}, RECIPE, 0.5)
        self.assertFalse(ok)
        self.assertIn("空桶", reason)

    def test_no_recipe_not_judged(self):
        ok, _ = logic.judge_bucket({"白": 100.0}, {}, 0.5)
        self.assertIsNone(ok)


if __name__ == "__main__":
    unittest.main()
