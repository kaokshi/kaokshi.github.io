"""Account audit and explicit recovery of production holds with reviewed billing evidence.

No provider calls. No chat reset. No reconstruction of missing invoices.
"""
import argparse
import json
import os
from pathlib import Path
import re
import time
from decimal import Decimal

from .editorial_zen_cloud import CloudCore, GitHubStore, STATE
from .editorial_zen_control import configured_account
from .editorial_zen_core import CoreBlocked, amount
from .editorial_memory import digest


def audit(core):
    rows = core.db.execute("SELECT id,article,day,main,reserve,actual FROM spend ORDER BY rowid").fetchall()
    settled = sum((amount(r["actual"]) for r in rows if r["actual"] is not None), Decimal(0))
    bounded = {r[0] for r in core.db.execute("SELECT request FROM bounded_uncertain_charges")}
    pending = [{"operation": r["id"], "day": r["day"],
                "reservedRub": str(amount(r["main"]) + amount(r["reserve"])),
                "status": "bounded_uncertain" if r["id"] in bounded else "unsettled"}
               for r in rows if r["actual"] is None]
    costs = {}
    for row in rows:
        item = costs.setdefault(row["article"], {"confirmedRub": Decimal(0), "reservedPendingRub": Decimal(0)})
        if row["actual"] is None:
            item["reservedPendingRub"] += amount(row["main"]) + amount(row["reserve"])
        else:
            item["confirmedRub"] += amount(row["actual"])
    return {"articleCosts": {key: {k: str(v) for k, v in item.items()} for key, item in costs.items()},
            "entries": len(rows), "settledRub": str(settled), "pending": pending,
            "budget": core.budget(core.day())}


LANES = {None: "production", "claudy_editorial": "claudyEditorial",
         "cinema": "productionLanes", "legends": "productionLanes", "science": "productionLanes"}


def close(account, hold, operation, outcome, lane):
    if lane is None:
        return account("close", hold["id"], operation, outcome)
    return account("close", hold["id"], operation, outcome, lane=lane)


def inspect(cloud, account, now=None, *, lane=None, allow_execution=False):
    if lane not in LANES:
        raise CoreBlocked("invalid_account_lane")
    now = int(time.time() * 1000) if now is None else now
    state = account("status")
    if (not isinstance(state, dict) or state.get("schema") != "zen-core/account-status-v1"
            or (state.get("executionEnabled") is not False
                and not (allow_execution and state.get("executionEnabled") is True))
            or type(state.get("observedAt")) is not int
            or not now - 30000 <= state["observedAt"] <= now + 5000
            or "production" not in state or "chat" not in state or LANES[lane] not in state):
        raise CoreBlocked("account_status_invalid")
    # The Claudy editorial lane has its own lock on a separate account and key.
    hold = state[LANES[lane]]
    if LANES[lane] == "productionLanes":
        # Only an explicit null for the requested channel means "no hold".
        # Older replies may lack other channels, which are irrelevant here.
        if not isinstance(hold, dict) or lane not in hold:
            raise CoreBlocked("account_status_invalid")
        hold = hold[lane]
    if hold is not None and (not isinstance(hold, dict)
            or not isinstance(hold.get("id"), str) or not re.fullmatch(r"[-a-zA-Z0-9:]{1,120}", hold["id"])
            or not isinstance(hold.get("operation"), str)
            or not re.fullmatch(r"[-a-zA-Z0-9:_/]{1,180}", hold["operation"])
            or not hold["operation"].startswith(hold["id"] + "/")):
        raise CoreBlocked("account_hold_invalid")

    # Never mistake a missing cloud checkpoint for an empty, reconciled ledger.
    checkpoint, revision = cloud.store.read(STATE)
    if not checkpoint or not revision:
        raise CoreBlocked("cloud_ledger_missing")

    def read(core):
        report = audit(core)
        if hold is None:
            report["productionRecovery"] = "no_hold"
        else:
            row = core.checked_spend(hold["operation"])
            if row is None:
                report["productionRecovery"] = "missing_reservation_requires_evidence"
            elif (row["article"].split("/", 1)[0] != hold["id"]
                  or LANES[lane] == "productionLanes" and row["article"].split("/")[1:2] != [lane]):
                raise CoreBlocked("ledger_operation_mismatch")
            elif row["actual"] is None:
                bounded = next(item for item in report["pending"] if item["operation"] == hold["operation"])
                report["productionRecovery"] = ("bounded_hold_can_close" if bounded["status"] == "bounded_uncertain"
                                                else "unsettled_requires_evidence")
                report["reservedRub"] = bounded["reservedRub"]
            else:
                report["productionRecovery"] = "settled_hold_can_close"
                report["confirmedRub"] = str(amount(row["actual"]))
        return report
    report = cloud.access(read, expected_revision=revision)
    return {**report, "productionHold": hold, "chatHold": state["chat"],
            "executionEnabled": state["executionEnabled"], "publicationAuthorized": False}


def recover(cloud, account, *, confirm=False, expected_operation=None, now=None, lane=None):
    if confirm is not True or not isinstance(expected_operation, str):
        raise CoreBlocked("explicit_recovery_confirmation_required")
    report = inspect(cloud, account, now=now, lane=lane)
    hold = report["productionHold"]
    if (not hold or hold["operation"] != expected_operation
            or report["productionRecovery"] != "settled_hold_can_close"):
        raise CoreBlocked("recovery_requires_settled_matching_operation")
    # Server checks the exact operation atomically, even if another hold appeared.
    close(account, hold, hold["operation"], "settled", lane)
    return {"closedOperation": expected_operation, "confirmedRub": report["confirmedRub"],
            "executed": False, "publicationAuthorized": False}


def recover_bounded(cloud, account, evidence, *, confirm=False, now=None):
    """Use reviewed evidence of a final provider-side maximum, never a local estimate."""
    if confirm is not True:
        raise CoreBlocked("explicit_recovery_confirmation_required")
    try:
        row = json.loads(evidence)
        operation = row["requestId"]
        maximum = amount(row["maxFinalRub"])
        reference = row["providerEvidence"]
        if (row["schema"] != "zen-core/billing-upper-bound-v1"
                or row["provider"] != "RouterAI" or row["billingFinal"] is not True
                or not isinstance(reference, str) or len(reference.strip()) < 8):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise CoreBlocked("invalid_billing_evidence") from None
    report = inspect(cloud, account, now=now)
    hold = report["productionHold"]
    if (not hold or hold["operation"] != operation or report["productionRecovery"] not in
            {"unsettled_requires_evidence", "bounded_hold_can_close"}):
        raise CoreBlocked("recovery_requires_matching_pending_operation")
    if maximum > amount(report["reservedRub"]):
        raise CoreBlocked("billing_bound_exceeds_reservation")
    sha = digest(evidence)
    cloud.store.immutable("billing-evidence/" + sha + ".json", evidence)
    cloud.access(lambda core: core.retain_bounded_uncertain(operation, maximum, sha), change=True)
    account("close", hold["id"], operation, "bounded_uncertain")
    return {"closedOperation": operation, "status": "bounded_uncertain", "confirmedRub": None,
            "reservedRub": report["reservedRub"], "executed": False, "publicationAuthorized": False}


def recover_owner_waived(cloud, account, *, confirm=False, expected_reserve=None, now=None, lane=None,
                         allow_execution=False):
    """Explicit owner write-off, not evidence of provider billing finality.

    Keep the reservation in budget as a conservative risk buffer; exclude it from
    confirmed spend. The existing worker bounded_uncertain outcome is a lock
    release compatibility marker, not a provider attestation for this path.
    """
    if confirm is not True or expected_reserve is None:
        raise CoreBlocked("explicit_recovery_confirmation_required")
    report = inspect(cloud, account, now=now, lane=lane, allow_execution=allow_execution)
    hold = report["productionHold"]
    if lane is not None:
        # A lane is waived on its own: only unsettled (not already bounded) charges of
        # this lane's channel count; the hold must be exactly that operation.
        channel = None if lane == "claudy_editorial" else lane
        report["pending"] = [item for item in report["pending"] if item["status"] == "unsettled"
                             and (channel is None or item["operation"].split("/")[1:2] == [channel])]
    if (not hold or len(report["pending"]) != 1
            or report["pending"][0]["operation"] != hold["operation"]
            or report["productionRecovery"] not in
            {"unsettled_requires_evidence", "bounded_hold_can_close"}
            or amount(report["reservedRub"]) != amount(expected_reserve)):
        raise CoreBlocked("owner_waiver_requires_matching_single_hold")
    operation = hold["operation"]
    record = json.dumps({"schema": "zen-core/owner-waiver-v1",
        "requestId": operation, "reservedRub": report["reservedRub"],
        "billingFinal": False, "confirmedRub": None,
        "decision": "owner_authorized_release_keep_risk_buffer"},
        sort_keys=True).encode()
    sha = digest(record)
    cloud.store.immutable("billing-evidence/" + sha + ".json", record)
    cloud.access(lambda core: core.retain_bounded_uncertain(
        operation, amount(expected_reserve), sha), change=True)
    close(account, hold, operation, "bounded_uncertain", lane)
    return {"status": "owner_waived", "confirmedRub": None,
            "riskBufferRub": report["reservedRub"], "billingFinal": False,
            "executed": False, "publicationAuthorized": False}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=("audit", "close-settled", "close-bounded", "owner-waive"))
    p.add_argument("--operation")
    p.add_argument("--expected-reserve")
    p.add_argument("--evidence", type=Path)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--lane", choices=("claudy_editorial",))
    args = p.parse_args()
    try:
        cloud = CloudCore(GitHubStore(os.getenv("EDITORIAL_PRIVATE_TOKEN")))
        account = configured_account()
        if args.command == "owner-waive":
            result = recover_owner_waived(cloud, account, confirm=args.confirm,
                                          expected_reserve=args.expected_reserve, lane=args.lane)
        elif args.command == "close-bounded":
            if args.lane is not None:
                raise CoreBlocked("claudy_lane_requires_close_settled_or_owner_waive")
            if not args.confirm or args.evidence is None:
                raise CoreBlocked("explicit_recovery_confirmation_required")
            result = recover_bounded(cloud, account, args.evidence.read_bytes(), confirm=True)
        elif args.command == "close-settled":
            result = recover(cloud, account, confirm=args.confirm, expected_operation=args.operation,
                             lane=args.lane)
        else:
            result = inspect(cloud, account, lane=args.lane)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except CoreBlocked as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc), "publicationAuthorized": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
