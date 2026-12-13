"""Medicine master: create/update with duplicate detection, search, CSV/XLSX import."""

from __future__ import annotations

import csv
import io
import re
import uuid
from decimal import Decimal, InvalidOperation

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.errors import BusinessRuleViolation, Conflict, NotFound
from app.modules.catalog.models import Manufacturer, Medicine, MedicineCategory
from app.modules.catalog.schemas import ImportResult, ImportRowError, MedicineIn, MedicineUpdate
from app.modules.identity import audit

_SPACE = re.compile(r"[^a-z0-9]+")


def _norm(value: str | None) -> str:
    # "500 mg", "500mg" and "500-MG" all normalise to "500mg".
    return _SPACE.sub("", (value or "").lower())


def dedupe_key(brand: str, strength: str | None, form: str, manufacturer: str | None) -> str:
    """Normalised identity of a product. Similar names are *not* treated as clinically equivalent; this
    key only prevents entering the same product twice."""
    return "|".join((_norm(brand), _norm(strength), _norm(form), _norm(manufacturer)))[:300]


def get_or_create_manufacturer(db: Session, org_id: uuid.UUID, name: str | None) -> Manufacturer | None:
    if not name:
        return None
    m = db.execute(
        select(Manufacturer).where(Manufacturer.organization_id == org_id, Manufacturer.name == name.strip())
    ).scalar_one_or_none()
    if m is None:
        m = Manufacturer(organization_id=org_id, name=name.strip())
        db.add(m)
        db.flush()
    return m


def get_or_create_category(db: Session, org_id: uuid.UUID, name: str | None) -> MedicineCategory | None:
    if not name:
        return None
    c = db.execute(
        select(MedicineCategory).where(
            MedicineCategory.organization_id == org_id, MedicineCategory.name == name.strip()
        )
    ).scalar_one_or_none()
    if c is None:
        c = MedicineCategory(organization_id=org_id, name=name.strip())
        db.add(c)
        db.flush()
    return c


def get_medicine(db: Session, ctx: AuthContext, medicine_id: uuid.UUID) -> Medicine:
    med = db.get(Medicine, medicine_id)
    if med is None or med.organization_id != ctx.org_id:
        raise NotFound("Medicine not found")
    return med


def _next_sku(db: Session, org_id: uuid.UUID) -> str:
    from app.modules.inventory.service import next_sequence

    return f"MED{next_sequence(db, org_id, 'SKU'):06d}"


def create_medicine(db: Session, ctx: AuthContext, data: MedicineIn, *, audit_it: bool = True) -> Medicine:
    manufacturer = get_or_create_manufacturer(db, ctx.org_id, data.manufacturer_name)
    category = get_or_create_category(db, ctx.org_id, data.category_name)
    key = dedupe_key(data.brand_name, data.strength, data.dosage_form, data.manufacturer_name)
    dup = db.execute(
        select(Medicine).where(Medicine.organization_id == ctx.org_id, Medicine.dedupe_key == key)
    ).scalar_one_or_none()
    if dup:
        raise Conflict(
            f"Possible duplicate of {dup.sku} ({dup.brand_name})",
            code="duplicate_medicine",
            extra={"existing_id": str(dup.id)},
        )
    if data.barcode:
        bdup = db.execute(
            select(Medicine.sku).where(Medicine.organization_id == ctx.org_id, Medicine.barcode == data.barcode)
        ).first()
        if bdup:
            raise Conflict(f"Barcode already used by {bdup[0]}", code="duplicate_barcode")
    sku = data.sku or _next_sku(db, ctx.org_id)
    if db.execute(select(Medicine.id).where(Medicine.organization_id == ctx.org_id, Medicine.sku == sku)).first():
        raise Conflict(f"SKU {sku} already exists", code="duplicate_sku")
    fields = data.model_dump(exclude={"manufacturer_name", "category_name", "sku"})
    med = Medicine(
        organization_id=ctx.org_id,
        sku=sku,
        dedupe_key=key,
        manufacturer_id=manufacturer.id if manufacturer else None,
        category_id=category.id if category else None,
        **fields,
    )
    if med.schedule in ("H", "H1", "X"):
        med.requires_prescription = True
    db.add(med)
    db.flush()
    if audit_it:
        audit.record(
            db,
            ctx=ctx,
            action="medicine.created",
            entity_type="medicine",
            entity_id=med.id,
            changes={"sku": sku, "brand_name": med.brand_name},
        )
    return med


def update_medicine(db: Session, ctx: AuthContext, medicine_id: uuid.UUID, data: MedicineUpdate) -> Medicine:
    med = get_medicine(db, ctx, medicine_id)
    changes = data.model_dump(exclude_unset=True)
    if "manufacturer_name" in changes:
        m = get_or_create_manufacturer(db, ctx.org_id, changes.pop("manufacturer_name"))
        med.manufacturer_id = m.id if m else None
    if "category_name" in changes:
        c = get_or_create_category(db, ctx.org_id, changes.pop("category_name"))
        med.category_id = c.id if c else None
    for key, value in changes.items():
        setattr(med, key, value)
    if med.schedule in ("H", "H1", "X"):
        med.requires_prescription = True
    manufacturer_name = db.get(Manufacturer, med.manufacturer_id).name if med.manufacturer_id else None
    med.dedupe_key = dedupe_key(med.brand_name, med.strength, med.dosage_form, manufacturer_name)
    db.flush()
    audit.record(
        db,
        ctx=ctx,
        action="medicine.updated",
        entity_type="medicine",
        entity_id=med.id,
        changes=data.model_dump(exclude_unset=True),
    )
    return med


def search_stmt(
    ctx: AuthContext,
    q: str | None,
    category_id: uuid.UUID | None = None,
    schedule: str | None = None,
    active: bool | None = True,
):
    stmt = select(Medicine).where(Medicine.organization_id == ctx.org_id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Medicine.brand_name.ilike(like),
                Medicine.generic_name.ilike(like),
                Medicine.sku.ilike(like),
                Medicine.barcode == q.strip(),
                Medicine.composition.ilike(like),
            )
        )
    if category_id:
        stmt = stmt.where(Medicine.category_id == category_id)
    if schedule:
        stmt = stmt.where(Medicine.schedule == schedule)
    if active is not None:
        stmt = stmt.where(Medicine.is_active.is_(active))
    return stmt


IMPORT_COLUMNS = [
    "sku",
    "brand_name",
    "generic_name",
    "composition",
    "strength",
    "dosage_form",
    "manufacturer_name",
    "category_name",
    "hsn_code",
    "gst_rate",
    "barcode",
    "pack_size",
    "unit",
    "schedule",
    "storage",
    "min_stock_level",
    "reorder_level",
]


def _rows_from_upload(filename: str, content: bytes) -> list[dict]:
    name = filename.lower()
    if name.endswith(".csv"):
        text = content.decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text)))
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        rows = ws.iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in next(rows)]
        return [{header[i]: ("" if v is None else str(v)) for i, v in enumerate(r) if i < len(header)} for r in rows]
    raise BusinessRuleViolation("Upload a .csv or .xlsx file", code="unsupported_file")


def import_medicines(db: Session, ctx: AuthContext, filename: str, content: bytes, dry_run: bool) -> ImportResult:
    rows = _rows_from_upload(filename, content)
    if len(rows) > 5000:
        raise BusinessRuleViolation("Import at most 5000 rows per file")
    created, errors, duplicates = 0, [], 0
    for index, raw in enumerate(rows, start=2):  # row 1 is the header
        clean = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
        payload = {k: v for k, v in clean.items() if k in IMPORT_COLUMNS and v not in ("", None)}
        try:
            for dec in ("gst_rate", "min_stock_level", "reorder_level"):
                if dec in payload:
                    payload[dec] = Decimal(str(payload[dec]))
            data = MedicineIn(**payload)
        except (ValueError, InvalidOperation) as exc:
            errors.append(ImportRowError(row=index, error=str(exc)[:300]))
            continue
        savepoint = db.begin_nested()
        try:
            create_medicine(db, ctx, data, audit_it=False)
            created += 1
            # Keep the row even in a dry run so later rows are checked against it; the caller rolls the
            # whole transaction back for dry runs.
            savepoint.commit()
        except Conflict as exc:
            savepoint.rollback()
            duplicates += 1
            errors.append(ImportRowError(row=index, error=exc.detail))
    if not dry_run and created:
        audit.record(
            db,
            ctx=ctx,
            action="medicine.imported",
            entity_type="medicine",
            changes={"file": filename, "created": created, "errors": len(errors)},
        )
    return ImportResult(
        total_rows=len(rows), created=created, duplicates=duplicates, errors=errors[:200], dry_run=dry_run
    )
