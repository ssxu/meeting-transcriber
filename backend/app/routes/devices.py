"""设备接入管理路由 - 设备密钥（API Key）与设备状态管理，供 Web 端设置页使用。"""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.device_auth import generate_api_key, hash_api_key, key_prefix
from app.models import Device, DeviceApiKey, DeviceFile, DeviceUpload, Recording
from app.routes.device_api import device_status, list_device_recordings
from app.schemas import (
    DeviceApiKeyCreate,
    DeviceApiKeyCreated,
    DeviceApiKeyOut,
    DeviceApiKeyUpdate,
    DeviceFileDeleteRequest,
    DeviceFileOut,
    DeviceOut,
    DeviceRecordingOut,
    DeviceUpdate,
)

logger = logging.getLogger("meeting-transcriber.devices")

keys_router = APIRouter(prefix="/api/device-keys", tags=["device-keys"])
devices_router = APIRouter(prefix="/api/devices", tags=["devices"])


# ===== 设备密钥管理 =====

@keys_router.get("", response_model=list[DeviceApiKeyOut])
async def list_keys(db: AsyncSession = Depends(get_db)):
    """获取所有设备密钥（不含明文）。"""
    result = await db.execute(select(DeviceApiKey).order_by(DeviceApiKey.created_at.desc()))
    return [DeviceApiKeyOut.model_validate(k) for k in result.scalars().all()]


@keys_router.post("", response_model=DeviceApiKeyCreated)
async def create_key(req: DeviceApiKeyCreate, db: AsyncSession = Depends(get_db)):
    """创建设备密钥，明文仅此一次返回。"""
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入密钥名称")
    raw = generate_api_key()
    key = DeviceApiKey(
        name=req.name.strip(),
        description=req.description,
        key_prefix=key_prefix(raw),
        key_hash=hash_api_key(raw),
    )
    db.add(key)
    await db.commit()
    await db.refresh(key)
    logger.info(f"设备密钥已创建: id={key.id}, name={key.name}, prefix={key.key_prefix}")
    return DeviceApiKeyCreated(**DeviceApiKeyOut.model_validate(key).model_dump(), key=raw)


@keys_router.patch("/{key_id}", response_model=DeviceApiKeyOut)
async def update_key(key_id: int, req: DeviceApiKeyUpdate, db: AsyncSession = Depends(get_db)):
    """更新密钥名称、描述或启用状态。"""
    key = await db.get(DeviceApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="密钥不存在")
    if req.name is not None:
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="请输入密钥名称")
        key.name = req.name.strip()
    if req.description is not None:
        key.description = req.description
    if req.is_enabled is not None:
        key.is_enabled = req.is_enabled
    await db.commit()
    await db.refresh(key)
    logger.info(f"设备密钥已更新: id={key.id}, enabled={key.is_enabled}")
    return DeviceApiKeyOut.model_validate(key)


@keys_router.post("/{key_id}/regenerate", response_model=DeviceApiKeyCreated)
async def regenerate_key(key_id: int, db: AsyncSession = Depends(get_db)):
    """重置密钥明文（旧明文立即失效），新明文仅此一次返回。"""
    key = await db.get(DeviceApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="密钥不存在")
    raw = generate_api_key()
    key.key_prefix = key_prefix(raw)
    key.key_hash = hash_api_key(raw)
    await db.commit()
    await db.refresh(key)
    logger.info(f"设备密钥已重置: id={key.id}, prefix={key.key_prefix}")
    return DeviceApiKeyCreated(**DeviceApiKeyOut.model_validate(key).model_dump(), key=raw)


@keys_router.delete("/{key_id}")
async def delete_key(key_id: int, db: AsyncSession = Depends(get_db)):
    """删除密钥，使用该密钥的设备将无法再接入。"""
    key = await db.get(DeviceApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="密钥不存在")
    await db.delete(key)
    await db.commit()
    logger.info(f"设备密钥已删除: id={key_id}")
    return {"detail": "已删除"}


# ===== 设备管理 =====

def _is_online(last_seen_at: datetime | None) -> bool:
    """超过两个心跳周期未上报视为离线。"""
    if not last_seen_at:
        return False
    deadline = datetime.now(timezone.utc) - timedelta(seconds=settings.device_heartbeat_sec * 2 + 30)
    return last_seen_at >= deadline


@devices_router.get("", response_model=list[DeviceOut])
async def list_devices(db: AsyncSession = Depends(get_db)):
    """获取所有上报过心跳的设备。"""
    result = await db.execute(select(Device).order_by(Device.last_seen_at.desc()))
    devices = []
    for d in result.scalars().all():
        out = DeviceOut.model_validate(d)
        out.online = _is_online(d.last_seen_at)
        devices.append(out)
    return devices


@devices_router.patch("/{sn}", response_model=DeviceOut)
async def update_device(sn: str, req: DeviceUpdate, db: AsyncSession = Depends(get_db)):
    """修改设备备注名称。"""
    result = await db.execute(select(Device).where(Device.sn == sn))
    device = result.scalars().first()
    if not device:
        raise HTTPException(status_code=404, detail="设备不存在")
    if req.name is not None:
        device.name = req.name.strip()
    await db.commit()
    await db.refresh(device)
    out = DeviceOut.model_validate(device)
    out.online = _is_online(device.last_seen_at)
    return out


@devices_router.delete("/{sn}")
async def delete_device(sn: str, db: AsyncSession = Depends(get_db)):
    """删除设备记录（不影响已上传的录音）。"""
    result = await db.execute(select(Device).where(Device.sn == sn))
    device = result.scalars().first()
    if not device:
        raise HTTPException(status_code=404, detail="设备不存在")
    await db.delete(device)
    await db.commit()
    logger.info(f"设备记录已删除: sn={sn}")
    return {"detail": "已删除"}


@devices_router.get("/{sn}/recordings", response_model=list[DeviceRecordingOut])
async def device_recordings(sn: str, limit: int = 100, db: AsyncSession = Depends(get_db)):
    """查看某台设备上传的录音及其处理状态。"""
    return await list_device_recordings(db, sn, limit=limit)


# 上传会话的优先级：同一文件可能存在多个会话，取最"靠前"的那个
_UPLOAD_RANK = {"completed": 3, "uploading": 2, "aborted": 1}


@devices_router.get("/{sn}/files", response_model=list[DeviceFileOut])
async def device_files(
    sn: str,
    include_missing: bool = False,
    db: AsyncSession = Depends(get_db),
):
    """查看设备本地文件清单、哪些已完整上传到系统，以及删除指令的执行情况。"""
    query = select(DeviceFile).where(DeviceFile.device_sn == sn).order_by(DeviceFile.created.desc())
    if not include_missing:
        query = query.where(DeviceFile.present.is_(True))
    files = (await db.execute(query)).scalars().all()

    uploads = (
        await db.execute(
            select(DeviceUpload)
            .where(DeviceUpload.device_sn == sn)
            .order_by(DeviceUpload.created_at.desc())
        )
    ).scalars().all()
    by_key: dict[str, DeviceUpload] = {}
    for upload in uploads:
        current = by_key.get(upload.client_key)
        if current is None or _UPLOAD_RANK.get(upload.status, 0) > _UPLOAD_RANK.get(current.status, 0):
            by_key[upload.client_key] = upload

    rec_ids = [u.recording_id for u in by_key.values() if u.recording_id]
    recordings: dict[int, Recording] = {}
    if rec_ids:
        rows = (await db.execute(select(Recording).where(Recording.id.in_(rec_ids)))).scalars().all()
        recordings = {r.id: r for r in rows}

    out = []
    for f in files:
        upload = by_key.get(f.client_key)
        rec = recordings.get(upload.recording_id) if upload and upload.recording_id else None
        out.append(
            DeviceFileOut(
                client_key=f.client_key,
                filename=f.filename,
                title=f.title,
                type=f.type,
                size=f.size,
                duration_sec=f.duration_sec,
                created=f.created,
                present=f.present,
                device_uploaded=f.device_uploaded,
                upload_status=upload.status if upload else "none",
                uploaded_bytes=upload.received_bytes if upload else 0,
                recording_id=rec.id if rec else None,
                recording_title=rec.title if rec else None,
                recording_status=device_status(rec.status) if rec else None,
                delete_requested_at=f.delete_requested_at,
                deleted_at=f.deleted_at,
                delete_error=f.delete_error,
                last_reported_at=f.last_reported_at,
            )
        )
    return out


@devices_router.post("/{sn}/files/delete")
async def request_file_delete(sn: str, req: DeviceFileDeleteRequest, db: AsyncSession = Depends(get_db)):
    """请求设备删除本地文件以释放空间。

    只有已完整上传到系统的文件才能删除；指令在设备下次心跳时下发。
    """
    keys = list(dict.fromkeys(req.client_keys))
    if not keys:
        raise HTTPException(status_code=400, detail="请选择要删除的文件")

    files = (
        await db.execute(select(DeviceFile).where(DeviceFile.device_sn == sn, DeviceFile.client_key.in_(keys)))
    ).scalars().all()
    by_key = {f.client_key: f for f in files}
    uploads = (
        await db.execute(
            select(DeviceUpload).where(
                DeviceUpload.device_sn == sn,
                DeviceUpload.client_key.in_(keys),
                DeviceUpload.status == "completed",
            )
        )
    ).scalars().all()
    rec_ids = {u.recording_id for u in uploads if u.recording_id}
    kept = (
        set((await db.execute(select(Recording.id).where(Recording.id.in_(rec_ids)))).scalars().all())
        if rec_ids
        else set()
    )
    # 系统里的录音已被删除的文件不算"已上传到系统"，不能让设备删掉原件
    completed = {u.client_key for u in uploads if u.recording_id in kept}

    now = datetime.now(timezone.utc)
    requested: list[str] = []
    skipped: dict[str, str] = {}
    for key in keys:
        f = by_key.get(key)
        if f is None or not f.present or f.deleted_at:
            skipped[key] = "文件已不在设备上"
        elif key not in completed:
            skipped[key] = "该文件尚未完整上传到系统，不能删除"
        elif f.delete_requested_at:
            skipped[key] = "删除指令已下发，等待设备执行"
        else:
            f.delete_requested_at = now
            f.delete_error = None
            requested.append(key)

    await db.commit()
    logger.info(f"设备文件删除请求: sn={sn}, requested={len(requested)}, skipped={len(skipped)}")
    return {"requested": requested, "skipped": skipped}
