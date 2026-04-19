"""HTML page routes — served via Jinja2 templates."""
from fastapi import APIRouter
from fastapi.requests import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

router = APIRouter(tags=["pages"])
templates = Jinja2Templates(directory="templates")


@router.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "chat.html")


@router.get("/login", response_class=HTMLResponse)
async def login(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html")


@router.get("/register", response_class=HTMLResponse)
async def register(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "register.html")


@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "forgot_password.html")


@router.get("/recovery-code", response_class=HTMLResponse)
async def recovery_code(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "recovery_code.html")


@router.get("/profile", response_class=HTMLResponse)
async def profile(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "profile.html")


@router.get("/sessions", response_class=HTMLResponse)
async def sessions_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "sessions.html")
