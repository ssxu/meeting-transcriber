"""图片验证码服务 — 生成验证码图片并管理一次性会话。

状态存内存（进程内 dict），服务重启即失效。当前 uvicorn 单进程部署，内存态足够；
若未来多副本部署，需把会话与失败计数移到 Redis。
"""
import base64
import secrets
import time

from captcha.image import ImageCaptcha

# 剔除易混字符（I/O/1/0 等）
CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 4
IMAGE_WIDTH = 160
IMAGE_HEIGHT = 60

# captcha_id -> {"answer": str, "expires_at": float}
_CAPTCHAS: dict[str, dict] = {}

_image_captcha = ImageCaptcha(width=IMAGE_WIDTH, height=IMAGE_HEIGHT)


def _cleanup_expired(ttl: int) -> None:
    """清理过期验证码，避免 dict 无限增长。"""
    now = time.time()
    for cid in [k for k, v in _CAPTCHAS.items() if v["expires_at"] < now]:
        del _CAPTCHAS[cid]


def generate_captcha(ttl: int) -> tuple[str, str]:
    """生成一个验证码，返回 (captcha_id, data URI 图片)。"""
    _cleanup_expired(ttl)
    code = "".join(secrets.choice(CHARS) for _ in range(CODE_LENGTH))
    captcha_id = secrets.token_urlsafe(16)
    _CAPTCHAS[captcha_id] = {"answer": code, "expires_at": time.time() + ttl}
    png = _image_captcha.generate(code).getvalue()
    return captcha_id, "data:image/png;base64," + base64.b64encode(png).decode()


def verify_captcha(captcha_id: str | None, code: str | None, ttl: int) -> bool:
    """校验验证码。无论成败该验证码即作废（一次性）。"""
    _cleanup_expired(ttl)
    if not captcha_id or not code:
        return False
    entry = _CAPTCHAS.pop(captcha_id, None)
    if entry is None:
        return False
    return entry["answer"].upper() == code.strip().upper()
