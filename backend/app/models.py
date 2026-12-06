"""数据模型定义模块。"""
from datetime import datetime
from sqlalchemy import String, Integer, Float, Text, JSON, func, Boolean, ForeignKey, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from app.db import UTCDateTime


class Base(DeclarativeBase):
    pass


class Recording(Base):
    """录音记录模型。"""
    __tablename__ = "recordings"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 录音标题（可编辑，默认为文件名）
    title: Mapped[str] = mapped_column(String(500), default="")
    original_filename: Mapped[str] = mapped_column(String(500))
    stored_filename: Mapped[str] = mapped_column(String(200))
    audio_path: Mapped[str] = mapped_column(String(500))
    # 转录文本文件路径
    transcript_path: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    # 摘要文本文件路径
    summary_path: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    content_type: Mapped[str] = mapped_column(String(100), default="audio/mpeg")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    language: Mapped[str | None] = mapped_column(String(20), nullable=True, default=None)
    # pending -> transcribing -> transcribed -> summarizing -> done / error
    status: Mapped[str] = mapped_column(String(30), default="pending")
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    transcript_segments: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    summary_text: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # 思维导图 Markdown 文本
    mindmap_text: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # 从 LLM 提取的关键词（JSON 数组）
    keywords: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    # 从 LLM 提取的标签（JSON 数组，转录完成后自动生成）
    tags: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    # 从 LLM 提取的待办事项（JSON 数组）
    action_items: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # 是否已分享（只读访问）
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    # 分享 token
    share_token: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # 关联的热词库 ID（可选，上传时选择）
    hotword_library_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("hotword_libraries.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # 关联的会议类型 ID（可选，上传时选择）
    meeting_type_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("meeting_types.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # 内容场景大类: meeting(会议沟通类) / learning(学习知识类)
    content_category: Mapped[str | None] = mapped_column(String(50), nullable=True, default=None)
    # 内容场景细分类型: regular/tech_review/.../course/podcast/academic
    content_sub_type: Mapped[str | None] = mapped_column(String(50), nullable=True, default=None)
    # 转录引擎: qwen_asr
    engine: Mapped[str] = mapped_column(String(30), default="qwen_asr")
    # 关联的 ASR 提供商 ID
    asr_provider_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("asr_providers.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # 用户备注（Markdown 格式）
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # 来源: web(网页上传) / device(外部设备 API 上传) / watch(目录监听)
    source: Mapped[str] = mapped_column(String(20), default="web")
    # 上传设备序列号（source=device 时有值）
    device_sn: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    # 标题是否已由模型重新生成
    title_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    # 时间戳
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class HotwordLibrary(Base):
    """热词库模型。"""
    __tablename__ = "hotword_libraries"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class Hotword(Base):
    """热词条目模型。"""
    __tablename__ = "hotwords"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(Integer, ForeignKey("hotword_libraries.id", ondelete="CASCADE"))
    word: Mapped[str] = mapped_column(String(100))
    weight: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())


class MeetingType(Base):
    """会议类型模型 - 管理录音类型及对应的 LLM 提示词模板（Map/Reduce/Single-Extract）。
    
    category: 大类 (meeting=会议沟通类 / learning=学习知识类)
    sub_type: 细分类型 (regular/tech_review/.../course/podcast/academic)
    map_prompt: Map 阶段提示词（逐块提取）
    reduce_prompt: Reduce 阶段提示词（全局汇总）
    single_extract_prompt: 单次提取提示词（短文本直接提取）
    """
    __tablename__ = "meeting_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    # 大类: meeting(会议沟通类) / learning(学习知识类)
    category: Mapped[str] = mapped_column(String(50), default="meeting")
    # 细分类型: regular/tech_review/product_req/executive/product_intro/tech_exchange/research/course/podcast/academic
    sub_type: Mapped[str] = mapped_column(String(50), default="regular")
    # Map 阶段提示词（逐块提取结构化信息）
    map_prompt: Mapped[str] = mapped_column(Text, default="")
    # Reduce 阶段提示词（全局汇总为完整纪要）
    reduce_prompt: Mapped[str] = mapped_column(Text, default="")
    # 单次提取提示词（短文本不分片时直接提取）
    single_extract_prompt: Mapped[str] = mapped_column(Text, default="")
    # 兼容旧字段（保留但不再使用）
    summary_prompt: Mapped[str] = mapped_column(Text, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    # 是否为系统内置类型（初始化时创建，不可删除）
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class VoiceprintSpeaker(Base):
    """声纹说话人模型 - 本地管理说话人信息，与ASR后端声纹系统同步。"""
    __tablename__ = "voiceprint_speakers"

    id: Mapped[int] = mapped_column(primary_key=True)
    # ASR 后端返回的持久化 speaker_id
    speaker_id: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    voiceprint_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class LLMModel(Base):
    """LLM 模型管理 - 管理可调用的大语言模型配置。
    model_type 区分: chat(对话) / embedding(向量) / rerank(重排序)
    """
    __tablename__ = "llm_models"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    # 模型标识（发送给 API 的 model 字段）
    model_id: Mapped[str] = mapped_column(String(200))
    # API Base URL
    base_url: Mapped[str] = mapped_column(String(500))
    # API Key
    api_key: Mapped[str] = mapped_column(String(500), default="")
    # 模型类型: chat / embedding / rerank
    model_type: Mapped[str] = mapped_column(String(30), default="chat")
    # 是否为默认模型（同类型内只能有一个默认）
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    # 是否启用
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # 排序权重
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # 最大上下文 token 数（用于分片调用）
    max_context_length: Mapped[int] = mapped_column(Integer, default=32000)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class TranscriptionQueue(Base):
    """转录队列模型 - 管理待转录任务。"""
    __tablename__ = "transcription_queue"

    id: Mapped[int] = mapped_column(primary_key=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(30), default="queued")  # queued / processing / done / cancelled
    # 转录引擎: qwen_asr (默认)
    engine: Mapped[str] = mapped_column(String(30), default="qwen_asr")
    queued_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)


class SystemSetting(Base):
    """系统设置模型 - 存储键值对配置。"""
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class PromptConfig(Base):
    """会议纪要提示词配置 - 管理 Map/Reduce 等提示词模板。

    prompt_type 区分: map / reduce / single_extract
    用户可在前端修改这些提示词，未配置时使用 config.py 中的默认值。
    """
    __tablename__ = "prompt_configs"

    id: Mapped[int] = mapped_column(primary_key=True)
    prompt_type: Mapped[str] = mapped_column(String(50), unique=True, index=True)  # map / reduce / single_extract
    content: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class AsrProvider(Base):
    """ASR 提供商配置 - 管理 OpenAI 兼容的语音识别服务。"""
    __tablename__ = "asr_providers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    base_url: Mapped[str] = mapped_column(String(500))
    auth_header: Mapped[str] = mapped_column(String(100), default="")
    auth_value: Mapped[str] = mapped_column(String(500), default="")
    timeout: Mapped[int] = mapped_column(Integer, default=600)
    supports_speaker: Mapped[bool] = mapped_column(Boolean, default=True)
    supports_hotwords: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class DeviceApiKey(Base):
    """设备接入密钥 - 外部设备通过 X-API-Key 调用本系统，数据库只保存哈希。"""
    __tablename__ = "device_api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    # 明文前缀，仅用于列表展示（如 mtk_3f9a1b2c）
    key_prefix: Mapped[str] = mapped_column(String(50))
    # sha256(明文)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class Device(Base):
    """外部设备状态 - 由设备心跳上报（电量、充电、存储、网络、时钟）。"""
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 设备序列号，设备侧唯一标识
    sn: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    api_key_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("device_api_keys.id", ondelete="SET NULL"), nullable=True, default=None
    )
    battery: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    charging: Mapped[bool] = mapped_column(Boolean, default=False)
    free_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    ssid: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None)
    bssid: Mapped[str | None] = mapped_column(String(50), nullable=True, default=None)
    firmware: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    client_version: Mapped[str | None] = mapped_column(String(50), nullable=True, default=None)
    # 设备自报的时钟状态: rtc_ok / synced / estimated / unknown
    clock_status: Mapped[str | None] = mapped_column(String(30), nullable=True, default=None)
    # 服务器时间 - 设备时间（毫秒），正值表示设备时钟偏慢
    clock_skew_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    ip_address: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class DeviceFile(Base):
    """设备本地录音文件清单 - 设备上报的本地文件、其在系统内的上传状态与删除指令状态。"""
    __tablename__ = "device_files"
    __table_args__ = (
        UniqueConstraint("device_sn", "client_key", name="uq_device_files_sn_client_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_sn: Mapped[str] = mapped_column(String(100), index=True)
    # 设备侧唯一标识（录音笔上的 wav 路径），与 DeviceUpload.client_key 对应
    client_key: Mapped[str] = mapped_column(String(500))
    filename: Mapped[str] = mapped_column(String(500))
    title: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    type: Mapped[str | None] = mapped_column(String(100), nullable=True, default=None)
    size: Mapped[int] = mapped_column(Integer, default=0)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # 设备上的录音时间（UTC）
    created: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    # 设备自报是否已上传（设备本地记录）
    device_uploaded: Mapped[bool] = mapped_column(Boolean, default=False)
    # 文件是否仍在设备上（清单里不再出现即视为不在）
    present: Mapped[bool] = mapped_column(Boolean, default=True)
    delete_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    delete_error: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    last_reported_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )


class DeviceUpload(Base):
    """设备分片上传会话 - 记录已接收偏移量以支持断点续传。"""
    __tablename__ = "device_uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    device_sn: Mapped[str] = mapped_column(String(100), index=True)
    # 设备侧唯一标识（如录音笔上的 wav 路径），同一文件续传时据此找回会话
    client_key: Mapped[str] = mapped_column(String(500))
    filename: Mapped[str] = mapped_column(String(500))
    total_size: Mapped[int] = mapped_column(Integer, default=0)
    received_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # uploading / completed / aborted
    status: Mapped[str] = mapped_column(String(20), default="uploading")
    temp_path: Mapped[str] = mapped_column(String(500))
    recording_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("recordings.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # 设备上报的录音元信息（title / created / durationSec / marks / bssids / type）
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now()
    )

