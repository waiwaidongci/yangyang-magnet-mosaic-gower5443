# 拼装体验馆磁吸块拆展分篮

柳岸实物拼装馆五人拆展组，负责体验墙版样的拆件回收的纯后端工作流。下墙样片含磁接、材质、形状和厚度等混合记录。按图案名归篮会混入不同厚度的组件，过早分得太细又占走回收篮，特殊连接件要留人工核对。按可拆卸件的回收兼容画像发布分篮建议，用可用篮数覆盖主要类别，向复拣台交出未入篮部件。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18334/healthz
curl --fail http://127.0.0.1:18334/api/workflow
```

直接访问 API 使用端口 19334，通过网关使用 18334，PostgreSQL 映射至 17834。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `liuan-magnet-stripout-M17.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-magnet-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/interactive-magnet-recovery-pieces` 定位 `liuan-magnet-stripout-M17.csv`。自有批次通过 `POST /api/interactive-magnet-recovery-pieces` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 Gower 混合距离层次聚类 指标 `holdout_compatible_share`。门槛为 ≥ 0.72，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18334/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-magnet-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/magnet-sort-baskets?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

拆展组记录体验墙每个部件的尺寸、形状、材质、磁接形式和可拆卸标记。样本名 `liuan-magnet-stripout-M17.csv`，含六块墙板的 180 件合成部件。审批后，组长向拆卸班分配不同兼容类别的回收篮，与不能拆卸的原位件分开。

Gower 距离使用拟合集数值范围缩放两个尺寸差值，类别不同计 1，相同计 0，再取均值。对可拆卸拟合样本用平均链接构建层次树，按距离阈值截断；小于五件的簇交人工。留出部件到参考家族的距离为与组内拟合件的平均 Gower 距离，低于门槛视为兼容，覆盖比例用作发布质量指标。拟合观测不足、特征低变异或切分后主要家族不足两个均使作业失败。校验范围与留出固定按 ID 和随机种子，最多 360 件参与层次拟合。

`capacity` 计可用回收篮数，优先分给可收件较多的兼容家族。每篮附代表件与按墙板分布的可拆卸部件清单；尺寸和材质不够匹配的可拆件转手工复拣，不能拆的原位件仅计数。验收可比较容量 0、5，检查篮间部件不重复，标签保持原位的部件无论容量均不会占篮。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `wall_panel` | 类别字符串 |
| `coupling` | 类别字符串 |
| `material` | 类别字符串 |
| `shape_group` | 类别字符串 |
| `thickness_mm` | 1–45 |
| `width_mm` | 5–300 |
| `detachable` | 0–1 |

调优字段为 `cut_distance`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
