import base64
import hashlib
import json
import logging
import time
from collections import Counter
from pathlib import Path
from threading import BoundedSemaphore, Thread
from uuid import uuid4

import pandas as pd
from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from fastapi.responses import Response, StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import MetaData, Table, create_engine as create_source_engine, inspect, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from .agent_tools.answer import render_answer
from .agent_tools.dashboard import prepare_dashboard_for_display, render_dashboard
from .agents.workflow import dashboard_workflow
from .config import settings
from .database import Base, SessionLocal, database_url, engine, get_db
from .models import Dashboard, DashboardMessage, DashboardRun, AiKey, Dataset, DatasetVersion, FinishedRun, LiveConnection, User
from .schemas import (
    ChatRefinementRequest,
    ChatRefinementResponse,
    DashboardSchema,
    DatabaseImportRequest,
    LiveConnectionRequest,
    LiveQuestionRequest,
    DatasetResponse,
    GenerateDashboardRequest,
    GenerateDashboardResponse,
    InsightsRequest,
    ModifyDashboardRequest,
    QuerySchema,
)
from .security import (
    PAGE_POLICY,
    ai_runs,
    allowed_origins,
    check_source_url,
    check_workbook,
    clean_image,
    connections,
    current_user,
    guard_requests,
    key_checks,
    own_logo,
    owned,
    read_upload,
    router as auth_router,
)
from .services import ai_access, saved
from .services.cleanup import start_cleanup
from .services.data_service import execute_query
from .services.object_storage import persist_file, read_logo
from .services.live_database import (
    ask_live, delete_secret, load_secret, save_secret, source_schema,
    validate_tables, validate_url,
)
from .services.data_service import (
    discover_file_tables,
    profile_dataset_tables,
    read_dataset_tables,
    table_slug,
    write_dataset_manifest,
)
from .services.brand_service import infer_brand_identity, resolve_brand_assets
from .services.report_template_service import list_report_templates
from .services.workflow_progress import (
    add_job,
    create_workflow_run,
    fail_workflow_run,
    get_workflow_run,
    update_workflow_run,
    watch_workflow_run,
)

log = logging.getLogger("text2bi")
OWNED_MODELS = (Dataset, Dashboard, LiveConnection)


def _add_owner_columns() -> None:
    """Databases made before accounts existed lack owner_id. Their records stay hidden until claimed."""
    for model in OWNED_MODELS:
        table = model.__tablename__
        if "owner_id" not in {column["name"] for column in inspect(engine).get_columns(table)}:
            with engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN owner_id INTEGER"))


def _prepare_database() -> None:
    """The API and its workers may start together on an empty database and both create the tables."""
    for attempt in range(5):
        try:
            Base.metadata.create_all(bind=engine)
            _add_owner_columns()
            return
        except DBAPIError:
            if attempt == 4:
                raise
            time.sleep(0.5 * (attempt + 1))


_prepare_database()

app = FastAPI(
    title=settings.app_name,
    version="0.3.0",
    root_path=settings.api_root_path,
    **({} if settings.enable_api_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}),
)
app.middleware("http")(guard_requests)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(auth_router)
# Every route on this router needs a signed-in account.
private = APIRouter(dependencies=[Depends(current_user)])
MAX_FILES = 10
MAX_STORED_BYTES = 1_000_000_000
_slots = BoundedSemaphore(settings.max_parallel_runs)
start_cleanup()


def _in_slot(owner_id: int, run, *args) -> None:
    """Run a workflow when a slot is free, with this account's AI access."""
    with _slots, ai_access.ai_for(owner_id):
        run(*args)


def _not_in_demo() -> None:
    if settings.hosted_demo:
        raise HTTPException(403, "Database connections are turned off in the online demo. Run Text2BI yourself to use them.")


def _check_room(db: Session, user: User) -> None:
    if not settings.hosted_demo:
        return
    if db.query(Dataset).filter(Dataset.owner_id == user.id).count() >= settings.demo_max_datasets:
        raise HTTPException(400, f"The online demo keeps up to {settings.demo_max_datasets} data sources for each account.")
    if sum(path.stat().st_size for path in settings.upload_dir.iterdir() if path.is_file()) > MAX_STORED_BYTES:
        raise HTTPException(503, "The online demo is full right now. Please try again tomorrow.")


def _refuse(exc: Exception, action: str) -> HTTPException:
    """Show messages this app wrote; keep driver and parser details in the log."""
    if isinstance(exc, HTTPException):
        return exc
    if type(exc) is ValueError:
        return HTTPException(400, f"{action}: {exc}")
    log.exception(action)
    return HTTPException(400, f"{action}. Check the input and try again.")

@app.get("/uploads/{name}")
def uploaded_logo(name: str):
    try:
        content = read_logo(name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "Logo not found") from None
    suffix = Path(name).suffix.lower()
    mime = {".png": "image/png", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg", ".webp": "image/webp", ".ico": "image/x-icon"}
    return Response(content, media_type=mime.get(suffix, "application/octet-stream"))


def _checked_logo(url: str | None) -> str | None:
    try:
        return own_logo(url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _latest_run(db: Session, dashboard_id: int) -> DashboardRun | None:
    return (
        db.query(DashboardRun)
        .filter(DashboardRun.dashboard_id == dashboard_id)
        .order_by(DashboardRun.id.desc())
        .first()
    )


def _workflow_input(
    dataset: Dataset,
    request: str,
    *,
    current_dashboard: dict | None = None,
    data_analysis: dict | None = None,
    business_analysis: dict | None = None,
    feedback: str | None = None,
    logo_url: str | None = None,
    logo_source: str | None = None,
    brand_identity: dict | None = None,
    preferences: str | None = None,
    run_id: str | None = None,
) -> dict:
    payload = {
        "dataset_id": dataset.id,
        "dataset_file_path": dataset.file_path,
        "profile": dataset.profile,
        "business_request": request,
        "logo_url": logo_url,
        "logo_source": logo_source,
        "brand_identity": brand_identity,
        "user_preferences": preferences,
        "user_feedback": feedback,
        "current_dashboard": current_dashboard,
        "iteration": 0,
    }
    if run_id:
        payload["run_id"] = run_id
    if data_analysis:
        payload["data_analysis"] = data_analysis
    if business_analysis:
        payload["business_analysis"] = business_analysis
    return payload


def _save_run(db: Session, dashboard_id: int, result: dict) -> DashboardRun:
    evaluation = result["evaluation"]
    run = DashboardRun(
        dashboard_id=dashboard_id,
        data_analysis=result["data_analysis"],
        business_analysis=result["business_analysis"],
        evaluation=evaluation,
        iteration_count=result["iteration"],
        status=evaluation["status"],
    )
    db.add(run)
    return run


def _persist_new_dashboard(
    db: Session,
    dataset: Dataset,
    business_request: str,
    result: dict,
    run_id: str | None = None,
) -> tuple[Dashboard, DashboardSchema]:
    schema = DashboardSchema.model_validate(result["dashboard"])
    dashboard = Dashboard(
        owner_id=dataset.owner_id,
        dataset_id=dataset.id,
        title=schema.title,
        business_request=business_request,
        schema=schema.model_dump(mode="json"),
    )
    db.add(dashboard)
    db.flush()
    _save_run(db, dashboard.id, result)
    if run_id:
        db.add(FinishedRun(run_id=run_id, dashboard_id=dashboard.id, ai_note=_ai_note()))
    db.commit()
    db.refresh(dashboard)
    return dashboard, schema


def _brand_context(
    business_request: str,
    uploaded_logo_url: str | None,
) -> tuple[str | None, dict | None, str | None]:
    if uploaded_logo_url:
        identity = infer_brand_identity(business_request)
        return (
            uploaded_logo_url,
            identity.model_dump(mode="json") if identity else None,
            "uploaded",
        )
    return resolve_brand_assets(business_request)


def _ai_note() -> str | None:
    return " ".join(ai_access.notes.get() or []) or None


def _publish_saved(run_id: str) -> bool:
    """Report a run whose dashboard is already in the database. False when there is none."""
    with SessionLocal() as db:
        saved_run = db.get(FinishedRun, run_id)
        board = db.get(Dashboard, saved_run.dashboard_id) if saved_run else None
        if not board:
            return False
        update_workflow_run(
            run_id,
            status="completed",
            node="published",
            stage="Revision ready" if saved_run.message else "Dashboard ready",
            message="The evaluated dashboard is ready for review.",
            progress=100,
            result={"dashboard_id": board.id, "message": saved_run.message, "dashboard": board.schema, "ai_note": saved_run.ai_note},
        )
    return True


def _run_generate_background(run_id: str, payload: dict) -> None:
    try:
        if _publish_saved(run_id):
            return
        update_workflow_run(
            run_id,
            status="running",
            node="brand_identity",
            stage="Brand identity",
            message="Preparing the company identity and logo.",
            progress=2,
        )
        with SessionLocal() as db:
            dataset = db.get(Dataset, payload["dataset_id"])
            if not dataset:
                raise ValueError("Dataset not found.")
            logo_url, brand_identity, logo_source = _brand_context(
                payload["business_request"],
                payload.get("logo_url"),
            )
            # The suggested request on our sample always gives the same answer, so it is made only once.
            # People with their own key still see their own AI at work.
            access = ai_access.current.get()
            key = saved.sample_key(dataset, payload["business_request"], payload.get("logo_url")) if not access or access.shared else None
            result = saved.load(key) if key else None
            if result:
                result["dashboard"]["dataset_id"] = dataset.id
                ai_access.note("This is the ready-made example for the sample data. Change the request to have AI build a new one.")
            else:
                result = dashboard_workflow.invoke(
                    _workflow_input(
                        dataset,
                        payload["business_request"],
                        logo_url=logo_url,
                        logo_source=logo_source,
                        brand_identity=brand_identity,
                        run_id=run_id,
                    ),
                    config={"recursion_limit": 60},
                )
                if key and access and not ai_access.notes.get():
                    saved.store(key, {name: result[name] for name in ("dashboard", "data_analysis", "business_analysis", "evaluation", "iteration")})
            dashboard, schema = _persist_new_dashboard(
                db,
                dataset,
                payload["business_request"],
                result,
                run_id,
            )
        update_workflow_run(
            run_id,
            status="completed",
            node="published",
            stage="Dashboard ready",
            message="The evaluated dashboard is ready for review.",
            progress=100,
            iteration=result["iteration"],
            result={
                "dashboard_id": dashboard.id,
                "dashboard": schema.model_dump(mode="json"),
                "ai_note": _ai_note(),
            },
        )
    except Exception as exc:
        log.exception("workflow failed")
        if _publish_saved(run_id):  # another worker finished the same job first
            return
        fail_workflow_run(run_id, str(exc) if type(exc) is ValueError else "The dashboard could not be finished. Please try again.")


def _run_chat_background(run_id: str, dashboard_id: int, message: str) -> None:
    try:
        if _publish_saved(run_id):
            return
        with SessionLocal() as db:
            record = db.get(Dashboard, dashboard_id)
            if not record:
                raise ValueError("Dashboard not found.")
            dataset = db.get(Dataset, record.dataset_id)
            previous_run = _latest_run(db, record.id)
            if not dataset or not previous_run:
                raise ValueError("Dashboard workflow context is unavailable.")
            current = DashboardSchema.model_validate(record.schema)
            brand_identity = (
                {
                    "company_name": current.company_name,
                    "primary_color": current.theme.get("primary", "#111827"),
                    "accent_color": current.theme.get("accent", "#00ADEF"),
                }
                if current.company_name
                else None
            )
            result = dashboard_workflow.invoke(
                _workflow_input(
                    dataset,
                    record.business_request,
                    current_dashboard=current.model_dump(mode="json"),
                    data_analysis=previous_run.data_analysis,
                    business_analysis=previous_run.business_analysis,
                    feedback=message,
                    logo_url=current.logo_url,
                    logo_source=current.logo_source,
                    brand_identity=brand_identity,
                    run_id=run_id,
                ),
                config={"recursion_limit": 60},
            )
            schema = DashboardSchema.model_validate(result["dashboard"])
            record.title = schema.title
            record.schema = schema.model_dump(mode="json")
            _save_run(db, record.id, result)
            db.add(DashboardMessage(dashboard_id=record.id, role="user", content=message))
            assistant_message = (
                f"Revision {schema.revision} is ready with status {schema.workflow_status} "
                f"and score {schema.quality_score}/100."
            )
            db.add(
                DashboardMessage(
                    dashboard_id=record.id,
                    role="assistant",
                    content=assistant_message,
                )
            )
            db.add(FinishedRun(run_id=run_id, dashboard_id=record.id, message=assistant_message, ai_note=_ai_note()))
            db.commit()
        update_workflow_run(
            run_id,
            status="completed",
            node="published",
            stage="Revision ready",
            message="The evaluated revision is ready.",
            progress=100,
            iteration=result["iteration"],
            result={
                "dashboard_id": dashboard_id,
                "message": assistant_message,
                "dashboard": schema.model_dump(mode="json"),
                "ai_note": _ai_note(),
            },
        )
    except Exception as exc:
        log.exception("workflow failed")
        if _publish_saved(run_id):  # another worker finished the same job first
            return
        fail_workflow_run(run_id, str(exc) if type(exc) is ValueError else "The dashboard could not be finished. Please try again.")


RUNNERS = {"generate": _run_generate_background, "refine": _run_chat_background}


def run_job(kind: str, run_id: str, owner_id: int, arguments: list) -> None:
    _in_slot(owner_id, RUNNERS[kind], run_id, *arguments)


def _start_run(kind: str, user: User, *arguments) -> dict:
    """Queue the run for a worker, or do it in this process when there is no Redis."""
    ai_runs.use(str(user.id))
    try:
        run = create_workflow_run(kind, user.id)
        if settings.redis_url:
            add_job(run["run_id"], user.id, kind, list(arguments))
            return run
    except RedisError:
        log.exception("the queue could not be reached")
        raise HTTPException(503, "Dashboards can't be made right now. Please try again in a minute.") from None
    Thread(target=run_job, args=(kind, run["run_id"], user.id, list(arguments)), daemon=True).start()
    return run


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/config")
def public_config():
    return {"hosted_demo": settings.hosted_demo, "keep_days": settings.demo_keep_days if settings.hosted_demo else None}


class AiKeyCheck(BaseModel):
    provider: str = Field(max_length=40)
    key: str = Field(max_length=400)


class AiKeyChoice(AiKeyCheck):
    model: str = Field(max_length=120)


def _ai_settings(db: Session, user: User) -> dict:
    record = db.get(AiKey, user.id)
    return {
        "providers": [{"id": key, "name": value[0]} for key, value in ai_access.PROVIDERS.items()],
        "own": {"provider": record.provider, "model": record.model} if record else None,
        "shared_available": ai_access.shared_ready(db),
    }


@private.get("/ai_settings")
def ai_settings(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    return _ai_settings(db, user)


@private.post("/ai_settings/models")
def ai_models(payload: AiKeyCheck, user: User = Depends(current_user)):
    key_checks.use(str(user.id))
    try:
        return {"models": ai_access.list_models(payload.provider, payload.key.strip())}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@private.put("/ai_settings")
def save_ai_key(payload: AiKeyChoice, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    try:
        ai_access.save_key(db, user.id, payload.provider, payload.key.strip(), payload.model.strip())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return _ai_settings(db, user)


@private.delete("/ai_settings")
def remove_ai_key(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    db.query(AiKey).filter(AiKey.user_id == user.id).delete()
    db.commit()
    return _ai_settings(db, user)


@private.get("/live_connections")
def list_live_connections(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    records = db.query(LiveConnection).filter(LiveConnection.owner_id == user.id).order_by(LiveConnection.created_at.desc()).all()
    return [{"id": item.id, "name": item.name, "allowed_tables": item.allowed_tables}
            for item in records]


@private.post("/live_connections", status_code=201)
def create_live_connection(payload: LiveConnectionRequest, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    if not settings.live_connection_secret_prefix:
        raise HTTPException(503, "Live connection secret storage is not configured.")
    _not_in_demo()
    connections.use(str(user.id))
    try:
        validate_url(payload.database_url)
        tables = validate_tables(payload.allowed_tables)
        source_schema(payload.database_url, tables, require_readonly=True)
    except Exception as exc:
        raise HTTPException(400, "Connection must use an accessible read-only PostgreSQL role and allowed tables.") from exc
    arn = None
    try:
        arn = save_secret(payload.database_url)
        record = LiveConnection(owner_id=user.id, name=payload.name, secret_arn=arn, allowed_tables=tables)
        db.add(record)
        db.commit()
        db.refresh(record)
    except Exception:
        db.rollback()
        if arn:
            try:
                delete_secret(arn)
            except Exception:
                pass
        raise HTTPException(502, "Could not save the connection securely.") from None
    return {"id": record.id, "name": record.name, "allowed_tables": record.allowed_tables}


@private.get("/live_connections/{connection_id}/schema")
def live_connection_schema(connection_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    record = owned(db, LiveConnection, connection_id, user, "Live connection")
    try:
        return {"tables": source_schema(load_secret(record.secret_arn), record.allowed_tables)}
    except Exception:
        raise HTTPException(502, "Could not inspect the live database.") from None


@private.post("/live_connections/{connection_id}/ask")
def ask_live_connection(
    connection_id: int,
    payload: LiveQuestionRequest,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    record = owned(db, LiveConnection, connection_id, user, "Live connection")
    try:
        with ai_access.ai_for(user.id):
            return ask_live(record.secret_arn, record.allowed_tables, payload.question)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception:
        raise HTTPException(502, "The governed query could not be completed.") from None


@private.delete("/live_connections/{connection_id}", status_code=204)
def remove_live_connection(connection_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    record = owned(db, LiveConnection, connection_id, user, "Live connection")
    try:
        delete_secret(record.secret_arn)
    except Exception:
        raise HTTPException(502, "Could not schedule credential deletion.") from None
    db.delete(record)
    db.commit()
    return Response(status_code=204)


@private.get("/datasets", response_model=list[DatasetResponse])
def list_datasets(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    records = db.query(Dataset).filter(Dataset.owner_id == user.id).order_by(Dataset.created_at.desc()).all()
    seen: set[str] = set()
    unique: list[Dataset] = []
    for record in records:
        key = record.name.strip().casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    return unique


@private.get("/datasets/{dataset_id}", response_model=DatasetResponse)
def get_dataset(dataset_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    dataset = owned(db, Dataset, dataset_id, user, "Dataset")
    return dataset


@private.get("/datasets/{dataset_id}/preview")
def preview_dataset(
    dataset_id: int,
    table_id: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    dataset = owned(db, Dataset, dataset_id, user, "Dataset")
    tables = read_dataset_tables(dataset.file_path)
    selected_id = table_id or next(iter(tables), None)
    if not selected_id or selected_id not in tables:
        raise HTTPException(404, "Table not found.")
    frame = tables[selected_id].head(limit).copy()
    frame = frame.astype(object).where(frame.notna(), None)
    return {
        "dataset_id": dataset.id,
        "table_id": selected_id,
        "columns": [str(column) for column in frame.columns],
        "rows": frame.to_dict(orient="records"),
        "total_rows": len(tables[selected_id]),
    }


@private.get("/datasets/{dataset_id}/understanding")
def understand_dataset(dataset_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    """What was measured about the data, and what the AI thinks it means once it has looked."""
    dataset = owned(db, Dataset, dataset_id, user, "Dataset")
    spec = saved.load(saved.analysis_key(dataset.id, dataset.file_path))
    return {
        "summary": spec["dataset_summary"] if spec else None,
        "meanings": [
            {"table_id": item["table_id"], "name": item["name"], "meaning": item["business_meaning"]}
            for item in spec["semantic_columns"]
        ] if spec else [],
    }


def _archive_dataset_version(db: Session, dataset: Dataset, operation: str) -> None:
    version_count = (
        db.query(DatasetVersion)
        .filter(DatasetVersion.dataset_id == dataset.id)
        .count()
    )
    db.add(
        DatasetVersion(
            dataset_id=dataset.id,
            version=version_count + 1,
            file_path=dataset.file_path,
            row_count=dataset.row_count,
            column_count=dataset.column_count,
            profile=dataset.profile,
            operation=operation,
        )
    )


def _missing_dashboard_fields(
    db: Session,
    dataset: Dataset,
    tables: dict[str, pd.DataFrame],
) -> list[str]:
    required: dict[str, set[str]] = {}
    dashboards = db.query(Dashboard).filter(Dashboard.dataset_id == dataset.id).all()
    for dashboard in dashboards:
        schema = DashboardSchema.model_validate(dashboard.schema)
        for filter_spec in schema.filters:
            required.setdefault(filter_spec.table_id, set()).add(filter_spec.field)
        for component in schema.components:
            required.setdefault(component.query.table_id, set()).add(component.query.metric)
            if component.query.group_by:
                required[component.query.table_id].add(component.query.group_by)
    return [
        f"{table_id}.{field}"
        for table_id, fields in required.items()
        for field in fields
        if table_id not in tables or field not in tables[table_id].columns
    ]
@private.get("/datasets/{dataset_id}/versions")
def dataset_versions(dataset_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    owned(db, Dataset, dataset_id, user, "Dataset")
    versions = (
        db.query(DatasetVersion)
        .filter(DatasetVersion.dataset_id == dataset_id)
        .order_by(DatasetVersion.version.desc())
        .all()
    )
    return {
        "versions": [
            {
                "id": item.id,
                "version": item.version,
                "operation": item.operation,
                "row_count": item.row_count,
                "column_count": item.column_count,
                "created_at": item.created_at,
            }
            for item in versions
        ]
    }


@private.post("/upload_dataset", response_model=DatasetResponse)
async def upload_dataset(
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    _check_room(db, user)
    if not files:
        raise HTTPException(400, "Upload at least one CSV or Excel file.")
    if len(files) > MAX_FILES:
        raise HTTPException(400, f"Upload at most {MAX_FILES} files at a time.")
    entries: list[dict] = []
    used_ids: set[str] = set()
    try:
        for file in files:
            suffix = Path(file.filename or "").suffix.lower()
            if suffix not in {".csv", ".xlsx", ".xls"}:
                raise ValueError(f"{file.filename}: only CSV and Excel files are supported.")
            content = await read_upload(file, settings.max_upload_mb)
            check_workbook(content)
            path = settings.upload_dir / f"{uuid4().hex}{suffix}"
            path.write_bytes(content)
            entries.extend(
                discover_file_tables(
                    path,
                    file.filename or path.name,
                    used_ids,
                )
            )
        manifest = write_dataset_manifest(
            entries,
            settings.upload_dir / f"dataset-{uuid4().hex}.json",
        )
        tables = read_dataset_tables(manifest)
        empty = [table_id for table_id, frame in tables.items() if frame.empty]
        if empty:
            raise ValueError(f"Empty tables: {', '.join(empty)}")
        profile = profile_dataset_tables(tables, entries)
    except Exception as exc:
        raise _refuse(exc, "Could not read dataset") from exc

    names = [file.filename or "dataset" for file in files]
    display_name = names[0] if len(names) == 1 else f"{names[0]} + {len(names) - 1} more"
    existing = next(
        (
            record
            for record in db.query(Dataset).filter(Dataset.owner_id == user.id).order_by(Dataset.created_at.desc()).all()
            if record.name.strip().casefold() == display_name.strip().casefold()
        ),
        None,
    )
    if existing:
        old_table_ids = [table["id"] for table in existing.profile.get("tables", [])]
        if len(old_table_ids) == len(entries):
            for entry, old_id in zip(entries, old_table_ids, strict=True):
                entry["id"] = old_id
            manifest = write_dataset_manifest(entries, manifest)
            tables = read_dataset_tables(manifest)
            profile = profile_dataset_tables(tables, entries)
        missing = _missing_dashboard_fields(db, existing, tables)
        if missing:
            raise HTTPException(
                409,
                "Same-name upload would break existing dashboards. Missing fields: "
                + ", ".join(missing[:12]),
            )
        _archive_dataset_version(db, existing, "same-name upload")
        existing.file_path = str(manifest)
        existing.row_count = profile.rows
        existing.column_count = profile.columns
        existing.profile = profile.model_dump()
        db.commit()
        db.refresh(existing)
        return existing

    dataset = Dataset(
        owner_id=user.id,
        name=display_name,
        file_path=str(manifest),
        row_count=profile.rows,
        column_count=profile.columns,
        profile=profile.model_dump(),
    )
    db.add(dataset)
    db.commit()
    db.refresh(dataset)
    return dataset


@private.post("/connect_database", response_model=DatasetResponse)
def connect_database(payload: DatabaseImportRequest, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    """Import a governed snapshot from one database table without storing credentials."""
    _not_in_demo()
    connections.use(str(user.id))
    try:
        parsed = check_source_url(payload.database_url)
    except ValueError as exc:
        raise _refuse(exc, "Could not import database table") from exc
    return _import_table(payload, parsed, db, user)


def _import_table(payload: DatabaseImportRequest, parsed: URL, db: Session, user: User) -> Dataset:
    try:
        source = create_source_engine(parsed, pool_pre_ping=True, connect_args={"connect_timeout": 10})
        inspector = inspect(source)
        available = inspector.get_table_names(schema=payload.schema_name)
        if payload.table_name not in available:
            raise ValueError(
                f"Table '{payload.table_name}' was not found. Available: {', '.join(available[:20])}"
            )
        metadata = MetaData()
        source_table = Table(
            payload.table_name,
            metadata,
            schema=payload.schema_name,
            autoload_with=source,
        )
        with source.connect() as connection:
            result = connection.execute(select(source_table).limit(payload.row_limit))
            frame = pd.DataFrame(result.fetchall(), columns=result.keys())
        source.dispose()
        if frame.empty:
            raise ValueError("The selected table is empty.")

        snapshot_path = settings.upload_dir / f"database-{uuid4().hex}.csv"
        frame.to_csv(snapshot_path, index=False)
        # Read it back as dashboards will: database dates and decimals aren't JSON values.
        frame = pd.read_csv(snapshot_path)
        table_id = table_slug(payload.table_name)
        entry = {
            "id": table_id,
            "name": payload.table_name,
            "source_file": f"database:{payload.table_name}",
            "path": str(snapshot_path),
            "sheet_name": None,
        }
        manifest = write_dataset_manifest(
            [entry],
            settings.upload_dir / f"dataset-{uuid4().hex}.json",
        )
        profile = profile_dataset_tables({table_id: frame}, [entry])
    except Exception as exc:
        raise _refuse(exc, "Could not import database table") from exc

    display_name = payload.dataset_name or f"{parsed.database or 'database'} · {payload.table_name}"
    existing = next(
        (
            record
            for record in db.query(Dataset).filter(Dataset.owner_id == user.id).order_by(Dataset.created_at.desc()).all()
            if record.name.strip().casefold() == display_name.strip().casefold()
        ),
        None,
    )
    if existing:
        missing = _missing_dashboard_fields(db, existing, {table_id: frame})
        if missing:
            raise HTTPException(
                409,
                "Database refresh would break existing dashboards. Missing fields: "
                + ", ".join(missing[:12]),
            )
        _archive_dataset_version(db, existing, "database refresh")
        existing.file_path = str(manifest)
        existing.row_count = profile.rows
        existing.column_count = profile.columns
        existing.profile = profile.model_dump()
        dataset = existing
    else:
        dataset = Dataset(
            owner_id=user.id,
            name=display_name,
            file_path=str(manifest),
            row_count=profile.rows,
            column_count=profile.columns,
            profile=profile.model_dump(),
        )
        db.add(dataset)
    db.commit()
    db.refresh(dataset)
    return dataset


@private.post("/datasets/connect_curated_tlc", response_model=DatasetResponse)
def connect_curated_tlc(
    table: str = Query(default="tlc_daily", pattern="^(tlc_daily|tlc_pickup_zone)$"),
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    """Register a small Spark-curated serving table using server-side credentials."""
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise HTTPException(409, "The curated TLC connector requires PostgreSQL.")
    payload = DatabaseImportRequest(
        database_url="the server's own database",
        schema_name="curated",
        table_name=table,
        dataset_name=f"NYC TLC · {table}",
    )
    return _import_table(payload, url, db, user)


@private.post("/datasets/sample", response_model=DatasetResponse)
async def add_sample_dataset(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    """Add the made-up furniture sales data, so people can try the app without a file."""
    with saved.SAMPLE.open("rb") as content:
        return await upload_dataset([UploadFile(content, filename="Sample furniture sales.csv")], db, user)


@private.post("/datasets/{dataset_id}/replace", response_model=DatasetResponse)
async def replace_dataset(
    dataset_id: int,
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    dataset = owned(db, Dataset, dataset_id, user, "Dataset")
    if not files:
        raise HTTPException(400, "Upload at least one CSV or Excel file.")
    if len(files) > MAX_FILES:
        raise HTTPException(400, f"Upload at most {MAX_FILES} files at a time.")

    entries: list[dict] = []
    used_ids: set[str] = set()
    try:
        for file in files:
            suffix = Path(file.filename or "").suffix.lower()
            if suffix not in {".csv", ".xlsx", ".xls"}:
                raise ValueError(f"{file.filename}: only CSV and Excel files are supported.")
            content = await read_upload(file, settings.max_upload_mb)
            check_workbook(content)
            path = settings.upload_dir / f"{uuid4().hex}{suffix}"
            path.write_bytes(content)
            entries.extend(discover_file_tables(path, file.filename or path.name, used_ids))

        old_table_ids = [table["id"] for table in dataset.profile.get("tables", [])]
        if len(old_table_ids) == len(entries):
            for entry, old_id in zip(entries, old_table_ids, strict=True):
                entry["id"] = old_id
        manifest = write_dataset_manifest(
            entries,
            settings.upload_dir / f"dataset-{uuid4().hex}.json",
        )
        tables = read_dataset_tables(manifest)
        if any(frame.empty for frame in tables.values()):
            raise ValueError("Replacement contains an empty table.")

        required: dict[str, set[str]] = {}
        dashboards = db.query(Dashboard).filter(Dashboard.dataset_id == dataset.id).all()
        for dashboard in dashboards:
            schema = DashboardSchema.model_validate(dashboard.schema)
            for filter_spec in schema.filters:
                required.setdefault(filter_spec.table_id, set()).add(filter_spec.field)
            for component in schema.components:
                required.setdefault(component.query.table_id, set()).add(component.query.metric)
                if component.query.group_by:
                    required[component.query.table_id].add(component.query.group_by)
        missing = [
            f"{table_id}.{field}"
            for table_id, fields in required.items()
            for field in fields
            if table_id not in tables or field not in tables[table_id].columns
        ]
        if missing:
            raise ValueError(
                "Replacement would break existing dashboards. Missing fields: "
                + ", ".join(missing[:12])
            )
        profile = profile_dataset_tables(tables, entries)
    except Exception as exc:
        raise _refuse(exc, "Could not replace dataset") from exc

    _archive_dataset_version(db, dataset, "replace")
    dataset.name = files[0].filename or dataset.name
    dataset.file_path = str(manifest)
    dataset.row_count = profile.rows
    dataset.column_count = profile.columns
    dataset.profile = profile.model_dump()
    db.commit()
    db.refresh(dataset)
    return dataset


@private.post("/upload_logo")
async def upload_logo(file: UploadFile = File(...)):
    content = await read_upload(file, 5)
    try:
        content = clean_image(content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    name = f"logo-{uuid4().hex}.png"
    path = settings.upload_dir / name
    path.write_bytes(content)
    persist_file(path, prefix="logos")
    return {"logo_url": f"{settings.backend_public_url.rstrip('/')}/uploads/{name}"}


@private.post("/generate_dashboard", response_model=GenerateDashboardResponse)
def generate_dashboard(payload: GenerateDashboardRequest, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    dataset = owned(db, Dataset, payload.dataset_id, user, "Dataset")
    logo = _checked_logo(payload.logo_url)
    ai_runs.use(str(user.id))
    with _slots, ai_access.ai_for(user.id):
        logo_url, brand_identity, logo_source = _brand_context(payload.business_request, logo)
        result = dashboard_workflow.invoke(
            _workflow_input(
                dataset,
                payload.business_request,
                logo_url=logo_url,
                logo_source=logo_source,
                brand_identity=brand_identity,
            ),
            config={"recursion_limit": 60},
        )
    dashboard, schema = _persist_new_dashboard(
        db,
        dataset,
        payload.business_request,
        result,
    )
    return {"dashboard_id": dashboard.id, "dashboard": schema}


@private.post("/workflow_runs/generate")
def start_generate_workflow(payload: GenerateDashboardRequest, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    owned(db, Dataset, payload.dataset_id, user, "Dataset")
    payload.logo_url = _checked_logo(payload.logo_url)
    return _start_run("generate", user, payload.model_dump(mode="json"))


@private.post("/dashboards/{dashboard_id}/workflow_runs")
def start_chat_workflow(
    dashboard_id: int,
    payload: ChatRefinementRequest,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    owned(db, Dashboard, dashboard_id, user, "Dashboard")
    return _start_run("refine", user, dashboard_id, payload.message)


@private.get("/workflow_runs/{run_id}")
def workflow_run_status(run_id: str, user: User = Depends(current_user)):
    run = get_workflow_run(run_id, user.id)
    if not run:
        raise HTTPException(404, "Workflow run not found.")
    return run


STREAM_SECONDS = 300  # then the browser reconnects, which checks the sign-in again
MAX_STREAMS = 6
_streams: Counter[int] = Counter()


@private.get("/workflow_runs/{run_id}/events")
def workflow_run_events(run_id: str, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    """Send each change of a run to the browser as it happens (server-sent events)."""
    owner_id = user.id
    if not get_workflow_run(run_id, owner_id):
        raise HTTPException(404, "Workflow run not found.")
    if _streams[owner_id] >= MAX_STREAMS:
        raise HTTPException(429, "Too many open pages are watching. Please close some.")
    db.close()  # a long answer must not hold a database connection

    async def events():
        _streams[owner_id] += 1
        try:
            async for run in watch_workflow_run(run_id, owner_id, STREAM_SECONDS):
                yield f"data: {json.dumps(run)}\n\n" if run else "event: ping\ndata: {}\n\n"
        except RedisError:
            log.warning("a progress stream lost Redis")  # the page reconnects or asks instead
        finally:
            _streams[owner_id] -= 1

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@private.get("/dashboards/{dashboard_id}", response_model=GenerateDashboardResponse)
def get_dashboard(dashboard_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    record = owned(db, Dashboard, dashboard_id, user, "Dashboard")
    return {
        "dashboard_id": record.id,
        "dashboard": prepare_dashboard_for_display(
            DashboardSchema.model_validate(record.schema)
        ),
    }


@private.get("/dashboards")
def list_dashboards(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    records = db.query(Dashboard).filter(Dashboard.owner_id == user.id).order_by(Dashboard.updated_at.desc()).all()
    seen: set[tuple[int, str]] = set()
    unique: list[Dashboard] = []
    for record in records:
        key = (record.dataset_id, record.title.strip().casefold())
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    return {
        "dashboards": [
            {
                "id": record.id,
                "title": record.title,
                "dataset_id": record.dataset_id,
                "business_request": record.business_request,
                "component_count": len(record.schema.get("components", [])),
                "filter_count": len(record.schema.get("filters", [])),
                "status": record.schema.get("workflow_status", "draft"),
                "quality_score": record.schema.get("quality_score", 0),
                "updated_at": record.updated_at,
            }
            for record in unique
        ]
    }


@private.get("/report_templates")
def report_templates():
    return {"templates": list_report_templates()}


@private.post(
    "/dashboards/{dashboard_id}/chat",
    response_model=ChatRefinementResponse,
)
def refine_with_chat(
    dashboard_id: int,
    payload: ChatRefinementRequest,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    record = owned(db, Dashboard, dashboard_id, user, "Dashboard")
    dataset = db.get(Dataset, record.dataset_id)
    ai_runs.use(str(user.id))
    run = _latest_run(db, record.id)
    if not dataset or not run:
        raise HTTPException(409, "Dashboard workflow context is unavailable.")
    current = DashboardSchema.model_validate(record.schema)
    with _slots, ai_access.ai_for(user.id):
        result = dashboard_workflow.invoke(
            _workflow_input(
                dataset,
                record.business_request,
                current_dashboard=current.model_dump(mode="json"),
                data_analysis=run.data_analysis,
                business_analysis=run.business_analysis,
                feedback=payload.message,
                logo_url=current.logo_url,
            ),
            config={"recursion_limit": 60},
        )
    schema = DashboardSchema.model_validate(result["dashboard"])
    record.title = schema.title
    record.schema = schema.model_dump(mode="json")
    _save_run(db, record.id, result)
    db.add(DashboardMessage(dashboard_id=record.id, role="user", content=payload.message))
    assistant_message = (
        f"Revision {schema.revision} is ready with status {schema.workflow_status} "
        f"and score {schema.quality_score}/100."
    )
    db.add(DashboardMessage(dashboard_id=record.id, role="assistant", content=assistant_message))
    db.commit()
    return {
        "dashboard_id": record.id,
        "message": assistant_message,
        "dashboard": schema,
    }


@private.get("/dashboards/{dashboard_id}/messages")
def dashboard_messages(dashboard_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    owned(db, Dashboard, dashboard_id, user, "Dashboard")
    messages = (
        db.query(DashboardMessage)
        .filter(DashboardMessage.dashboard_id == dashboard_id)
        .order_by(DashboardMessage.id.asc())
        .all()
    )
    return {
        "messages": [
            {"id": item.id, "role": item.role, "content": item.content}
            for item in messages
        ]
    }


@private.get("/dashboards/{dashboard_id}/download")
def download_dashboard(
    dashboard_id: int,
    template_id: str = Query(default="generic-executive"),
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    record = owned(db, Dashboard, dashboard_id, user, "Dashboard")
    dataset = db.get(Dataset, record.dataset_id)
    if not dataset:
        raise HTTPException(404, "Dataset not found.")
    schema = DashboardSchema.model_validate(record.schema)
    try:
        rendered, artifact = render_dashboard(
            schema,
            read_dataset_tables(dataset.file_path),
            template_id=template_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    safe_name = "".join(character if character.isalnum() else "-" for character in rendered.title).strip("-")
    return Response(
        content=artifact.html,
        media_type="text/html",
        headers={"Content-Disposition": f'attachment; filename="{safe_name or "dashboard"}.html"'},
    )


@private.get("/dashboards/{dashboard_id}/answer")
def answer_page(
    dashboard_id: int,
    download: bool = False,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    """The one-page answer. It runs in a sandbox, so its script can reach neither the account nor the network."""
    record = owned(db, Dashboard, dashboard_id, user, "Dashboard")
    dataset = db.get(Dataset, record.dataset_id)
    if not dataset:
        raise HTTPException(404, "Dataset not found.")
    try:
        page = render_answer(DashboardSchema.model_validate(record.schema).answer, read_dataset_tables(dataset.file_path))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    script = base64.b64encode(hashlib.sha256(page.rsplit("<script>", 1)[1].split("</script>", 1)[0].encode()).digest()).decode()
    headers = {
        "Content-Security-Policy": f"sandbox allow-scripts; default-src 'none'; script-src 'sha256-{script}'; style-src 'unsafe-inline'; "
        f"base-uri 'none'; form-action 'none'; frame-ancestors 'self' {' '.join(allowed_origins())}",
        "X-Frame-Options": "SAMEORIGIN",
    }
    if download:
        headers["Content-Disposition"] = 'attachment; filename="answer.html"'
    return Response(page, media_type="text/html", headers=headers)


@private.post("/modify_dashboard", response_model=GenerateDashboardResponse)
def modify_dashboard(payload: ModifyDashboardRequest, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    record = owned(db, Dashboard, payload.dashboard_id, user, "Dashboard")
    if payload.dashboard:
        schema = payload.dashboard
        schema.dataset_id = record.dataset_id
        if schema.logo_url != record.schema.get("logo_url"):
            schema.logo_url = _checked_logo(schema.logo_url)
        record.title = schema.title
        record.schema = schema.model_dump(mode="json")
        db.commit()
        return {"dashboard_id": record.id, "dashboard": schema}
    if payload.instruction:
        refined = refine_with_chat(
            record.id,
            ChatRefinementRequest(message=payload.instruction),
            db,
            user,
        )
        return {"dashboard_id": record.id, "dashboard": refined["dashboard"]}
    raise HTTPException(400, "Provide an instruction or dashboard schema.")


@private.post("/generate_insights")
def generate_insights(payload: InsightsRequest, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)):
    record = owned(db, Dashboard, payload.dashboard_id, user, "Dashboard")
    return {"dashboard_id": record.id, "insights": record.schema.get("insights", [])}


@private.get("/query")
def query_dataset(
    dataset_id: int,
    metric: str,
    table_id: str = "main",
    aggregation: str = "sum",
    group_by: str | None = None,
    sort: str = "desc",
    filter_field: list[str] | None = Query(default=None),
    filter_value: list[str] | None = Query(default=None),
    limit: int = Query(12, ge=1, le=100),
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    dataset = owned(db, Dataset, dataset_id, user, "Dataset")
    valid_fields = {
        (column.get("table_id", "main"), column["name"])
        for column in dataset.profile["column_profiles"]
    }
    if (table_id, metric) not in valid_fields or (
        group_by and (table_id, group_by) not in valid_fields
    ):
        raise HTTPException(400, "Query references an unknown field.")
    fields = filter_field or []
    values = filter_value or []
    if len(fields) != len(values) or any((table_id, field) not in valid_fields for field in fields):
        raise HTTPException(400, "Filters are invalid.")
    try:
        query = QuerySchema(
            table_id=table_id,
            metric=metric,
            aggregation=aggregation,
            group_by=group_by,
            sort=sort,
            limit=limit,
        )
        filters = dict(zip(fields, values, strict=True))
        tables = read_dataset_tables(dataset.file_path)
        if table_id not in tables:
            raise ValueError("Unknown table.")
        return execute_query(tables[table_id], query, filters)
    except Exception as exc:
        raise _refuse(exc, "Could not execute query") from exc


@private.get("/filter_options")
def filter_options(
    dataset_id: int,
    field: str,
    table_id: str = "main",
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
):
    dataset = owned(db, Dataset, dataset_id, user, "Dataset")
    valid_fields = {
        (column.get("table_id", "main"), column["name"])
        for column in dataset.profile["column_profiles"]
    }
    if (table_id, field) not in valid_fields:
        raise HTTPException(400, "Unknown filter field.")
    tables = read_dataset_tables(dataset.file_path)
    values = tables[table_id][field].dropna().astype(str).value_counts().head(50).index
    return {"options": values.tolist()}


app.include_router(private)


if settings.frontend_build_dir:

    class Page(StaticFiles):
        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            response.headers["Content-Security-Policy"] = PAGE_POLICY
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return response

    app.mount("/", Page(directory=settings.frontend_build_dir, html=True), name="page")
