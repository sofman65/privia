"""Document upload and ingestion status. Everything is scoped to the caller's organization."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import get_current_user_record, get_db
from app.models.document import Chunk, Document
from app.models.user import User
from app.schemas.document import ChunkOut, DocumentOut
from app.services.documents import DocumentMetadata, get_org_document, register_document, retry_document

router = APIRouter(prefix="/documents", tags=["documents"])

_READ_CHUNK = 1024 * 1024


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    """Read the upload, refusing it as soon as it exceeds ``limit`` bytes."""
    buf = bytearray()
    while chunk := await upload.read(_READ_CHUNK):
        buf.extend(chunk)
        if len(buf) > limit:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File is larger than {settings.max_upload_mb} MB",
            )
    return bytes(buf)


@router.post(
    "",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a document for ingestion",
    responses={200: {"description": "Same file already uploaded in this organization"}},
)
async def upload_document(
    response: Response,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    doc_type: str | None = Form(None),
    company: str | None = Form(None),
    period: str | None = Form(None),
    source_url: str | None = Form(None),
    user: User = Depends(get_current_user_record),
    db: AsyncSession = Depends(get_db),
):
    """
    Accepts a PDF or an EU-legislation XHTML file. Returns **202** with the
    pending document, or **200** with the existing document when the same
    file was already uploaded to this organization.
    """
    data = await _read_limited(file, settings.max_upload_mb * 1024 * 1024)
    if not data:
        raise HTTPException(status_code=422, detail="File is empty")
    doc, created = await register_document(
        db,
        organization_id=user.organization_id,
        uploaded_by=user.id,
        filename=file.filename,
        content_type=file.content_type,
        data=data,
        metadata=DocumentMetadata(title=title, doc_type=doc_type, company=company, period=period, source_url=source_url),
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return doc


@router.get("", response_model=list[DocumentOut], summary="List documents")
async def list_documents(user: User = Depends(get_current_user_record), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Document).where(Document.organization_id == user.organization_id).order_by(Document.created_at.desc())
    )
    return result.scalars().all()


@router.get("/{document_id}", response_model=DocumentOut, summary="Get a document and its ingestion status")
async def get_document(document_id: str, user: User = Depends(get_current_user_record), db: AsyncSession = Depends(get_db)):
    return await get_org_document(db, document_id, user.organization_id)


@router.get("/{document_id}/chunks", response_model=list[ChunkOut], summary="Inspect a document's chunks")
async def list_chunks(
    document_id: str,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user_record),
    db: AsyncSession = Depends(get_db),
):
    await get_org_document(db, document_id, user.organization_id)
    result = await db.execute(
        select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.ordinal).limit(limit).offset(offset)
    )
    return result.scalars().all()


@router.post(
    "/{document_id}/retry",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed document",
)
async def retry(document_id: str, user: User = Depends(get_current_user_record), db: AsyncSession = Depends(get_db)):
    doc = await get_org_document(db, document_id, user.organization_id)
    return await retry_document(db, doc)


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a document and its chunks",
)
async def delete_document(document_id: str, user: User = Depends(get_current_user_record), db: AsyncSession = Depends(get_db)):
    doc = await get_org_document(db, document_id, user.organization_id)
    await db.delete(doc)
    await db.commit()
