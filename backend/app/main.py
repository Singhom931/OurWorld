import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]

app = FastAPI(title="OurWorld API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "ourworld-api"}


@app.get("/api/v1/world", tags=["world"])
async def world_info() -> dict[str, str]:
    """Public bootstrap metadata only; private world data requires authentication."""
    return {
        "name": "OurWorld",
        "description": "A private digital world for two invited members",
        "status": "foundation",
    }
