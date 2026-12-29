"""recon-agent v2.0 Web Workbench FastAPI 应用入口。"""

from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from api.auth import DEMO_ACCOUNTS, AuthUser, authenticate, get_current_user
from api.dataset_loader import DatasetLoader, default_loader
from api.routes_actions import router as actions_router
from api.routes_batch import router as batch_router
from api.routes_dashboard import router as dashboard_router
from api.routes_diagnose import router as diagnose_router
from api.routes_ledgers import router as ledgers_router
from api.storage import WorkbenchStorage, default_storage


class LoginReq(BaseModel):
    username: str
    password: str


def create_app(
    *,
    loader: DatasetLoader | None = None,
    storage: WorkbenchStorage | None = None,
) -> FastAPI:
    app = FastAPI(
        title="ReconPilot 财务对账管理中台 API",
        version="2.0.0",
        description="recon-agent v2.0 Web Workbench FastAPI 薄封装层",
    )

    app.state.loader = loader or default_loader
    app.state.storage = storage or default_storage

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health", tags=["system"])
    def health() -> dict:
        return {"status": "ok", "service": "recon-workbench-api", "version": "2.0.0"}

    @app.post("/api/auth/login", tags=["auth"])
    def login(body: LoginReq) -> dict:
        token, user = authenticate(body.username, body.password)
        return {
            "token": token,
            "user": user.to_dict(),
        }

    @app.get("/api/auth/me", tags=["auth"])
    def me(user: AuthUser = Depends(get_current_user)) -> dict:
        return {"user": user.to_dict()}

    @app.get("/api/auth/demo-accounts", tags=["auth"])
    def demo_accounts() -> dict:
        return {
            "accounts": [
                {
                    "username": acc.username,
                    "role": acc.role,
                    "display_name": acc.display_name,
                }
                for acc in DEMO_ACCOUNTS.values()
            ]
        }

    app.include_router(dashboard_router)
    app.include_router(ledgers_router)
    app.include_router(diagnose_router)
    app.include_router(actions_router)
    app.include_router(batch_router)

    return app


app = create_app()
