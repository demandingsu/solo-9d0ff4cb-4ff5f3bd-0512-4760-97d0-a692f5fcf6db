"""端到端测试：Flask test client 走完整业务流程。

场景：三桶 + 三次加色浆 + 两次转倒，然后
- 坏更正（导致后续转倒墨量不足）被拒，指出第一笔冲突，原记录照旧；
- 好更正（蓝 200→150）成功，三桶由合格变不合格并全部标「须撤下」；
- 超容量更正被拒；非整克登记被拒；配方合计非 100 被拒。
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

_TMP = tempfile.mkdtemp(prefix="printshop-test-")
os.environ["DB_PATH"] = os.path.join(_TMP, "test.db")

import app as app_module  # noqa: E402


def ok_count(html):
    return html.count('class="ok">合格<')


def pull_count(html):
    return html.count('class="pull"')


class AppFlowTest(unittest.TestCase):
    def setUp(self):
        db = os.environ["DB_PATH"]
        if os.path.exists(db):
            os.remove(db)
        app_module.init_db()
        self.client = app_module.app.test_client()
        # 配方 白70/蓝20/黄10，允差 0.5
        r = self.post("/recipe", {"color": ["白", "蓝", "黄"],
                                  "percent": ["70", "20", "10"], "tol": "0.5"})
        self.assertIn("配方已保存", r)
        self.post("/buckets", {"name": "A桶", "capacity": "1000"})
        self.post("/buckets", {"name": "B桶", "capacity": "500"})
        self.post("/buckets", {"name": "C桶", "capacity": "2000"})
        self.post("/ops/add", {"bucket_id": "1", "color": "白", "grams": "700"})
        self.post("/ops/add", {"bucket_id": "1", "color": "蓝", "grams": "200"})
        self.post("/ops/add", {"bucket_id": "1", "color": "黄", "grams": "100"})

    def post(self, path, data):
        r = self.client.post(path, data=data, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def get(self):
        return self.client.get("/").get_data(as_text=True)

    def test_register_and_judge(self):
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        page = self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        self.assertEqual(ok_count(page), 3)          # 三桶全部合格
        self.assertIn("70.00%", page)                # 转倒后配比不变

    def test_register_rejected_when_impossible(self):
        page = self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "2000"})
        self.assertIn("登记被拒绝", page)
        self.assertIn("墨量不足", page)
        page = self.post("/ops/add", {"bucket_id": "1", "color": "白", "grams": "5000"})
        self.assertIn("登记被拒绝", page)
        self.assertIn("超过桶容量", page)
        page = self.post("/ops/add", {"bucket_id": "1", "color": "白", "grams": "10.5"})
        self.assertIn("按整克登记", page)
        page = self.post("/ops/transfer", {"src_id": "1", "dst_id": "1", "grams": "10"})
        self.assertIn("不能相同", page)

    def test_recipe_sum_must_be_100(self):
        page = self.post("/recipe", {"color": ["白", "蓝", "黄"],
                                     "percent": ["70", "20", "5"], "tol": "0.5"})
        self.assertIn("必须等于 100%", page)

    def test_bad_correction_rejected_and_first_conflict_pointed(self):
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        # 把第 1 步白 700 改成 100：第 5 步（A→C 850 克）将墨量不足
        page = self.post("/ops/1/correct", {"grams": "100"})
        self.assertIn("更正未保存", page)
        self.assertIn("第5步", page)
        self.assertIn("墨量不足", page)
        self.assertIn("原记录和配方判断照旧", page)
        # 原记录照旧：第 1 步仍是 700 克，三桶仍合格
        page = self.get()
        self.assertIn("加入「白」色浆 700 克", page)
        self.assertEqual(ok_count(page), 3)
        self.assertEqual(pull_count(page), 0)

    def test_over_capacity_correction_rejected(self):
        page = self.post("/ops/1/correct", {"grams": "1200"})
        self.assertIn("更正未保存", page)
        self.assertIn("第1步", page)
        self.assertIn("超过桶容量", page)

    def test_good_correction_marks_pull_buckets(self):
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        # 把第 2 步蓝 200 改成 150：三桶配比变为 73.68/15.79/10.53，全部不合格
        page = self.post("/ops/2/correct", {"grams": "150"})
        self.assertIn("核对通过", page)
        self.assertIn("须撤下", page)
        for name in ("A桶", "B桶", "C桶"):
            self.assertIn(name, page)
        page = self.get()
        self.assertEqual(ok_count(page), 0)
        self.assertEqual(pull_count(page), 3)        # 三桶都标「须撤下」
        self.assertIn("73.68%", page)
        self.assertIn("15.79%", page)
        # 更正回去后恢复合格，撤下标记自动取消
        page = self.post("/ops/2/correct", {"grams": "200"})
        self.assertIn("没有桶由合格变为不合格", page)
        page = self.get()
        self.assertEqual(ok_count(page), 3)
        self.assertEqual(pull_count(page), 0)

    def test_clear_pull_manually(self):
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/2/correct", {"grams": "150"})
        self.assertEqual(pull_count(self.get()), 2)
        self.post("/buckets/1/clear_pull", {})
        self.assertEqual(pull_count(self.get()), 1)


if __name__ == "__main__":
    unittest.main()
