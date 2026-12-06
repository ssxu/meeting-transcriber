"""外部设备接入 API - 校时、心跳上报、分片断点续传、录音状态查询。

所有端点都需要在请求头携带设备密钥（X-API-Key），由 require_device_key 校验。
"""
import asyncio
import logging
import os
import shutil
import uuid
from datetime import datetime, timezone

import aiofiles
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.device_auth import require_device_key
from app.models import Device, DeviceApiKey, DeviceFile, DeviceUpload, Recording
from app.utils.storage import get_dated_subdir
from app.utils.timezone import get_app_tz

logger = logging.getLogger("meeting-transcriber.device-api")

router = APIRouter(
    prefix="/api/device",
    tags=["device-api"],
    dependencies=[Depends(require_device_key)],
)

CONTENT_TYPE_MAP = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".mov": "video/quicktime",
    ".wmv": "video/x-ms-wmv",
}

# Recording.status -> 设备侧状态
DEVICE_STATUS_MAP = {
    "pending": "uploaded",
    "transcribing": "transcribing",
    "transcribed": "transcribed",
    "summarizing": "summarizing",
    "done": "summarized",
    "error": "error",
}

# 同一 upload_id 的分片写入串行化，避免并发追加写乱文件
_upload_locks: dict[str, asyncio.Lock] = {}
_locks_guard = asyncio.Lock()


async def _lock_for(upload_id: str) -> asyncio.Lock:
    async with _locks_guard:
        lock = _upload_locks.get(upload_id)
        if lock is None:
            lock = asyncio.Lock()
            _upload_locks[upload_id] = lock
        return lock


def _uploads_dir() -> str:
    path = os.path.join(settings.storage_path, "uploads")
    os.makedirs(path, exist_ok=True)
    return path


def _now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _parse_created(value: str | None) -> datetime | None:
    """解析设备上报的录音时间（RFC3339 / ISO8601）。

    带时区偏移的按偏移算；不带时区的按应用配置的时区（TZ）算，不能当成 UTC，
    否则东八区设备上报的本地时间会早 8 小时。
    """
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        logger.warning(f"无法解析录音时间: {value}")
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_app_tz())
    return dt


def device_status(recording_status: str) -> str:
    """把录音的内部状态映射为设备侧状态。"""
    return DEVICE_STATUS_MAP.get(recording_status, recording_status)


async def list_device_recordings(
    db: AsyncSession,
    sn: str,
    client_key: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """查询某台设备已上传录音的处理状态。"""
    query = (
        select(DeviceUpload, Recording)
        .join(Recording, DeviceUpload.recording_id == Recording.id)
        .where(DeviceUpload.device_sn == sn, DeviceUpload.status == "completed")
        .order_by(DeviceUpload.created_at.desc())
        .limit(max(1, min(500, limit)))
    )
    if client_key:
        query = query.where(DeviceUpload.client_key == client_key)

    rows = (await db.execute(query)).all()
    return [
        {
            "client_key": upload.client_key,
            "filename": upload.filename,
            "recording_id": rec.id,
            "title": rec.title,
            "status": device_status(rec.status),
            "error_message": rec.error_message,
            "duration": rec.duration,
            "created_at": rec.created_at,
            "updated_at": rec.updated_at,
        }
        for upload, rec in rows
    ]


async def pending_deletes(db: AsyncSession, sn: str) -> list[str]:
    """待下发给设备的删除指令。

    只有系统已完整收到、且录音仍在系统里的文件才会下发，避免设备删掉系统里已经没有的录音。
    """
    result = await db.execute(
        select(DeviceFile.client_key)
        .join(
            DeviceUpload,
            and_(
                DeviceUpload.device_sn == DeviceFile.device_sn,
                DeviceUpload.client_key == DeviceFile.client_key,
            ),
        )
        .join(Recording, DeviceUpload.recording_id == Recording.id)
        .where(
            DeviceFile.device_sn == sn,
            DeviceFile.present.is_(True),
            DeviceFile.deleted_at.is_(None),
            DeviceFile.delete_requested_at.is_not(None),
            DeviceUpload.status == "completed",
        )
    )
    return list(dict.fromkeys(result.scalars().all()))


# ===== 请求模型 =====

class HeartbeatRequest(BaseModel):
    """设备心跳上报。"""
    sn: str
    version: str | None = None
    battery: int | None = None
    charging: bool = False
    free_bytes: int | None = None
    ssid: str | None = None
    bssid: str | None = None
    firmware: str | None = None
    clock_status: str | None = None
    # 设备当前时间（Unix 毫秒），用于计算时钟偏差
    device_time_ms: int | None = None


class UploadInitRequest(BaseModel):
    """分片上传初始化。"""
    sn: str
    # 设备侧唯一标识（如录音笔上的文件路径），续传时据此找回会话
    client_key: str
    filename: str
    size: int = Field(gt=0)
    title: str | None = None
    type: str | None = None
    created: str | None = None
    duration_sec: float | None = None
    marks: list[int] | None = None
    bssids: list[str] | None = None


class DeviceFileReport(BaseModel):
    """设备上报的单个本地录音文件。"""
    client_key: str
    filename: str
    title: str | None = None
    type: str | None = None
    size: int = 0
    duration_sec: float | None = None
    created: str | None = None
    # 设备本地是否已标记为上传过
    uploaded: bool = False


class DeviceFilesRequest(BaseModel):
    """设备上报本地全部录音文件清单。"""
    sn: str
    files: list[DeviceFileReport] = []


class DeviceFileDeleteFailure(BaseModel):
    """删除失败的文件及原因。"""
    client_key: str
    error: str


class DeviceFileDeleteAck(BaseModel):
    """设备回报删除指令的执行结果。"""
    sn: str
    deleted: list[str] = []
    failed: list[DeviceFileDeleteFailure] = []


# ===== 时间校准 =====

@router.get("/time")
async def get_server_time():
    """返回服务器当前时间，设备据此校准自身时钟。"""
    now = datetime.now(timezone.utc)
    return {
        "server_time": now.isoformat(),
        "server_time_ms": _now_ms(),
        "unix": int(now.timestamp()),
        "timezone": settings.timezone,
    }


# ===== 心跳上报 =====

@router.post("/heartbeat")
async def heartbeat(
    req: HeartbeatRequest,
    request: Request,
    key: DeviceApiKey = Depends(require_device_key),
    db: AsyncSession = Depends(get_db),
):
    """上报设备电量、充电状态、存储与网络信息，并取回服务器时间与录音状态。"""
    server_ms = _now_ms()
    result = await db.execute(select(Device).where(Device.sn == req.sn))
    device = result.scalars().first()
    if not device:
        device = Device(sn=req.sn)
        db.add(device)

    device.api_key_id = key.id
    device.battery = req.battery
    device.charging = req.charging
    device.free_bytes = req.free_bytes
    device.ssid = req.ssid
    device.bssid = req.bssid
    device.firmware = req.firmware
    device.client_version = req.version
    device.clock_status = req.clock_status
    device.clock_skew_ms = server_ms - req.device_time_ms if req.device_time_ms else None
    device.ip_address = request.client.host if request.client else None
    device.last_seen_at = datetime.now(timezone.utc)
    await db.commit()

    logger.info(
        f"设备心跳: sn={req.sn}, battery={req.battery}%, charging={req.charging}, "
        f"free={req.free_bytes}, skew={device.clock_skew_ms}ms"
    )
    return {
        "server_time": datetime.now(timezone.utc).isoformat(),
        "server_time_ms": server_ms,
        "timezone": settings.timezone,
        "config": {
            "intervalSec": settings.device_interval_sec,
            "heartbeatSec": settings.device_heartbeat_sec,
            "minDurationSec": settings.device_min_duration_sec,
            "chunkBytes": settings.device_chunk_bytes,
        },
        "recordings": await list_device_recordings(db, req.sn, limit=200),
        "deletes": await pending_deletes(db, req.sn),
    }


# ===== 本地文件清单与删除指令 =====

@router.post("/files")
async def report_files(req: DeviceFilesRequest, db: AsyncSession = Depends(get_db)):
    """上报设备本地全部录音文件及其上传状态。

    清单是全量的：本次没出现的文件视为已不在设备上。
    """
    existing = (await db.execute(select(DeviceFile).where(DeviceFile.device_sn == req.sn))).scalars().all()
    by_key = {f.client_key: f for f in existing}
    now = datetime.now(timezone.utc)

    seen = set()
    for item in req.files:
        seen.add(item.client_key)
        f = by_key.get(item.client_key)
        if f is None:
            f = DeviceFile(device_sn=req.sn, client_key=item.client_key)
            db.add(f)
        f.filename = item.filename
        f.title = item.title
        f.type = item.type
        f.size = item.size
        f.duration_sec = item.duration_sec
        created = _parse_created(item.created)
        if created:
            f.created = created.astimezone(timezone.utc)
        f.device_uploaded = item.uploaded
        f.present = True
        f.last_reported_at = now

    removed = 0
    for f in existing:
        if f.client_key not in seen and f.present:
            f.present = False
            removed += 1

    await db.commit()
    logger.info(f"设备文件清单: sn={req.sn}, files={len(req.files)}, removed={removed}")
    return {"synced": len(req.files), "removed": removed}


@router.post("/files/deleted")
async def ack_deleted(req: DeviceFileDeleteAck, db: AsyncSession = Depends(get_db)):
    """设备回报删除结果。

    失败的指令会被撤销并记录原因，避免设备反复重试；需要时由后台重新下发。
    """
    keys = set(req.deleted) | {f.client_key for f in req.failed}
    if not keys:
        return {"deleted": 0, "failed": 0}

    rows = (
        await db.execute(
            select(DeviceFile).where(DeviceFile.device_sn == req.sn, DeviceFile.client_key.in_(keys))
        )
    ).scalars().all()
    by_key = {f.client_key: f for f in rows}
    now = datetime.now(timezone.utc)

    for key in req.deleted:
        f = by_key.get(key)
        if f:
            f.deleted_at = now
            f.present = False
            f.delete_requested_at = None
            f.delete_error = None
    for item in req.failed:
        f = by_key.get(item.client_key)
        if f:
            f.delete_error = item.error
            f.delete_requested_at = None

    await db.commit()
    logger.info(f"设备删除回报: sn={req.sn}, deleted={len(req.deleted)}, failed={len(req.failed)}")
    return {"deleted": len(req.deleted), "failed": len(req.failed)}


# ===== 分片断点续传 =====

async def _get_upload(db: AsyncSession, upload_id: str) -> DeviceUpload:
    result = await db.execute(select(DeviceUpload).where(DeviceUpload.upload_id == upload_id))
    upload = result.scalars().first()
    if not upload:
        raise HTTPException(status_code=404, detail="上传会话不存在")
    return upload


def _upload_state(upload: DeviceUpload, rec: Recording | None = None) -> dict:
    state = {
        "upload_id": upload.upload_id,
        "status": upload.status,
        "offset": upload.received_bytes,
        "total_size": upload.total_size,
        "chunk_size": settings.device_chunk_bytes,
        "recording_id": upload.recording_id,
    }
    if rec is not None:
        state["recording_status"] = device_status(rec.status)
    return state


@router.post("/uploads/init")
async def init_upload(req: UploadInitRequest, db: AsyncSession = Depends(get_db)):
    """创建或找回上传会话。

    同一 (sn, client_key) 重复调用不会重复建会话：未完成则返回已接收偏移量供续传，
    已完成则直接返回录音 ID，设备无需再传。
    """
    result = await db.execute(
        select(DeviceUpload)
        .where(
            DeviceUpload.device_sn == req.sn,
            DeviceUpload.client_key == req.client_key,
            DeviceUpload.status.in_(["uploading", "completed"]),
        )
        .order_by(DeviceUpload.created_at.desc())
        .limit(1)
    )
    upload = result.scalars().first()

    if upload and upload.status == "completed":
        rec = await db.get(Recording, upload.recording_id) if upload.recording_id else None
        logger.info(f"上传会话已完成，直接返回: sn={req.sn}, key={req.client_key}, rec_id={upload.recording_id}")
        return _upload_state(upload, rec)

    if upload:
        # 续传：以磁盘上的实际长度为准确认偏移量（临时文件可能因异常缺失或被截断）
        actual = os.path.getsize(upload.temp_path) if os.path.exists(upload.temp_path) else 0
        if actual != upload.received_bytes:
            logger.warning(
                f"上传偏移与磁盘不一致，按磁盘修正: upload_id={upload.upload_id}, "
                f"db={upload.received_bytes}, disk={actual}"
            )
            upload.received_bytes = min(actual, upload.total_size)
            await db.commit()
        if upload.total_size != req.size:
            raise HTTPException(status_code=409, detail="同一文件的大小与已有上传会话不一致")
        logger.info(f"续传会话: upload_id={upload.upload_id}, offset={upload.received_bytes}")
        return _upload_state(upload)

    upload_id = uuid.uuid4().hex
    temp_path = os.path.join(_uploads_dir(), f"{upload_id}.part")
    async with aiofiles.open(temp_path, "wb"):
        pass

    upload = DeviceUpload(
        upload_id=upload_id,
        device_sn=req.sn,
        client_key=req.client_key,
        filename=req.filename,
        total_size=req.size,
        received_bytes=0,
        status="uploading",
        temp_path=temp_path,
        meta={
            "title": req.title,
            "type": req.type,
            "created": req.created,
            "duration_sec": req.duration_sec,
            "marks": req.marks or [],
            "bssids": req.bssids or [],
        },
    )
    db.add(upload)
    await db.commit()
    logger.info(f"新建上传会话: upload_id={upload_id}, sn={req.sn}, file={req.filename}, size={req.size}")
    return _upload_state(upload)


@router.get("/uploads/{upload_id}")
async def get_upload(upload_id: str, db: AsyncSession = Depends(get_db)):
    """查询上传进度（设备断线重连后据此决定从哪个偏移继续）。"""
    upload = await _get_upload(db, upload_id)
    rec = await db.get(Recording, upload.recording_id) if upload.recording_id else None
    return _upload_state(upload, rec)


@router.patch("/uploads/{upload_id}")
async def upload_chunk(
    upload_id: str,
    request: Request,
    x_offset: int | None = Header(default=None, alias="X-Offset"),
    db: AsyncSession = Depends(get_db),
):
    """追加一个分片。请求头 X-Offset 必须是该分片在文件中的起始偏移。

    偏移小于已接收长度时按偏移截断后重写（允许设备重发），大于则返回 409 并告知当前偏移。
    """
    if x_offset is None or x_offset < 0:
        raise HTTPException(status_code=400, detail="缺少 X-Offset 请求头")

    upload = await _get_upload(db, upload_id)
    if upload.status != "uploading":
        raise HTTPException(status_code=409, detail=f"上传会话已结束（{upload.status}）")

    content_length = request.headers.get("content-length")
    if content_length and x_offset + int(content_length) > upload.total_size:
        raise HTTPException(status_code=400, detail="分片超出文件总长度")

    lock = await _lock_for(upload_id)
    async with lock:
        if x_offset > upload.received_bytes:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "偏移超出已接收长度",
                    "offset": upload.received_bytes,
                },
            )

        written = 0
        async with aiofiles.open(upload.temp_path, "r+b") as f:
            await f.seek(x_offset)
            if x_offset < upload.received_bytes:
                await f.truncate(x_offset)
            async for chunk in request.stream():
                if not chunk:
                    continue
                await f.write(chunk)
                written += len(chunk)

        if x_offset + written > upload.total_size:
            # 分片超长：截回总长度，避免文件比声明的尺寸大
            async with aiofiles.open(upload.temp_path, "r+b") as f:
                await f.truncate(upload.total_size)
            written = upload.total_size - x_offset

        upload.received_bytes = x_offset + written
        await db.commit()

    return {
        "upload_id": upload.upload_id,
        "offset": upload.received_bytes,
        "total_size": upload.total_size,
        "remaining": upload.total_size - upload.received_bytes,
    }


@router.post("/uploads/{upload_id}/complete")
async def complete_upload(
    upload_id: str,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """完成上传：落盘到录音目录、创建录音记录并加入转录队列。重复调用是幂等的。"""
    upload = await _get_upload(db, upload_id)

    if upload.status == "completed":
        rec = await db.get(Recording, upload.recording_id) if upload.recording_id else None
        return _upload_state(upload, rec)
    if upload.status != "uploading":
        raise HTTPException(status_code=409, detail=f"上传会话已结束（{upload.status}）")

    async with await _lock_for(upload_id):
        if upload.received_bytes != upload.total_size:
            return JSONResponse(
                status_code=409,
                content={"detail": "文件尚未传完", "offset": upload.received_bytes},
            )
        actual = os.path.getsize(upload.temp_path) if os.path.exists(upload.temp_path) else 0
        if actual != upload.total_size:
            upload.received_bytes = min(actual, upload.total_size)
            await db.commit()
            return JSONResponse(
                status_code=409,
                content={"detail": "临时文件长度与声明不符", "offset": upload.received_bytes},
            )

        meta = upload.meta or {}
        created = _parse_created(meta.get("created"))
        ext = os.path.splitext(upload.filename)[1].lower() or ".wav"
        stored_name = f"{uuid.uuid4().hex}{ext}"
        dest = os.path.join(get_dated_subdir("recordings", created), stored_name)
        shutil.move(upload.temp_path, dest)

        # 标题先用原文件名：处理失败时列表里也能凭文件名认出是哪条录音，成功后由模型重写
        rec = Recording(
            title=upload.filename,
            original_filename=upload.filename,
            stored_filename=stored_name,
            audio_path=dest,
            content_type=CONTENT_TYPE_MAP.get(ext, "application/octet-stream"),
            file_size=upload.total_size,
            duration=meta.get("duration_sec"),
            status="pending",
            source="device",
            device_sn=upload.device_sn,
        )
        if created:
            rec.created_at = created.astimezone(timezone.utc)
        db.add(rec)
        try:
            await db.commit()
        except Exception:
            # 入库失败时把音频挪回临时文件，保留上传会话让设备续传，避免音频变成无主文件
            await db.rollback()
            try:
                shutil.move(dest, upload.temp_path)
            except OSError as move_err:
                logger.error(f"音频回滚失败: {dest} -> {upload.temp_path}, error={move_err}")
            raise
        await db.refresh(rec)

        upload.recording_id = rec.id
        upload.status = "completed"
        await db.commit()

    logger.info(f"设备上传完成: sn={upload.device_sn}, file={upload.filename}, rec_id={rec.id}")

    rec_id = rec.id
    try:
        from app.routes.transcription import add_recording_to_queue
        await add_recording_to_queue(rec_id, "qwen_asr", background_tasks, db)
    except Exception as e:
        # 入队失败不能丢录音：标记为失败留在列表里，设备无需重传
        logger.error(f"设备录音加入转录队列失败: rec_id={rec_id}, error={type(e).__name__}: {e}", exc_info=True)
        await db.rollback()
        rec = await db.get(Recording, rec_id)
        if rec:
            rec.status = "error"
            rec.error_message = f"加入转录队列失败: {type(e).__name__}: {e}"
            await db.commit()

    return _upload_state(upload, rec)


@router.delete("/uploads/{upload_id}")
async def abort_upload(upload_id: str, db: AsyncSession = Depends(get_db)):
    """放弃上传会话并清理临时文件。"""
    upload = await _get_upload(db, upload_id)
    if upload.status == "completed":
        raise HTTPException(status_code=409, detail="上传已完成，无法放弃")
    if os.path.exists(upload.temp_path):
        os.remove(upload.temp_path)
    upload.status = "aborted"
    await db.commit()
    logger.info(f"上传会话已放弃: upload_id={upload_id}")
    return {"upload_id": upload_id, "status": "aborted"}


# ===== 录音状态查询 =====

@router.get("/recordings")
async def get_recordings(
    sn: str,
    client_key: str | None = None,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
):
    """查询设备已上传录音的状态：uploaded / transcribing / transcribed / summarizing / summarized / error。"""
    return await list_device_recordings(db, sn, client_key, limit)
