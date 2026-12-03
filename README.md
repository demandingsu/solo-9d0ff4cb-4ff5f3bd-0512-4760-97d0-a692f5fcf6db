# 丝印工坊 · 墨桶配比核对

水性墨分桶称量记录工具。称量记错时，更正旧记录后按原顺序重新核对全部操作，
逐桶给出当前配比与合格结论，并标出由合格变为不合格、须撤下的桶。

## 功能与规则

- **目标配比（上机配方）**：网页填写各色浆百分比（合计须等于 100%）与合格允差
  （单位：百分点，默认 ±0.5）。
- **桶**：登记每桶容量（克）。
- **登记操作（按整克）**：
  - 加色浆：选择桶、色浆、整克数；
  - 桶间转倒：选择源桶、目标桶、整克数；**转倒按源桶当时的配比分出各色，
    分量不取整**（内部保留浮点，展示保留两位小数）。
  - 登记时若墨量不足或超容量，拒绝并说明原因，记录不保存。
- **更正旧记录**：在称量记录表中直接改克数（整克）。系统按**原顺序**用
  **实称克数**从头核对全部记录：
  - 若某一步因墨量不足或超容量做不成，**拒绝更正并指出第一笔冲突**
    （第几步、哪个桶、差/超多少克），**原记录和配方判断照旧**；
  - 核对通过则保存更正，逐桶重新判定，**由合格变为不合格的桶标为「须撤下」**
    （红色标记，处理后可手动取消；恢复合格时自动取消）。
- **逐桶显示**：现墨量、各色克数与百分比、对照目标的逐项达标情况、合格结论
  （未设置配方时显示「未判定」）。

## 运行

### Docker Compose（推荐）

```bash
docker compose up --build
```

打开 http://localhost:8000 。SQLite 数据保存在名为 `ink_data` 的卷中
（容器内 `/data/printshop.db`），删容器不丢数据。

### 本地运行（需 Python 3.11+ 与 Flask 3）

```bash
pip install -r app/requirements.txt
python app/app.py          # 默认 http://0.0.0.0:8000
```

环境变量：`PORT`（默认 8000）、`DB_PATH`（默认 `app/printshop.db`）、
`SECRET_KEY`。

## 自测

```bash
# 单元测试 + 端到端测试（Flask test client）
python -m unittest discover -s tests -v

# 网页自测（对运行中的服务发真实 HTTP 请求）
python app/app.py &        # 或 docker compose up
tests/smoke.sh http://127.0.0.1:8000
```

## 目录结构

```
app/
  app.py               Flask 路由、SQLite 存取、更正核对流程
  logic.py             墨量推演与配比判定（纯函数）
  templates/index.html 单页界面
  static/style.css
  requirements.txt
  Dockerfile
docker-compose.yml
tests/
  test_logic.py        推演/判定单元测试
  test_app.py          端到端业务流程测试
  smoke.sh             网页自测脚本
```
