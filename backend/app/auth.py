"""认证模块 - JWT 令牌签发与校验。"""
import jwt
import logging
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from app.config import settings
from app.services.captcha import generate_captcha, verify_captcha

logger = logging.getLogger("meeting-transcriber.auth")

security = HTTPBearer(auto_error=False)

# 不需要认证的路径前缀
PUBLIC_PATHS = (
    "/api/health",
    "/api/share/",  # 分享链接公开访问
    "/mcp",  # MCP 端点使用独立 token 认证
    "/api/device/",  # 设备接入端点使用独立的设备密钥认证
)

# 不需要认证的路径精确匹配
PUBLIC_PATHS_EXACT = (
    "/api/auth/login",
    "/api/auth/captcha",
)

# 不需要认证的路径精确匹配（带 query 参数判断）
PUBLIC_PATHS_WITH_TOKEN = (
    "/api/recordings/audio-share",  # 分享页音频访问
)

# 分享页面不需要认证（前端路由）
PUBLIC_FRONTEND_PATHS = (
    "/share/",
)


def create_token() -> str:
    """签发 JWT 令牌。"""
    expire = datetime.now(timezone.utc) + timedelta(hours=settings.jwt_expire_hours)
    payload = {
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "sub": "meeting-transcriber",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def verify_token(token: str) -> bool:
    """校验 JWT 令牌。"""
    try:
        jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return True
    except jwt.ExpiredSignatureError:
        return False
    except jwt.InvalidTokenError:
        return False


async def auth_middleware(request: Request, call_next):
    """认证中间件 - 拦截需要认证的请求。"""
    # CORS 预检请求直接放行，避免阻断跨域
    if request.method == "OPTIONS":
        return await call_next(request)
    path = request.url.path

    # 公开路径直接放行
    for pub in PUBLIC_PATHS:
        if path.startswith(pub):
            return await call_next(request)

    # 精确匹配的公开路径（登录、验证码）
    if path in PUBLIC_PATHS_EXACT:
        return await call_next(request)

    # 带 share_token 的音频访问放行（路径前缀匹配）
    for pub_wt in PUBLIC_PATHS_WITH_TOKEN:
        if path.startswith(pub_wt):
            return await call_next(request)

    # 非 /api 路径放行（前端静态资源由 nginx 处理）
    if not path.startswith("/api/"):
        return await call_next(request)

    # 从 Authorization header 提取 token
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:]
    else:
        # 也支持 query parameter（用于 audio/video 等直接嵌入的 URL）
        token = request.query_params.get("token")

    if not token:
        return _unauthorized_response("未提供认证令牌")

    if not verify_token(token):
        return _unauthorized_response("认证令牌无效或已过期")

    return await call_next(request)


def _unauthorized_response(detail: str, captcha_required: bool = False):
    """返回 401 响应。"""
    from fastapi.responses import JSONResponse
    content = {"detail": detail}
    if captcha_required:
        content["captcha_required"] = True
    return JSONResponse(
        status_code=401,
        content=content,
    )


# ===== 登录路由 =====
router = APIRouter(prefix="/api/auth", tags=["auth"])

# 全局连续登录失败次数（成功登录归零）
# 不按 IP 计数：服务部署在 nginx 反代之后，X-Forwarded-For 可被客户端伪造
_failed_global = 0
# 按 IP 的失败次数，仅用于日志排查，不参与判定
_failed_by_ip: dict[str, int] = {}


class LoginRequest(BaseModel):
    password: str
    captcha_id: str | None = None
    captcha_code: str | None = None


class LoginResponse(BaseModel):
    token: str
    expires_in: int


class CaptchaResponse(BaseModel):
    captcha_id: str
    image: str


@router.get("/captcha", response_model=CaptchaResponse)
async def get_captcha():
    """获取图片验证码（无需认证）。"""
    captcha_id, image = generate_captcha(settings.auth_captcha_ttl)
    return CaptchaResponse(captcha_id=captcha_id, image=image)


@router.post("/login", response_model=LoginResponse)
async def login(req: LoginRequest, request: Request):
    """密码登录，返回 JWT 令牌。连续输错达阈值后需附带图片验证码。"""
    global _failed_global

    client_ip = request.client.host if request.client else "unknown"
    captcha_required = _failed_global >= settings.auth_max_failures

    # 已达阈值：必须先通过验证码
    if captcha_required:
        if not verify_captcha(req.captcha_id, req.captcha_code, settings.auth_captcha_ttl):
            _failed_global += 1
            _failed_by_ip[client_ip] = _failed_by_ip.get(client_ip, 0) + 1
            logger.warning(
                f"登录失败: 验证码错误或缺失, ip={client_ip}, 累计失败={_failed_global}"
            )
            return _unauthorized_response("验证码错误或已过期", captcha_required=True)

    if req.password != settings.auth_password:
        _failed_global += 1
        _failed_by_ip[client_ip] = _failed_by_ip.get(client_ip, 0) + 1
        captcha_required = _failed_global >= settings.auth_max_failures
        logger.warning(
            f"登录失败: 密码错误, ip={client_ip}, 累计失败={_failed_global}, 需要验证码={captcha_required}"
        )
        return _unauthorized_response("密码错误", captcha_required=captcha_required)

    _failed_global = 0
    _failed_by_ip.clear()
    token = create_token()
    logger.info("用户登录成功")
    return LoginResponse(token=token, expires_in=settings.jwt_expire_hours * 3600)


@router.get("/check")
async def check_auth():
    """检查认证状态（需要携带有效 token 才能访问）。"""
    return {"authenticated": True}
