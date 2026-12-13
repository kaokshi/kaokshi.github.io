"""Read a Studio workbook from stdin, emit only verified channel totals."""
import json
import sys
from .zen_dzen_xlsx import EmptyDailyReport, MAX_BYTES, import_report


def compact_report(data, channel, channel_id, period_days=1):
    try:
        report = import_report(data, channel, channel_id, period_days=period_days, allow_all_only=True)
    except EmptyDailyReport as empty:
        return {"channel": channel, "start": empty.day, "end": empty.day, "empty": True}
    main, dzen = report["all_platforms"], report["dzen_platform"]
    return {"channel": channel, "channelId": channel_id,
            "digest": report["snapshot_id"], "start": main["start"], "end": main["end"],
            "all": main["totals"], "dzen": dzen["totals"] if dzen else None}


if __name__ == "__main__":
    try:
        channel, channel_id = sys.argv[1:3]
        # The window the owner asked for. A report for a different window is
        # refused by the importer rather than shown under the wrong label.
        period_days = int(sys.argv[3]) if len(sys.argv) > 3 else 1
        print(json.dumps(compact_report(sys.stdin.buffer.read(MAX_BYTES + 1), channel, channel_id,
                                        period_days),
                         separators=(",", ":"), allow_nan=False))
    except Exception as exc:
        # The reason goes to stderr as a fixed code, so a failing collection can
        # be diagnosed without printing the report or any private content.
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print("studio_import_rejected:" + reason[:80], file=sys.stderr)
        raise SystemExit(1)
