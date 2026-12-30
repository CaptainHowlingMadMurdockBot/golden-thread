"""Add separate cache token counts to a Claude plan job record.

Reads a JSON object from stdin and writes the same record, with two additional
fields, to stdout. The caller supplies the existing job record and Claude
result; this script does not create or store job records.
"""

import json
import sys


def add_cache_tokens(record, result):
    """Preserve the caller's in_tokens and add the result's cache counts."""
    usage = result.get("usage") or {}
    record["cache_read_tokens"] = usage.get("cache_read_input_tokens", 0)
    record["cache_write_tokens"] = usage.get("cache_creation_input_tokens", 0)
    return record


def main():
    payload = json.load(sys.stdin)
    record = add_cache_tokens(payload["record"], payload["result"])
    json.dump(record, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
