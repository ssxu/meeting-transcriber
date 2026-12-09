# Roadmap — 会议转录平台

本文件汇总项目进度与开发指南。功能说明、接口清单、快速开始见 [README.md](README.md)。

## 当前阶段

认证安全加固：登录失败次数限制 + 图片验证码。

## 已完成

### 登录失败次数限制与图片验证码（2026-12-07）

- 连续输错密码达到 `AUTH_MAX_FAILURES`（默认 3）次后，后续登录必须附带后端下发的图片验证码；登录成功后计数归零。
- 失败计数为**全局**维度而非按 IP：服务部署在 nginx 反代之后，`X-Forwarded-For` 可被客户端伪造，按 IP 计数形同虚设。按 IP 的计数仅记入日志供排查。
- 验证码由 `captcha` 库渲染为 PNG（字符做扭曲 + 噪点 + 干扰弧线），后端以 base64 data URI 内联返回。选 PNG 而非 SVG 是因为 SVG 里的字符是明文 markup，base64 解码即可读出答案。
- 验证码一次性（校验后立即作废），有效期 `AUTH_CAPTCHA_TTL`（默认 120 秒）。
- 失败计数与验证码会话均存于进程内存，服务重启即清零。当前 uvicorn 单进程部署，内存态足够。

改动文件：`backend/app/services/captcha.py`（新增）、`backend/app/auth.py`、`backend/app/config.py`、`backend/requirements.txt`、`backend/.env.example`、`docker-compose.yml`、`frontend/src/api/index.js`、`frontend/src/views/Login.vue`、`README.md`。

## 进行中

无。

## 待办

- **失败计数迁 Redis**：当前为进程内状态，多 worker 或多副本部署时各自独立计数。若横向扩展需把计数与验证码会话移到 Redis。
- **验证码强度**：当前为「拖慢撞库」级别的图片验证码，不对抗真人打码。如需更强可换 TOTP / 短信，但项目当前无对应基础设施。

## 阻塞

无。

## 最近验证

- `backend/scripts/verify_captcha_flow.py` — 覆盖验证码获取、正常登录、连错 3 次触发验证码、错误验证码被拒、正确验证码登录成功、验证码一次性、计数归零、验证码过期、`/api/auth/check` 仍需认证。
- `frontend` — `npm run build` 通过。

---

# 开发指南

## 数据库迁移（Alembic）

本项目使用 [Alembic](https://alembic.sqlalchemy.org/) 管理数据库 schema 迁移。

### 目录结构

```
backend/
├── alembic.ini          # Alembic 配置
├── alembic/
│   ├── env.py           # 迁移环境配置（从 app.models 导入 Base.metadata）
│   ├── script.py.mako   # 迁移脚本模板
│   └── versions/        # 迁移版本文件（自动生成，必须提交到 Git）
```

当前迁移链：`565d72bc9b59`（initial_schema）→ `a8f3c2e1b4d6` → `c2a1f3e8b7d9` → `e7f8a9b1c2d3` → `d4b7e2f9a1c3` → `f1a2b3c4d5e6`（head）。

### 常用命令

> 以下命令在 `backend/` 目录下执行。

```bash
export DATABASE_URL="sqlite+aiosqlite:///./data/meeting.db"

# 生成新迁移（修改 app/models.py 后）
python -m alembic revision --autogenerate -m "描述本次变更"

# 迁移到最新版本
python -m alembic upgrade head

# 回滚一个版本
python -m alembic downgrade -1

# 查看当前版本 / 迁移历史
python -m alembic current
python -m alembic history --verbose
```

### 迁移不会自动执行

`app/db.py` 的 `init_db()` 中调用 `alembic upgrade head` 的代码**已被注释**（Windows 下 `run_in_executor` + SQLite 会卡住），因此：

- **应用启动不会自动迁移**，部署新版本后必须手动执行 `python -m alembic upgrade head`，否则新表/新列缺失。
- `backend/Dockerfile` 中已打包 `alembic/` 与 `alembic.ini`，容器内可直接执行该命令。

### 已有数据库升级

若数据库在引入 Alembic 之前已存在（schema 与当前模型一致），需标记当前数据库为最新版本，**不实际执行迁移**：

```bash
python -m alembic stamp head
```

这会在 `alembic_version` 表中记录当前版本号，后续 `alembic upgrade head` 不会重复执行已应用的迁移。

### 注意事项

1. **SQLite 限制**：SQLite 不支持部分 ALTER TABLE 操作。`alembic/env.py` 已启用 `render_as_batch=True`，会自动使用 "copy-table" 策略处理。
2. **异步 driver 转换**：Alembic 在线模式使用同步 SQLAlchemy 引擎，`env.py` 的 `_get_sync_url()` 会自动将 `sqlite+aiosqlite://` 转为 `sqlite://`、`postgresql+asyncpg://` 转为 `postgresql://`。
3. **迁移文件提交到 Git**：`alembic/versions/` 下的迁移文件必须提交到版本控制。
4. **不要手动修改迁移文件**：已生成的迁移文件不应修改，如需调整请创建新迁移。
5. **生成前检查**：`alembic revision --autogenerate` 后请检查生成的文件，确保检测到的变更正确。
