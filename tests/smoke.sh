#!/usr/bin/env bash
# 网页自测脚本：对运行中的服务发起真实 HTTP 请求，核对页面结论。
# 用法：tests/smoke.sh [BASE_URL]   默认 http://127.0.0.1:8000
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

echo "== 1. 设置配方 白70/蓝20/黄10，允差 0.5 =="
H=$(req "$BASE/recipe" \
  --data-urlencode 'color=白' --data-urlencode 'percent=70' \
  --data-urlencode 'color=蓝' --data-urlencode 'percent=20' \
  --data-urlencode 'color=黄' --data-urlencode 'percent=10' \
  --data-urlencode 'tol=0.5')
check "配方保存成功" "$H" "配方已保存"

echo "== 2. 配方合计非 100 应被拒 =="
H=$(req "$BASE/recipe" \
  --data-urlencode 'color=白' --data-urlencode 'percent=70' \
  --data-urlencode 'color=蓝' --data-urlencode 'percent=25' \
  --data-urlencode 'tol=0.5')
check "合计非100被拒" "$H" "必须等于 100%"

echo "== 3. 添加三只桶 A(1000) B(500) C(2000) =="
H=$(req "$BASE/buckets" --data-urlencode 'name=A桶' --data-urlencode 'capacity=1000')
check "A桶已添加" "$H" "已添加桶「A桶」"
req "$BASE/buckets" --data-urlencode 'name=B桶' --data-urlencode 'capacity=500' >/dev/null
req "$BASE/buckets" --data-urlencode 'name=C桶' --data-urlencode 'capacity=2000' >/dev/null

echo "== 4. A桶加色浆 白700/蓝200/黄100 =="
req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=白' --data-urlencode 'grams=700' >/dev/null
req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=蓝' --data-urlencode 'grams=200' >/dev/null
H=$(req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=黄' --data-urlencode 'grams=100')
check "加色浆已登记" "$H" "已登记"
check "A桶判定合格" "$H" 'class="ok">合格<'

echo "== 5. 非整克登记应被拒 =="
H=$(req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=白' --data-urlencode 'grams=10.5')
check "非整克被拒" "$H" "按整克登记"

echo "== 6. 转倒 A→B 100 克、A→C 850 克 =="
req "$BASE/ops/transfer" --data-urlencode 'src_id=1' --data-urlencode 'dst_id=2' --data-urlencode 'grams=100' >/dev/null
H=$(req "$BASE/ops/transfer" --data-urlencode 'src_id=1' --data-urlencode 'dst_id=3' --data-urlencode 'grams=850')
N=$(printf '%s' "$H" | grep -o 'class="ok">合格<' | wc -l)
[ "$N" = "3" ] && { echo "PASS  三桶全部合格"; PASS=$((PASS+1)); } || { echo "FAIL  三桶全部合格（实际合格数 $N）"; FAIL=$((FAIL+1)); }

echo "== 7. 墨量不足/超容量的新登记应被拒 =="
H=$(req "$BASE/ops/transfer" --data-urlencode 'src_id=1' --data-urlencode 'dst_id=2' --data-urlencode 'grams=2000')
check "转倒墨量不足被拒" "$H" "墨量不足"
H=$(req "$BASE/ops/add" --data-urlencode 'bucket_id=1' --data-urlencode 'color=白' --data-urlencode 'grams=5000')
check "加色浆超容量被拒" "$H" "超过桶容量"

echo "== 8. 坏更正：第1步 白700→100，第5步将墨量不足，应被拒并指出第一笔冲突 =="
H=$(req "$BASE/ops/1/correct" --data-urlencode 'grams=100')
check "更正被拒" "$H" "更正未保存"
check "指出第一笔冲突（第5步）" "$H" "第5步"
check "冲突原因：墨量不足" "$H" "墨量不足"
check "提示原记录照旧" "$H" "原记录和配方判断照旧"
H=$(req "$BASE/")
check "原记录仍是 700 克" "$H" "加入「白」色浆 700 克"

echo "== 9. 超容量更正：第1步 白700→1200，应被拒 =="
H=$(req "$BASE/ops/1/correct" --data-urlencode 'grams=1200')
check "更正被拒" "$H" "更正未保存"
check "冲突在第1步" "$H" "第1步"
check "冲突原因：超容量" "$H" "超过桶容量"

echo "== 10. 好更正：第2步 蓝200→150，三桶应由合格变不合格并标须撤下 =="
H=$(req "$BASE/ops/2/correct" --data-urlencode 'grams=150')
check "更正成功" "$H" "核对通过"
check "提示须撤下" "$H" "须撤下"
check "撤下名单含A桶" "$H" "「A桶」"
check "撤下名单含B桶" "$H" "「B桶」"
check "撤下名单含C桶" "$H" "「C桶」"
H=$(req "$BASE/")
N=$(printf '%s' "$H" | grep -o 'class="pull"' | wc -l)
[ "$N" = "3" ] && { echo "PASS  三桶均标须撤下"; PASS=$((PASS+1)); } || { echo "FAIL  三桶均标须撤下（实际 $N）"; FAIL=$((FAIL+1)); }
check "新配比 白73.68%" "$H" "73.68%"
check "新配比 蓝15.79%" "$H" "15.79%"
check "结论为不合格" "$H" 'class="ng">不合格<'

echo "== 11. 更正回 200 克：恢复合格，撤下标记自动取消 =="
H=$(req "$BASE/ops/2/correct" --data-urlencode 'grams=200')
check "更正成功" "$H" "没有桶由合格变为不合格"
H=$(req "$BASE/")
N=$(printf '%s' "$H" | grep -o 'class="ok">合格<' | wc -l)
[ "$N" = "3" ] && { echo "PASS  三桶恢复合格"; PASS=$((PASS+1)); } || { echo "FAIL  三桶恢复合格（实际 $N）"; FAIL=$((FAIL+1)); }
N=$(printf '%s' "$H" | grep -o 'class="pull"' | wc -l)
[ "$N" = "0" ] && { echo "PASS  撤下标记已取消"; PASS=$((PASS+1)); } || { echo "FAIL  撤下标记已取消（实际 $N）"; FAIL=$((FAIL+1)); }

rm -f "$JAR"
echo
echo "结果：$PASS 通过，$FAIL 失败"
[ "$FAIL" = "0" ]
