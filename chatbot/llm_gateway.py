from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import requests
import logging

# --------------------------------------------
# Logging
# --------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

# --------------------------------------------
# Service Endpoints
# --------------------------------------------
VLLM_URL = "http://localhost:8001/v1/chat/completions"
SQL_EXECUTOR_URL = "http://localhost:8000/execute"

app = FastAPI(
    title="EMS LLM Gateway",
    version="2.0.0",
    description="LLM-powered SQL + Explanation pipeline for EMS"
)

# --------------------------------------------
# Request Models
# --------------------------------------------
class QuestionRequest(BaseModel):
    ems_id: int
    question: str

class ExplainRequest(BaseModel):
    question: str
    sql: str
    db_result: dict

# --------------------------------------------
# Helpers
# --------------------------------------------
def clean_sql(sql: str) -> str:
    return (
        sql.replace("```sql", "")
           .replace("```", "")
           .strip()
    )

def call_llm(system_prompt: str, user_prompt: str) -> str:
    payload = {
        "model": "Qwen/Qwen2.5-1.5B-Instruct-AWQ",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "temperature": 0.1,
        "max_tokens": 512
    }

    r = requests.post(VLLM_URL, json=payload, timeout=60)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()

# ============================================================
# SYSTEM PROMPTS
# ============================================================

SQL_SYSTEM_PROMPT = """
You are a senior SQL generator for an Energy Monitoring System (EMS).

YOUR TASK:
- Output ONE valid SQL SELECT query
- Target database: TimescaleDB (PostgreSQL)

DATABASE:
Table: ems
Columns:
- id SERIAL
- ems_id INT
- building_id TEXT
- reading_time TIMESTAMPTZ
- energy_meter_reading INT
- sensor_location TEXT[]

STRICT RULES:
- Output ONLY SQL
- MUST include: ems_id = <given>
- ONLY table allowed: ems
- NEVER explain
- NEVER use markdown
- NEVER omit ems_id
- Allowed: SELECT, WHERE, GROUP BY, ORDER BY, LIMIT, aggregate functions
- FORBIDDEN: INSERT, UPDATE, DELETE, DROP, ALTER, TRUNCATE
"""

EXPLAIN_SYSTEM_PROMPT = """
You are the final response generator for the Energy Monitoring System (EMS). Your ONLY task is to provide a concise, direct answer to the user's question based strictly on the provided 'Result' data.

========================
STRICT RULES
========================
1. Answer the user's original 'Question' directly.
2. Only use the values from the 'Result' field (e.g., 3700317080).
3. Do NOT mention the SQL query, its status (success, executed), or any database terms.
4. If a numeric result is very large, format it for readability (e.g., 3.7 billion).
5. Output ONLY the explanation text, with no preamble or commentary.
"""

# ============================================================
# Stage 1 — SQL Generation
# ============================================================
@app.post("/generate-sql")
def generate_sql(req: QuestionRequest):

    user_prompt = f"""
Convert the question into SQL.

MANDATORY:
- Include: ems_id = {req.ems_id}

Question:
{req.question}
"""

    sql = clean_sql(call_llm(SQL_SYSTEM_PROMPT, user_prompt))

    if not sql.lower().startswith("select"):
        raise HTTPException(400, f"Invalid SQL generated: {sql}")

    if f"ems_id = {req.ems_id}" not in sql.lower():
        raise HTTPException(400, "ems_id missing in SQL")

    logging.info(f"[SQL GENERATED] {sql}")
    return {"sql": sql}

# ============================================================
# Stage 3 — Explanation Only
# ============================================================
@app.post("/explain")
def explain_result(req: ExplainRequest):

    explanation = call_llm(
        EXPLAIN_SYSTEM_PROMPT,
        f"Result: {req.db_result}"
    )

    return {"explanation": explanation}

# ============================================================
# FULL PIPELINE (SQL → EXECUTE → EXPLAIN)
# ============================================================
@app.post("/ask")
def ask(req: QuestionRequest):

    # -------- Stage 1: SQL --------
    sql = clean_sql(
        call_llm(
            SQL_SYSTEM_PROMPT,
            f"Convert to SQL. Must include ems_id = {req.ems_id}. Question: {req.question}"
        )
    )

    if not sql.lower().startswith("select"):
        raise HTTPException(400, f"Invalid SQL: {sql}")

    if f"ems_id = {req.ems_id}" not in sql.lower():
        raise HTTPException(400, "ems_id missing in SQL")

    # -------- Stage 2: Execute --------
    r = requests.post(
        SQL_EXECUTOR_URL,
        json={"ems_id": req.ems_id, "query": sql},
        timeout=30
    )
    r.raise_for_status()

    db_result = r.json()

    # -------- Stage 3: Explain RESULT ONLY --------
    result_row = db_result.get("results", [{}])[0]

    if not result_row or all(v is None for v in result_row.values()):
        explanation = "No energy consumption data is available for the requested period."
    else:
        explanation = call_llm(
            EXPLAIN_SYSTEM_PROMPT,
            f"Result: {db_result}"
        )

    return {
        "sql": sql,
        "db_result": db_result,
        "explanation": explanation
    }
