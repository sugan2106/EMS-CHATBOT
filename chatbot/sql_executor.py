from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import psycopg2
import psycopg2.extras
import re
import os
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

app = FastAPI(
    title="EMS SQL Query Service",
    description="Secure multi-tenant TimescaleDB query backend",
    version="2.0.0"
)

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
    "host": os.getenv("DB_HOST", "localhost"),
    "port": os.getenv("DB_PORT", "5433")
}

missing_vars = [k for k, v in DB_CONFIG.items() if v is None]
if missing_vars:
    raise RuntimeError(
        f"Missing required database environment variables: {', '.join(missing_vars)}"
    )

class QueryRequest(BaseModel):
    ems_id: int
    query: str

def verify_ems_id(ems_id: int):
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM ems WHERE ems_id=%s LIMIT 1", (ems_id,))
        exists = cur.fetchone()
        cur.close()
        conn.close()

        if not exists:
            raise HTTPException(status_code=404, detail="EMS resource not found.")

    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"EMS validation error: {e}")
        raise HTTPException(status_code=500, detail="Internal validation error.")

def execute_sql(query: str, ems_id: int):

    if not re.match(r"^\s*(select|with)", query.strip(), re.IGNORECASE):
        raise HTTPException(status_code=400, detail="Only read-only SQL queries allowed.")

    restricted = ["delete", "update", "insert", "drop", "alter", "truncate", "grant", "revoke"]
    if any(word in query.lower() for word in restricted):
        raise HTTPException(status_code=403, detail="Restricted SQL command detected.")

    if "ems_id" not in query.lower():
        raise HTTPException(status_code=400, detail="Query must include ems_id scope.")

    pattern = rf"ems_id\s*=\s*{ems_id}"
    if not re.search(pattern, query, re.IGNORECASE):
        raise HTTPException(status_code=403, detail="Tenant isolation violation detected.")

    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(query)
        result = cur.fetchall()
        cur.close()
        conn.close()
        return result

    except Exception as e:
        logging.error(f"Query execution failed: {e}")
        raise HTTPException(status_code=500, detail="Database execution error.")

@app.post("/execute")
def run_sql(request: QueryRequest):
    logging.info("SQL request received for tenant validation mode.")
    verify_ems_id(request.ems_id)
    result = execute_sql(request.query, request.ems_id)

    return {
        "status": "success",
        "message": "Query executed successfully.",
        "rows": len(result),
        "results": result
    }

@app.get("/")
def health_check():
    return {
        "status": "ok",
        "service": "EMS SQL Query Backend"
    }
