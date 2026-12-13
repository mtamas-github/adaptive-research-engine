"""Application services behind the research management dashboard.

Thin, validated operations shared by the HTTP API, the worker and the CLI: project
workspace settings, research plan revisions, durable job submission and scoped reads.
All research runs through ``pipeline.loop.run``; nothing here plans searches, judges
evidence or keeps a ledger of its own.
"""
