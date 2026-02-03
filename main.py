from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    select,
)
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker
from pathlib import Path

DATABASE_URL = "sqlite:///./templates.db"

engine = create_engine(
    DATABASE_URL, connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

ROLE_AUTHOR = "автор"
ROLE_APPROVER = "согласующий"
ROLE_READER = "читатель"

ROLE_ALIASES = {
    "author": ROLE_AUTHOR,
    "approver": ROLE_APPROVER,
    "reader": ROLE_READER,
}

STATUS_DRAFT = "черновик"
STATUS_REVIEW = "на согласовании"
STATUS_PUBLISHED = "опубликован"


class Template(Base):
    __tablename__ = "templates"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    category = Column(String(100), nullable=False, index=True)
    status = Column(String(30), nullable=False, default=STATUS_DRAFT, index=True)
    author = Column(String(100), nullable=False, index=True)
    current_version_id = Column(Integer, ForeignKey("versions.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
        index=True,
    )

    versions = relationship(
        "TemplateVersion",
        back_populates="template",
        foreign_keys="TemplateVersion.template_id",
    )
    current_version = relationship(
        "TemplateVersion",
        foreign_keys=[current_version_id],
        post_update=True,
    )


class TemplateVersion(Base):
    __tablename__ = "versions"

    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("templates.id"), nullable=False, index=True)
    version_num = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    author = Column(String(100), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    template = relationship(
        "Template",
        back_populates="versions",
        foreign_keys=[template_id],
    )


class TemplateCreate(BaseModel):
    title: str = Field(..., max_length=200)
    category: str = Field(..., max_length=100)
    content: str


class TemplateUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    category: Optional[str] = Field(None, max_length=100)
    content: Optional[str] = None


class TemplateOut(BaseModel):
    id: int
    title: str
    category: str
    status: str
    author: str
    content: str
    version_num: int
    created_at: datetime
    updated_at: datetime


class VersionOut(BaseModel):
    id: int
    version_num: int
    content: str
    author: str
    created_at: datetime


app = FastAPI(title="Support Template Service")
WEB_PATH = Path(__file__).parent / "web" / "index.html"


def init_db() -> None:
    Base.metadata.create_all(bind=engine)


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_role(x_role: Optional[str] = Header(None)) -> str:
    raw_role = (x_role or "").strip().lower()
    role = ROLE_ALIASES.get(raw_role, raw_role)
    if role not in {ROLE_AUTHOR, ROLE_APPROVER, ROLE_READER}:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-Role must be one of: автор, согласующий, читатель, author, approver, reader",
        )
    return role


def get_user(x_user: Optional[str] = Header(None)) -> str:
    user = (x_user or "").strip()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-User header is required",
        )
    return user


def ensure_role(role: str, allowed: set[str]) -> None:
    if role not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Недостаточно прав",
        )


def ensure_status(template: Template, allowed: set[str]) -> None:
    if template.status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Неверный статус для операции",
        )


def to_out(template: Template) -> TemplateOut:
    if not template.current_version:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Template has no current version",
        )
    return TemplateOut(
        id=template.id,
        title=template.title,
        category=template.category,
        status=template.status,
        author=template.author,
        content=template.current_version.content,
        version_num=template.current_version.version_num,
        created_at=template.created_at,
        updated_at=template.updated_at,
    )


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/", response_class=HTMLResponse)
def root() -> HTMLResponse:
    if not WEB_PATH.exists():
        raise HTTPException(status_code=404, detail="Web UI not found")
    return HTMLResponse(WEB_PATH.read_text(encoding="utf-8"))


@app.post("/templates", response_model=TemplateOut)
def create_template(
    payload: TemplateCreate,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER})
    template = Template(
        title=payload.title,
        category=payload.category,
        status=STATUS_DRAFT,
        author=user,
    )
    db.add(template)
    db.flush()
    version = TemplateVersion(
        template_id=template.id,
        version_num=1,
        content=payload.content,
        author=user,
    )
    db.add(version)
    db.flush()
    template.current_version_id = version.id
    template.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(template)
    return to_out(template)


@app.get("/templates", response_model=list[TemplateOut])
def list_templates(
    q: Optional[str] = Query(None, description="Поиск по названию или содержимому"),
    category: Optional[str] = Query(None, description="Фильтр по категории"),
    status_filter: Optional[str] = Query(
        None, alias="status", description="Фильтр по статусу"
    ),
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> list[TemplateOut]:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER, ROLE_READER})
    stmt = (
        select(Template)
        .join(TemplateVersion, Template.current_version_id == TemplateVersion.id)
        .order_by(Template.updated_at.desc())
    )
    if category:
        stmt = stmt.where(Template.category == category)
    if status_filter:
        stmt = stmt.where(Template.status == status_filter)
    if q:
        query = f"%{q.lower()}%"
        stmt = stmt.where(
            Template.title.ilike(query)
            | TemplateVersion.content.ilike(query)
        )
    if role == ROLE_READER:
        stmt = stmt.where(Template.status == STATUS_PUBLISHED)
    if role == ROLE_AUTHOR:
        stmt = stmt.where(Template.author == user)
    templates = db.scalars(stmt).all()
    results: list[TemplateOut] = []
    for template in templates:
        if template.current_version:
            results.append(to_out(template))
    return results


@app.get("/templates/{template_id}", response_model=TemplateOut)
def get_template(
    template_id: int,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER, ROLE_READER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    if role == ROLE_READER and template.status != STATUS_PUBLISHED:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    if role == ROLE_AUTHOR and template.author != user:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    return to_out(template)


@app.delete("/templates/{template_id}", status_code=204)
def delete_template(
    template_id: int,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> Response:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    if role == ROLE_AUTHOR and template.author != user:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    if template.status != STATUS_DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Можно удалить только черновик",
        )
    db.query(TemplateVersion).filter(
        TemplateVersion.template_id == template_id
    ).delete()
    db.delete(template)
    db.commit()
    return Response(status_code=204)


@app.put("/templates/{template_id}", response_model=TemplateOut)
def update_template(
    template_id: int,
    payload: TemplateUpdate,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER})
    if (
        payload.title is None
        and payload.category is None
        and payload.content is None
    ):
        raise HTTPException(status_code=400, detail="Нет данных для обновления")
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    if role == ROLE_AUTHOR and template.author != user:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    ensure_status(template, {STATUS_DRAFT})
    if payload.title:
        template.title = payload.title
    if payload.category:
        template.category = payload.category
    if payload.content is not None:
        current_version = template.current_version
        if not current_version:
            raise HTTPException(status_code=500, detail="No current version")
        version = TemplateVersion(
            template_id=template.id,
            version_num=current_version.version_num + 1,
            content=payload.content,
            author=user,
        )
        db.add(version)
        db.flush()
        template.current_version_id = version.id
    template.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(template)
    return to_out(template)


@app.post("/templates/{template_id}/submit", response_model=TemplateOut)
def submit_for_review(
    template_id: int,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    if role == ROLE_AUTHOR and template.author != user:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    ensure_status(template, {STATUS_DRAFT})
    template.status = STATUS_REVIEW
    db.commit()
    db.refresh(template)
    return to_out(template)


@app.post("/templates/{template_id}/publish", response_model=TemplateOut)
def publish_template(
    template_id: int,
    role: str = Depends(get_role),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_APPROVER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    ensure_status(template, {STATUS_REVIEW})
    template.status = STATUS_PUBLISHED
    db.commit()
    db.refresh(template)
    return to_out(template)


@app.post("/templates/{template_id}/unpublish", response_model=TemplateOut)
def unpublish_template(
    template_id: int,
    role: str = Depends(get_role),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_APPROVER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    ensure_status(template, {STATUS_PUBLISHED})
    template.status = STATUS_DRAFT
    db.commit()
    db.refresh(template)
    return to_out(template)


@app.get("/templates/{template_id}/versions", response_model=list[VersionOut])
def list_versions(
    template_id: int,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> list[VersionOut]:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER, ROLE_READER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    if role == ROLE_READER and template.status != STATUS_PUBLISHED:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    if role == ROLE_AUTHOR and template.author != user:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    versions = (
        db.query(TemplateVersion)
        .filter(TemplateVersion.template_id == template_id)
        .order_by(TemplateVersion.version_num.desc())
        .all()
    )
    return [
        VersionOut(
            id=version.id,
            version_num=version.version_num,
            content=version.content,
            author=version.author,
            created_at=version.created_at,
        )
        for version in versions
    ]


@app.post("/templates/{template_id}/rollback/{version_id}", response_model=TemplateOut)
def rollback_template(
    template_id: int,
    version_id: int,
    role: str = Depends(get_role),
    user: str = Depends(get_user),
    db: Session = Depends(get_db),
) -> TemplateOut:
    ensure_role(role, {ROLE_AUTHOR, ROLE_APPROVER})
    template = db.get(Template, template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    if role == ROLE_AUTHOR and template.author != user:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    version = db.get(TemplateVersion, version_id)
    if not version or version.template_id != template_id:
        raise HTTPException(status_code=404, detail="Version not found")
    current_version = template.current_version
    if not current_version:
        raise HTTPException(status_code=500, detail="No current version")
    new_version = TemplateVersion(
        template_id=template.id,
        version_num=current_version.version_num + 1,
        content=version.content,
        author=user,
    )
    db.add(new_version)
    db.flush()
    template.current_version_id = new_version.id
    template.status = STATUS_DRAFT
    db.commit()
    db.refresh(template)
    return to_out(template)
