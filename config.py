import os
from zoneinfo import ZoneInfo

import dotenv

dotenv.load_dotenv()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if raw is None:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


class Settings:
    DEPLOYMENT_ROLE = "platform"
    # Compatibility with installations whose channel predates neutral protocol identifiers.
    H3_STORAGE_PROTOCOL = os.getenv("CAT_H3_STORAGE_PROTOCOL") or "h3_standard"
    # 数据库配置
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL", "sqlite://./data/cat-api.db"  # 默认使用 SQLite 数据库
    )


    # 应用配置
    DEBUG: bool = _env_bool("DEBUG", True)
    GENERATE_SCHEMAS: bool = _env_bool("GENERATE_SCHEMAS", True)
    STARTUP_MIGRATIONS_ENABLED: bool = _env_bool("STARTUP_MIGRATIONS_ENABLED", True)
    DEPLOYMENT_DRAIN_FILE: str = os.getenv("DEPLOYMENT_DRAIN_FILE", "data/deployment-draining")

    API_DOCUMENTATION_URL: str = os.getenv("API_DOCUMENTATION_URL", "")
    PUBLIC_API_BASE_URL: str = os.getenv("PUBLIC_API_BASE_URL", "")

    # HTTP 安全配置：开发态保持兼容，生产环境通过环境变量收紧。
    SECURITY_HEADERS_ENABLED: bool = _env_bool(
        "SECURITY_HEADERS_ENABLED", not DEBUG
    )
    EXPOSE_INTERNAL_ERRORS: bool = _env_bool("EXPOSE_INTERNAL_ERRORS", DEBUG)
    ALLOWED_ORIGINS: list[str] = _env_list(
        "ALLOWED_ORIGINS", ["*"] if DEBUG else []
    )
    CONTENT_SECURITY_POLICY: str = os.getenv(
        "CONTENT_SECURITY_POLICY",
        "default-src 'self'; base-uri 'self'; object-src 'none'; "
        "frame-ancestors 'none'; form-action 'self'; "
        "img-src 'self' data: blob: https:; media-src 'self' blob: https:; "
        "font-src 'self' data: https:; style-src 'self' 'unsafe-inline' https:; "
        "script-src 'self' https://challenges.cloudflare.com; "
        "frame-src https://challenges.cloudflare.com; "
        "connect-src 'self' https: wss:; worker-src 'self' blob:",
    )
    DOCS_CONTENT_SECURITY_POLICY: str = os.getenv(
        "DOCS_CONTENT_SECURITY_POLICY",
        "default-src 'self'; base-uri 'self'; object-src 'none'; "
        "frame-ancestors 'none'; img-src 'self' data: https:; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
    )

    # 仅信任由这些直连代理注入的客户端 IP 头，支持单 IP 或 CIDR。
    TRUSTED_PROXY_NETWORKS: list[str] = _env_list(
        "TRUSTED_PROXY_NETWORKS", ["127.0.0.1/32", "::1/128"]
    )

    # 登录限流：每 IP 的总尝试频率 + IP/用户名组合的失败窗口。
    LOGIN_RATE_LIMIT_ENABLED: bool = _env_bool("LOGIN_RATE_LIMIT_ENABLED", True)
    LOGIN_RATE_LIMIT_IP_ATTEMPTS: int = max(
        1, int(os.getenv("LOGIN_RATE_LIMIT_IP_ATTEMPTS", "30"))
    )
    LOGIN_RATE_LIMIT_IP_WINDOW_SECONDS: int = max(
        1, int(os.getenv("LOGIN_RATE_LIMIT_IP_WINDOW_SECONDS", "60"))
    )
    LOGIN_RATE_LIMIT_FAILURES: int = max(
        1, int(os.getenv("LOGIN_RATE_LIMIT_FAILURES", "5"))
    )
    LOGIN_RATE_LIMIT_FAILURE_WINDOW_SECONDS: int = max(
        1, int(os.getenv("LOGIN_RATE_LIMIT_FAILURE_WINDOW_SECONDS", "900"))
    )
    LOGIN_RATE_LIMIT_MAX_KEYS: int = max(
        100, int(os.getenv("LOGIN_RATE_LIMIT_MAX_KEYS", "10000"))
    )
    MEDIA_LIBRARY_SEED_ENABLED: bool = _env_bool(
        "MEDIA_LIBRARY_SEED_ENABLED", True
    )
    MODEL_CONFIG_SEED_ENABLED: bool = _env_bool(
        "MODEL_CONFIG_SEED_ENABLED", True
    )


    # 微信支付 v3（Native 扫码支付）
    WECHAT_PAY_APP_ID: str = os.getenv("WECHAT_PAY_APP_ID", "").strip()
    WECHAT_PAY_MCH_ID: str = os.getenv("WECHAT_PAY_MCH_ID", "").strip()
    WECHAT_PAY_API_V3_KEY: str = os.getenv("WECHAT_PAY_API_V3_KEY", "").strip()
    WECHAT_PAY_SERIAL_NO: str = os.getenv("WECHAT_PAY_SERIAL_NO", "").strip()
    WECHAT_PAY_PRIVATE_KEY: str = os.getenv("WECHAT_PAY_PRIVATE_KEY", "").strip()
    WECHAT_PAY_PRIVATE_KEY_PATH: str = os.getenv("WECHAT_PAY_PRIVATE_KEY_PATH", "").strip()
    WECHAT_PAY_PUBLIC_KEY: str = os.getenv("WECHAT_PAY_PUBLIC_KEY", "").strip()
    WECHAT_PAY_PUBLIC_KEY_PATH: str = os.getenv("WECHAT_PAY_PUBLIC_KEY_PATH", "").strip()
    WECHAT_PAY_PUBLIC_KEY_ID: str = os.getenv("WECHAT_PAY_PUBLIC_KEY_ID", "").strip()
    WECHAT_PAY_NOTIFY_URL: str = os.getenv("WECHAT_PAY_NOTIFY_URL", "").strip()
    WECHAT_PAY_MOCK: bool = _env_bool("WECHAT_PAY_MOCK", False)

    # 媒体文件目录
    MEDIA_PATH = os.getenv("MEDIA_PATH", "./media")

    # 时区配置
    TIMEZONE = "Asia/Shanghai"
    tz = ZoneInfo(TIMEZONE)
    DATETIME_FORMAT: str = "%Y-%m-%d %H:%M:%S"

    # 自建工作台默认启用本地账号与账户。
    LEGACY_WORKS_ENABLED: bool = _env_bool("LEGACY_WORKS_ENABLED", False)
    AUTH_ENABLED: bool = True
    CONSOLE_LOCALE: str = os.getenv('CONSOLE_LOCALE', 'zh').strip().lower()
    if CONSOLE_LOCALE not in {'zh', 'en'}:
        raise ValueError('CONSOLE_LOCALE must be zh or en')
    AUTH_PROVIDER: str = os.getenv("AUTH_PROVIDER", "qiling").strip().lower()
    if AUTH_PROVIDER not in {"password", "qiling", "phone", "wechat"}:
        raise ValueError("AUTH_PROVIDER must be password, qiling, phone or wechat")
    WECHAT_LOGIN_ENABLED = _env_bool("WECHAT_LOGIN_ENABLED", False)
    WECHAT_LOGIN_APP_ID = os.getenv("WECHAT_LOGIN_APP_ID", "").strip()
    WECHAT_LOGIN_APP_SECRET = os.getenv("WECHAT_LOGIN_APP_SECRET", "").strip()
    WECHAT_LOGIN_ORIGIN = os.getenv("WECHAT_LOGIN_ORIGIN", "").strip().rstrip("/")
    PHONE_AUTH_ENABLED = _env_bool("PHONE_AUTH_ENABLED", False)
    PHONE_SIGNUP_ENABLED = _env_bool("PHONE_SIGNUP_ENABLED", False)
    PHONE_AUTH_SECRET = os.getenv("PHONE_AUTH_SECRET", "").strip()
    PHONE_BIND_BLOCKED_USER_IDS = _env_list("PHONE_BIND_BLOCKED_USER_IDS", [])
    SMS_ACCESS_KEY_ID = os.getenv("SMS_ACCESS_KEY_ID", "").strip()
    SMS_ACCESS_KEY_SECRET = os.getenv("SMS_ACCESS_KEY_SECRET", "").strip()
    SMS_SIGN_NAME = os.getenv("SMS_SIGN_NAME", "").strip()
    SMS_TEMPLATE_CODE = os.getenv("SMS_TEMPLATE_CODE", "").strip()
    SMS_CODE_PARAMETER = os.getenv("SMS_CODE_PARAMETER", "code").strip()
    SMS_DAILY_LIMIT = max(1, int(os.getenv("SMS_DAILY_LIMIT", "200")))
    QILING_API_BASE_URL: str = os.getenv(
        "QILING_API_BASE_URL", ""
    ).strip().rstrip("/")
    QILING_SIGNUP_ENABLED: bool = _env_bool("QILING_SIGNUP_ENABLED", False)
    SUPER_ADMIN_USERNAME: str = os.getenv("SUPER_ADMIN_USERNAME", "")
    SUPER_ADMIN_PASSWORD: str = os.getenv("SUPER_ADMIN_PASSWORD", "")
    API_KEY_ENCRYPTION_KEY: str = os.getenv("API_KEY_ENCRYPTION_KEY", "").strip()


    # 会话有效期（小时）
    LEGAL_OPERATOR_NAME: str = os.getenv("LEGAL_OPERATOR_NAME", "").strip()
    LEGAL_CONTACT_EMAIL: str = os.getenv("LEGAL_CONTACT_EMAIL", "").strip()
    LEGAL_CONTACT_ADDRESS: str = os.getenv("LEGAL_CONTACT_ADDRESS", "").strip()
    LEGAL_EFFECTIVE_DATE: str = os.getenv("LEGAL_EFFECTIVE_DATE", "").strip()
    LEGAL_STORAGE_DESCRIPTION: str = os.getenv("LEGAL_STORAGE_DESCRIPTION", "").strip()
    LEGAL_RETENTION_DESCRIPTION: str = os.getenv("LEGAL_RETENTION_DESCRIPTION", "").strip()
    LEGAL_ACCOUNT_DELETION_DESCRIPTION: str = os.getenv("LEGAL_ACCOUNT_DELETION_DESCRIPTION", "").strip()
    LEGAL_AI_MARKING_DESCRIPTION: str = os.getenv("LEGAL_AI_MARKING_DESCRIPTION", "").strip()
    LEGAL_THIRD_PARTIES_JSON: str = os.getenv("LEGAL_THIRD_PARTIES_JSON", "").strip()

    SESSION_TTL_HOURS: int = int(os.getenv("SESSION_TTL_HOURS", "168"))

    # ---- 对象存储（默认 local：本地磁盘，行为不变） ----
    OSS_PROVIDER: str = os.getenv("OSS_PROVIDER", "local").strip().lower()
    if OSS_PROVIDER not in {"local", "aliyun"}:
        raise ValueError("OSS_PROVIDER must be local or aliyun")
    OSS_BUCKET: str = os.getenv("OSS_BUCKET", "")
    # 公网 endpoint（前端直传与公网访问域名拼接），如 oss-cn-beijing.aliyuncs.com
    OSS_ENDPOINT: str = os.getenv("OSS_ENDPOINT", "")
    # 内网 endpoint（服务端读写用，省流量），如 oss-cn-beijing-internal.aliyuncs.com
    OSS_INTERNAL_ENDPOINT: str = os.getenv("OSS_INTERNAL_ENDPOINT", "")
    # 公网访问前缀（可选 CDN/自定义域名），留空则用 https://{bucket}.{endpoint}
    OSS_PUBLIC_BASE: str = os.getenv("OSS_PUBLIC_BASE", "")
    OSS_ACCESS_KEY_ID: str = os.getenv("OSS_ACCESS_KEY_ID", "")
    OSS_ACCESS_KEY_SECRET: str = os.getenv("OSS_ACCESS_KEY_SECRET", "")

    # Private temporary-object bucket on the platform; the local studio needs only its scoped API key.
    STUDIO_TEMP_PATH = os.getenv("STUDIO_TEMP_PATH", "./data/temporary-media")
    STUDIO_TEMP_SIGNING_KEY = os.getenv("STUDIO_TEMP_SIGNING_KEY", "").strip()
    STUDIO_TEMP_FREE_BYTES = int(os.getenv("STUDIO_TEMP_FREE_BYTES", str(1024**3)))
    if STUDIO_TEMP_FREE_BYTES < 0:
        raise ValueError("STUDIO_TEMP_FREE_BYTES must be non-negative")
    STUDIO_TEMP_BUCKET = os.getenv("STUDIO_TEMP_BUCKET", "")
    STUDIO_TEMP_REGION = os.getenv("STUDIO_TEMP_REGION", "")
    STUDIO_TEMP_ACCOUNT_BYTES = int(os.getenv("STUDIO_TEMP_ACCOUNT_BYTES", str(20 * 1024**3)))

    # 视频供应商任务由后端持续收口，不依赖浏览器页面保持打开。
    VIDEO_RECONCILE_INTERVAL_SECONDS: int = max(
        5,
        int(os.getenv("VIDEO_RECONCILE_INTERVAL_SECONDS", "30")),
    )
    VIDEO_RECONCILE_BATCH_SIZE: int = max(
        1,
        int(os.getenv("VIDEO_RECONCILE_BATCH_SIZE", "50")),
    )



settings = Settings()
