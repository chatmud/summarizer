from fastapi import FastAPI, Query, Request, HTTPException
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from typing import Union
from urllib.parse import urlparse
import ipaddress
from services.preview import PreviewService
from models import LinkPreview, ResponseStatus, SummarizedLinkPreview
from utils.logging import setup_logger

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'"
        
        return response

logger = setup_logger(__name__)
app = FastAPI(title="Link Preview API")
preview_service = PreviewService()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Configure this for production
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["*"])
app.add_middleware(SecurityHeadersMiddleware)

@app.on_event("startup")
async def startup_event():
    logger.info("Starting Link Preview API")
    await preview_service.initialize()

@app.on_event("shutdown")
async def shutdown_event():
    logger.info("Shutting down Link Preview API")
    await preview_service.close()

@app.get("/health")
async def health_check() -> ResponseStatus:
    try:
        if preview_service.redis:
            await preview_service.redis.ping()
            return ResponseStatus(status="healthy", message="All services operational")
        else:
            return ResponseStatus(status="degraded", message="Redis not connected")
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        return JSONResponse(
            status_code=503,
            content=ResponseStatus(
                status="unhealthy",
                message="Service unavailable"
            ).dict()
        )

def get_client_ip(request: Request) -> str:
    for header in ("X-Forwarded-For", "X-Real-IP"):
        if value := request.headers.get(header):
            return value.split(",")[0].strip()
    return request.client.host

def validate_safe_url(url: str) -> str:
    logger.debug(f"Validating URL: {url}")
    try:
        parsed = urlparse(url)
        logger.debug(f"Parsed URL - scheme: {parsed.scheme}, hostname: {parsed.hostname}")
        
        if parsed.scheme not in ('http', 'https'):
            raise ValueError(f"Invalid URL scheme: {parsed.scheme}")
        
        if not parsed.netloc:
            raise ValueError("URL must have a valid hostname")
        
        hostname = parsed.hostname
        if hostname:
            if hostname.lower() in ('localhost', '127.0.0.1', '0.0.0.0', '[::1]'):
                raise ValueError("Localhost URLs are not allowed")
            
            try:
                ip = ipaddress.ip_address(hostname)
                if ip.is_private or ip.is_reserved or ip.is_loopback:
                    raise ValueError("Private or reserved IP addresses are not allowed")
            except ValueError as e:
                if "does not appear to be an IPv4 or IPv6 address" not in str(e):
                    raise
        
        if parsed.scheme in ('file', 'ftp', 'sftp', 'data', 'javascript'):
            raise ValueError(f"Scheme {parsed.scheme} is not allowed")
            
        return url
    except Exception as e:
        raise ValueError(f"Invalid URL: {str(e)}")

@app.get("/preview")
async def get_preview(
    request: Request,
    url: str = Query(..., description="URL to preview", max_length=2048),
    force_refresh: bool = Query(False, description="Bypass cache and fetch fresh data"),
    summarizer: bool = Query(False, description="Include AI-generated summary")
) -> Union[LinkPreview, SummarizedLinkPreview]:
    try:
        validated_url = validate_safe_url(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    client_ip = get_client_ip(request)
    logger.info(f"Processing preview request for URL: {validated_url} from IP: {client_ip}")
    logger.debug(f"Options: force_refresh={force_refresh}, summarizer={summarizer}")
    
    preview_args = {
        'url': validated_url,
        'ip_address': client_ip,
        'force_refresh': force_refresh,
        'summarizer': summarizer
    }

    try:
        preview = await preview_service.get_preview(**preview_args)
        logger.debug(f"Final response: {preview}")
        return preview
    except Exception as e:
        logger.error(f"Preview generation failed for {validated_url}: {e}")
        return LinkPreview(
            status="failure",
            message=str(e),
            url=validated_url
        )
