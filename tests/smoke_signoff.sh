#!/usr/bin/env bash
# 签样页网页自测：对运行中的服务发起真实 HTTP 请求，核对签样业务规则。
# 用法：tests/smoke_signoff.sh [BASE_URL]   默认 http://127.0.0.1:8000
#
# 约定：对全新数据库运行（与 smoke.sh 相同的 id 约定：桶 1/2/3/4，操作 1..6）。
# Docker Compose 全新启动（卷 ink_data 为空）后可直接运行本脚本。
set -u
BASE="${1:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
PASS=0; FAIL=0

req() { curl -sS -L -b "$JAR" -c "$JAR" "$@"; }

check() { # check <描述> <html> <应包含的字符串>
  if printf '%s' "$2" | grep -qF "$3"; then
    printf 'PASS  %s\n' "$1"; PASS=$((PASS+1))
  else
    printf 'FAIL  %s  （未找到：%s）\n' "$1" "$3"; FAIL=$((FAIL+1))
  fi
}

count() { # count <html> <固定字符串> -> 出现次数
  printf '%s' "$1" | grep -oF "$2" | wc -l | tr -d ' '
}

echo "== 0. 签样页可打开，空库提示先开单 =="
H=$(req "$BASE/signoff")
check "签样页 200 且提示还没有取样单" "$H" "还没有取样单"

echo "== 1. 设置配方 白70/蓝20/黄10，允差 0.5 =="
H=$(req "$BASE/recipe" \
  --data-urlencode 'color=白' --data-urlencode 'percent=70' \
  --data-urlencode 'color=蓝' --data-urlencode 'percent=20' \
  --data-urlencode 'color=黄' --data-urlencode 'percent=10' \
  --data-urlencode 'tol=0.5')
check "配方保存成功" "$H" "配方已保存"

echo "== 2. 添加桶：签样A(1000) 签样B(500) 签样C(2000) 空D(100) =="
req "$BASE/buckets" --data-urlencode 'name=签样A桶' --data-urlencode 'capacity=1000' >/dev/null
req "$BASE/buckets" --data-urlencode 'name=签样B桶' --data-urlencode 'capacity=500' >/dev/null
req "$BASE/buckets" --data-urlencode 'name=签样C桶' --data-urlencode 'capacity=2000' >/dev/null
req "$BASE/buckets" --data-urlencode 'name=空D桶' --data-urlencode 'capacity=100' >/dev/null

echo "== 3. A桶加色浆 白700/蓝200/黄100（操作 1-3） =="
req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=白' --data-urlencode 'grams=700' >/dev/null
req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=蓝' --data-urlencode 'grams=200' >/dev/null
H=$(req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=黄' --data-urlencode 'grams=100')
check "加色浆已登记" "$H" "已登记"

echo "== 4. 空桶不能开取样单 =="
H=$(req "$BASE/signoff/orders" --data-urlencode 'bucket_id=4')
check "空桶开单被拒" "$H" "没有可取样的墨"

echo "== 5. 选 A桶 开取样单 QY0001（锚点=第3步） =="
H=$(req "$BASE/signoff/orders" --data-urlencode 'bucket_id=1')
check "开单成功并给出单号" "$H" "取样单 QY0001 已开"
check "页面显示待回填" "$H" "待回填"
ORDER1=$(printf '%s' "$H" | grep -o 'QY[0-9]\{4\}' | head -1)
[ "$ORDER1" = "QY0001" ] && { echo "PASS  单号为 $ORDER1"; PASS=$((PASS+1)); } || { echo "FAIL  单号解析为 '$ORDER1'"; FAIL=$((FAIL+1)); }

echo "== 6. 分装（取样后）：A→B 100、A→C 850、B→A 30（分开再汇回） =="
req "$BASE/ops/transfer" --data-urlencode 'src_id=1' --data-urlencode 'dst_id=2' --data-urlencode 'grams=100' >/dev/null
req "$BASE/ops/transfer" --data-urlencode 'src_id=1' --data-urlencode 'dst_id=3' --data-urlencode 'grams=850' >/dev/null
H=$(req "$BASE/ops/transfer" --data-urlencode 'src_id=2' --data-urlencode 'dst_id=1' --data-urlencode 'grams=30')
check "分开再汇回转倒已登记" "$H" "已登记"

echo "== 7. 按单号 QY0001 回填试印通过（分装后补签） =="
H=$(req "$BASE/signoff/backfill" --data-urlencode 'order_no=QY0001' --data-urlencode 'result=pass' \
  --data-urlencode 'note=机长试印确认')
check "回填成功提示" "$H" "签样已回填：单号 QY0001 试印通过"
H=$(req "$BASE/signoff")
N=$(count "$H" 'class="elig elig-ok">可沿用<')
[ "$N" = "3" ] && { echo "PASS  分装后 A/B/C 三桶全部可沿用（实际 $N）"; PASS=$((PASS+1)); } \
  || { echo "FAIL  可沿用桶数应为 3（实际 $N）"; FAIL=$((FAIL+1)); }
NB=$(count "$H" 'class="elig elig-bad">已混料·不可沿用<')
[ "$NB" = "0" ] && { echo "PASS  没有桶被判混料"; PASS=$((PASS+1)); } || { echo "FAIL  出现 $NB 个混料桶"; FAIL=$((FAIL+1)); }
check "汇总可沿用数量为 3" "$H" 'class="elig-count">3</strong>'
check "汇回后 A 桶现墨 80.00 克" "$H" "80.00"
check "分出后 B 桶剩 70.00 克" "$H" "70.00"
check "C 桶分到 850.00 克" "$H" "850.00"
check "记录中单据状态为已签样" "$H" 'st-passed">试印通过·已签样'
check "备注已保存" "$H" "机长试印确认"

echo "== 8. 坏更正（第1步 白700→100，第5步将墨量不足）被退回，签样照旧 =="
H=$(req "$BASE/ops/1/correct" --data-urlencode 'grams=100')
check "更正被拒" "$H" "更正未保存"
check "指出第一笔冲突第5步" "$H" "第5步"
check "冲突原因墨量不足" "$H" "墨量不足"
check "提示原记录照旧" "$H" "原记录和配方判断照旧"
H=$(req "$BASE/signoff")
N=$(count "$H" 'class="elig elig-ok">可沿用<')
[ "$N" = "3" ] && { echo "PASS  更正退回后 QY0001 仍有 3 桶可沿用"; PASS=$((PASS+1)); } \
  || { echo "FAIL  更正退回后可沿用数 $N（应 3）"; FAIL=$((FAIL+1)); }
check "签样状态仍为通过" "$H" 'st-passed">试印通过·已签样'
H=$(req "$BASE/")
check "原称量记录仍是白 700 克" "$H" "加入「白」色浆 700 克"

echo "== 9. 改变取样克数的更正（第2步 蓝200→150，核对通过）→ QY0001 自动作废 =="
H=$(req "$BASE/ops/2/correct" --data-urlencode 'grams=150')
check "更正本身核对通过" "$H" "核对通过"
check "提示签样单 QY0001 已作废" "$H" "签样单 QY0001"
check "作废提示含须重新取样" "$H" "须重新取样"
H=$(req "$BASE/signoff")
check "页面显示作废徽章" "$H" 'st-void">已作废'
check "作废原因提到蓝色克数变化" "$H" "「蓝」200→150.00"
check "页面要求重新取样开单" "$H" "须重新取样开单"
N=$(count "$H" 'class="elig elig-ok">可沿用<')
[ "$N" = "0" ] && { echo "PASS  作废后没有可沿用桶"; PASS=$((PASS+1)); } \
  || { echo "FAIL  作废后仍有 $N 个可沿用标记"; FAIL=$((FAIL+1)); }

echo "== 10. 旧单被替换后不能再回填 =="
H=$(req "$BASE/signoff/orders" --data-urlencode 'bucket_id=3')   # QY0002 取 C
check "作废后可重新开单 QY0002" "$H" "取样单 QY0002 已开"
H=$(req "$BASE/signoff/orders" --data-urlencode 'bucket_id=1')   # QY0003 取 A，替换 QY0002
check "再开 QY0003" "$H" "取样单 QY0003 已开"
check "提示旧单 QY0002 被替换" "$H" "旧单 QY0002 已被替换"
H=$(req "$BASE/signoff/backfill" --data-urlencode 'order_no=QY0002' --data-urlencode 'result=pass')
check "回填已替换旧单被拒" "$H" "回填未保存"
check "拒绝原因：已被新的取样单替换" "$H" "已被新的取样单替换"
check "明确不能再回填" "$H" "不能再回填"
H=$(req "$BASE/signoff/backfill" --data-urlencode 'order_no=QY0003' --data-urlencode 'result=pass')
check "当前单 QY0003 可正常回填" "$H" "签样已回填：单号 QY0003 试印通过"
H=$(req "$BASE/signoff")
N=$(count "$H" 'class="elig elig-ok">可沿用<')
[ "$N" = "1" ] && { echo "PASS  QY0003 锚点后无分装，仅取样桶 A 可沿用（实际 $N）"; PASS=$((PASS+1)); } \
  || { echo "FAIL  QY0003 可沿用数应为 1（实际 $N）"; FAIL=$((FAIL+1)); }

echo "== 11. 通过后向 A 加新色浆 白10 → A 混料，不再可沿用 =="
H=$(req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=白' --data-urlencode 'grams=10')
check "加色浆已登记" "$H" "已登记"
H=$(req "$BASE/signoff")
N=$(count "$H" 'class="elig elig-ok">可沿用<')
[ "$N" = "0" ] && { echo "PASS  混入新色浆后可沿用桶清零"; PASS=$((PASS+1)); } \
  || { echo "FAIL  混料后仍有 $N 个可沿用"; FAIL=$((FAIL+1)); }
NB=$(count "$H" 'class="elig elig-bad">已混料·不可沿用<')
[ "$NB" -ge "1" ] && { echo "PASS  页面标出已混料桶（$NB 处）"; PASS=$((PASS+1)); } \
  || { echo "FAIL  未出现混料标记"; FAIL=$((FAIL+1)); }
check "混料说明列出新增白浆克数" "$H" "白 +10.00 克"

rm -f "$JAR"
echo
echo "结果：$PASS 通过，$FAIL 失败"
[ "$FAIL" = "0" ]
