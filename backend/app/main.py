import asyncio
import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import inspect, text

from app.core.config import get_settings
from app.database import Base, engine
from app.routers.auth import router as auth_router
from app.routers.authority import router as authority_router
from app.routers.dashboard import router as dashboard_router
from app.routers.ai import router as ai_router
from app.routers.community import router as community_router
from app.routers.issues import router as issues_router
from app.storage import UPLOAD_DIR


settings = get_settings()
logger = logging.getLogger(__name__)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

MIGRATED_COLUMNS = {
    "issues": (
        "reporter_id",
        "resolution_summary",
        "resolution_public_note",
        "resolution_worker",
        "resolution_date",
        "resolution_materials",
        "resolution_before_image",
        "resolution_after_image",
        "ai_resolution_resolved",
        "ai_resolution_confidence",
        "ai_resolution_remarks",
    ),
    "issue_assignments": ("field_worker", "priority", "eta"),
    "votes": ("user_id",),
}


def initialize_database() -> None:
    try:
        Base.metadata.create_all(bind=engine)
        with engine.begin() as connection:
            inspector = inspect(connection)
            preparer = connection.dialect.identifier_preparer
            for table_name, column_names in MIGRATED_COLUMNS.items():
                existing_columns = {
                    column["name"] for column in inspector.get_columns(table_name)
                }
                table = Base.metadata.tables[table_name]
                for column_name in column_names:
                    if column_name in existing_columns:
                        continue

                    column = table.columns[column_name]
                    definition = (
                        f"ALTER TABLE {preparer.quote(table_name)} "
                        f"ADD COLUMN {preparer.quote(column_name)} "
                        f"{column.type.compile(dialect=connection.dialect)}"
                    )
                    for foreign_key in column.foreign_keys:
                        target = foreign_key.column
                        definition += (
                            f" REFERENCES {preparer.quote(target.table.name)}"
                            f" ({preparer.quote(target.name)})"
                        )
                        if foreign_key.ondelete:
                            definition += f" ON DELETE {foreign_key.ondelete}"
                    connection.execute(text(definition))

            for table_name in ("issues", "authority_workers", "votes"):
                for index in Base.metadata.tables[table_name].indexes:
                    index.create(bind=connection, checkfirst=True)

            connection.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_votes_issue_user_type ON votes (issue_id, user_id, vote_type) WHERE user_id IS NOT NULL'))
    except SQLAlchemyError:
        logger.exception("Database initialization failed at startup")
        raise


app = FastAPI(title="Jansahyak API", version="1.0.0")


@app.on_event("startup")
async def startup_event() -> None:
    await asyncio.to_thread(initialize_database)


# Determine CORS settings based on environment.
# In development, dynamically allow all HTTP/HTTPS origins to completely resolve development CORS blocks,
# since allow_origins=["*"] is incompatible with allow_credentials=True.
if settings.environment.lower() == "development":
    cors_kwargs = {
        "allow_origin_regex": r"https?://.*",
    }
else:
    cors_kwargs = {
        "allow_origins": settings.cors_origins,
    }

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    **cors_kwargs,
)

app.include_router(auth_router)
app.include_router(authority_router)
app.include_router(dashboard_router)
app.include_router(ai_router)
app.include_router(community_router)
app.include_router(issues_router)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readiness() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return {"status": "error", "database": "unavailable"}
    return {"status": "ok", "database": "available"}
