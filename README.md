# cms-static-generator (v1.0.0)

API REST productiva de generación y entrega de páginas estáticas HTML5 + CSS3 en **FastAPI** y **Python puro**, diseñada como servicio/worker de compilación estática para el ecosistema CMS:

- **CMS API en producción:** `https://cms-back-5izr.onrender.com`
- **CMS Frontend en producción:** `https://z3k-erick.github.io/cms-frontend/`

Sin dependencias de binarios pesados (sin Hugo, Quarto, Node.js ni Astro) para ejecutarse con bajo consumo de memoria en **Render Free + PostgreSQL (Neon)**.

---

## Arquitectura

```text
cms-static-generator/
├── app/
│   ├── core/
│   │   ├── config.py          # Configuración por entorno, normalización PostgreSQL y validaciones prod
│   │   └── database.py        # SQLAlchemy 2.0 (pool_pre_ping, pool_size, max_overflow, pool_recycle)
│   ├── routers/
│   │   ├── health.py          # GET /health (SELECT 1 real en BD)
│   │   ├── builds.py          # POST /api/v1/builds y POST /api/v1/builds/from-cms/{document_id}
│   │   ├── artifacts.py       # GET/POST rebuild/DELETE /api/v1/artifacts (ETag + SHA-256)
│   │   └── sites.py           # GET /sites/{slug} (entrega HTML5 con ETag y Cache-Control)
│   ├── services/
│   │   ├── compiler.py        # Compilador HTML5/CSS3 100% Python puro + sanitización XSS + SHA-256
│   │   └── builds.py          # Persistencia de snapshots, artefactos, idempotencia y auto-reparación
│   ├── models.py              # Tablas snapshots, artifacts e idempotency_keys
│   ├── schemas.py             # Modelos Pydantic v2 estrictos (*In / *Out)
│   └── main.py                # FastAPI, CORS estricto, cabeceras de seguridad y logs JSON
├── alembic/                   # Migraciones dinámicas leyendo DATABASE_URL desde app.core.config
├── docs/openapi.json          # Contrato OpenAPI 3.1 exportado
├── tests/test_ssg_api.py      # Suite completa de pruebas automatizadas
├── Dockerfile                 # Multi-stage python:3.12-slim con usuario non-root
└── render.yaml                # Blueprint listo para Render
```

### Capacidades clave

- **Compilación estática en Python puro (`python-html5`)**: soporta bloques `heading`, `paragraph`, `code`, `quote`, `list`, `image`, `markdown` y las 12 tipografías del CMS (incluida `ibm-plex-mono`).
- **Sanitización XSS estricta**: escapado completo en bloques de texto y sanitizador HTML con lista blanca para Markdown (bloquea `<script>`, manejadores `on*` y esquemas `javascript:` / `data:`).
- **Persistencia en BD y auto-reparación**: tanto los `snapshots` como el HTML compilado (`artifacts`) se persisten en PostgreSQL para sobrevivir reinicios en Render Free. Al consultar o servir un artefacto se valida su `SHA-256` y, si está corrupto o vacío, se recompila automáticamente desde su `snapshot`.
- **Idempotencia REST**: soporte de cabecera `Idempotency-Key` (TTL 24h) con `X-Idempotent-Replay: true` y `409 Conflict` ante reutilización con payload distinto.
- **Caché HTTP condicional**: cabeceras `ETag` / `If-None-Match` (`304 Not Modified`) y `Cache-Control: public, max-age=60`.

---

## Variables de entorno

| Variable | Descripción | Default |
|---|---|---|
| `APP_ENV` | `development` o `production` | `development` |
| `DEBUG` | Forzado a `false` en producción | `true` (dev) / `false` (prod) |
| `PORT` | Puerto HTTP del servicio | `8002` |
| `DATABASE_URL` | PostgreSQL obligatorio en prod (`postgres://` y `postgresql://` se normalizan a `postgresql+psycopg://`). En dev hace fallback a `sqlite:///./ssg_local.db`. | `sqlite:///./ssg_local.db` (solo dev) |
| `ALLOWED_ORIGINS` | Orígenes CORS separados por coma (`*` prohibido en prod) | `https://z3k-erick.github.io,https://cms-back-5izr.onrender.com` |
| `CMS_API_URL` | URL base del backend CMS | `https://cms-back-5izr.onrender.com` |

---

## Ejecución local

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8002
```

Documentación interactiva disponible en:
- Swagger UI: `http://localhost:8002/docs`
- OpenAPI 3.1 JSON: `http://localhost:8002/openapi.json`

### Ejecutar pruebas y linter

```bash
pytest -v
ruff check .
```

---

## Despliegue en Render + Neon (PostgreSQL)

1. Crea una base de datos PostgreSQL en **Neon** y copia su connection string (`postgresql://...`).
2. En **Render**, crea un nuevo **Web Service** conectado a este repositorio (o usa el Blueprint `render.yaml`).
3. Configura las variables de entorno en Render:
   - `APP_ENV=production`
   - `DEBUG=false`
   - `DATABASE_URL=<connection-string-de-neon>`
   - `ALLOWED_ORIGINS=https://z3k-erick.github.io,https://cms-back-5izr.onrender.com`
   - `CMS_API_URL=https://cms-back-5izr.onrender.com`
4. Render construirá el `Dockerfile` multi-stage, ejecutará `alembic upgrade head` al iniciar y levantará `gunicorn` con `UvicornWorker` escuchando en `$PORT`.

---

## Ejemplos `curl`

### 1. Verificar salud

```bash
curl -i http://localhost:8002/health
```

### 2. Compilar un snapshot de forma síncrona (con `Idempotency-Key`)

```bash
curl -X POST "http://localhost:8002/api/v1/builds" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: build-hola-mundo-v1" \
  -d '{
    "document_id": "doc-001",
    "slug": "hola-mundo",
    "title": "Hola Mundo Estático",
    "frozen_template": "article-v1",
    "metadata_values": {"autor": "Erick", "categoria": "Ingeniería"},
    "canvas_blocks": [
      {"type": "heading", "level": 2, "content": "Introducción"},
      {"type": "paragraph", "content": "Página compilada 100% en Python puro."},
      {"type": "code", "language": "python", "content": "print(\"Hola CMS\")"}
    ],
    "style_config": {
      "font_family": "ibm-plex-mono",
      "font_size_px": 16,
      "text_align": "left"
    }
  }'
```

### 3. Compilar automáticamente desde el CMS en producción

```bash
curl -X POST "http://localhost:8002/api/v1/builds/from-cms/123"
```

### 4. Previsualizar la página estática generada

```bash
curl -i "http://localhost:8002/sites/hola-mundo"
```

### 5. Listar artefactos y recompilar

```bash
curl -i "http://localhost:8002/api/v1/artifacts?slug=hola-mundo&limit=10&offset=0"
curl -X POST "http://localhost:8002/api/v1/artifacts/<artifact_id>/rebuild"
curl -X DELETE "http://localhost:8002/api/v1/artifacts/<artifact_id>"
```
