"""轻量模拟鉴权与角色权限校验（finance_ops / finance_lead）。

使用进程级 HMAC-SHA256 签名 Token，既保证无外部依赖、支持一键切角色，
又能在后端热重载后避免演示会话意外失效。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Query, status

ROLE_OPS = "finance_ops"
ROLE_LEAD = "finance_lead"

# 默认演示密钥（仅用于本地工作台模拟登录，不涉及任何真实资金或外部 API）
_SIGNING_SECRET = os.environ.get("WORKBENCH_AUTH_SECRET", "recon-workbench-local-demo-secret").encode("utf-8")


@dataclass(frozen=True)
class UserAccount:
    username: str
    password: str
    role: str
    display_name: str
    permissions: tuple[str, ...]


DEMO_ACCOUNTS: dict[str, UserAccount] = {
    "finance_ops": UserAccount(
        username="finance_ops",
        password="demo1234",
        role=ROLE_OPS,
        display_name="财务专员",
        permissions=("read", "diagnose", "submit_approval", "export_evidence", "batch_run"),
    ),
    "finance_lead": UserAccount(
        username="finance_lead",
        password="demo1234",
        role=ROLE_LEAD,
        display_name="财务主管",
        permissions=(
            "read",
            "diagnose",
            "submit_approval",
            "approve_action",
            "fault_drill",
            "export_evidence",
            "batch_run",
        ),
    ),
}


@dataclass(frozen=True)
class AuthUser:
    username: str
    role: str
    display_name: str
    permissions: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "username": self.username,
            "role": self.role,
            "display_name": self.display_name,
            "permissions": list(self.permissions),
            "can_approve": "approve_action" in self.permissions,
            "can_fault_drill": "fault_drill" in self.permissions,
        }


def _sign(payload_b64: str) -> str:
    return hmac.new(_SIGNING_SECRET, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()


def issue_token(account: UserAccount) -> str:
    payload = {
        "sub": account.username,
        "role": account.role,
        "iat": int(time.time()),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = _sign(b64)
    return f"{b64}.{sig}"


def verify_token(token: str) -> AuthUser:
    if not token or "." not in token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的会话令牌")
    b64, sig = token.split(".", 1)
    expected = _sign(b64)
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="会话令牌签名校验失败")
    try:
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="会话令牌解析失败") from exc

    username = str(payload.get("sub") or "")
    account = DEMO_ACCOUNTS.get(username)
    if account is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未知操作员账号")
    return AuthUser(
        username=account.username,
        role=account.role,
        display_name=account.display_name,
        permissions=account.permissions,
    )


def authenticate(username: str, password: str) -> tuple[str, AuthUser]:
    account = DEMO_ACCOUNTS.get(username.strip())
    if account is None or account.password != password:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号或密码错误")
    user = AuthUser(
        username=account.username,
        role=account.role,
        display_name=account.display_name,
        permissions=account.permissions,
    )
    return issue_token(account), user


def _extract_token(
    authorization: str | None = Header(default=None),
    token_query: str | None = Query(default=None, alias="token"),
) -> str:
    """支持 Bearer Header 或下载场景下的 ?token= 查询参数。"""
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    if token_query:
        return token_query.strip()
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录或缺少认证令牌")


def get_current_user(token: str = Depends(_extract_token)) -> AuthUser:
    return verify_token(token)


def require_lead(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    if user.role != ROLE_LEAD:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该操作需要财务主管（finance_lead）权限",
        )
    return user
