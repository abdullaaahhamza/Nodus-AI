from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import BusinessRuleViolation, NotFound
from app.core.pagination import Page, PageParams, paginate
from app.db.session import get_db
from app.modules.catalog import service
from app.modules.catalog.models import Manufacturer, Medicine, MedicineCategory, TaxRate
from app.modules.catalog.schemas import (
    ImportResult,
    MedicineIn,
    MedicineOut,
    MedicineUpdate,
    NamedOut,
    TaxRateOut,
)

router = APIRouter(tags=["medicines"])
MAX_IMPORT_BYTES = 5 * 1024 * 1024


@router.get("/medicines", response_model=Page[MedicineOut])
def list_medicines(
    params: PageParams = Depends(),
    q: str | None = None,
    category_id: uuid.UUID | None = None,
    schedule: str | None = None,
    active: bool | None = True,
    ctx: AuthContext = Depends(require("medicine:read")),
    db: Session = Depends(get_db),
):
    stmt = service.search_stmt(ctx, q, category_id, schedule, active).order_by(Medicine.brand_name)
    rows, total = paginate(
        db, stmt, params, {"name": Medicine.brand_name, "sku": Medicine.sku, "generic": Medicine.generic_name}
    )
    return Page(items=[MedicineOut.of(m) for m in rows], total=total, page=params.page, page_size=params.page_size)


@router.get("/medicines/search", response_model=list[MedicineOut])
def quick_search(
    q: str = Query(min_length=1),
    limit: int = Query(15, le=50),
    ctx: AuthContext = Depends(require("medicine:read")),
    db: Session = Depends(get_db),
):
    """Typeahead/barcode lookup for POS and forms. Exact barcode/SKU matches come first."""
    exact = (
        db.execute(
            select(Medicine).where(
                Medicine.organization_id == ctx.org_id,
                Medicine.is_active.is_(True),
                (Medicine.barcode == q) | (Medicine.sku == q),
            )
        )
        .unique()
        .scalars()
        .all()
    )
    rest = db.execute(service.search_stmt(ctx, q).order_by(Medicine.brand_name).limit(limit)).unique().scalars().all()
    seen, out = set(), []
    for m in [*exact, *rest]:
        if m.id not in seen:
            seen.add(m.id)
            out.append(MedicineOut.of(m))
    return out[:limit]


@router.post("/medicines", response_model=MedicineOut, status_code=201)
def create_medicine(
    data: MedicineIn, ctx: AuthContext = Depends(require("medicine:manage")), db: Session = Depends(get_db)
):
    ctx.require("medicine:manage")
    med = service.create_medicine(db, ctx, data)
    db.commit()
    return MedicineOut.of(med)


@router.get("/medicines/{medicine_id}", response_model=MedicineOut)
def get_medicine(
    medicine_id: uuid.UUID, ctx: AuthContext = Depends(require("medicine:read")), db: Session = Depends(get_db)
):
    return MedicineOut.of(service.get_medicine(db, ctx, medicine_id))


@router.patch("/medicines/{medicine_id}", response_model=MedicineOut)
def update_medicine(
    medicine_id: uuid.UUID,
    data: MedicineUpdate,
    ctx: AuthContext = Depends(require("medicine:manage")),
    db: Session = Depends(get_db),
):
    ctx.require("medicine:manage")
    med = service.update_medicine(db, ctx, medicine_id, data)
    db.commit()
    return MedicineOut.of(med)


@router.post("/medicines/import", response_model=ImportResult)
async def import_medicines(
    file: UploadFile = File(...),
    dry_run: bool = Query(True),
    ctx: AuthContext = Depends(require("medicine:manage")),
    db: Session = Depends(get_db),
):
    """CSV/XLSX import. Defaults to a dry run that validates every row and reports duplicates."""
    ctx.require("medicine:manage")
    content = await file.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise BusinessRuleViolation("File too large (max 5 MB)")
    result = service.import_medicines(db, ctx, file.filename or "upload.csv", content, dry_run)
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return result


@router.get("/medicines/import/template", response_model=list[str])
def import_template(ctx: AuthContext = Depends(require("medicine:read"))):
    return service.IMPORT_COLUMNS


@router.get("/medicine-categories", response_model=list[NamedOut])
def categories(ctx: AuthContext = Depends(require("medicine:read")), db: Session = Depends(get_db)):
    return (
        db.execute(
            select(MedicineCategory)
            .where(MedicineCategory.organization_id == ctx.org_id)
            .order_by(MedicineCategory.name)
        )
        .scalars()
        .all()
    )


@router.get("/manufacturers", response_model=list[NamedOut])
def manufacturers(ctx: AuthContext = Depends(require("medicine:read")), db: Session = Depends(get_db)):
    return (
        db.execute(select(Manufacturer).where(Manufacturer.organization_id == ctx.org_id).order_by(Manufacturer.name))
        .scalars()
        .all()
    )


@router.get("/tax-rates", response_model=list[TaxRateOut])
def tax_rates(ctx: AuthContext = Depends(require("medicine:read")), db: Session = Depends(get_db)):
    return (
        db.execute(
            select(TaxRate)
            .where((TaxRate.organization_id == ctx.org_id) | TaxRate.organization_id.is_(None))
            .order_by(TaxRate.hsn_prefix, TaxRate.effective_from.desc())
        )
        .scalars()
        .all()
    )


def _unused(_: NotFound) -> None:  # keep import for type-checkers
    return None
