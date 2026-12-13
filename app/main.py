import base64
import csv
import hashlib
import hmac
import io
import json
import os
import random
import re
import string
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from xml.sax.saxutils import escape

import anthropic
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from google import genai
from google.genai import types
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import Column, DateTime, Float, Integer, String, inspect, text
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from .database import Base, SessionLocal, engine, get_db
from .models import AuditoriaLog, Cliente, Licencia, Venta
from .schemas import (
    LicenciaEstadoRequest,
    LicenciaHeartbeatRequest,
    LicenciaRenovarRequest,
    LoginRequest,
    VentaRapidaCreate,
    VentaUpdateRequest,
)
from .seed import poblar_datos_demo

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_SOPORTADO = True
except ImportError:
    HEIF_SOPORTADO = False


def _ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


class FacturaUsuario(Base):
    __tablename__ = "facturas_usuarios"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(80), unique=True, index=True, nullable=False)
    nombre = Column(String(120), nullable=False)
    password_hash = Column(String(255), nullable=False)
    es_admin = Column(Integer, default=0)
    creado_en = Column(DateTime(timezone=True), default=_ahora_utc)


class FacturaComprobante(Base):
    __tablename__ = "facturas_comprobantes"

    id = Column(Integer, primary_key=True, index=True)
    usuario_id = Column(Integer, nullable=False, default=1, index=True)
    tipo = Column(String(20), nullable=False)
    fecha = Column(String(20), nullable=False)
    entidad = Column(String(180), nullable=False)
    ruc = Column(String(50), default="")
    nro_factura = Column(String(80), default="")
    gravada_10 = Column(Integer, default=0)
    gravada_5 = Column(Integer, default=0)
    exenta = Column(Integer, default=0)
    iva_10 = Column(Integer, default=0)
    iva_5 = Column(Integer, default=0)
    total = Column(Integer, default=0)
    observacion = Column(String(255), default="")
    imagen = Column(String(255), default="")
    creado_en = Column(DateTime(timezone=True), default=_ahora_utc)


class Prospecto(Base):
    __tablename__ = "prospectos"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String(150), nullable=False)
    rubro = Column(String(40), default="clinicas")
    modelo = Column(String(20), default="saas")
    plan_interes = Column(String(120), default="")
    monto_estimado = Column(Integer, default=0)
    telefono = Column(String(50), default="")
    etapa = Column(String(30), default="nuevo")
    proximo_seguimiento = Column(String(20), default="")
    notas = Column(String(255), default="")
    creado_en = Column(DateTime(timezone=True), default=_ahora_utc)


class PresupuestoGuardado(Base):
    __tablename__ = "presupuestos_guardados"

    id = Column(Integer, primary_key=True, index=True)
    numero = Column(String(30), index=True, nullable=False)
    cliente = Column(String(150), nullable=False)
    telefono = Column(String(50), default="")
    plan = Column(String(120), default="")
    modelo = Column(String(30), default="SaaS")
    ciclo = Column(String(30), default="Mensual")
    monto = Column(Integer, default=0)
    implementacion = Column(Integer, default=0)
    descuento = Column(Integer, default=0)
    total = Column(Integer, default=0)
    notas = Column(String(255), default="")
    creado_en = Column(DateTime(timezone=True), default=_ahora_utc)


class BolsoUser(Base):
    __tablename__ = "bolso_users"

    id = Column(Integer, primary_key=True, index=True)
    nome = Column(String(120), nullable=False)
    email = Column(String(150), unique=True, index=True, nullable=False)
    senha_hash = Column(String(255), nullable=False)
    plano = Column(String(100), default="Essencial (R$ 19,90/mês)")
    tipo_conta = Column(String(20), default="teste")
    status_conta = Column(String(20), default="ativo")
    vencimento_em = Column(String(20), default="")
    is_admin = Column(Integer, default=0)
    reserva_atual = Column(Float, default=0.0)
    reserva_meta = Column(Float, default=6000.0)
    limite_impulso_mensual = Column(Float, default=400.0)
    impulso_evitado_acumulado = Column(Float, default=0.0)
    criado_em = Column(String(30), default=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))


class BolsoVenta(Base):
    __tablename__ = "bolso_vendas"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    valor = Column(Float, nullable=False)
    plano = Column(String(100), nullable=False)
    metodo = Column(String(50), default="Pix")
    observacao = Column(String(255), default="")
    pago_em = Column(String(30), default=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))


class BolsoTransacao(Base):
    __tablename__ = "bolso_transacoes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    tipo = Column(String(20), nullable=False)
    categoria = Column(String(80), nullable=False)
    descricao = Column(String(180), nullable=False)
    valor = Column(Float, nullable=False)
    impulso = Column(Integer, default=0)
    data = Column(String(20), nullable=False)


class BolsoMeta(Base):
    __tablename__ = "bolso_metas"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    titulo = Column(String(120), nullable=False)
    valor_atual = Column(Float, default=0.0)
    valor_alvo = Column(Float, nullable=False)
    prazo = Column(String(30), default="")


class BolsoReservaExtra(Base):
    __tablename__ = "bolso_reservas_extra"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    nome = Column(String(120), nullable=False)
    valor_atual = Column(Float, default=0.0)
    valor_alvo = Column(Float, default=3000.0)


class BolsoCategoriaCustom(Base):
    __tablename__ = "bolso_categorias_custom"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    nome = Column(String(80), nullable=False)
    tipo = Column(String(20), default="despesa")


class BolsoPresupuestoCat(Base):
    __tablename__ = "bolso_presupuestos_cat"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    categoria = Column(String(80), nullable=False)
    limite_mensual = Column(Float, nullable=False)


class BolsoCierreMes(Base):
    __tablename__ = "bolso_cierres_mes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    periodo = Column(String(20), nullable=False)
    total_receitas = Column(Float, default=0.0)
    total_despesas = Column(Float, default=0.0)
    total_impulso = Column(Float, default=0.0)
    saldo_libre = Column(Float, default=0.0)
    tasa_ahorro = Column(Float, default=0.0)
    cerrado_em = Column(String(30), default=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))


CATEGORIAS_PADRAO_BOLSO = [
    "Alimentação",
    "Moradia",
    "Transporte",
    "Compras por Impulso",
    "Assinaturas & Lazer",
    "Saúde",
    "Dívidas / Parcelas",
    "Salário",
    "Renda Extra",
]

LIMITE_METAS_ESSENCIAL = 3


def _bolso_es_pro(user: BolsoUser) -> bool:
    if not user:
        return False
    if int(user.is_admin or 0) == 1:
        return True
    return "pro" in (user.plano or "").strip().lower()


def asegurar_columnas_db():
    """Agrega columnas nuevas sin borrar datos existentes en Render/PostgreSQL/SQLite."""
    inspector = inspect(engine)
    tablas = set(inspector.get_table_names())

    if "licencias" in tablas:
        cols_lic = {c["name"] for c in inspector.get_columns("licencias")}
        with engine.begin() as conn:
            if "canon_mensual" not in cols_lic:
                conn.execute(text("ALTER TABLE licencias ADD COLUMN canon_mensual FLOAT DEFAULT 0"))
            if "saldo_pendiente" not in cols_lic:
                conn.execute(text("ALTER TABLE licencias ADD COLUMN saldo_pendiente FLOAT DEFAULT 0"))
            if "dias_ciclo" not in cols_lic:
                conn.execute(text("ALTER TABLE licencias ADD COLUMN dias_ciclo INTEGER DEFAULT 30"))

    if "clientes" in tablas:
        cols_cli = {c["name"] for c in inspector.get_columns("clientes")}
        with engine.begin() as conn:
            if "ruc_ci" not in cols_cli:
                conn.execute(text("ALTER TABLE clientes ADD COLUMN ruc_ci VARCHAR(50) DEFAULT ''"))
            if "razon_social" not in cols_cli:
                conn.execute(text("ALTER TABLE clientes ADD COLUMN razon_social VARCHAR(180) DEFAULT ''"))
            if "email" not in cols_cli:
                conn.execute(text("ALTER TABLE clientes ADD COLUMN email VARCHAR(150) DEFAULT ''"))

    if "bolso_users" in tablas:
        cols_bolso = {c["name"] for c in inspector.get_columns("bolso_users")}
        with engine.begin() as conn:
            if "limite_impulso_mensual" not in cols_bolso:
                conn.execute(text("ALTER TABLE bolso_users ADD COLUMN limite_impulso_mensual FLOAT DEFAULT 400.0"))
            if "impulso_evitado_acumulado" not in cols_bolso:
                conn.execute(text("ALTER TABLE bolso_users ADD COLUMN impulso_evitado_acumulado FLOAT DEFAULT 0.0"))

    if "licencias" in tablas:
        db = SessionLocal()
        try:
            for lic in db.query(Licencia).all():
                duracion = (lic.fecha_vencimiento - (lic.fecha_inicio or date.today())).days
                if (lic.canon_mensual or 0) == 0 and (lic.monto_referencia or 0) > 0:
                    if duracion <= 45:
                        lic.canon_mensual = lic.monto_referencia
                        lic.dias_ciclo = 30
                    else:
                        lic.canon_mensual = 0.0
                        lic.dias_ciclo = 365 if duracion <= 400 else 3650
            db.commit()
        finally:
            db.close()


ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "medysis2026")
ADMIN_PIN = os.getenv("ADMIN_PIN", "2026")
SESSION_SECRET = os.getenv("SESSION_SECRET", "medysis-secret-key-change-in-prod")
COOKIE_NAME = "medysis_session"
FACTURAS_COOKIE_NAME = "medysis_facturas_session"
BOLSO_COOKIE_NAME = "medysis_bolso_session"
BOLSO_ADMIN_EMAIL = os.environ.get("BOLSO_ADMIN_EMAIL", os.environ.get("ADMIN_EMAIL", "admin@bolsoemdia.com.br")).strip().lower()
BOLSO_ADMIN_PASSWORD = os.environ.get("BOLSO_ADMIN_PASSWORD", os.environ.get("ADMIN_PASSWORD", "Admin2026!"))

CARGAR_DEMO = os.getenv("CARGAR_DEMO", "true").lower() == "true"
EMPRESA_NOMBRE = os.getenv("EMPRESA_NOMBRE", "MEDYSIS")
EMPRESA_RUC = os.getenv("EMPRESA_RUC", "4775796-5")
EMPRESA_LOGO = os.getenv("EMPRESA_LOGO", "/static/logo.png.jpeg")
ALIAS_PAGO = os.getenv("ALIAS_PAGO", "")

FACTURACION_MODO = os.getenv("FACTURACION_MODO", "ejemplo").strip().lower()
FACTURACION_API_URL = os.getenv("FACTURACION_API_URL", "").strip()
FACTURACION_API_KEY = os.getenv("FACTURACION_API_KEY", "").strip()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
UPLOAD_FACTURAS_DIR = os.path.join(DATA_DIR, "uploads_facturas")
os.makedirs(UPLOAD_FACTURAS_DIR, exist_ok=True)

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

CLAUDE_CANDIDATES = [
    "claude-sonnet-5-5",
    "claude-sonnet-4-6",
    "claude-haiku-4-5-20251001",
]


def _crear_token_sesion(usuario: str) -> str:
    payload = {"u": usuario, "exp": int(time.time()) + 60 * 60 * 24 * 7}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
    firma = hmac.new(SESSION_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw}.{firma}"


def _sesion_valida(request: Request) -> Optional[str]:
    token = request.cookies.get(COOKIE_NAME)
    if not token or "." not in token:
        return None
    raw, firma = token.split(".", 1)
    esperada = hmac.new(SESSION_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(firma, esperada):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw.encode("utf-8")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data.get("u")
    except Exception:
        return None


def _crear_token_facturas(usuario_id: int, username: str) -> str:
    payload = {"uid": usuario_id, "u": username, "exp": int(time.time()) + 60 * 60 * 24 * 7}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
    firma = hmac.new(SESSION_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw}.{firma}"


def _sesion_facturas_valida(request: Request) -> Optional[dict]:
    token = request.cookies.get(FACTURAS_COOKIE_NAME)
    if not token or "." not in token:
        return None
    raw, firma = token.split(".", 1)
    esperada = hmac.new(SESSION_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(firma, esperada):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw.encode("utf-8")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


def _crear_token_bolso(user_id: int) -> str:
    payload = {"buid": user_id, "exp": int(time.time()) + 60 * 60 * 24 * 7}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
    firma = hmac.new(SESSION_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw}.{firma}"


def _bolso_uid_sesion(request: Request) -> Optional[int]:
    token = request.cookies.get(BOLSO_COOKIE_NAME)
    if not token or "." not in token:
        return None
    raw, firma = token.split(".", 1)
    esperada = hmac.new(SESSION_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(firma, esperada):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw.encode("utf-8")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return int(data.get("buid"))
    except Exception:
        return None


def requerir_acceso(
    request: Request,
    x_admin_pin: Optional[str] = Header(default=None),
):
    usuario_sesion = _sesion_valida(request)
    if usuario_sesion:
        return usuario_sesion
    if ADMIN_PIN and x_admin_pin and hmac.compare_digest(x_admin_pin, ADMIN_PIN):
        return ADMIN_USER
    raise HTTPException(status_code=401, detail="Debes iniciar sesión con usuario y contraseña")


def registrar_auditoria(db: Session, accion: str, detalle: str):
    db.add(AuditoriaLog(accion=accion, detalle=detalle))


def recalcular_estados_licencias(db: Session):
    hoy = date.today()
    licencias = db.query(Licencia).all()
    for lic in licencias:
        if lic.estado == "suspendida":
            continue
        dias_rest = (lic.fecha_vencimiento - hoy).days
        gracia = lic.dias_gracia or 0
        if dias_rest < -gracia:
            lic.estado = "vencida"
        elif dias_rest < 0:
            lic.estado = "en_gracia"
        elif dias_rest <= 15:
            lic.estado = "por_vencer"
        else:
            lic.estado = "activa"
    db.commit()


def _inicializar_facturas_db(db: Session):
    existe = db.query(FacturaUsuario).count()
    if existe == 0:
        db.add(
            FacturaUsuario(
                username=ADMIN_USER.strip().lower(),
                nombre=EMPRESA_NOMBRE,
                password_hash=generate_password_hash(ADMIN_PASSWORD),
                es_admin=1,
            )
        )
        db.commit()


def _inicializar_bolso_db(db: Session):
    admin_row = db.query(BolsoUser).filter(BolsoUser.email == BOLSO_ADMIN_EMAIL).first()
    if not admin_row:
        vence_admin = (datetime.now() + timedelta(days=365)).strftime("%Y-%m-%d")
        db.add(
            BolsoUser(
                nome="Administrador",
                email=BOLSO_ADMIN_EMAIL,
                senha_hash=generate_password_hash(BOLSO_ADMIN_PASSWORD),
                plano="Pro (R$ 39,90/mês)",
                tipo_conta="real",
                status_conta="ativo",
                vencimento_em=vence_admin,
                is_admin=1,
                limite_impulso_mensual=500.0,
            )
        )
    else:
        admin_row.senha_hash = generate_password_hash(BOLSO_ADMIN_PASSWORD)
        admin_row.is_admin = 1

    demo = db.query(BolsoUser).filter(BolsoUser.email == "demo@financas.com.br").first()
    if not demo:
        vence_demo = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        demo = BolsoUser(
            nome="Gabriela Silva (Demo Pro)",
            email="demo@financas.com.br",
            senha_hash=generate_password_hash("123456"),
            plano="Pro (R$ 39,90/mês)",
            tipo_conta="teste",
            status_conta="ativo",
            vencimento_em=vence_demo,
            reserva_atual=3450.0,
            reserva_meta=9000.0,
            limite_impulso_mensual=450.0,
            impulso_evitado_acumulado=320.0,
        )
        db.add(demo)
        db.flush()

        hoje = datetime.now().strftime("%Y-%m-%d")
        for tipo, cat, desc, val, imp in [
            ("receita", "Salário", "Salário Mensal", 4200.0, 0),
            ("receita", "Renda Extra", "Freela / Comissão", 650.0, 0),
            ("despesa", "Moradia", "Aluguel + Condomínio", 1350.0, 0),
            ("despesa", "Alimentação", "Supermercado do mês", 680.0, 0),
            ("despesa", "Transporte", "Combustível / Uber", 320.0, 0),
            ("despesa", "Compras por Impulso", "Delivery + Compras online", 290.0, 1),
            ("despesa", "Assinaturas & Lazer", "Academia + Streaming", 185.0, 0),
        ]:
            db.add(BolsoTransacao(user_id=demo.id, tipo=tipo, categoria=cat, descricao=desc, valor=val, impulso=imp, data=hoje))

        for tit, act, tgt, prz in [
            ("Quitar Cartão de Crédito", 1200.0, 1800.0, "2027-02"),
            ("Viagem de Férias", 1500.0, 4000.0, "2027-07"),
            ("Notebook / Trabalho", 900.0, 3500.0, "2027-05"),
        ]:
            db.add(BolsoMeta(user_id=demo.id, titulo=tit, valor_atual=act, valor_alvo=tgt, prazo=prz))

        db.add(BolsoReservaExtra(user_id=demo.id, nome="Tributos & Documentos", valor_atual=800.0, valor_alvo=2400.0))
        db.add(BolsoCategoriaCustom(user_id=demo.id, nome="Educação & Cursos", tipo="despesa"))
        db.add(BolsoPresupuestoCat(user_id=demo.id, categoria="Alimentação", limite_mensual=900.0))
        db.add(BolsoPresupuestoCat(user_id=demo.id, categoria="Assinaturas & Lazer", limite_mensual=250.0))

    db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        Base.metadata.create_all(bind=engine)
        asegurar_columnas_db()
        db = SessionLocal()
        try:
            if CARGAR_DEMO:
                poblar_datos_demo(db)
            recalcular_estados_licencias(db)
            _inicializar_facturas_db(db)
            _inicializar_bolso_db(db)
        finally:
            db.close()
    except Exception as e:
        print(f"[STARTUP ERROR] {e}", flush=True)
        raise
    yield


app = FastAPI(
    title="MEDYSIS · Control de Ventas & Licencias",
    version="3.9.2",
    lifespan=lifespan,
)

if os.path.isdir("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")

templates = Jinja2Templates(directory="templates")


def generar_codigo_licencia(rubro: str, modelo: str) -> str:
    prefijos = {"clinicas": "CLI", "institutos": "INS", "sorteos": "SRT"}
    sufijos = {"saas": "CLD", "local": "LOC"}
    aleatorio = "".join(random.choices(string.digits, k=4))
    return f"{prefijos.get(rubro, 'SYS')}-{date.today().year}-{aleatorio}-{sufijos.get(modelo, 'PRO')}"


def calcular_canon_efectivo(canon_input: Optional[float], monto: float, dias_vigencia: int) -> float:
    if canon_input is not None:
        return float(canon_input)
    if dias_vigencia <= 45:
        return float(monto)
    return 0.0


@app.get("/api/auth/estado")
def estado_sesion(request: Request):
    usuario = _sesion_valida(request)
    return {
        "autenticado": bool(usuario),
        "usuario": usuario or "",
        "empresa": {
            "nombre": EMPRESA_NOMBRE,
            "ruc": EMPRESA_RUC,
            "logo": EMPRESA_LOGO,
        },
    }


@app.post("/api/auth/login")
def iniciar_sesion(payload: LoginRequest, response: Response):
    usuario_ok = hmac.compare_digest(payload.usuario.strip(), ADMIN_USER)
    pass_ok = hmac.compare_digest(payload.password, ADMIN_PASSWORD)
    if not (usuario_ok and pass_ok):
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")

    token = _crear_token_sesion(ADMIN_USER)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
        path="/",
    )
    return {"status": "ok", "usuario": ADMIN_USER}


@app.post("/api/auth/logout")
def cerrar_sesion(response: Response):
    response.delete_cookie(key=COOKIE_NAME, path="/")
    return {"status": "ok"}


@app.get("/manifest.json")
def pwa_manifest():
    return JSONResponse({
        "name": f"{EMPRESA_NOMBRE} · Control de Ventas",
        "short_name": EMPRESA_NOMBRE,
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0b0f19",
        "theme_color": "#0b0f19",
        "orientation": "portrait-primary",
        "icons": [
            {
                "src": EMPRESA_LOGO,
                "sizes": "512x512",
                "type": "image/jpeg",
                "purpose": "any maskable"
            }
        ]
    })


@app.get("/sw.js")
def pwa_service_worker():
    js_code = """
    self.addEventListener('install', (e) => self.skipWaiting());
    self.addEventListener('activate', (e) => {
      e.waitUntil(
        caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k))))
          .then(() => self.clients.claim())
      );
    });
    self.addEventListener('fetch', (e) => {
      e.respondWith(fetch(e.request));
    });
    """
    return Response(content=js_code, media_type="application/javascript")


@app.get("/", response_class=HTMLResponse)
def dashboard_view(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
    )


@app.get("/api/dashboard")
def obtener_metricas_dashboard(
    _: str = Depends(requerir_acceso),
    rubro: Optional[str] = "todos",
    modelo: Optional[str] = "todos",
    estado_lic: Optional[str] = "todos",
    buscar: Optional[str] = "",
    db: Session = Depends(get_db)
):
    recalcular_estados_licencias(db)
    hoy = date.today()
    inicio_mes_actual = hoy.replace(day=1)
    mes_anterior_fin = inicio_mes_actual - timedelta(days=1)
    inicio_mes_anterior = mes_anterior_fin.replace(day=1)

    query_ventas = db.query(Venta)
    query_licencias = db.query(Licencia)

    if rubro and rubro != "todos":
        query_ventas = query_ventas.filter(Venta.rubro == rubro)
        query_licencias = query_licencias.filter(Licencia.rubro == rubro)

    if modelo and modelo != "todos":
        query_ventas = query_ventas.filter(Venta.modelo == modelo)
        query_licencias = query_licencias.filter(Licencia.modelo == modelo)

    ventas = query_ventas.order_by(Venta.fecha_venta.asc()).all()
    todas_licencias_filtro = query_licencias.all()

    termino = (buscar or "").strip().lower()
    if termino:
        ventas = [
            v for v in ventas
            if termino in v.cliente.nombre.lower()
            or termino in v.plan.lower()
            or termino in (v.cliente.telefono or "").lower()
        ]
        todas_licencias_filtro = [
            l for l in todas_licencias_filtro
            if termino in l.cliente.nombre.lower()
            or termino in l.codigo.lower()
            or termino in l.plan.lower()
            or termino in (l.cliente.telefono or "").lower()
        ]

    licencias = list(todas_licencias_filtro)
    if estado_lic and estado_lic != "todos":
        licencias = [l for l in licencias if l.estado == estado_lic]

    ingresos_totales = sum(v.monto for v in ventas)
    ingresos_mes_actual = sum(v.monto for v in ventas if v.fecha_venta >= inicio_mes_actual)
    ingresos_mes_anterior = sum(
        v.monto for v in ventas
        if inicio_mes_anterior <= v.fecha_venta <= mes_anterior_fin
    )

    variacion_mes = (
        round(((ingresos_mes_actual - ingresos_mes_anterior) / ingresos_mes_anterior) * 100, 1)
        if ingresos_mes_anterior > 0 else 100.0
    )

    cobro_mensual_fijo = sum(
        float(l.canon_mensual or 0)
        for l in todas_licencias_filtro
        if l.estado in ("activa", "por_vencer", "en_gracia")
    )

    saldos_pendientes_total = sum(
        float(l.saldo_pendiente or 0)
        for l in todas_licencias_filtro
        if l.estado != "suspendida"
    )

    lic_activas = sum(1 for l in todas_licencias_filtro if l.estado in ("activa", "por_vencer"))
    lic_en_gracia = sum(1 for l in todas_licencias_filtro if l.estado == "en_gracia")
    lic_por_vencer = sum(1 for l in todas_licencias_filtro if l.estado == "por_vencer")
    lic_vencidas = sum(1 for l in todas_licencias_filtro if l.estado == "vencida")
    lic_suspendidas = sum(1 for l in todas_licencias_filtro if l.estado == "suspendida")
    ticket_promedio = round(ingresos_totales / len(ventas), 0) if ventas else 0.0

    total_cartera = len([l for l in todas_licencias_filtro if l.estado != "suspendida"])
    vigentes_cartera = lic_activas + lic_en_gracia
    tasa_retencion = round((vigentes_cartera / total_cartera) * 100, 1) if total_cartera > 0 else 100.0

    cobro_vencido = 0.0
    cobro_7d = 0.0
    cobro_15d = 0.0
    cobro_30d = 0.0

    for l in todas_licencias_filtro:
        if l.estado == "suspendida":
            continue
        dias_rest = (l.fecha_vencimiento - hoy).days
        a_cobrar_ciclo = float(l.canon_mensual or 0) + float(l.saldo_pendiente or 0)
        if (l.dias_ciclo or 30) >= 365 and dias_rest <= 30 and (l.canon_mensual or 0) == 0:
            a_cobrar_ciclo += float(l.monto_referencia or 0)

        if dias_rest < 0:
            cobro_vencido += a_cobrar_ciclo
        elif dias_rest <= 7:
            cobro_7d += a_cobrar_ciclo
        elif dias_rest <= 15:
            cobro_15d += a_cobrar_ciclo
        elif dias_rest <= 30:
            cobro_30d += a_cobrar_ciclo

    proyeccion_30d_total = round(cobro_7d + cobro_15d + cobro_30d, 0)

    acumulado_clientes = {}
    for v in ventas:
        cid = v.cliente_id
        if cid not in acumulado_clientes:
            acumulado_clientes[cid] = {
                "cliente_id": cid,
                "nombre": v.cliente.nombre,
                "rubro": v.rubro,
                "total": 0.0,
                "operaciones": 0
            }
        acumulado_clientes[cid]["total"] += v.monto
        acumulado_clientes[cid]["operaciones"] += 1

    top_clientes = sorted(
        [
            {**item, "total": round(item["total"], 0)}
            for item in acumulado_clientes.values()
        ],
        key=lambda x: x["total"],
        reverse=True
    )[:5]

    meses_labels = []
    serie_clinicas = []
    serie_institutos = []
    serie_sorteos = []
    serie_total = []
    serie_saas = []
    serie_local = []

    for i in range(5, -1, -1):
        anio = hoy.year
        mes = hoy.month - i
        while mes <= 0:
            mes += 12
            anio -= 1
        etiqueta = f"{anio}-{mes:02d}"
        meses_labels.append(etiqueta)

        v_mes = [v for v in ventas if v.fecha_venta.year == anio and v.fecha_venta.month == mes]
        c_val = round(sum(v.monto for v in v_mes if v.rubro == "clinicas"), 0)
        i_val = round(sum(v.monto for v in v_mes if v.rubro == "institutos"), 0)
        s_val = round(sum(v.monto for v in v_mes if v.rubro == "sorteos"), 0)

        saas_val = round(sum(v.monto for v in v_mes if v.modelo == "saas"), 0)
        loc_val = round(sum(v.monto for v in v_mes if v.modelo == "local"), 0)

        serie_clinicas.append(c_val)
        serie_institutos.append(i_val)
        serie_sorteos.append(s_val)
        serie_total.append(round(c_val + i_val + s_val, 0))
        serie_saas.append(saas_val)
        serie_local.append(loc_val)

    todas_ventas_modelo = db.query(Venta)
    if modelo and modelo != "todos":
        todas_ventas_modelo = todas_ventas_modelo.filter(Venta.modelo == modelo)
    lista_modelo = todas_ventas_modelo.all()

    distribucion_rubro = [
        {"name": "Médicos / Clínicas", "value": round(sum(v.monto for v in lista_modelo if v.rubro == "clinicas"), 0)},
        {"name": "Institutos", "value": round(sum(v.monto for v in lista_modelo if v.rubro == "institutos"), 0)},
        {"name": "Sorteos", "value": round(sum(v.monto for v in lista_modelo if v.rubro == "sorteos"), 0)},
    ]

    licencias_detalle = []
    for l in sorted(licencias, key=lambda x: x.fecha_vencimiento):
        dias_restantes = (l.fecha_vencimiento - hoy).days
        licencias_detalle.append({
            "id": l.id,
            "cliente_id": l.cliente_id,
            "codigo": l.codigo,
            "cliente": l.cliente.nombre,
            "telefono": l.cliente.telefono or "",
            "ruc_ci": getattr(l.cliente, "ruc_ci", "") or "",
            "email": getattr(l.cliente, "email", "") or "",
            "rubro": l.rubro,
            "modelo": l.modelo,
            "plan": l.plan,
            "monto_referencia": round(l.monto_referencia or 0, 0),
            "canon_mensual": round(l.canon_mensual or 0, 0),
            "saldo_pendiente": round(l.saldo_pendiente or 0, 0),
            "dias_ciclo": l.dias_ciclo or 30,
            "vencimiento": l.fecha_vencimiento.isoformat(),
            "dias_restantes": dias_restantes,
            "dias_gracia": l.dias_gracia or 0,
            "estado": l.estado,
            "version_app": l.version_app or "",
            "ultimo_heartbeat": l.ultimo_heartbeat.strftime("%Y-%m-%d %H:%M") if l.ultimo_heartbeat else "Sin conexión"
        })

    ventas_recientes = []
    for v in sorted(ventas, key=lambda x: (x.fecha_venta, x.id), reverse=True)[:15]:
        ventas_recientes.append({
            "id": v.id,
            "cliente_id": v.cliente_id,
            "cliente": v.cliente.nombre,
            "ruc_ci": getattr(v.cliente, "ruc_ci", "") or "",
            "telefono": v.cliente.telefono or "",
            "email": getattr(v.cliente, "email", "") or "",
            "rubro": v.rubro,
            "modelo": v.modelo,
            "tipo_operacion": v.tipo_operacion,
            "plan": v.plan,
            "monto": round(v.monto, 0),
            "moneda": "PYG",
            "metodo_pago": v.metodo_pago,
            "fecha_venta": v.fecha_venta.isoformat(),
            "fecha_vencimiento": v.fecha_vencimiento.isoformat(),
            "notas": v.notas or ""
        })

    return {
        "moneda": "PYG",
        "empresa": {
            "nombre": EMPRESA_NOMBRE,
            "ruc": EMPRESA_RUC,
            "logo": EMPRESA_LOGO,
            "alias_pago": ALIAS_PAGO,
            "facturacion_modo": FACTURACION_MODO,
        },
        "kpis": {
            "ingresos_totales": round(ingresos_totales, 0),
            "ingresos_mes_actual": round(ingresos_mes_actual, 0),
            "variacion_mes": variacion_mes,
            "mrr_estimado": round(cobro_mensual_fijo, 0),
            "saldos_pendientes": round(saldos_pendientes_total, 0),
            "proyeccion_30d": proyeccion_30d_total,
            "cobro_vencido": round(cobro_vencido, 0),
            "tasa_retencion": tasa_retencion,
            "lic_activas": lic_activas,
            "lic_en_gracia": lic_en_gracia,
            "lic_por_vencer": lic_por_vencer,
            "lic_vencidas": lic_vencidas,
            "lic_suspendidas": lic_suspendidas,
            "ticket_promedio": ticket_promedio
        },
        "graficos": {
            "meses": meses_labels,
            "clinicas": serie_clinicas,
            "institutos": serie_institutos,
            "sorteos": serie_sorteos,
            "total": serie_total,
            "saas": serie_saas,
            "local": serie_local,
            "distribucion_rubro": distribucion_rubro,
            "proyeccion_cobros": {
                "vencido": round(cobro_vencido, 0),
                "dias_7": round(cobro_7d, 0),
                "dias_15": round(cobro_15d, 0),
                "dias_30": round(cobro_30d, 0),
            }
        },
        "top_clientes": top_clientes,
        "licencias": licencias_detalle,
        "ventas_recientes": ventas_recientes
    }


@app.get("/api/auditoria")
def listar_auditoria(_: str = Depends(requerir_acceso), db: Session = Depends(get_db)):
    logs = db.query(AuditoriaLog).order_by(AuditoriaLog.id.desc()).limit(40).all()
    return [
        {
            "id": l.id,
            "accion": l.accion,
            "detalle": l.detalle,
            "fecha": l.creado_en.strftime("%Y-%m-%d %H:%M")
        }
        for l in logs
    ]


@app.get("/api/ventas/exportar-csv")
def exportar_ventas_csv(_: str = Depends(requerir_acceso), db: Session = Depends(get_db)):
    ventas = db.query(Venta).order_by(Venta.fecha_venta.desc(), Venta.id.desc()).all()
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["ID", "Fecha", "Cliente", "Rubro", "Modelo", "Operacion", "Plan", "Monto_PYG", "Vencimiento"])
    for v in ventas:
        writer.writerow([
            v.id,
            v.fecha_venta.isoformat(),
            v.cliente.nombre,
            v.rubro,
            v.modelo,
            v.tipo_operacion,
            v.plan,
            int(round(v.monto)),
            v.fecha_vencimiento.isoformat(),
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=medysis_ventas_{date.today().isoformat()}.csv"},
    )


@app.get("/api/clientes/{cliente_id}")
def detalle_cliente(cliente_id: int, _: str = Depends(requerir_acceso), db: Session = Depends(get_db)):
    cliente = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")

    total_pagado = round(sum(v.monto for v in cliente.ventas), 0)
    return {
        "id": cliente.id,
        "nombre": cliente.nombre,
        "rubro": cliente.rubro,
        "contacto": cliente.contacto or "",
        "telefono": cliente.telefono or "",
        "ciudad": cliente.ciudad or "",
        "ruc_ci": getattr(cliente, "ruc_ci", "") or "",
        "razon_social": getattr(cliente, "razon_social", "") or "",
        "email": getattr(cliente, "email", "") or "",
        "total_pagado": total_pagado,
        "cantidad_pagos": len(cliente.ventas),
        "licencias": [
            {
                "codigo": l.codigo,
                "modelo": l.modelo,
                "plan": l.plan,
                "canon_mensual": round(l.canon_mensual or 0, 0),
                "saldo_pendiente": round(l.saldo_pendiente or 0, 0),
                "estado": l.estado,
                "vencimiento": l.fecha_vencimiento.isoformat(),
                "version_app": l.version_app or "-",
                "ultimo_heartbeat": l.ultimo_heartbeat.strftime("%Y-%m-%d %H:%M") if l.ultimo_heartbeat else "Sin conexión"
            }
            for l in cliente.licencias
        ],
        "ventas": [
            {
                "id": v.id,
                "fecha_venta": v.fecha_venta.isoformat(),
                "tipo_operacion": v.tipo_operacion,
                "plan": v.plan,
                "monto": round(v.monto, 0),
                "metodo_pago": v.metodo_pago,
                "notas": v.notas or ""
            }
            for v in sorted(cliente.ventas, key=lambda x: x.fecha_venta, reverse=True)
        ]
    }


@app.put("/api/clientes/{cliente_id}")
async def actualizar_datos_cliente(
    cliente_id: int,
    request: Request,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    cliente = db.query(Cliente).filter(Cliente.id == cliente_id).first()
    if not cliente:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")

    data = await request.json()
    if "telefono" in data:
        cliente.telefono = str(data.get("telefono") or "").strip()
    if "ciudad" in data:
        cliente.ciudad = str(data.get("ciudad") or "").strip()
    if "ruc_ci" in data:
        cliente.ruc_ci = str(data.get("ruc_ci") or "").strip()
    if "razon_social" in data:
        cliente.razon_social = str(data.get("razon_social") or "").strip()
    if "email" in data:
        cliente.email = str(data.get("email") or "").strip()

    registrar_auditoria(db, "CLIENTE", f"Actualizados datos de {cliente.nombre}")
    db.commit()
    return {"status": "ok", "mensaje": "Datos del cliente actualizados"}


@app.post("/api/ventas/rapida")
def registrar_venta_rapida(
    payload: VentaRapidaCreate,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db)
):
    hoy = date.today()
    fecha_op = payload.fecha_pago or hoy
    fecha_venc = fecha_op + timedelta(days=payload.dias_vigencia)
    canon = calcular_canon_efectivo(payload.canon_mensual, payload.monto, payload.dias_vigencia)

    cliente = db.query(Cliente).filter(
        Cliente.nombre.ilike(payload.cliente_nombre.strip()),
        Cliente.rubro == payload.rubro
    ).first()

    if not cliente:
        cliente = Cliente(
            nombre=payload.cliente_nombre.strip(),
            rubro=payload.rubro,
            telefono=payload.telefono,
            ciudad=payload.ciudad
        )
        db.add(cliente)
        db.commit()
        db.refresh(cliente)
    else:
        if payload.telefono:
            cliente.telefono = payload.telefono
        if payload.ciudad:
            cliente.ciudad = payload.ciudad

    venta = Venta(
        cliente_id=cliente.id,
        rubro=payload.rubro,
        modelo=payload.modelo,
        tipo_operacion=payload.tipo_operacion,
        plan=payload.plan,
        monto=payload.monto,
        moneda="PYG",
        metodo_pago=payload.metodo_pago,
        fecha_venta=fecha_op,
        fecha_vencimiento=fecha_venc,
        notas=payload.notas
    )
    db.add(venta)

    licencia = db.query(Licencia).filter(
        Licencia.cliente_id == cliente.id,
        Licencia.rubro == payload.rubro,
        Licencia.modelo == payload.modelo
    ).first()

    if payload.actualizar_licencia:
        if licencia and payload.tipo_operacion in ("renovacion", "upgrade", "soporte"):
            base_fecha = licencia.fecha_vencimiento if licencia.fecha_vencimiento > hoy else fecha_op
            licencia.fecha_vencimiento = base_fecha + timedelta(days=payload.dias_vigencia)
            licencia.plan = payload.plan
            licencia.monto_referencia = payload.monto
            licencia.canon_mensual = canon
            licencia.saldo_pendiente = payload.saldo_pendiente
            licencia.dias_ciclo = payload.dias_vigencia
            licencia.dias_gracia = payload.dias_gracia
            licencia.estado = "activa"
        elif not licencia:
            codigo = generar_codigo_licencia(payload.rubro, payload.modelo)
            licencia = Licencia(
                cliente_id=cliente.id,
                codigo=codigo,
                rubro=payload.rubro,
                modelo=payload.modelo,
                plan=payload.plan,
                monto_referencia=payload.monto,
                canon_mensual=canon,
                saldo_pendiente=payload.saldo_pendiente,
                dias_ciclo=payload.dias_vigencia,
                fecha_inicio=fecha_op,
                fecha_vencimiento=fecha_venc,
                dias_gracia=payload.dias_gracia,
                estado="activa",
                usuarios_limite=payload.usuarios_limite
            )
            db.add(licencia)
            db.flush()

    registrar_auditoria(
        db,
        "VENTA / ALTA",
        f"{cliente.nombre} · {payload.plan} · Gs. {int(payload.monto):,} ({fecha_op.isoformat()})"
    )
    db.commit()

    return {
        "status": "ok",
        "mensaje": "Venta registrada correctamente",
        "codigo_licencia": licencia.codigo if licencia else "SIN-LICENCIA",
        "vencimiento": licencia.fecha_vencimiento.isoformat() if licencia else fecha_venc.isoformat()
    }


@app.put("/api/ventas/{venta_id}")
def editar_venta(
    venta_id: int,
    payload: VentaUpdateRequest,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db)
):
    venta = db.query(Venta).filter(Venta.id == venta_id).first()
    if not venta:
        raise HTTPException(status_code=404, detail="Venta no encontrada")

    monto_anterior = int(venta.monto)
    venta.plan = payload.plan.strip()
    venta.monto = payload.monto
    venta.metodo_pago = payload.metodo_pago
    if payload.fecha_venta:
        venta.fecha_venta = payload.fecha_venta
    venta.notas = payload.notas

    registrar_auditoria(
        db,
        "EDICIÓN VENTA",
        f"ID #{venta.id} ({venta.cliente.nombre}): Gs. {monto_anterior:,} -> Gs. {int(payload.monto):,}"
    )
    db.commit()
    return {"status": "ok", "mensaje": "Movimiento actualizado"}


@app.delete("/api/ventas/{venta_id}")
def eliminar_venta(
    venta_id: int,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db)
):
    venta = db.query(Venta).filter(Venta.id == venta_id).first()
    if not venta:
        raise HTTPException(status_code=404, detail="Venta no encontrada")

    registrar_auditoria(
        db,
        "ANULACIÓN",
        f"Anulada venta #{venta.id} de {venta.cliente.nombre} por Gs. {int(venta.monto):,}"
    )
    db.delete(venta)
    db.commit()
    return {"status": "ok", "mensaje": "Movimiento eliminado"}


@app.post("/api/licencias/{licencia_id}/renovar")
def renovar_licencia_rapida(
    licencia_id: int,
    payload: LicenciaRenovarRequest,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db)
):
    lic = db.query(Licencia).filter(Licencia.id == licencia_id).first()
    if not lic:
        raise HTTPException(status_code=404, detail="Licencia no encontrada")

    hoy = date.today()
    fecha_op = payload.fecha_pago or hoy
    base_fecha = lic.fecha_vencimiento if lic.fecha_vencimiento > hoy else fecha_op
    nueva_fecha = base_fecha + timedelta(days=payload.dias_vigencia)
    plan_final = payload.plan.strip() if payload.plan and payload.plan.strip() else lic.plan
    canon = calcular_canon_efectivo(payload.canon_mensual, payload.monto, payload.dias_vigencia)

    lic.fecha_vencimiento = nueva_fecha
    lic.plan = plan_final
    lic.monto_referencia = payload.monto
    lic.canon_mensual = canon
    lic.saldo_pendiente = payload.saldo_pendiente
    lic.dias_ciclo = payload.dias_vigencia
    lic.estado = "por_vencer" if (nueva_fecha - hoy).days <= 15 else "activa"

    venta = Venta(
        cliente_id=lic.cliente_id,
        rubro=lic.rubro,
        modelo=lic.modelo,
        tipo_operacion="renovacion",
        plan=plan_final,
        monto=payload.monto,
        moneda="PYG",
        metodo_pago=payload.metodo_pago,
        fecha_venta=fecha_op,
        fecha_vencimiento=nueva_fecha,
        notas=f"Cobro/renovación licencia {lic.codigo} (+{payload.dias_vigencia} días)"
    )
    db.add(venta)
    registrar_auditoria(
        db,
        "RENOVACIÓN",
        f"{lic.cliente.nombre} ({lic.codigo}) +{payload.dias_vigencia}d · Gs. {int(payload.monto):,} ({fecha_op.isoformat()})"
    )
    db.commit()

    return {
        "status": "ok",
        "mensaje": f"Licencia {lic.codigo} renovada hasta {nueva_fecha.isoformat()}",
        "vencimiento": nueva_fecha.isoformat()
    }


@app.patch("/api/licencias/{licencia_id}/estado")
def cambiar_estado_licencia(
    licencia_id: int,
    payload: LicenciaEstadoRequest,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db)
):
    lic = db.query(Licencia).filter(Licencia.id == licencia_id).first()
    if not lic:
        raise HTTPException(status_code=404, detail="Licencia no encontrada")

    if payload.estado == "suspendida":
        lic.estado = "suspendida"
    else:
        lic.estado = "activa"
        recalcular_estados_licencias(db)

    registrar_auditoria(
        db,
        "ESTADO LICENCIA",
        f"{lic.cliente.nombre} ({lic.codigo}) -> {lic.estado.upper()}"
    )
    db.commit()
    return {"status": "ok", "estado": lic.estado}


@app.post("/api/licencias/{licencia_id}/recordatorio-enviado")
def marcar_recordatorio_enviado(
    licencia_id: int,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    lic = db.query(Licencia).filter(Licencia.id == licencia_id).first()
    if not lic:
        raise HTTPException(status_code=404, detail="Licencia no encontrada")
    registrar_auditoria(
        db,
        "RECORDATORIO WPP",
        f"{lic.cliente.nombre} ({lic.codigo}) · Vence {lic.fecha_vencimiento.isoformat()}",
    )
    db.commit()
    return {"status": "ok", "mensaje": "Recordatorio registrado en auditoría"}


@app.post("/api/licencias/heartbeat")
@app.post("/api/licencias/validar")
def validar_y_heartbeat_licencia(payload: LicenciaHeartbeatRequest, db: Session = Depends(get_db)):
    recalcular_estados_licencias(db)
    lic = db.query(Licencia).filter(Licencia.codigo == payload.codigo.strip()).first()
    if not lic:
        raise HTTPException(status_code=404, detail="Licencia no encontrada")

    lic.ultimo_heartbeat = _ahora_utc()
    if payload.equipo_id:
        lic.equipo_id = payload.equipo_id.strip()
    if payload.version_app:
        lic.version_app = payload.version_app.strip()
    db.commit()

    hoy = date.today()
    dias_restantes = (lic.fecha_vencimiento - hoy).days
    valida = lic.estado in ("activa", "por_vencer", "en_gracia")

    aviso = ""
    if lic.estado == "en_gracia":
        aviso = f"Licencia vencida en período de gracia. Regularizar pago de Gs. {int(lic.canon_mensual or lic.monto_referencia or 0):,}."
    elif lic.estado == "por_vencer":
        aviso = f"Tu licencia vence en {dias_restantes} días ({lic.fecha_vencimiento.isoformat()})."

    return {
        "valida": valida,
        "estado": lic.estado,
        "cliente": lic.cliente.nombre,
        "rubro": lic.rubro,
        "modelo": lic.modelo,
        "plan": lic.plan,
        "fecha_vencimiento": lic.fecha_vencimiento.isoformat(),
        "dias_restantes": dias_restantes,
        "usuarios_limite": lic.usuarios_limite,
        "aviso": aviso
    }


@app.delete("/api/admin/limpiar-todo")
def limpiar_base_para_produccion(
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db)
):
    db.query(Venta).delete()
    db.query(Licencia).delete()
    db.query(Cliente).delete()
    db.query(AuditoriaLog).delete()
    db.commit()
    return {"status": "ok", "mensaje": "Base limpiada. Listo para cargar clientes reales."}


# =====================================================================
# GESTIÓN COMERCIAL: PRESUPUESTOS PDF, HISTORIAL, PROSPECTOS Y UPGRADE
# =====================================================================

@app.get("/api/comercial/presupuestos")
def listar_presupuestos(_: str = Depends(requerir_acceso), db: Session = Depends(get_db)):
    rows = db.query(PresupuestoGuardado).order_by(PresupuestoGuardado.id.desc()).limit(20).all()
    return [
        {
            "id": r.id,
            "numero": r.numero,
            "cliente": r.cliente,
            "telefono": r.telefono or "",
            "plan": r.plan or "",
            "modelo": r.modelo or "SaaS",
            "ciclo": r.ciclo or "Mensual",
            "monto": int(r.monto or 0),
            "implementacion": int(r.implementacion or 0),
            "descuento": int(r.descuento or 0),
            "total": int(r.total or 0),
            "notas": r.notas or "",
            "fecha": r.creado_en.strftime("%Y-%m-%d") if r.creado_en else date.today().isoformat(),
        }
        for r in rows
    ]


@app.post("/api/comercial/presupuestos")
async def guardar_presupuesto(
    request: Request,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    data = await request.json()
    cliente = str(data.get("cliente") or "Cliente / Institución").strip()
    monto = _facturas_parse_int(data.get("monto") or 0)
    impl = _facturas_parse_int(data.get("implementacion") or 0)
    desc = _facturas_parse_int(data.get("descuento") or 0)
    total = max(0, monto + impl - desc)

    correlativo = db.query(PresupuestoGuardado).count() + 1
    numero = f"PRE-{date.today().year}-{correlativo:04d}"

    p = PresupuestoGuardado(
        numero=numero,
        cliente=cliente,
        telefono=str(data.get("telefono") or "").strip(),
        plan=str(data.get("plan") or "MEDYSIS").strip(),
        modelo=str(data.get("modelo") or "SaaS").strip(),
        ciclo=str(data.get("ciclo") or "Mensual").strip(),
        monto=monto,
        implementacion=impl,
        descuento=desc,
        total=total,
        notas=str(data.get("notas") or "").strip()[:255],
    )
    db.add(p)
    registrar_auditoria(db, "PRESUPUESTO", f"{numero} · {cliente} · {_facturas_format_gs(total)}")
    db.commit()
    db.refresh(p)
    return JSONResponse(status_code=201, content={"ok": True, "id": p.id, "numero": p.numero})


@app.post("/api/comercial/presupuesto-pdf")
async def generar_presupuesto_pdf(
    request: Request,
    _: str = Depends(requerir_acceso),
):
    data = await request.json()
    cliente = str(data.get("cliente") or "Cliente / Institución").strip()
    telefono = str(data.get("telefono") or "-").strip()
    plan = str(data.get("plan") or "MEDYSIS").strip()
    modelo = str(data.get("modelo") or "SaaS").strip()
    ciclo = str(data.get("ciclo") or "Mensual").strip()
    monto = _facturas_parse_int(data.get("monto") or 0)
    implementacion = _facturas_parse_int(data.get("implementacion") or 0)
    descuento = _facturas_parse_int(data.get("descuento") or 0)
    notas = str(data.get("notas") or "").strip()

    subtotal = max(0, monto + implementacion - descuento)
    validez = (date.today() + timedelta(days=15)).isoformat()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=1.6 * cm,
        rightMargin=1.6 * cm,
        topMargin=1.6 * cm,
        bottomMargin=1.6 * cm,
    )

    styles = getSampleStyleSheet()
    titulo = ParagraphStyle("PresTitulo", parent=styles["Heading1"], fontSize=16, textColor=colors.HexColor("#0f172a"), spaceAfter=4)
    sub = ParagraphStyle("PresSub", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#475569"), spaceAfter=12)
    sec = ParagraphStyle("PresSec", parent=styles["Heading2"], fontSize=11, textColor=colors.HexColor("#1e293b"), spaceBefore=10, spaceAfter=6)
    normal = ParagraphStyle("PresNorm", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#0f172a"), leading=13)

    elementos = []
    logo_path = os.path.join(BASE_DIR, EMPRESA_LOGO.lstrip("/")) if EMPRESA_LOGO else ""
    if logo_path and os.path.exists(logo_path):
        try:
            elementos.append(RLImage(logo_path, width=2.2 * cm, height=2.2 * cm))
            elementos.append(Spacer(1, 6))
        except Exception:
            pass

    elementos.append(Paragraph(f"PRESUPUESTO DE SOFTWARE — {escape(EMPRESA_NOMBRE)}", titulo))
    elementos.append(
        Paragraph(
            f"RUC: <b>{escape(EMPRESA_RUC)}</b> &nbsp;|&nbsp; Fecha: <b>{date.today().isoformat()}</b> &nbsp;|&nbsp; Válido hasta: <b>{validez}</b>",
            sub,
        )
    )

    datos_cliente = [
        ["Cliente / Institución", escape(cliente), "WhatsApp / Tel.", escape(telefono or "-")],
        ["Plan / Solución", escape(plan), "Modalidad / Ciclo", f"{escape(modelo)} · {escape(ciclo)}"],
    ]
    t_cli = Table(datos_cliente, colWidths=[3.4 * cm, 5.8 * cm, 3.4 * cm, 5.2 * cm])
    t_cli.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f5f9")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#f1f5f9")),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elementos.append(t_cli)
    elementos.append(Spacer(1, 10))

    elementos.append(Paragraph("Detalle de la Propuesta", sec))
    filas_conceptos = [
        ["Concepto", "Detalle", "Importe"],
        [f"Licencia / Plan ({escape(ciclo)})", f"{escape(plan)} ({escape(modelo)})", _facturas_format_gs(monto)],
    ]
    if implementacion > 0:
        filas_conceptos.append(["Implementación / Puesta en marcha", "Configuración inicial y capacitación", _facturas_format_gs(implementacion)])
    if descuento > 0:
        filas_conceptos.append(["Bonificación / Descuento", "Ajuste comercial aplicado", f"- {_facturas_format_gs(descuento)}"])
    filas_conceptos.append(["TOTAL ESTIMADO", "", _facturas_format_gs(subtotal)])

    t_det = Table(filas_conceptos, colWidths=[6.5 * cm, 7.5 * cm, 3.8 * cm])
    t_det.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("ALIGN", (2, 1), (2, -1), "RIGHT"),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f1f5f9")),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elementos.append(t_det)

    if notas:
        elementos.append(Spacer(1, 10))
        elementos.append(Paragraph("Observaciones", sec))
        elementos.append(Paragraph(escape(notas), normal))

    if ALIAS_PAGO:
        elementos.append(Spacer(1, 10))
        elementos.append(Paragraph(f"Datos de pago / Alias: <b>{escape(ALIAS_PAGO)}</b>", normal))

    doc.build(elementos)
    buffer.seek(0)

    nombre_archivo = f"Presupuesto_{re.sub(r'[^A-Za-z0-9_-]+', '_', cliente) or 'MEDYSIS'}_{date.today().isoformat()}.pdf"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={nombre_archivo}"},
    )


@app.get("/api/comercial/resumen")
def resumen_comercial(_: str = Depends(requerir_acceso), db: Session = Depends(get_db)):
    hoy = date.today()
    prospectos = db.query(Prospecto).order_by(Prospecto.id.desc()).all()
    licencias = db.query(Licencia).all()

    pipeline_activo = sum(
        int(p.monto_estimado or 0)
        for p in prospectos
        if p.etapa in ("nuevo", "demo", "negociando")
    )

    oportunidades_upgrade = []
    for l in licencias:
        if l.estado == "suspendida":
            continue
        dias_rest = (l.fecha_vencimiento - hoy).days
        if dias_rest <= 15 or (l.dias_ciclo or 30) <= 30:
            oportunidades_upgrade.append({
                "licencia_id": l.id,
                "cliente_id": l.cliente_id,
                "cliente": l.cliente.nombre,
                "telefono": l.cliente.telefono or "",
                "codigo": l.codigo,
                "plan": l.plan,
                "modelo": l.modelo,
                "dias_restantes": dias_rest,
                "canon_mensual": int(round(l.canon_mensual or l.monto_referencia or 0)),
                "motivo": "Por vencer / renovar" if dias_rest <= 15 else "Ciclo mensual (upsell anual/plan)",
            })

    return {
        "pipeline_activo": pipeline_activo,
        "total_prospectos": len(prospectos),
        "prospectos": [
            {
                "id": p.id,
                "nombre": p.nombre,
                "rubro": p.rubro,
                "modelo": p.modelo,
                "plan_interes": p.plan_interes or "",
                "monto_estimado": int(p.monto_estimado or 0),
                "telefono": p.telefono or "",
                "etapa": p.etapa,
                "proximo_seguimiento": p.proximo_seguimiento or "",
                "notas": p.notas or "",
            }
            for p in prospectos
        ],
        "oportunidades_upgrade": oportunidades_upgrade[:8],
    }


@app.post("/api/comercial/prospectos")
async def crear_prospecto(
    request: Request,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    data = await request.json()
    nombre = str(data.get("nombre") or "").strip()
    if not nombre:
        return JSONResponse(status_code=400, content={"error": "Ingresá el nombre del prospecto"})

    p = Prospecto(
        nombre=nombre,
        rubro=str(data.get("rubro") or "clinicas").strip(),
        modelo=str(data.get("modelo") or "saas").strip(),
        plan_interes=str(data.get("plan_interes") or "").strip(),
        monto_estimado=_facturas_parse_int(data.get("monto_estimado")),
        telefono=str(data.get("telefono") or "").strip(),
        etapa=str(data.get("etapa") or "nuevo").strip(),
        proximo_seguimiento=str(data.get("proximo_seguimiento") or "").strip(),
        notas=str(data.get("notas") or "").strip()[:255],
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return JSONResponse(status_code=201, content={"ok": True, "id": p.id})


@app.patch("/api/comercial/prospectos/{pid}")
async def actualizar_prospecto(
    pid: int,
    request: Request,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    p = db.query(Prospecto).filter(Prospecto.id == pid).first()
    if not p:
        raise HTTPException(status_code=404, detail="Prospecto no encontrado")
    data = await request.json()
    if "etapa" in data and data["etapa"]:
        p.etapa = str(data["etapa"]).strip()
    if "proximo_seguimiento" in data:
        p.proximo_seguimiento = str(data["proximo_seguimiento"] or "").strip()
    if "notas" in data:
        p.notas = str(data["notas"] or "").strip()[:255]
    db.commit()
    return {"ok": True}


@app.delete("/api/comercial/prospectos/{pid}")
def eliminar_prospecto(pid: int, _: str = Depends(requerir_acceso), db: Session = Depends(get_db)):
    p = db.query(Prospecto).filter(Prospecto.id == pid).first()
    if not p:
        raise HTTPException(status_code=404, detail="Prospecto no encontrado")
    db.delete(p)
    db.commit()
    return {"ok": True}


# =====================================================================
# FACTURACIÓN ELECTRÓNICA (MODO EJEMPLO / CONECTOR CONFIGURABLE)
# =====================================================================

def _procesar_emision_factura(request: Request, data: dict, db: Session):
    cliente_nombre = str(data.get("cliente_nombre") or "Cliente de Prueba").strip()
    ruc_ci = str(data.get("ruc_ci") or "80012345-6").strip()
    telefono = str(data.get("telefono") or "").strip()
    email = str(data.get("email") or "").strip()
    concepto = str(data.get("concepto") or "Renovación / Licencia MEDYSIS").strip()
    monto = _facturas_parse_int(data.get("monto") or 0)
    registrar_en_iva = bool(data.get("registrar_en_iva", True))

    if monto <= 0:
        return JSONResponse(status_code=400, content={"error": "El monto debe ser mayor a 0"})

    cli = db.query(Cliente).filter(Cliente.nombre.ilike(cliente_nombre)).first()
    if cli:
        if ruc_ci:
            cli.ruc_ci = ruc_ci
        if not cli.razon_social:
            cli.razon_social = cliente_nombre
        if email:
            cli.email = email
        if telefono and not cli.telefono:
            cli.telefono = telefono

    g10 = monto
    g5 = 0
    ex = 0
    iva_10 = round(g10 / 11)
    iva_5 = 0
    fecha_hoy = date.today().isoformat()

    modo_real = FACTURACION_MODO in ("sandbox", "produccion") and bool(FACTURACION_API_URL)
    nro_factura_sim = f"001-001-{random.randint(1000000, 9999999)}"
    cdc_sim = "".join(random.choices(string.digits, k=44))
    etiqueta_obs = "[SIFEN-API]" if modo_real else "[EJEMPLO SIFEN]"

    if registrar_en_iva:
        u = _facturas_usuario_actual(request, db)
        comp = FacturaComprobante(
            usuario_id=u.id,
            tipo="venta",
            fecha=fecha_hoy,
            entidad=cliente_nombre,
            ruc=ruc_ci,
            nro_factura=nro_factura_sim,
            gravada_10=g10,
            gravada_5=g5,
            exenta=ex,
            iva_10=iva_10,
            iva_5=iva_5,
            total=monto,
            observacion=f"{etiqueta_obs} {concepto}"[:250],
            imagen="",
        )
        db.add(comp)

    registrar_auditoria(
        db,
        "FACTURA ELECTRÓNICA (EJEMPLO)" if not modo_real else f"FACTURA {FACTURACION_MODO.upper()}",
        f"{cliente_nombre} ({ruc_ci}) · {nro_factura_sim} · {_facturas_format_gs(monto)}",
    )
    db.commit()

    tel_limpio = "".join(ch for ch in telefono if ch.isdigit())
    if len(tel_limpio) == 10 and tel_limpio.startswith("0"):
        tel_limpio = "595" + tel_limpio[1:]
    elif len(tel_limpio) == 9 and tel_limpio.startswith("9"):
        tel_limpio = "595" + tel_limpio

    texto_wa = (
        f"Comprobante Electrónico ({'API' if modo_real else 'Ejemplo'})\n"
        f"{EMPRESA_NOMBRE} (RUC: {EMPRESA_RUC})\n"
        f"Cliente: {cliente_nombre} (RUC/CI: {ruc_ci})\n"
        f"N.º Factura: {nro_factura_sim}\n"
        f"CDC: {cdc_sim}\n"
        f"Concepto: {concepto}\n"
        f"Total: {_facturas_format_gs(monto)} (IVA 10%: {_facturas_format_gs(iva_10)})"
    )
    codificado = urllib.parse.quote(texto_wa)
    wa_url = f"https://wa.me/{tel_limpio}?text={codificado}" if tel_limpio else f"https://wa.me/?text={codificado}"

    return {
        "ok": True,
        "modo": FACTURACION_MODO if modo_real else "ejemplo_simulado",
        "comprobante": {
            "fecha": fecha_hoy,
            "emisor": EMPRESA_NOMBRE,
            "ruc_emisor": EMPRESA_RUC,
            "cliente": cliente_nombre,
            "ruc_ci": ruc_ci,
            "nro_factura": nro_factura_sim,
            "cdc": cdc_sim,
            "concepto": concepto,
            "total": monto,
            "iva_10": iva_10,
            "registrado_en_iva": registrar_en_iva,
            "whatsapp_url": wa_url,
            "texto_whatsapp": texto_wa,
        },
    }


@app.post("/api/facturacion-electronica/emitir")
async def emitir_factura_electronica(
    request: Request,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    data = await request.json()
    return _procesar_emision_factura(request, data, db)


@app.post("/api/facturacion-electronica/emitir-ejemplo")
async def emitir_factura_electronica_ejemplo(
    request: Request,
    _: str = Depends(requerir_acceso),
    db: Session = Depends(get_db),
):
    data = await request.json()
    return _procesar_emision_factura(request, data, db)


# =====================================================================
# MÓDULO INTEGRADO: CONTROL DE FACTURAS & IVA (/facturas)
# =====================================================================

def _facturas_format_gs(valor: int) -> str:
    return f"Gs. {int(round(valor)):,}".replace(",", ".")


def _facturas_parse_int(val) -> int:
    if val is None or val == "":
        return 0
    if isinstance(val, (int, float)):
        return int(round(val))
    limpio = str(val).replace(".", "").replace(",", "").strip()
    return int(limpio) if limpio.isdigit() else 0


def _facturas_extraer_json(texto: str) -> dict:
    texto = texto.strip()
    bloque = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", texto, re.DOTALL)
    if bloque:
        texto = bloque.group(1)
    else:
        inicio = texto.find("{")
        fin = texto.rfind("}")
        if inicio != -1 and fin != -1:
            texto = texto[inicio : fin + 1]
    return json.loads(texto)


def _facturas_preparar_ia(raw_bytes: bytes, filename: str, mimetype: str):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".pdf" or mimetype == "application/pdf":
        return raw_bytes, "application/pdf"

    if ext in (".heic", ".heif") and not HEIF_SOPORTADO:
        raise ValueError("El formato HEIC no es compatible en este servidor; subí la foto en JPG o PDF.")

    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "P", "LA"):
        fondo = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        fondo.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
        img = fondo
    else:
        img = img.convert("RGB")

    img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85, optimize=True)
    return out.getvalue(), "image/jpeg"


def _facturas_leer_claude(raw_bytes: bytes, mime_type: str, prompt: str):
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    b64_data = base64.standard_b64encode(raw_bytes).decode("utf-8")
    media_block = (
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64_data}}
        if mime_type == "application/pdf"
        else {"type": "image", "source": {"type": "base64", "media_type": mime_type, "data": b64_data}}
    )
    errores = []
    for modelo in CLAUDE_CANDIDATES:
        try:
            msg = client.messages.create(
                model=modelo,
                max_tokens=1024,
                messages=[{"role": "user", "content": [media_block, {"type": "text", "text": prompt}]}],
            )
            return _facturas_extraer_json(msg.content[0].text), modelo
        except Exception as e:
            errores.append(f"{modelo}: {e}")
    raise RuntimeError(" | ".join(errores))


def _facturas_leer_gemini(raw_bytes: bytes, mime_type: str, prompt: str):
    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[types.Part.from_bytes(data=raw_bytes, mime_type=mime_type), prompt],
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.1),
    )
    return _facturas_extraer_json(response.text)


def _facturas_guardar_archivo(raw_bytes: bytes, filename: str, mimetype: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    base_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    if ext == ".pdf" or mimetype == "application/pdf":
        nombre = f"{base_name}.pdf"
        with open(os.path.join(UPLOAD_FACTURAS_DIR, nombre), "wb") as f:
            f.write(raw_bytes)
        return nombre

    if ext in (".heic", ".heif") and not HEIF_SOPORTADO:
        raise ValueError("El formato HEIC no es compatible en este servidor; subí la foto en JPG o PDF.")

    nombre = f"{base_name}.jpg"
    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "P", "LA"):
        fondo = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        fondo.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
        img = fondo
    else:
        img = img.convert("RGB")

    img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    img.save(os.path.join(UPLOAD_FACTURAS_DIR, nombre), "JPEG", quality=82, optimize=True)
    return nombre


def _facturas_obtener_resumen_y_lista(db: Session, usuario_id: int, mes: Optional[str] = None, tipo: str = "todos"):
    q = db.query(FacturaComprobante).filter(FacturaComprobante.usuario_id == usuario_id)
    q_kpi = db.query(FacturaComprobante).filter(FacturaComprobante.usuario_id == usuario_id)

    if mes:
        q = q.filter(FacturaComprobante.fecha.startswith(mes))
        q_kpi = q_kpi.filter(FacturaComprobante.fecha.startswith(mes))
    if tipo in ("compra", "venta"):
        q = q.filter(FacturaComprobante.tipo == tipo)

    rows_obj = q.order_by(FacturaComprobante.fecha.desc(), FacturaComprobante.id.desc()).all()
    all_obj = q_kpi.all()

    rows = [
        {
            "id": r.id,
            "usuario_id": r.usuario_id,
            "tipo": r.tipo,
            "fecha": r.fecha,
            "entidad": r.entidad,
            "ruc": r.ruc or "",
            "nro_factura": r.nro_factura or "",
            "gravada_10": r.gravada_10 or 0,
            "gravada_5": r.gravada_5 or 0,
            "exenta": r.exenta or 0,
            "iva_10": r.iva_10 or 0,
            "iva_5": r.iva_5 or 0,
            "total": r.total or 0,
            "observacion": r.observacion or "",
            "imagen": r.imagen or "",
        }
        for r in rows_obj
    ]

    compras = [r for r in all_obj if r.tipo == "compra"]
    ventas = [r for r in all_obj if r.tipo == "venta"]

    total_compras = sum(r.total or 0 for r in compras)
    total_ventas = sum(r.total or 0 for r in ventas)
    iva_compras_10 = sum(r.iva_10 or 0 for r in compras)
    iva_compras_5 = sum(r.iva_5 or 0 for r in compras)
    credito_fiscal = iva_compras_10 + iva_compras_5

    iva_ventas_10 = sum(r.iva_10 or 0 for r in ventas)
    iva_ventas_5 = sum(r.iva_5 or 0 for r in ventas)
    debito_fiscal = iva_ventas_10 + iva_ventas_5

    resumen = {
        "total_compras": total_compras,
        "total_ventas": total_ventas,
        "balance_neto": total_ventas - total_compras,
        "cant_compras": len(compras),
        "cant_ventas": len(ventas),
        "iva_compras_10": iva_compras_10,
        "iva_compras_5": iva_compras_5,
        "credito_fiscal": credito_fiscal,
        "iva_ventas_10": iva_ventas_10,
        "iva_ventas_5": iva_ventas_5,
        "debito_fiscal": debito_fiscal,
        "saldo_iva": debito_fiscal - credito_fiscal,
    }
    return rows, resumen


def _facturas_usuario_actual(request: Request, db: Session) -> FacturaUsuario:
    ses_fac = _sesion_facturas_valida(request)
    if ses_fac and ses_fac.get("uid"):
        u = db.query(FacturaUsuario).filter(FacturaUsuario.id == int(ses_fac["uid"])).first()
        if u:
            return u

    usuario_medysis = _sesion_valida(request)
    if usuario_medysis:
        uname = usuario_medysis.strip().lower()
        u = db.query(FacturaUsuario).filter(FacturaUsuario.username == uname).first()
        if not u:
            u = FacturaUsuario(
                username=uname,
                nombre=EMPRESA_NOMBRE,
                password_hash=generate_password_hash(ADMIN_PASSWORD),
                es_admin=1,
            )
            db.add(u)
            db.commit()
            db.refresh(u)
        return u

    raise HTTPException(status_code=401, detail="Debes iniciar sesión en Facturas")


@app.get("/facturas/login", response_class=HTMLResponse)
def vista_facturas_login(request: Request, db: Session = Depends(get_db)):
    try:
        _facturas_usuario_actual(request, db)
        return RedirectResponse(url="/facturas", status_code=302)
    except HTTPException:
        pass
    return HTMLResponse(
        """
        <!DOCTYPE html>
        <html lang="es">
        <head>
          <meta charset="UTF-8" />
          <meta name="viewport" content="width=device-width, initial-scale=1.0" />
          <title>Ingresar — Control de Facturas</title>
          <style>
            body { margin:0; background:#0b0f19; color:#f1f5f9; font-family:system-ui,sans-serif; display:flex; align-items:center; justify-content:center; min-height:100vh; padding:16px; }
            .card { background:#111827; border:1px solid #1f2937; border-radius:12px; padding:24px; width:100%; max-width:360px; }
            h1 { margin:0 0 6px 0; font-size:1.2rem; }
            p { margin:0 0 18px 0; color:#94a3b8; font-size:0.85rem; }
            label { display:block; font-size:0.8rem; color:#94a3b8; margin-bottom:4px; }
            input { width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px; border:1px solid #334155; background:#0b0f19; color:#f8fafc; margin-bottom:12px; }
            button { width:100%; padding:10px; border:none; border-radius:8px; background:#0284c7; color:#ffffff; font-weight:600; cursor:pointer; }
            button:hover { background:#0369a1; }
          </style>
        </head>
        <body>
          <form class="card" method="post" action="/facturas/login">
            <h1>Control de Facturas</h1>
            <p>Ingresá con tu usuario creado en Facturas</p>
            <label>Usuario</label>
            <input type="text" name="username" required autofocus />
            <label>Contraseña</label>
            <input type="password" name="password" required />
            <button type="submit">Entrar a Facturas</button>
          </form>
        </body>
        </html>
        """
    )


@app.post("/facturas/login")
def procesar_facturas_login(
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    uname = username.strip().lower()
    u = db.query(FacturaUsuario).filter(FacturaUsuario.username == uname).first()
    if not u or not check_password_hash(u.password_hash, password):
        return HTMLResponse(
            "<p style='font-family:sans-serif;padding:24px;background:#0b0f19;color:#fca5a5;'>Usuario o contraseña incorrectos. <a href='/facturas/login' style='color:#38bdf8;'>Volver</a></p>",
            status_code=401,
        )
    resp = RedirectResponse(url="/facturas", status_code=302)
    resp.set_cookie(
        key=FACTURAS_COOKIE_NAME,
        value=_crear_token_facturas(u.id, u.username),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
        path="/",
    )
    return resp


@app.get("/facturas/logout")
def cerrar_sesion_facturas():
    resp = RedirectResponse(url="/facturas/login", status_code=302)
    resp.delete_cookie(key=FACTURAS_COOKIE_NAME, path="/")
    return resp


@app.get("/facturas", response_class=HTMLResponse)
def vista_facturas(request: Request, db: Session = Depends(get_db)):
    try:
        u = _facturas_usuario_actual(request, db)
    except HTTPException:
        return RedirectResponse(url="/facturas/login", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="facturas/index.html",
        context={"usuario_nombre": u.nombre, "es_admin": bool(u.es_admin)},
    )


@app.get("/facturas/uploads/{filename}")
def ver_archivo_factura(request: Request, filename: str, db: Session = Depends(get_db)):
    u = _facturas_usuario_actual(request, db)
    safe_name = os.path.basename(filename)
    row = (
        db.query(FacturaComprobante)
        .filter(FacturaComprobante.imagen == safe_name, FacturaComprobante.usuario_id == u.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=403, detail="No autorizado")

    ruta = os.path.join(UPLOAD_FACTURAS_DIR, safe_name)
    if not os.path.exists(ruta):
        raise HTTPException(status_code=404, detail="Archivo no encontrado")

    media = "application/pdf" if safe_name.lower().endswith(".pdf") else "image/jpeg"
    with open(ruta, "rb") as f:
        return Response(content=f.read(), media_type=media)


@app.get("/api/facturas/usuarios")
def listar_usuarios_facturas(request: Request, db: Session = Depends(get_db)):
    u = _facturas_usuario_actual(request, db)
    if not u.es_admin:
        raise HTTPException(status_code=403, detail="Acceso solo para administrador")
    rows = db.query(FacturaUsuario).order_by(FacturaUsuario.id.asc()).all()
    return {
        "usuarios": [
            {
                "id": r.id,
                "username": r.username,
                "nombre": r.nombre,
                "es_admin": r.es_admin,
                "creado_en": r.creado_en.isoformat() if r.creado_en else "",
            }
            for r in rows
        ]
    }


@app.post("/api/facturas/usuarios")
async def crear_usuario_facturas(request: Request, db: Session = Depends(get_db)):
    u = _facturas_usuario_actual(request, db)
    if not u.es_admin:
        raise HTTPException(status_code=403, detail="Acceso solo para administrador")

    data = await request.json()
    username = str(data.get("username") or "").strip().lower()
    nombre = str(data.get("nombre") or "").strip()
    password = str(data.get("password") or "").strip()
    es_admin = 1 if data.get("es_admin") else 0

    if not username or not nombre or len(password) < 4:
        return JSONResponse(status_code=400, content={"error": "Completá nombre, usuario y contraseña (mín. 4 caracteres)"})

    if db.query(FacturaUsuario).filter(FacturaUsuario.username == username).first():
        return JSONResponse(status_code=400, content={"error": "Ese nombre de usuario ya existe"})

    db.add(
        FacturaUsuario(
            username=username,
            nombre=nombre,
            password_hash=generate_password_hash(password),
            es_admin=es_admin,
        )
    )
    db.commit()
    return JSONResponse(status_code=201, content={"ok": True})


@app.delete("/api/facturas/usuarios/{uid}")
def eliminar_usuario_facturas(uid: int, request: Request, db: Session = Depends(get_db)):
    actual = _facturas_usuario_actual(request, db)
    if not actual.es_admin:
        raise HTTPException(status_code=403, detail="Acceso solo para administrador")
    if uid == actual.id:
        return JSONResponse(status_code=400, content={"error": "No podés eliminar tu propio usuario"})

    comps = db.query(FacturaComprobante).filter(FacturaComprobante.usuario_id == uid).all()
    for c in comps:
        if c.imagen:
            ruta = os.path.join(UPLOAD_FACTURAS_DIR, os.path.basename(c.imagen))
            if os.path.exists(ruta):
                os.remove(ruta)
    db.query(FacturaComprobante).filter(FacturaComprobante.usuario_id == uid).delete()
    db.query(FacturaUsuario).filter(FacturaUsuario.id == uid).delete()
    db.commit()
    return {"ok": True}


@app.post("/api/facturas/leer-factura")
async def leer_factura_endpoint(
    request: Request,
    archivo: UploadFile = File(...),
    tipo: str = Form("compra"),
    db: Session = Depends(get_db),
):
    _facturas_usuario_actual(request, db)
    if not ANTHROPIC_API_KEY and not GEMINI_API_KEY:
        return JSONResponse(status_code=500, content={"error": "Falta configurar ANTHROPIC_API_KEY o GEMINI_API_KEY"})

    raw = await archivo.read()
    if not raw:
        return JSONResponse(status_code=400, content={"error": "Archivo vacío"})

    try:
        raw_bytes, mime_type = _facturas_preparar_ia(raw, archivo.filename or "", archivo.content_type or "")
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": f"No se pudo procesar la imagen: {e}"})

    rol_entidad = (
        "el EMISOR / PROVEEDOR (quien vende)"
        if tipo.strip().lower() == "compra"
        else "el CLIENTE / RECEPTOR (a quien se facturó)"
    )

    prompt = f"""
    Sos un asistente contable experto en facturas de Paraguay (DNIT / SIFEN / facturas físicas y electrónicas).
    Analizá el comprobante adjunto y devolvé ÚNICAMENTE un objeto JSON válido (sin texto adicional) con estas claves exactas:
    {{
      "fecha": "YYYY-MM-DD (si no se ve, cadena vacía)",
      "entidad": "Nombre o Razón Social de {rol_entidad}",
      "ruc": "RUC de {rol_entidad} (ej: 80012345-6)",
      "nro_factura": "Número de factura (ej: 001-001-0001234)",
      "gravada_10": 0,
      "gravada_5": 0,
      "exenta": 0,
      "observacion": "Resumen corto del concepto o productos principales (máx. 60 caracteres)"
    }}
    Reglas:
- Los montos gravada_10, gravada_5 y exenta deben ser números enteros en Guaraníes (sin puntos ni símbolos).
- En Paraguay, gravada_10 es el subtotal de la columna 10% (IVA incluido), gravada_5 es el subtotal de la columna 5% (IVA incluido), y exenta es el subtotal de la columna Exentas.
- Si la factura solo muestra un total general con IVA 10% sin discriminar, colocá ese total en gravada_10.
- No inventes datos que no estén en el documento.
    """

    datos = None
    motor_usado = ""
    ultimo_error = ""

    if ANTHROPIC_API_KEY:
        try:
            datos, modelo_usado = _facturas_leer_claude(raw_bytes, mime_type, prompt)
            motor_usado = f"Claude ({modelo_usado})"
        except Exception as e:
            ultimo_error = f"Claude: {e}"

    if datos is None and GEMINI_API_KEY:
        try:
            datos = _facturas_leer_gemini(raw_bytes, mime_type, prompt)
            motor_usado = "Gemini (gemini-2.5-flash)"
        except Exception as e:
            ultimo_error = f"{ultimo_error} | Gemini: {e}".strip(" |")

    if datos is None:
        return JSONResponse(status_code=500, content={"error": f"No se pudo leer el comprobante ({ultimo_error})"})

    return {
        "ok": True,
        "motor": motor_usado,
        "datos": {
            "fecha": str(datos.get("fecha") or "").strip(),
            "entidad": str(datos.get("entidad") or "").strip(),
            "ruc": str(datos.get("ruc") or "").strip(),
            "nro_factura": str(datos.get("nro_factura") or "").strip(),
            "gravada_10": _facturas_parse_int(datos.get("gravada_10")),
            "gravada_5": _facturas_parse_int(datos.get("gravada_5")),
            "exenta": _facturas_parse_int(datos.get("exenta")),
            "observacion": str(datos.get("observacion") or "").strip(),
        },
    }


@app.get("/api/facturas/comprobantes")
def listar_comprobantes_facturas(
    request: Request,
    mes: Optional[str] = "",
    tipo: Optional[str] = "todos",
    db: Session = Depends(get_db),
):
    u = _facturas_usuario_actual(request, db)
    rows, resumen = _facturas_obtener_resumen_y_lista(db, u.id, (mes or "").strip() or None, (tipo or "todos").strip())
    return {"comprobantes": rows, "resumen": resumen}


@app.post("/api/facturas/comprobantes")
async def crear_comprobante_facturas(
    request: Request,
    tipo: str = Form("compra"),
    fecha: str = Form(""),
    entidad: str = Form(""),
    ruc: str = Form(""),
    nro_factura: str = Form(""),
    gravada_10: str = Form("0"),
    gravada_5: str = Form("0"),
    exenta: str = Form("0"),
    observacion: str = Form(""),
    imagen: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
):
    u = _facturas_usuario_actual(request, db)
    tipo_clean = tipo.strip().lower()
    if tipo_clean not in ("compra", "venta"):
        return JSONResponse(status_code=400, content={"error": "Tipo inválido"})

    fecha_clean = fecha.strip() or datetime.now().strftime("%Y-%m-%d")
    entidad_clean = entidad.strip()
    if not entidad_clean:
        return JSONResponse(status_code=400, content={"error": "Ingresá el proveedor o cliente"})

    g10 = _facturas_parse_int(gravada_10)
    g5 = _facturas_parse_int(gravada_5)
    ex = _facturas_parse_int(exenta)
    total = g10 + g5 + ex
    if total <= 0:
        return JSONResponse(status_code=400, content={"error": "El monto total debe ser mayor a 0"})

    iva_10 = round(g10 / 11) if g10 > 0 else 0
    iva_5 = round(g5 / 21) if g5 > 0 else 0

    archivo_nombre = ""
    if imagen and imagen.filename:
        try:
            raw = await imagen.read()
            archivo_nombre = _facturas_guardar_archivo(raw, imagen.filename, imagen.content_type or "")
        except Exception as e:
            return JSONResponse(status_code=400, content={"error": f"No se pudo procesar el archivo: {e}"})

    comp = FacturaComprobante(
        usuario_id=u.id,
        tipo=tipo_clean,
        fecha=fecha_clean,
        entidad=entidad_clean,
        ruc=ruc.strip(),
        nro_factura=nro_factura.strip(),
        gravada_10=g10,
        gravada_5=g5,
        exenta=ex,
        iva_10=iva_10,
        iva_5=iva_5,
        total=total,
        observacion=observacion.strip(),
        imagen=archivo_nombre,
    )
    db.add(comp)
    db.commit()
    db.refresh(comp)
    return JSONResponse(status_code=201, content={"ok": True, "id": comp.id})


@app.delete("/api/facturas/comprobantes/{comp_id}")
def eliminar_comprobante_facturas(comp_id: int, request: Request, db: Session = Depends(get_db)):
    u = _facturas_usuario_actual(request, db)
    row = (
        db.query(FacturaComprobante)
        .filter(FacturaComprobante.id == comp_id, FacturaComprobante.usuario_id == u.id)
        .first()
    )
    if not row:
        return JSONResponse(status_code=404, content={"error": "No encontrado"})
    if row.imagen:
        ruta = os.path.join(UPLOAD_FACTURAS_DIR, os.path.basename(row.imagen))
        if os.path.exists(ruta):
            os.remove(ruta)
    db.delete(row)
    db.commit()
    return {"ok": True}


@app.get("/facturas/exportar-pdf")
def exportar_pdf_facturas(
    request: Request,
    mes: Optional[str] = "",
    tipo: Optional[str] = "todos",
    db: Session = Depends(get_db),
):
    u = _facturas_usuario_actual(request, db)
    mes_clean = (mes or "").strip()
    tipo_clean = (tipo or "todos").strip()
    rows, resumen = _facturas_obtener_resumen_y_lista(db, u.id, mes_clean or None, tipo_clean)
    rows_ordenados = sorted(rows, key=lambda x: (x["fecha"], x["id"]))

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=1.5 * cm,
        bottomMargin=1.5 * cm,
    )

    styles = getSampleStyleSheet()
    titulo_style = ParagraphStyle("Titulo", parent=styles["Heading1"], fontSize=16, textColor=colors.HexColor("#0f172a"), spaceAfter=4)
    sub_style = ParagraphStyle("Sub", parent=styles["Normal"], fontSize=9.5, textColor=colors.HexColor("#475569"), spaceAfter=12)
    seccion_style = ParagraphStyle("Seccion", parent=styles["Heading2"], fontSize=12, textColor=colors.HexColor("#1e293b"), spaceBefore=12, spaceAfter=6)
    celda_style = ParagraphStyle("Celda", parent=styles["Normal"], fontSize=8, leading=10)

    elementos = []
    periodo_txt = mes_clean if mes_clean else "Histórico completo"
    filtro_txt = {"todos": "Compras y Ventas", "compra": "Solo Compras", "venta": "Solo Ventas"}.get(tipo_clean, "Todos")

    elementos.append(Paragraph(f"Reporte de Comprobantes e IVA — {escape(u.nombre)}", titulo_style))
    elementos.append(
        Paragraph(
            f"Período: <b>{escape(periodo_txt)}</b> &nbsp;|&nbsp; Filtro: <b>{escape(filtro_txt)}</b> &nbsp;|&nbsp; Generado: {datetime.now().strftime('%d/%m/%Y %H:%M')}",
            sub_style,
        )
    )

    saldo_label = "IVA a Pagar" if resumen["saldo_iva"] >= 0 else "Saldo IVA a Favor"
    resumen_data = [
        ["Concepto", "Monto", "Detalle IVA", "Monto IVA"],
        ["Total Ventas", _facturas_format_gs(resumen["total_ventas"]), "Débito Fiscal (10% + 5%)", _facturas_format_gs(resumen["debito_fiscal"])],
        ["Total Compras", _facturas_format_gs(resumen["total_compras"]), "Crédito Fiscal (10% + 5%)", _facturas_format_gs(resumen["credito_fiscal"])],
        ["Balance Neto (Ventas - Compras)", _facturas_format_gs(resumen["balance_neto"]), saldo_label, _facturas_format_gs(abs(resumen["saldo_iva"]))],
    ]
    t_resumen = Table(resumen_data, colWidths=[5.2 * cm, 3.8 * cm, 5.2 * cm, 3.8 * cm])
    t_resumen.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BACKGROUND", (0, 3), (-1, 3), colors.HexColor("#f1f5f9")),
                ("FONTNAME", (0, 3), (-1, 3), "Helvetica-Bold"),
                ("ALIGN", (1, 1), (1, -1), "RIGHT"),
                ("ALIGN", (3, 1), (3, -1), "RIGHT"),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elementos.append(t_resumen)
    elementos.append(Spacer(1, 10))

    elementos.append(Paragraph(f"Detalle de Comprobantes ({len(rows_ordenados)})", seccion_style))
    if rows_ordenados:
        tabla_data = [["Fecha", "Tipo", "Proveedor / Cliente", "N.º Factura", "Exenta", "IVA 10%", "IVA 5%", "Total"]]
        for r in rows_ordenados:
            tabla_data.append(
                [
                    r["fecha"],
                    "COMPRA" if r["tipo"] == "compra" else "VENTA",
                    Paragraph(
                        f"{escape(r['entidad'])}<br/><font size=7 color='#64748b'>{escape(r['ruc'] or '')}</font>",
                        celda_style,
                    ),
                    r["nro_factura"] or "-",
                    _facturas_format_gs(r["exenta"]),
                    _facturas_format_gs(r["iva_10"]),
                    _facturas_format_gs(r["iva_5"]),
                    _facturas_format_gs(r["total"]),
                ]
            )

        t_det = Table(
            tabla_data,
            colWidths=[1.8 * cm, 1.5 * cm, 4.5 * cm, 2.3 * cm, 1.9 * cm, 1.9 * cm, 1.8 * cm, 2.3 * cm],
            repeatRows=1,
        )
        t_det.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (4, 1), (7, -1), "RIGHT"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("PADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elementos.append(t_det)
    else:
        elementos.append(Paragraph("No hay comprobantes registrados para este período.", sub_style))

    doc.build(elementos)
    buffer.seek(0)

    writer = PdfWriter()
    for page in PdfReader(buffer).pages:
        writer.add_page(page)

    con_archivo = [
        r for r in rows_ordenados
        if r["imagen"] and os.path.exists(os.path.join(UPLOAD_FACTURAS_DIR, os.path.basename(r["imagen"])))
    ]

    for idx, r in enumerate(con_archivo, start=1):
        ruta_archivo = os.path.join(UPLOAD_FACTURAS_DIR, os.path.basename(r["imagen"]))
        if r["imagen"].lower().endswith(".pdf"):
            try:
                adj_reader = PdfReader(ruta_archivo)
                for page in adj_reader.pages:
                    writer.add_page(page)
            except Exception:
                continue
        else:
            img_buf = io.BytesIO()
            img_doc = SimpleDocTemplate(
                img_buf,
                pagesize=A4,
                leftMargin=1.5 * cm,
                rightMargin=1.5 * cm,
                topMargin=1.5 * cm,
                bottomMargin=1.5 * cm,
            )
            tipo_lbl = "COMPRA" if r["tipo"] == "compra" else "VENTA"
            img_elems = [
                Paragraph(f"Comprobante #{idx} — {tipo_lbl} | {r['fecha']} | {escape(r['entidad'])}", seccion_style),
                Paragraph(
                    f"RUC: {escape(r['ruc'] or '-')} &nbsp;|&nbsp; N.º: {escape(r['nro_factura'] or '-')} &nbsp;|&nbsp; "
                    f"Total: <b>{_facturas_format_gs(r['total'])}</b> (Exenta: {_facturas_format_gs(r['exenta'])} | IVA 10%: {_facturas_format_gs(r['iva_10'])} | IVA 5%: {_facturas_format_gs(r['iva_5'])})",
                    sub_style,
                ),
            ]
            with Image.open(ruta_archivo) as im:
                w, h = im.size
            max_w, max_h = 17.5 * cm, 22.0 * cm
            ratio = min(max_w / w, max_h / h)
            img_elems.append(RLImage(ruta_archivo, width=w * ratio, height=h * ratio))

            img_doc.build(img_elems)
            img_buf.seek(0)
            for page in PdfReader(img_buf).pages:
                writer.add_page(page)

    final_buffer = io.BytesIO()
    writer.write(final_buffer)
    final_buffer.seek(0)

    nombre_pdf = f"Facturas_{u.username}_{mes_clean or 'historico'}_{tipo_clean}.pdf"
    return StreamingResponse(
        iter([final_buffer.getvalue()]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={nombre_pdf}"},
    )


# =====================================================================
# MÓDULO BOLSOEMDIA (/bolsoemdia)
# =====================================================================

def _bolso_usuario_actual(request: Request, db: Session) -> Optional[BolsoUser]:
    uid = _bolso_uid_sesion(request)
    if uid:
        return db.query(BolsoUser).filter(BolsoUser.id == uid).first()
    return None


def _bolso_redirect_login(flash_msg: str = "", cat: str = "erro"):
    resp = RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if flash_msg:
        resp.set_cookie("bolso_flash", urllib.parse.quote(f"{cat}:{flash_msg}"), max_age=30, path="/bolsoemdia")
    return resp


def _bolso_redirect_app(flash_msg: str = "", cat: str = "ok"):
    resp = RedirectResponse(url="/bolsoemdia", status_code=302)
    if flash_msg:
        resp.set_cookie("bolso_flash", urllib.parse.quote(f"{cat}:{flash_msg}"), max_age=30, path="/bolsoemdia")
    return resp


def _bolso_leer_flash(request: Request):
    raw = request.cookies.get("bolso_flash")
    if not raw or ":" not in raw:
        return []
    dec = urllib.parse.unquote(raw)
    cat, msg = dec.split(":", 1)
    return [(cat, msg)]


def _bolso_set_sesion(resp: Response, user_id: int, flash_msg: str = "", cat: str = "ok"):
    resp.set_cookie(
        key=BOLSO_COOKIE_NAME,
        value=_crear_token_bolso(user_id),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
        path="/",
    )
    resp.delete_cookie("bolso_flash", path="/bolsoemdia")
    if flash_msg:
        resp.set_cookie("bolso_flash", urllib.parse.quote(f"{cat}:{flash_msg}"), max_age=30, path="/bolsoemdia")
    return resp


@app.get("/bolsoemdia/login", response_class=HTMLResponse)
def bolso_login_get(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="bolsoemdia/index.html",
        context={
            "modo": "auth",
            "mensajes": _bolso_leer_flash(request),
        },
    )


@app.post("/bolsoemdia/login")
async def bolso_login_post(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    acao = str(form.get("acao") or "login")
    email = str(form.get("email") or "").strip().lower()
    senha = str(form.get("senha") or "")

    if acao == "registrar":
        return _bolso_redirect_login("Cadastro disponível apenas pelo administrador.", "erro")

    user = db.query(BolsoUser).filter(BolsoUser.email == email).first()
    if user and check_password_hash(user.senha_hash, senha):
        destino = "/bolsoemdia/admin" if user.is_admin else "/bolsoemdia"
        resp = RedirectResponse(url=destino, status_code=302)
        return _bolso_set_sesion(resp, user.id)

    return _bolso_redirect_login("E-mail ou senha inválidos.", "erro")


@app.get("/bolsoemdia/demo")
def bolso_demo(db: Session = Depends(get_db)):
    demo = db.query(BolsoUser).filter(BolsoUser.email == "demo@financas.com.br").first()
    resp = RedirectResponse(url="/bolsoemdia", status_code=302)
    if demo:
        _bolso_set_sesion(resp, demo.id)
    return resp


@app.get("/bolsoemdia/logout")
def bolso_logout():
    resp = RedirectResponse(url="/bolsoemdia/login", status_code=302)
    resp.delete_cookie(BOLSO_COOKIE_NAME, path="/")
    return resp


@app.get("/bolsoemdia", response_class=HTMLResponse)
def bolso_dashboard(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)

    es_pro = _bolso_es_pro(user)
    transacoes = (
        db.query(BolsoTransacao)
        .filter(BolsoTransacao.user_id == user.id)
        .order_by(BolsoTransacao.data.desc(), BolsoTransacao.id.desc())
        .all()
    )
    metas = db.query(BolsoMeta).filter(BolsoMeta.user_id == user.id).order_by(BolsoMeta.id.desc()).all()

    reservas_extra = (
        db.query(BolsoReservaExtra).filter(BolsoReservaExtra.user_id == user.id).order_by(BolsoReservaExtra.id.desc()).all()
        if es_pro else []
    )
    categorias_custom = (
        db.query(BolsoCategoriaCustom).filter(BolsoCategoriaCustom.user_id == user.id).order_by(BolsoCategoriaCustom.id.asc()).all()
        if es_pro else []
    )
    presupuestos_raw = (
        db.query(BolsoPresupuestoCat).filter(BolsoPresupuestoCat.user_id == user.id).order_by(BolsoPresupuestoCat.categoria.asc()).all()
        if es_pro else []
    )
    cierres_mes = (
        db.query(BolsoCierreMes).filter(BolsoCierreMes.user_id == user.id).order_by(BolsoCierreMes.id.desc()).limit(6).all()
        if es_pro else []
    )

    categorias_disponibles = list(CATEGORIAS_PADRAO_BOLSO)
    for c in categorias_custom:
        if c.nome not in categorias_disponibles:
            categorias_disponibles.append(c.nome)

    gasto_por_categoria = {}
    for t in transacoes:
        if t.tipo == "despesa":
            gasto_por_categoria[t.categoria] = gasto_por_categoria.get(t.categoria, 0.0) + float(t.valor or 0)

    presupuestos_cat = []
    for p in presupuestos_raw:
        gasto_cat = round(gasto_por_categoria.get(p.categoria, 0.0), 2)
        lim_cat = float(p.limite_mensual or 0)
        pct_cat = min(100.0, round((gasto_cat / lim_cat) * 100, 1)) if lim_cat > 0 else 0.0
        presupuestos_cat.append({
            "id": p.id,
            "categoria": p.categoria,
            "limite_mensual": lim_cat,
            "gasto_actual": gasto_cat,
            "porcentaje": pct_cat,
            "excedido": gasto_cat > lim_cat and lim_cat > 0,
        })

    total_receitas = sum(float(t.valor or 0) for t in transacoes if t.tipo == "receita")
    total_despesas = sum(float(t.valor or 0) for t in transacoes if t.tipo == "despesa")
    total_impulso = sum(float(t.valor or 0) for t in transacoes if t.tipo == "despesa" and t.impulso == 1)
    total_fixos = max(0.0, total_despesas - total_impulso)
    saldo_livre = total_receitas - total_despesas

    total_extras = sum(float(r.valor_atual or 0) for r in reservas_extra)
    total_metas_guardado = sum(float(m.valor_atual or 0) for m in metas)
    tasa_ahorro = round((saldo_livre / total_receitas) * 100, 1) if total_receitas > 0 else 0.0

    limite_impulso = float(user.limite_impulso_mensual or 400.0)
    perc_impulso_limite = min(100.0, round((total_impulso / limite_impulso) * 100, 1)) if limite_impulso > 0 else 0.0
    impulso_anual_estimado = round(total_impulso * 12, 2)
    perc_impulso_receita = round((total_impulso / total_receitas) * 100, 1) if total_receitas > 0 else 0.0
    impulso_evitado = float(user.impulso_evitado_acumulado or 0.0)

    perc_reserva = 0.0
    if (user.reserva_meta or 0) > 0:
        perc_reserva = min(100.0, round(((user.reserva_atual or 0) / user.reserva_meta) * 100, 1))

    resp = templates.TemplateResponse(
        request=request,
        name="bolsoemdia/index.html",
        context={
            "modo": "app",
            "user": user,
            "es_pro": es_pro,
            "limite_metas_essencial": LIMITE_METAS_ESSENCIAL,
            "categorias": categorias_disponibles,
            "categorias_custom": categorias_custom,
            "reservas_extra": reservas_extra,
            "presupuestos_cat": presupuestos_cat,
            "cierres_mes": cierres_mes,
            "transacoes": transacoes,
            "metas": metas,
            "total_receitas": total_receitas,
            "total_despesas": total_despesas,
            "total_impulso": total_impulso,
            "total_fixos": total_fixos,
            "saldo_livre": saldo_livre,
            "total_extras": total_extras,
            "total_metas_guardado": total_metas_guardado,
            "tasa_ahorro": tasa_ahorro,
            "perc_reserva": perc_reserva,
            "limite_impulso": limite_impulso,
            "perc_impulso_limite": perc_impulso_limite,
            "impulso_anual_estimado": impulso_anual_estimado,
            "perc_impulso_receita": perc_impulso_receita,
            "impulso_evitado": impulso_evitado,
            "hoje": datetime.now().strftime("%Y-%m-%d"),
            "mes_actual": datetime.now().strftime("%Y-%m"),
            "mensajes": _bolso_leer_flash(request),
        },
    )
    resp.delete_cookie("bolso_flash", path="/bolsoemdia")
    return resp


@app.get("/bolsoemdia/exportar-csv")
def bolso_exportar_csv(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Exportação CSV disponível no plano Pro.", "erro")

    transacoes = (
        db.query(BolsoTransacao)
        .filter(BolsoTransacao.user_id == user.id)
        .order_by(BolsoTransacao.data.desc(), BolsoTransacao.id.desc())
        .all()
    )
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["Data", "Tipo", "Categoria", "Descricao", "Impulso", "Valor_BRL"])
    for t in transacoes:
        writer.writerow([
            t.data,
            t.tipo,
            t.categoria,
            t.descricao,
            "Sim" if t.impulso == 1 else "Nao",
            f"{float(t.valor or 0):.2f}",
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=bolsoemdia_{user.id}_{date.today().isoformat()}.csv"},
    )


@app.post("/bolsoemdia/pro/impulso-limite")
async def bolso_pro_impulso_limite(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Tope mensal de impulsos exclusivo do plano Pro.", "erro")

    form = await request.form()
    limite = float(form.get("limite_impulso_mensual") or 0)
    if limite >= 0:
        user.limite_impulso_mensual = limite
        db.commit()
    return _bolso_redirect_app("Tope de gastos por impulso atualizado.", "ok")


@app.post("/bolsoemdia/pro/impulso-evitado")
async def bolso_pro_impulso_evitado(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Registro de impulso evitado exclusivo do plano Pro.", "erro")

    form = await request.form()
    valor = float(form.get("valor_evitado") or 0)
    mover_reserva = form.get("mover_reserva") == "on"
    if valor > 0:
        user.impulso_evitado_acumulado = float(user.impulso_evitado_acumulado or 0.0) + valor
        if mover_reserva:
            user.reserva_atual = float(user.reserva_atual or 0.0) + valor
        db.commit()
        msg = "Impulso evitado registrado e movido para a reserva." if mover_reserva else "Impulso evitado registrado."
        return _bolso_redirect_app(msg, "ok")
    return _bolso_redirect_app("Informe um valor maior que zero.", "erro")


@app.post("/bolsoemdia/pro/categoria-nova")
async def bolso_pro_categoria_nova(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Categorias personalizadas exclusivas do plano Pro.", "erro")

    form = await request.form()
    nome = str(form.get("nome") or "").strip()
    tipo = str(form.get("tipo") or "despesa").strip()
    if nome:
        existe = db.query(BolsoCategoriaCustom).filter(
            BolsoCategoriaCustom.user_id == user.id,
            BolsoCategoriaCustom.nome.ilike(nome),
        ).first()
        if not existe:
            db.add(BolsoCategoriaCustom(user_id=user.id, nome=nome, tipo=tipo))
            db.commit()
    return _bolso_redirect_app("Categoria adicionada.", "ok")


@app.post("/bolsoemdia/pro/categoria-excluir/{cat_id}")
def bolso_pro_categoria_excluir(cat_id: int, request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Recurso exclusivo do plano Pro.", "erro")

    db.query(BolsoCategoriaCustom).filter(BolsoCategoriaCustom.id == cat_id, BolsoCategoriaCustom.user_id == user.id).delete()
    db.commit()
    return _bolso_redirect_app("Categoria removida.", "ok")


@app.post("/bolsoemdia/pro/presupuesto-cat")
async def bolso_pro_presupuesto_cat(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Orçamento por categoria exclusivo do plano Pro.", "erro")

    form = await request.form()
    categoria = str(form.get("categoria") or "").strip()
    limite = float(form.get("limite_mensual") or 0)
    if categoria and limite > 0:
        existente = db.query(BolsoPresupuestoCat).filter(
            BolsoPresupuestoCat.user_id == user.id,
            BolsoPresupuestoCat.categoria == categoria,
        ).first()
        if existente:
            existente.limite_mensual = limite
        else:
            db.add(BolsoPresupuestoCat(user_id=user.id, categoria=categoria, limite_mensual=limite))
        db.commit()
    return _bolso_redirect_app("Orçamento da categoria salvo.", "ok")


@app.post("/bolsoemdia/pro/presupuesto-cat/excluir/{pid}")
def bolso_pro_presupuesto_cat_excluir(pid: int, request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Recurso exclusivo do plano Pro.", "erro")

    db.query(BolsoPresupuestoCat).filter(BolsoPresupuestoCat.id == pid, BolsoPresupuestoCat.user_id == user.id).delete()
    db.commit()
    return _bolso_redirect_app("Limite de categoria removido.", "ok")


@app.post("/bolsoemdia/pro/reserva-extra")
async def bolso_pro_reserva_extra(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Múltiplas reservas exclusivas do plano Pro.", "erro")

    form = await request.form()
    nome = str(form.get("nome") or "").strip()
    alvo = float(form.get("valor_alvo") or 0)
    atual = float(form.get("valor_atual") or 0)
    if nome and alvo > 0:
        db.add(BolsoReservaExtra(user_id=user.id, nome=nome, valor_atual=max(0.0, atual), valor_alvo=alvo))
        db.commit()
    return _bolso_redirect_app("Reserva adicional criada.", "ok")


@app.post("/bolsoemdia/pro/reserva-extra/aportar/{res_id}")
async def bolso_pro_reserva_extra_aportar(res_id: int, request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Múltiplas reservas exclusivas do plano Pro.", "erro")

    form = await request.form()
    aporte = float(form.get("aporte") or 0)
    res_obj = db.query(BolsoReservaExtra).filter(BolsoReservaExtra.id == res_id, BolsoReservaExtra.user_id == user.id).first()
    if res_obj and aporte != 0:
        res_obj.valor_atual = max(0.0, float(res_obj.valor_atual or 0) + aporte)
        db.commit()
    return RedirectResponse(url="/bolsoemdia", status_code=302)


@app.post("/bolsoemdia/pro/reserva-extra/excluir/{res_id}")
def bolso_pro_reserva_extra_excluir(res_id: int, request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Recurso exclusivo do plano Pro.", "erro")

    db.query(BolsoReservaExtra).filter(BolsoReservaExtra.id == res_id, BolsoReservaExtra.user_id == user.id).delete()
    db.commit()
    return _bolso_redirect_app("Reserva adicional removida.", "ok")


@app.post("/bolsoemdia/pro/fechar-mes")
async def bolso_pro_fechar_mes(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not _bolso_es_pro(user):
        return _bolso_redirect_app("Fechamento mensal exclusivo do plano Pro.", "erro")

    form = await request.form()
    periodo = str(form.get("periodo") or datetime.now().strftime("%Y-%m")).strip()
    limpar_tx = form.get("limpar_transacoes") == "on"

    transacoes = db.query(BolsoTransacao).filter(BolsoTransacao.user_id == user.id).all()
    total_receitas = sum(float(t.valor or 0) for t in transacoes if t.tipo == "receita")
    total_despesas = sum(float(t.valor or 0) for t in transacoes if t.tipo == "despesa")
    total_impulso = sum(float(t.valor or 0) for t in transacoes if t.tipo == "despesa" and t.impulso == 1)
    saldo_libre = total_receitas - total_despesas
    tasa_ahorro = round((saldo_libre / total_receitas) * 100, 1) if total_receitas > 0 else 0.0

    db.add(
        BolsoCierreMes(
            user_id=user.id,
            periodo=periodo,
            total_receitas=total_receitas,
            total_despesas=total_despesas,
            total_impulso=total_impulso,
            saldo_libre=saldo_libre,
            tasa_ahorro=tasa_ahorro,
        )
    )
    if limpiar_tx:
        db.query(BolsoTransacao).filter(BolsoTransacao.user_id == user.id).delete()
    db.commit()
    return _bolso_redirect_app(f"Fechamento do período {periodo} registrado.", "ok")


@app.get("/bolsoemdia/admin", response_class=HTMLResponse)
def bolso_admin(request: Request, db: Session = Depends(get_db)):
    admin_user = _bolso_usuario_actual(request, db)
    if not admin_user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    if not admin_user.is_admin:
        return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia", status_code=302), admin_user.id, "Acesso restrito ao painel administrativo.", "erro")

    usuarios_rows = db.query(BolsoUser).filter(BolsoUser.is_admin == 0).order_by(BolsoUser.id.desc()).all()
    todas_ventas = db.query(BolsoVenta).order_by(BolsoVenta.id.desc()).all()
    usuarios_map = {u.id: u for u in db.query(BolsoUser).all()}

    usuarios = []
    for u in usuarios_rows:
        v_u = [v for v in todas_ventas if v.user_id == u.id]
        usuarios.append({
            "id": u.id,
            "nome": u.nome,
            "email": u.email,
            "plano": u.plano,
            "tipo_conta": u.tipo_conta,
            "status_conta": u.status_conta,
            "vencimento_em": u.vencimento_em,
            "total_pago": sum(float(x.valor or 0) for x in v_u),
            "qtd_vendas": len(v_u),
        })

    ventas_list = [
        {
            "pago_em": v.pago_em,
            "usuario_nome": usuarios_map[v.user_id].nome if v.user_id in usuarios_map else "-",
            "usuario_email": usuarios_map[v.user_id].email if v.user_id in usuarios_map else "-",
            "plano": v.plano,
            "metodo": v.metodo,
            "valor": float(v.valor or 0),
        }
        for v in todas_ventas[:50]
    ]

    resp = templates.TemplateResponse(
        request=request,
        name="bolsoemdia/index.html",
        context={
            "modo": "admin",
            "user": admin_user,
            "usuarios": usuarios,
            "vendas": ventas_list,
            "total_faturado": sum(float(v.valor or 0) for v in todas_ventas),
            "total_clientes": len(usuarios),
            "total_reais": sum(1 for u in usuarios if u["tipo_conta"] == "real" and u["status_conta"] == "ativo"),
            "total_testes": sum(1 for u in usuarios if u["tipo_conta"] == "teste"),
            "mensajes": _bolso_leer_flash(request),
        },
    )
    resp.delete_cookie("bolso_flash", path="/bolsoemdia")
    return resp


@app.post("/bolsoemdia/admin/criar-usuario")
async def bolso_admin_criar_usuario(request: Request, db: Session = Depends(get_db)):
    admin_user = _bolso_usuario_actual(request, db)
    if not admin_user or not admin_user.is_admin:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)

    form = await request.form()
    nome = str(form.get("nome") or "").strip() or "Cliente Brasil"
    email = str(form.get("email") or "").strip().lower()
    senha = str(form.get("senha") or "").strip() or "123456"
    tipo_conta = str(form.get("tipo_conta") or "teste")
    plano = str(form.get("plano") or "Essencial (R$ 19,90/mês)")
    dias_acesso = int(form.get("dias_acesso") or 7)
    valor_venda = float(form.get("valor_venda") or 0)
    metodo = str(form.get("metodo") or "Pix")

    if not email:
        return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia/admin", status_code=302), admin_user.id, "Informe o e-mail do usuário.", "erro")
    if db.query(BolsoUser).filter(BolsoUser.email == email).first():
        return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia/admin", status_code=302), admin_user.id, "Já existe um usuário com esse e-mail.", "erro")

    vence_em = (datetime.now() + timedelta(days=max(1, dias_acesso))).strftime("%Y-%m-%d")
    nuevo = BolsoUser(
        nome=nome,
        email=email,
        senha_hash=generate_password_hash(senha),
        plano=plano,
        tipo_conta=tipo_conta,
        status_conta="ativo",
        vencimento_em=vence_em,
    )
    db.add(nuevo)
    db.flush()
    if tipo_conta == "real" and valor_venda > 0:
        db.add(BolsoVenta(user_id=nuevo.id, valor=valor_venda, plano=plano, metodo=metodo, observacao="Venda inicial na criação da conta"))
    db.commit()
    return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia/admin", status_code=302), admin_user.id, f"Usuário '{nome}' ({tipo_conta.upper()}) criado com sucesso.", "ok")


@app.post("/bolsoemdia/admin/marcar-venda/{uid}")
async def bolso_admin_marcar_venda(uid: int, request: Request, db: Session = Depends(get_db)):
    admin_user = _bolso_usuario_actual(request, db)
    if not admin_user or not admin_user.is_admin:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)

    form = await request.form()
    valor = float(form.get("valor") or 19.90)
    dias_renovar = int(form.get("dias_renovar") or 30)
    metodo = str(form.get("metodo") or "Pix")
    plano = str(form.get("plano") or "Essencial (R$ 19,90/mês)")
    obs = str(form.get("observacao") or "Mensalidade paga").strip()

    user = db.query(BolsoUser).filter(BolsoUser.id == uid).first()
    if user:
        base_dt = datetime.now()
        if user.vencimento_em:
            try:
                dt_actual = datetime.strptime(user.vencimento_em, "%Y-%m-%d")
                if dt_actual > base_dt:
                    base_dt = dt_actual
            except ValueError:
                pass
        novo_venc = (base_dt + timedelta(days=max(1, dias_renovar))).strftime("%Y-%m-%d")
        db.add(BolsoVenta(user_id=uid, valor=valor, plano=plano, metodo=metodo, observacao=obs))
        user.tipo_conta = "real"
        user.status_conta = "ativo"
        user.plano = plano
        user.vencimento_em = novo_venc
        db.commit()
        return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia/admin", status_code=302), admin_user.id, f"Venda de R$ {valor:.2f} registrada para {user.nome} (vence {novo_venc}).", "ok")
    return RedirectResponse(url="/bolsoemdia/admin", status_code=302)


@app.post("/bolsoemdia/admin/estado-usuario/{uid}")
async def bolso_admin_estado_usuario(uid: int, request: Request, db: Session = Depends(get_db)):
    admin_user = _bolso_usuario_actual(request, db)
    if not admin_user or not admin_user.is_admin:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)

    form = await request.form()
    user = db.query(BolsoUser).filter(BolsoUser.id == uid, BolsoUser.is_admin == 0).first()
    if user:
        user.tipo_conta = str(form.get("tipo_conta") or "teste")
        user.status_conta = str(form.get("status_conta") or "ativo")
        user.vencimento_em = str(form.get("vencimento_em") or (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d"))
        db.commit()
    return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia/admin", status_code=302), admin_user.id, "Configuração do usuário atualizada.", "ok")


@app.post("/bolsoemdia/admin/entrar-como/{uid}")
def bolso_admin_entrar_como(uid: int, request: Request, db: Session = Depends(get_db)):
    admin_user = _bolso_usuario_actual(request, db)
    if not admin_user or not admin_user.is_admin:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    return _bolso_set_sesion(RedirectResponse(url="/bolsoemdia", status_code=302), uid)


@app.post("/bolsoemdia/transacao/nova")
async def bolso_nova_transacao(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    form = await request.form()
    descricao = str(form.get("descricao") or "").strip()
    valor = float(form.get("valor") or 0)
    if descricao and valor > 0:
        db.add(
            BolsoTransacao(
                user_id=user.id,
                tipo=str(form.get("tipo") or "despesa"),
                categoria=str(form.get("categoria") or "Outros"),
                descricao=descricao,
                valor=valor,
                impulso=1 if form.get("impulso") == "on" else 0,
                data=str(form.get("data") or datetime.now().strftime("%Y-%m-%d")),
            )
        )
        db.commit()
    return RedirectResponse(url="/bolsoemdia", status_code=302)


@app.post("/bolsoemdia/transacao/excluir/{tx_id}")
def bolso_excluir_transacao(tx_id: int, request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    db.query(BolsoTransacao).filter(BolsoTransacao.id == tx_id, BolsoTransacao.user_id == user.id).delete()
    db.commit()
    return RedirectResponse(url="/bolsoemdia", status_code=302)


@app.post("/bolsoemdia/reserva/atualizar")
async def bolso_atualizar_reserva(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    form = await request.form()
    aporte = float(form.get("aporte") or 0)
    nova_meta = form.get("reserva_meta")
    user.reserva_atual = max(0.0, float(user.reserva_atual or 0) + aporte)
    if nova_meta:
        user.reserva_meta = float(nova_meta)
    db.commit()
    return RedirectResponse(url="/bolsoemdia", status_code=302)


@app.post("/bolsoemdia/meta/nova")
async def bolso_nova_meta(request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    form = await request.form()
    titulo = str(form.get("titulo") or "").strip()
    valor_alvo = float(form.get("valor_alvo") or 0)
    valor_atual = float(form.get("valor_atual") or 0)
    prazo = str(form.get("prazo") or "")

    if not _bolso_es_pro(user):
        actuales = db.query(BolsoMeta).filter(BolsoMeta.user_id == user.id).count()
        if actuales >= LIMITE_METAS_ESSENCIAL:
            return _bolso_redirect_app(
                f"O plano Essencial permite até {LIMITE_METAS_ESSENCIAL} metas. Atualize para o plano Pro para metas ilimitadas.",
                "erro",
            )

    if titulo and valor_alvo > 0:
        db.add(BolsoMeta(user_id=user.id, titulo=titulo, valor_atual=valor_atual, valor_alvo=valor_alvo, prazo=prazo))
        db.commit()
    return RedirectResponse(url="/bolsoemdia", status_code=302)


@app.post("/bolsoemdia/meta/aportar/{meta_id}")
async def bolso_aportar_meta(meta_id: int, request: Request, db: Session = Depends(get_db)):
    user = _bolso_usuario_actual(request, db)
    if not user:
        return RedirectResponse(url="/bolsoemdia/login", status_code=302)
    form = await request.form()
    aporte = float(form.get("aporte") or 0)
    meta = db.query(BolsoMeta).filter(BolsoMeta.id == meta_id, BolsoMeta.user_id == user.id).first()
    if meta and aporte != 0:
        meta.valor_atual = max(0.0, float(meta.valor_atual or 0) + aporte)
        db.commit()
    return RedirectResponse(url="/bolsoemdia", status_code=302)
