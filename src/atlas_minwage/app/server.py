import uvicorn
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI

from atlas_minwage.config.settings import INTERVAL_MINUTES
from atlas_minwage.database import compliance_db, db
from atlas_minwage.services.monitor import check_all_sources

from .routes import compliance, proposals, snapshots

@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    compliance_db.init_compliance_db()
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        check_all_sources,
        "interval",
        minutes=INTERVAL_MINUTES,
        next_run_time=datetime.now(timezone.utc),  # also run once at startup
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="Atlas", lifespan=lifespan)

@app.get("/")
async def root():
    return {"message": "Atlas minwage is up and running"}

@app.post("/live-check")
def check_now():
    """Run a check immediately instead of waiting for the schedule."""
    return check_all_sources()

app.include_router(snapshots.router, prefix="/api/v1/snapshots", tags=["Snapshots"])
app.include_router(proposals.router, prefix="/api/v1/proposals", tags=["Proposals"])
app.include_router(compliance.router, prefix="/api/v1", tags=["Compliance"])

def main():
    host = "0.0.0.0"
    port = 8000
    uvicorn.run(
        "atlas_minwage.app.server:app",
        host=host,
        port=port,
        reload=False,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )