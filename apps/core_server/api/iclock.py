"""Native Linux eSSL ADMS HTTP push/pull wire endpoints (/iclock/* and .aspx aliases)."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.services.adms_ingestion_service import (
    AdmsDeviceRejectedError,
    AdmsIngestionService,
    extract_client_ip,
    extract_reported_mac,
)

router = APIRouter(prefix="/iclock", tags=["iclock"])


def _get_ingestion_service(request: Request) -> AdmsIngestionService:
    return cast(AdmsIngestionService, request.app.state.adms_ingestion_service)


@router.get("/cdata", response_class=PlainTextResponse)
@router.get("/cdata.aspx", response_class=PlainTextResponse)
async def adms_handshake(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> PlainTextResponse:
    """Serve eSSL ADMS GET /iclock/cdata(.aspx) handshake and Push v3.x options."""
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reported_mac = extract_reported_mac(request.headers, request.query_params)
    try:
        body = await ingestion_service.handle_handshake(
            session,
            raw_sn=request.query_params.get("SN"),
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
    except AdmsDeviceRejectedError as exc:
        return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
    return PlainTextResponse(body)


@router.post("/cdata", response_class=PlainTextResponse)
@router.post("/cdata.aspx", response_class=PlainTextResponse)
async def adms_push_cdata(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> PlainTextResponse:
    """Ingest eSSL ATTLOG, BIODATA, OPERLOG, BIOPHOTO, and options uploads."""
    raw_bytes = await request.body()
    raw_body = raw_bytes.decode("utf-8", errors="replace")
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reported_mac = extract_reported_mac(
        request.headers,
        request.query_params,
        raw_body=raw_body,
    )
    try:
        reply = await ingestion_service.handle_cdata_post(
            session,
            raw_sn=request.query_params.get("SN"),
            table=request.query_params.get("table"),
            stamp=request.query_params.get("Stamp"),
            client_ip=client_ip,
            reported_mac=reported_mac,
            raw_body=raw_body,
        )
    except AdmsDeviceRejectedError as exc:
        return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
    return PlainTextResponse(reply)


@router.get("/getrequest", response_class=PlainTextResponse)
@router.get("/getrequest.aspx", response_class=PlainTextResponse)
async def adms_get_request(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> PlainTextResponse:
    """Deliver paginated <1.8MB decrypted ADMS command batches to polling terminals."""
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reported_mac = extract_reported_mac(request.headers, request.query_params)
    try:
        reply = await ingestion_service.handle_getrequest(
            session,
            raw_sn=request.query_params.get("SN"),
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
    except AdmsDeviceRejectedError as exc:
        return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
    return PlainTextResponse(reply)


@router.post("/devicecmd", response_class=PlainTextResponse)
@router.post("/devicecmd.aspx", response_class=PlainTextResponse)
async def adms_device_cmd_ack(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> PlainTextResponse:
    """Consume ADMS command execution acknowledgments from eSSL terminals."""
    raw_bytes = await request.body()
    raw_body = raw_bytes.decode("utf-8", errors="replace")
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reported_mac = extract_reported_mac(request.headers, request.query_params)
    try:
        reply = await ingestion_service.handle_devicecmd(
            session,
            raw_sn=request.query_params.get("SN"),
            client_ip=client_ip,
            reported_mac=reported_mac,
            raw_body=raw_body,
        )
    except AdmsDeviceRejectedError as exc:
        return PlainTextResponse(str(exc), status_code=status.HTTP_403_FORBIDDEN)
    return PlainTextResponse(reply)


@router.get("/ping", response_class=PlainTextResponse)
@router.get("/ping.aspx", response_class=PlainTextResponse)
async def adms_ping(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> PlainTextResponse:
    """Handle eSSL ADMS keepalive ping requests."""
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reported_mac = extract_reported_mac(request.headers, request.query_params)
    await ingestion_service.touch_device_if_registered(
        session,
        raw_sn=request.query_params.get("SN"),
        client_ip=client_ip,
        reported_mac=reported_mac,
    )
    return PlainTextResponse("OK")


@router.post("/fdata", response_class=PlainTextResponse)
@router.post("/fdata.aspx", response_class=PlainTextResponse)
async def adms_fdata(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ingestion_service: Annotated[AdmsIngestionService, Depends(_get_ingestion_service)],
) -> PlainTextResponse:
    """Handle eSSL ADMS firmware file/data upload acknowledgments."""
    client_ip = extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reported_mac = extract_reported_mac(request.headers, request.query_params)
    await ingestion_service.touch_device_if_registered(
        session,
        raw_sn=request.query_params.get("SN"),
        client_ip=client_ip,
        reported_mac=reported_mac,
    )
    return PlainTextResponse("OK")
