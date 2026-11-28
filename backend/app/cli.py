"""Operational CLI.

  python -m app.cli verify-audit     # recompute keyed chain + check external anchors
  python -m app.cli anchor-audit     # append the current audit head to the anchor file
  python -m app.cli mcp-env          # print the env vars a standalone MCP client needs
"""

from __future__ import annotations

import argparse
import json

from app.config import get_settings
from app.db.connection import open_db
from app.governance.audit import anchor_head, verify_chain


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    ap.add_argument("command", choices=["verify-audit", "anchor-audit", "mcp-env"])
    args = ap.parse_args()
    s = get_settings()
    if args.command == "verify-audit":
        with open_db(s.database_path, "readonly") as conn:
            result = verify_chain(conn, {"api": s.audit_key_api, "mcp": s.audit_key_mcp}, s.anchor_path,
                                  anchor_public_key=s.anchor_public_key, mirror_path=s.audit_anchor_mirror_path,
                                  max_lag_seconds=s.audit_anchor_max_lag_seconds)
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if result["valid"] else 1)
    if args.command == "anchor-audit":
        with open_db(s.database_path) as conn:
            print(json.dumps(anchor_head(conn, s.anchor_signing_key, s.anchor_path, s.audit_anchor_mirror_path)))
        return
    # mcp-env: the MCP server gets a PUBLIC identity key and its audit key - never the master secret or LLM keys.
    print(f"BIZ_MCP_DB_PATH={s.database_path}")
    print(f"BIZ_MCP_IDENTITY_PUBLIC_KEY={s.identity_public_key}")
    print(f"BIZ_MCP_AUDIT_KEY={s.audit_key_mcp}")


if __name__ == "__main__":
    main()
