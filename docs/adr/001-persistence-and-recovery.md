# ADR 001: One application, two PostgreSQL schemas and operation receipts

Status: accepted.

Use async SQLAlchemy for application research records in `research`, and AsyncPostgresSaver for LangGraph state in `checkpoints`. Keep checkpoints small and store large worker output and original documents in separate content-addressed file stores. Use explicit reviewed Alembic DDL for application tables; let the checkpointer manage its own migrations.

External operations commit a started record before dispatch and a completed receipt afterwards. Completed receipts are replay-safe. Uncertain started operations require human investigation rather than automatic replay. This accepts a manual recovery boundary in exchange for avoiding accidental duplicate paid work. A session advisory lock protects a single run driver; project locks serialize DAG mutations and active-run creation.

Rejected alternatives: memory checkpointers (no durable recovery), graph state containing whole reports (large, duplicated private data), and microservice workers (unnecessary deployment complexity at this stage).
