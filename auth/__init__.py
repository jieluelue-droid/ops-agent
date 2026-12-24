"""项目的全局用户认证入口。"""

from .config import AuthSettings
from .dependencies import CurrentUser
from .routes import mount_auth
from .service import AuthService

__all__ = ["AuthService", "AuthSettings", "CurrentUser", "mount_auth"]
