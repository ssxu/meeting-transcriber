"""登录验证码流程的后端接口验证脚本。

用法：backend/.venv_test/bin/python backend/scripts/verify_captcha_flow.py
"""
import base64
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("AUTH_PASSWORD", "correct-password")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:////tmp/mt_verify/test_verify.db")
os.environ.setdefault("STORAGE_PATH", "/tmp/mt_verify/storage")
os.environ.setdefault("ZVEC_DATA_PATH", "/tmp/mt_verify/zvec")
os.environ.setdefault("WATCH_ENABLED", "false")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services import captcha as captcha_service  # noqa: E402

PASSWORD = os.environ["AUTH_PASSWORD"]
failures = []


def check(label: str, cond: bool, extra: str = "") -> None:
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {label}" + (f"  {extra}" if extra else ""))
    if not cond:
        failures.append(label)


def read_answer(captcha_id: str) -> str:
    """从服务端内存里读出正确答案（模拟人眼识别）。"""
    return captcha_service._CAPTCHAS[captcha_id]["answer"]


with TestClient(app) as client:
    # ===== 1. 验证码接口 =====
    r = client.get("/api/auth/captcha")
    check("GET /api/auth/captcha 状态 200", r.status_code == 200, str(r.status_code))
    body = r.json()
    check("返回 captcha_id", bool(body.get("captcha_id")))
    img = body.get("image", "")
    check("图片是 png data URI", img.startswith("data:image/png;base64,"))
    png = base64.b64decode(img.split(",", 1)[1])
    check("解码后是合法 PNG", png[:4] == b"\x89PNG", repr(png[:4]))

    # ===== 2. 正常登录（回归） =====
    r = client.post("/api/auth/login", json={"password": PASSWORD})
    check("一次输对登录成功", r.status_code == 200, str(r.status_code))
    check("返回 token", bool(r.json().get("token")))

    # ===== 3. 连错 3 次 =====
    r1 = client.post("/api/auth/login", json={"password": "wrong"})
    check("第 1 次错: 401", r1.status_code == 401)
    check("第 1 次错: 无 captcha_required", "captcha_required" not in r1.json())

    r2 = client.post("/api/auth/login", json={"password": "wrong"})
    check("第 2 次错: 401", r2.status_code == 401)
    check("第 2 次错: 无 captcha_required", "captcha_required" not in r2.json())

    r3 = client.post("/api/auth/login", json={"password": "wrong"})
    check("第 3 次错: 401", r3.status_code == 401)
    check("第 3 次错: captcha_required=true", r3.json().get("captcha_required") is True)

    # ===== 4. 达阈值后无验证码直接提交 =====
    r4 = client.post("/api/auth/login", json={"password": PASSWORD})
    check("达阈值后不带验证码: 401", r4.status_code == 401)
    check("达阈值后不带验证码: captcha_required=true", r4.json().get("captcha_required") is True)

    # ===== 5. 错误验证码 =====
    cap = client.get("/api/auth/captcha").json()
    r5 = client.post("/api/auth/login", json={
        "password": PASSWORD, "captcha_id": cap["captcha_id"], "captcha_code": "ZZZZ"})
    check("错误验证码: 401", r5.status_code == 401)
    check("错误验证码: captcha_required=true", r5.json().get("captcha_required") is True)

    # ===== 7. 验证码一次性 =====
    # 用「验证码正确但密码错」保持计数仍在阈值之上，验证同一个 captcha_id 不能复用
    client.post("/api/auth/login", json={"password": "wrong"})
    client.post("/api/auth/login", json={"password": "wrong"})
    client.post("/api/auth/login", json={"password": "wrong"})
    cap = client.get("/api/auth/captcha").json()
    answer = read_answer(cap["captcha_id"])
    r7 = client.post("/api/auth/login", json={
        "password": "wrong", "captcha_id": cap["captcha_id"], "captcha_code": answer})
    check("验证码正确但密码错: 401", r7.status_code == 401, str(r7.status_code))
    r7b = client.post("/api/auth/login", json={
        "password": PASSWORD, "captcha_id": cap["captcha_id"], "captcha_code": answer})
    check("同一验证码重复使用被拒: 401", r7b.status_code == 401, str(r7b.status_code))
    check("重复使用: captcha_required=true", r7b.json().get("captcha_required") is True)

    # ===== 8. 成功后计数归零 =====
    cap = client.get("/api/auth/captcha").json()
    answer = read_answer(cap["captcha_id"])
    r8a = client.post("/api/auth/login", json={
        "password": PASSWORD, "captcha_id": cap["captcha_id"], "captcha_code": answer})
    check("正确验证码+正确密码: 200", r8a.status_code == 200, r8a.text[:120])
    check("返回 token", bool(r8a.json().get("token")))
    r8 = client.post("/api/auth/login", json={"password": "wrong"})
    check("成功后计数归零: 第 1 次错无 captcha_required", "captcha_required" not in r8.json())

    # ===== 9. 验证码过期 =====
    client.post("/api/auth/login", json={"password": "wrong"})
    client.post("/api/auth/login", json={"password": "wrong"})
    client.post("/api/auth/login", json={"password": "wrong"})
    cap = client.get("/api/auth/captcha").json()
    captcha_service._CAPTCHAS[cap["captcha_id"]]["expires_at"] = 0  # 强制过期
    r9 = client.post("/api/auth/login", json={
        "password": PASSWORD, "captcha_id": cap["captcha_id"], "captcha_code": "ABCD"})
    check("过期验证码被拒: 401", r9.status_code == 401, str(r9.status_code))
    check("过期验证码: captcha_required=true", r9.json().get("captcha_required") is True)

    # ===== 10. /api/auth/check 仍需认证 =====
    r10 = client.get("/api/auth/check")
    check("/api/auth/check 无 token: 401", r10.status_code == 401, str(r10.status_code))

print()
if failures:
    print(f"失败 {len(failures)} 项: {failures}")
    sys.exit(1)
print("全部通过")
