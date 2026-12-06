"""设备接入认证模块 - 校验外部设备携带的 API Key。"""
import hashlib
import logging
import secrets
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models import DeviceApiKey

logger = logging.getLogger("meeting-transcriber.device-auth")

KEY_PREFIX = "mtk_"


def generate_api_key() -> str:
    """生成一个新的设备密钥明文。"""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(raw: str) -> str:
    """计算密钥明文的 sha256 摘要。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def key_prefix(raw: str) -> str:
    """取明文前 12 位用于列表展示。"""
    return raw[:12]


def _extract_key(request: Request) -> str:
    """从 X-API-Key 或 Authorization: Bearer 中提取密钥。"""
    key = request.headers.get("X-API-Key", "").strip()
    if key:
        return key
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


async def require_device_key(request: Request, db: AsyncSession = Depends(get_db)) -> DeviceApiKey:
    """FastAPI 依赖：校验设备密钥并记录最近使用时间。"""
    raw = _extract_key(request)
    if not raw:
        raise HTTPException(status_code=401, detail="缺少设备密钥，请在 X-API-Key 请求头中携带")

    result = await db.execute(
        select(DeviceApiKey).where(DeviceApiKey.key_hash == hash_api_key(raw))
    )
    key = result.scalars().first()
    if not key or not key.is_enabled:
        raise HTTPException(status_code=401, detail="设备密钥无效或已停用")

    key.last_used_at = datetime.now(timezone.utc)
    await db.commit()
    return key
