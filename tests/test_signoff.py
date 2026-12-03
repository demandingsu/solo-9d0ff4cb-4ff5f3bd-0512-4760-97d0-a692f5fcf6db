"""签样页端到端测试：Flask test client 走完整签样业务流程。

覆盖需求：
- 只能选当前有墨的桶开取样单，单号自动生成，开单保存取样快照与流水锚点；
- 按单号回填试印通过/不通过；一次跟踪一张单，旧单被替换后不能再回填、不能重复回填；
- 分装（转倒到多桶）后补签通过：所有纯同源桶可沿用；分开再汇回仍可沿用；
- 混进新色浆或别份墨的桶判「已混料」，不能沿用，污染随转倒传播；
- 称量更正改变取样时桶内任一色克数 → 原单自动作废，须重新取样；
- 更正被核对退回（Conflict）时签样照旧；
- 不改变取样锚点克数的更正入账后，单据保留，适用桶按新流水重算。
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import app as app_module  # noqa: E402


class SignoffFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="printshop-signoff-test-")
        cls.db_path = os.path.join(cls._tmp, "signoff.db")
        cls._old_db_path = app_module.DB_PATH
        app_module.DB_PATH = cls.db_path

    @classmethod
    def tearDownClass(cls):
        app_module.DB_PATH = cls._old_db_path

    def setUp(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)
        app_module.init_db()
        self.client = app_module.app.test_client()
        # 配方 白70/蓝20/黄10，允差 0.5；A(1000) B(500) C(2000)
        self.post("/recipe", {"color": ["白", "蓝", "黄"],
                              "percent": ["70", "20", "10"], "tol": "0.5"})
        self.post("/buckets", {"name": "A桶", "capacity": "1000"})
        self.post("/buckets", {"name": "B桶", "capacity": "500"})
        self.post("/buckets", {"name": "C桶", "capacity": "2000"})
        self.post("/ops/add", {"bucket_id": "1", "color": "白", "grams": "700"})
        self.post("/ops/add", {"bucket_id": "1", "color": "蓝", "grams": "200"})
        self.post("/ops/add", {"bucket_id": "1", "color": "黄", "grams": "100"})

    # -- helpers -----------------------------------------------------------

    def post(self, path, data):
        r = self.client.post(path, data=data, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def get(self, path="/signoff"):
        r = self.client.get(path)
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def db_conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def orders(self):
        with self.db_conn() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM sample_orders ORDER BY id")]

    def create_order(self, bucket_id="1"):
        page = self.post("/signoff/orders", {"bucket_id": str(bucket_id)})
        self.assertIn("取样单 QY", page)
        return page

    def backfill(self, order_no, result="pass"):
        return self.post("/signoff/backfill",
                         {"order_no": order_no, "result": result})

    def elig_ok_count(self, html):
        return html.count('class="elig elig-ok">可沿用<')

    # -- 开单 --------------------------------------------------------------

    def test_page_empty_before_any_order(self):
        page = self.get()
        self.assertIn("还没有取样单", page)
        self.assertIn("开取样单", page)

    def test_create_requires_inked_and_existing_bucket(self):
        self.post("/buckets", {"name": "空D桶", "capacity": "100"})  # id=4 无墨
        page = self.post("/signoff/orders", {"bucket_id": "4"})
        self.assertIn("没有可取样的墨", page)
        page = self.post("/signoff/orders", {"bucket_id": "999"})
        self.assertIn("请选择一个有墨的桶", page)
        self.assertEqual(self.orders(), [])

    def test_create_order_saves_snapshot_and_anchor(self):
        page = self.create_order("1")
        self.assertIn("QY0001", page)
        self.assertIn("待回填", page)
        orders = self.orders()
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertEqual(o["order_no"], "QY0001")
        self.assertEqual(o["bucket_id"], 1)
        self.assertEqual(o["anchor_op_id"], 3)          # 开单时流水末尾是第 3 条加色浆
        self.assertEqual(o["status"], "pending")
        self.assertAlmostEqual(o["snapshot_total"], 1000.0)
        self.assertEqual(json.loads(o["snapshot"]),
                         {"白": 700.0, "蓝": 200.0, "黄": 100.0})
        self.assertIn("700.00", page)                   # 快照配比展示

    # -- 分装后补签：核心场景 ----------------------------------------------

    def test_split_distribution_then_backfill_all_buckets_eligible(self):
        self.create_order("1")                          # QY0001 取样于 A（锚点=3）
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        self.post("/ops/transfer", {"src_id": "2", "dst_id": "1", "grams": "30"})
        page = self.backfill("QY0001", "pass")
        self.assertIn("签样已回填", page)
        page = self.get()
        self.assertEqual(self.elig_ok_count(page), 3)   # A(80) B(70) C(850) 全同源
        self.assertIn('class="elig-count">3</strong>', page)
        self.assertIn("80.00", page)                    # A：分出 950 后汇回 30
        self.assertIn("70.00", page)                    # B：100 分出 30 后剩 70
        self.assertIn("850.00", page)                   # C
        # 直接核对视图数据
        with self.db_conn() as db:
            view = app_module.build_signoff_view(db)
        cur = view["current"]
        by_bucket = {r["name"]: r for r in cur["rows"]}
        self.assertEqual(cur["order"]["order_no"], "QY0001")
        self.assertEqual(cur["order"]["status"], "passed")
        self.assertEqual(by_bucket["A桶"]["state"], "eligible")
        self.assertAlmostEqual(by_bucket["A桶"]["s_mass"], 80.0)
        self.assertEqual(by_bucket["B桶"]["state"], "eligible")
        self.assertAlmostEqual(by_bucket["B桶"]["s_mass"], 70.0)
        self.assertEqual(by_bucket["C桶"]["state"], "eligible")
        self.assertAlmostEqual(by_bucket["C桶"]["s_mass"], 850.0)

    def test_backfill_fail_shows_no_eligible(self):
        self.create_order("1")
        page = self.backfill("QY0001", "fail")
        self.assertIn("试印不通过", page)           # 回填响应页带 flash
        page = self.get()
        self.assertIn("该单试印不通过，没有桶可以沿用本次签样", page)
        self.assertEqual(self.elig_ok_count(page), 0)
        self.assertNotIn("当前哪些桶能沿用", page)       # 通过表只在 pass 后出现

    def test_backfill_validates_result_and_order_no(self):
        self.create_order("1")
        page = self.post("/signoff/backfill",
                         {"order_no": "QY0001", "result": "maybe"})
        self.assertIn("请选择试印结果", page)
        page = self.backfill("QY9999", "pass")
        self.assertIn("找不到单号", page)
        page = self.post("/signoff/backfill", {"order_no": "", "result": "pass"})
        self.assertIn("请填写取样单号", page)

    # -- 一次一张单 / 替换 --------------------------------------------------

    def test_old_order_replaced_cannot_be_backfilled(self):
        self.create_order("1")                           # QY0001 pending
        self.create_order("1")                          # QY0002 开新单 → QY0001 替换
        orders = {o["order_no"]: o for o in self.orders()}
        self.assertEqual(orders["QY0001"]["status"], "replaced")
        self.assertEqual(orders["QY0002"]["status"], "pending")
        page = self.get()
        self.assertIn('st-replaced">已被新单替换', page)
        # 旧单按单号回填被拒
        page = self.backfill("QY0001", "pass")
        self.assertIn("回填未保存", page)
        self.assertIn("已被新的取样单替换", page)
        self.assertIn("不能再回填", page)
        orders = {o["order_no"]: o for o in self.orders()}
        self.assertIsNone(orders["QY0001"]["result"])  # 仍未回填
        # 当前单可正常回填；重复回填被拒
        page = self.backfill("QY0002", "pass")
        self.assertIn("签样已回填", page)
        page = self.backfill("QY0002", "pass")
        self.assertIn("不能重复回填", page)

    def test_new_order_after_void_tracks_fresh_order(self):
        self.create_order("1")                          # QY0001
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        self.backfill("QY0001", "pass")
        self.post("/ops/2/correct", {"grams": "150"})  # 改变取样快照 → 作废
        page = self.create_order("3")                   # 从仍有墨的 C 重新取样 QY0002
        self.assertIn("QY0002", page)
        orders = {o["order_no"]: o for o in self.orders()}
        self.assertEqual(orders["QY0001"]["status"], "void")
        self.assertEqual(orders["QY0002"]["status"], "pending")

    # -- 更正与作废 ---------------------------------------------------------

    def test_correction_changing_snapshot_voids_passed_order(self):
        self.create_order("1")                          # 锚点=3，快照 700/200/100
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        self.backfill("QY0001", "pass")
        self.assertEqual(self.elig_ok_count(self.get()), 3)
        # 第 2 步蓝 200→150：全流仍核对通过（A 加完 950，第 5 步恰好转 850），
        # 但取样锚点处蓝克数改变 → 原单作废。
        page = self.post("/ops/2/correct", {"grams": "150"})
        self.assertIn("核对通过", page)
        self.assertIn("QY0001", page)
        self.assertIn("已作废", page)
        self.assertIn("须重新取样", page)
        orders = {o["order_no"]: o for o in self.orders()}
        self.assertEqual(orders["QY0001"]["status"], "void")
        self.assertIn("蓝", orders["QY0001"]["void_reason"])
        page = self.get()
        self.assertIn('st-void">已作废', page)
        self.assertIn("须重新取样开单", page)
        self.assertEqual(self.elig_ok_count(page), 0)  # 通过表不再渲染

    def test_correction_changing_snapshot_voids_pending_order(self):
        self.create_order("1")                          # 未回填
        page = self.post("/ops/3/correct", {"grams": "90"})  # 黄 100→90，锚点色变
        self.assertIn("核对通过", page)
        self.assertIn("已作废", page)
        self.assertEqual(self.orders()[0]["status"], "void")
        self.assertIsNone(self.orders()[0]["filled_at"])

    def test_rejected_correction_leaves_passed_signoff_intact(self):
        self.create_order("1")
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        self.backfill("QY0001", "pass")
        # 第 1 步白 700→100 会让第 5 步 A→C 850 墨量不足 → 更正被退回
        page = self.post("/ops/1/correct", {"grams": "100"})
        self.assertIn("更正未保存", page)
        self.assertIn("第5步", page)
        self.assertIn("原记录和配方判断照旧", page)
        # 签样照旧：仍是通过单，三桶仍可沿用
        page = self.get()
        self.assertIn('st-passed">试印通过·已签样', page)
        self.assertEqual(self.elig_ok_count(page), 3)
        # 原克数未被改写
        with self.db_conn() as db:
            g = db.execute("SELECT grams FROM ops WHERE id=1").fetchone()[0]
        self.assertAlmostEqual(g, 700.0)

    def test_non_snapshot_correction_recomputes_applicable_buckets(self):
        self.create_order("1")                          # 锚点=3
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "850"})
        self.backfill("QY0001", "pass")
        # 更正的是锚点之后的第 5 步转倒 850→700：不改变取样快照，单不作废
        page = self.post("/ops/5/correct", {"grams": "700"})
        self.assertIn("核对通过", page)
        self.assertNotIn("已作废", page)
        order = self.orders()[0]
        self.assertEqual(order["status"], "passed")
        with self.db_conn() as db:
            view = app_module.build_signoff_view(db)
        by_bucket = {r["name"]: r for r in view["current"]["rows"]}
        self.assertEqual(view["current"]["eligible_count"], 3)
        self.assertAlmostEqual(by_bucket["A桶"]["s_mass"], 200.0)   # 900-700
        self.assertAlmostEqual(by_bucket["B桶"]["s_mass"], 100.0)
        self.assertAlmostEqual(by_bucket["C桶"]["s_mass"], 700.0)

    # -- 混料判定 -----------------------------------------------------------

    def test_new_color_addition_makes_bucket_mixed(self):
        self.create_order("1")
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "2", "grams": "200"})
        self.backfill("QY0001", "pass")
        self.assertEqual(self.elig_ok_count(self.get()), 2)   # A、B 纯同源
        # 向已带取样墨的 B 加入 50 克白（新色浆）→ B 混料
        self.post("/ops/add", {"bucket_id": "2", "color": "白", "grams": "50"})
        page = self.get()
        self.assertEqual(self.elig_ok_count(page), 1)          # 只剩 A
        self.assertIn('elig-bad">已混料·不可沿用', page)
        self.assertIn("白 +50.00 克", page)

    def test_other_batch_ink_mixing_disqualifies(self):
        # 开单前 B 桶已有另一份「黑」墨（第 4 步）；先从满桶的 A 分出 200 到 C 腾出容量
        self.post("/ops/add", {"bucket_id": "2", "color": "黑", "grams": "100"})
        self.post("/ops/transfer", {"src_id": "1", "dst_id": "3", "grams": "200"})
        self.create_order("1")                                 # 锚点=5，快照 A=800 同源墨
        # 开单后把 B 的别份墨转 50 进取样桶 A（A 现 800，容量 1000，可倒入）
        page = self.post("/ops/transfer", {"src_id": "2", "dst_id": "1", "grams": "50"})
        self.assertIn("已登记", page)
        self.backfill("QY0001", "pass")
        page = self.get()
        self.assertEqual(self.elig_ok_count(page), 0)
        self.assertIn('elig-bad">已混料·不可沿用', page)
        self.assertIn("黑 +50.00 克", page)


if __name__ == "__main__":
    unittest.main()
