"""One isolated paid comparison, with private evidence and fail-closed accounting."""
import base64
from datetime import datetime, timedelta
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import random
import sqlite3
import time
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageOps

from . import editorial_routerai as router
from .editorial_images import decode_candidate
from .editorial_routerai_two_articles import github_private, json_bytes, money
from .editorial_zen_cloud import GitHubStore
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-control"))
from settings_client import owner_budget

SEED = router.MODELS["image"]
MODELS = [SEED] + [
    f"openai/gpt-image-{version}-{variant}"
    for version in ("2.5", "2.6") for variant in ("flare", "sunburst")
]
JUDGE = "google/gemini-3.5-flash"
CAP = Decimal(70)
GROUP = "routerai-image-comparison-20261203"
INTAKE = "https://zen-editorial-control.kvasrapr.workers.dev/internal/zen-core/intake"
MARKS = {"relevance": 35, "details": 25, "visual": 20}


def require(condition, reason):
    if not condition:
        raise router.UnsafeToTest(reason)


def scene(private, run, channel, index):
    raw = github_private(f"routerai-validation/{run}", private, f"{channel}/qwen-visual-plan.json")
    row = json.loads(raw)["images"][index]
    return {"source": f"{run}/{channel}/qwen-visual-plan.json#{index}",
            "subject": row["subject"], "prompt": row["brief"]}


class Comparison:
    def __init__(self):
        self.private = os.environ["EDITORIAL_PRIVATE_TOKEN"]
        self.token = os.environ["ROUTERAI_API_KEY"]
        self.run = os.environ["GITHUB_RUN_ID"]
        self.prefix = f"routerai-validation/{self.run}"
        self.store = GitHubStore(self.private)
        self.store.verify_private()
        self.report = {"run": self.run, "calls": [], "images": [], "status": "preflight"}
        self.spent = Decimal(0)
        self.initial = router.credits(self.token)
        self.main_limit = Decimal(owner_budget(INTAKE, os.environ["ZEN_CORE_INTAKE_SECRET"]))
        self.day = datetime.now(ZoneInfo("Europe/Moscow")).date()
        self.ledger_version = None
        self.catalog = {
            row["id"]: row for row in router.call(
                "/models", self.token, limit=8_000_000, exact_numbers=True)["data"]
            if row["id"] in [*MODELS, JUDGE]
        }

    def save(self, path, value):
        github_private(self.prefix, self.private, path,
                       value if isinstance(value, bytes) else json_bytes(value))

    def price(self, model, component, unit):
        row = self.catalog[model]
        require(row["pricing_units"].get(component) == unit, "price_unit_unverified")
        price = money(row["pricing"][component])
        require(price > 0, "invalid_zero_price")
        return price

    def image_bound(self, model, prompt):
        row = self.catalog[model]
        require("16:9" in row["supported_aspect_ratios"] and "1K" in row["supported_image_sizes"],
                "image_settings_unavailable")
        if model == SEED:
            return self.price(model, "image_output", "image")
        require("medium" in row["supported_qualities"], "medium_unavailable")
        # Conservative admission estimate for 1K medium. Charge is reconciled after every call.
        return (4000 * self.price(model, "image_output", "token")
                + (len(prompt.encode()) + 64) * self.price(model, "prompt", "token"))

    def judge_bound(self):
        return (4096 * max(self.price(JUDGE, "prompt", "token"), self.price(JUDGE, "image", "token"))
                + 400 * max(self.price(JUDGE, "completion", "token"),
                            self.price(JUDGE, "internal_reasoning", "token")))

    def remaining(self):
        require(datetime.now(ZoneInfo("Europe/Moscow")).date() == self.day, "budget_day_changed")
        # Read the production ledger without updating it or reserving any completion funds.
        raw, version = self.store.read("ledger.sqlite")
        require(raw is not None, "production_ledger_missing")
        if version != self.ledger_version:
            with sqlite3.connect(":memory:") as db:
                db.deserialize(raw)
                start = self.day - timedelta(days=29)
                rows = db.execute("SELECT day,main,reserve FROM spend WHERE day BETWEEN ? AND ?",
                                  (start.isoformat(), self.day.isoformat())).fetchall()
                self.production_today = sum((money(m) for d,m,r in rows if d == self.day.isoformat()), Decimal(0))
                self.production_rolling = sum((money(m) + money(r) for d,m,r in rows), Decimal(0))
            self.ledger_version = version
        before = router.credits(self.token)
        require(before <= self.initial + Decimal("0.01"), "balance_increased_during_test")
        consumed = max(self.spent, self.initial - before)
        return before, min(before, CAP - consumed,
                           self.main_limit - self.production_today - consumed,
                           Decimal(9000) - self.production_rolling - consumed)

    def operation(self, model, path, payload, bound, code, retain):
        before, remaining = self.remaining()
        require(remaining >= bound, "next_operation_exceeds_available_budget")
        entry = {"code": code, "model": model, "estimate_rub": str(bound),
                 "remaining_before_rub": str(remaining), "status": "charge_unknown"}
        self.report["calls"].append(entry)
        self.save(f"comparison/receipts/{code}-pending.json", entry)
        start = time.monotonic()
        identifier = []
        try:
            answer = router.call(path, self.token, {"model": model, **payload},
                                 limit=20_000_000, timeout=180, exact_numbers=True,
                                 on_generation_id=identifier.append)
        finally:
            entry["seconds"] = round(time.monotonic() - start, 3)
            if identifier:
                entry["generation_id"] = identifier[-1]
        cost = money((answer.get("usage") or {}).get("cost"))
        require(cost > 0, "cost_missing_or_zero")
        entry.update(cost_rub=str(cost), status="metered")
        self.spent += cost
        self.save(f"comparison/receipts/{code}-settled.json", entry)
        result = retain(answer)
        after = router.credits(self.token)
        require(cost <= bound and before - after <= bound + Decimal("0.01")
                and after <= before + Decimal("0.01")
                and max(self.spent, self.initial - after) <= CAP,
                "cost_or_balance_outside_estimate")
        return result

    def evaluate(self, code, scene_data, picture):
        small = picture.copy()
        small.thumbnail((768, 432))
        buffer = io.BytesIO()
        small.save(buffer, "JPEG", quality=86)
        url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
        request = (
            "Independently grade this anonymous editorial image. Use only visible evidence. "
            "Return a JSON object with integer relevance (0..35), details (0..25), visual (0..20), "
            "and Russian strings observations and defects. Explain missing mandatory details, "
            "incorrect objects, anatomy, geometry, text or watermarks. Subject: "
            + scene_data["subject"] + "\nOriginal scene brief: " + scene_data["prompt"]
        )
        def review(answer):
            text = answer["choices"][0]["message"]["content"].strip()
            self.save(f"comparison/reviews/{code}-raw.txt", text.encode())
            data = json.loads(text.removeprefix("```json").removesuffix("```").strip())
            require(all(type(data.get(k)) is int and 0 <= data[k] <= v for k,v in MARKS.items()),
                    "judge_scores_invalid")
            require(all(isinstance(data.get(k), str) for k in ("observations", "defects")),
                    "judge_evidence_missing")
            self.save(f"comparison/reviews/{code}.json", data)
            return data
        return self.operation(JUDGE, "/chat/completions", {
            "messages": [{"role": "user", "content": [{"type": "text", "text": request},
                          {"type": "image_url", "image_url": {"url": url}}]}],
            "reasoning": {"effort": "none"}, "max_tokens": 400,
            "response_format": {"type": "json_object"},
        }, self.judge_bound(), code + "-qa", review)

    def run_scene(self, label, scene_data, models):
        self.save(f"comparison/{label}-source.json", scene_data)
        anonymized = list(models)
        random.SystemRandom().shuffle(anonymized)
        pictures = []
        for number, model in enumerate(anonymized, 1):
            code = f"{label}-{number:02d}"
            params = {"prompt": scene_data["prompt"], "n": 1, "aspect_ratio": "16:9",
                      "resolution": "1K", "output_format": "jpeg"}
            if model != SEED:
                params["quality"] = "medium"
            row = {"code": code, "scene": label, "model": model,
                   "settings": {k:v for k,v in params.items() if k != "prompt"}}
            self.report["images"].append(row)
            def capture(answer):
                require(len(answer["data"]) == 1, "unexpected_image_count")
                raw = base64.b64decode(answer["data"][0]["b64_json"], validate=True)
                self.save(f"comparison/images/{code}.jpg", raw)
                with Image.open(io.BytesIO(raw)) as original:
                    row["dimensions"] = list(original.size)
                    row["format"] = original.format
                    row["ratio_16_9"] = original.width * 9 == original.height * 16
                    picture = ImageOps.exif_transpose(original).convert("RGB")
                try:
                    _, contrast = decode_candidate(raw)
                    row["local_check"] = {"status": "pass", "contrast": round(contrast, 2)}
                except ValueError as exc:
                    row["local_check"] = {"status": "fail", "reason": str(exc)}
                return picture
            picture = self.operation(model, "/images", params,
                                     self.image_bound(model, scene_data["prompt"]), code, capture)
            pictures.append((code, picture))
            row["review"] = self.evaluate(code, scene_data, picture)
            row["quality_80"] = sum(row["review"][k] for k in MARKS)
        sheet = Image.new("RGB", (1100, 330 * ((len(pictures) + 1) // 2)), "#202020")
        draw = ImageDraw.Draw(sheet)
        for i, (code, picture) in enumerate(pictures):
            x, y = (i % 2) * 550 + 10, (i // 2) * 330 + 8
            draw.text((x, y), code, fill="white")
            picture.thumbnail((530, 298))
            sheet.paste(picture, (x, y + 20))
        stream = io.BytesIO()
        sheet.save(stream, "JPEG", quality=92)
        self.save(f"comparison/{label}-collage.jpg", stream.getvalue())
        rows = [r for r in self.report["images"] if r["scene"] == label]
        calls = {r["code"]:r for r in self.report["calls"]}
        fastest = min(calls[r["code"]]["seconds"] for r in rows)
        cheapest = min(money(calls[r["code"]]["cost_rub"]) for r in rows)
        for row in rows:
            charge = calls[row["code"]]
            row["generation_rub"] = charge["cost_rub"]
            row["generation_seconds"] = charge["seconds"]
            row["score_100"] = round(row["quality_80"] +
                10 * float(cheapest / money(charge["cost_rub"])) +
                10 * fastest / charge["seconds"], 2)
        return sorted(rows, key=lambda row: (row["score_100"], row["quality_80"]), reverse=True)

    def run_test(self):
        mystic = scene(self.private, "45391436901", "legends", 0)
        extra = [
            ("mystic-extra", scene(self.private, "45391436901", "legends", 1)),
            ("science", scene(self.private, "45395283968", "science", 0)),
        ]
        for data in [mystic, *(s for _,s in extra)]:
            require(0 < len(data["prompt"].encode()) <= 5000, "invalid_archived_scene")
        for model in MODELS:
            path = f"/models/{model}/endpoints"
            router.READ_PATHS.add(path)
            require(router.call(path, self.token).get("data", {}).get("endpoints"), "route_missing")
        router.WRITE_MODELS["/images"] = set(MODELS)
        cost = sum(self.image_bound(m, mystic["prompt"]) + self.judge_bound() for m in MODELS)
        balance, remaining = self.remaining()
        self.report["preflight"] = {"balance_rub":str(balance), "available_rub":str(remaining),
                                    "stage1_estimate_rub":str(cost), "ceiling_rub":"70"}
        require(remaining >= cost, "stage_one_exceeds_available_budget")
        if os.environ.get("CONFIRM_PAID") != "true":
            self.report["status"] = "preflight_passed"
            return
        # The private, immutable marker is shared across workflow runs. No retries after submission.
        github_private("routerai-validation/20261203", self.private,
                       GROUP + "/paid-run.json", json_bytes({"run":self.run}))
        ranked = self.run_scene("mystic", mystic, MODELS)
        self.report["stage1_rank"] = [r["model"] for r in ranked]
        finalists = self.report["stage1_rank"][:2]
        for label, data in extra:
            _, available = self.remaining()
            if available < sum(self.image_bound(m, data["prompt"]) + self.judge_bound() for m in finalists):
                self.report["status"] = "stage_two_budget_stop"
                return
            self.run_scene(label, data, finalists)
        self.report["status"] = "complete"


def main():
    report = Comparison()
    try:
        report.run_test()
    except router.UnsafeToTest as exc:
        report.report["status"] = str(exc)
        raise SystemExit("Comparison stopped: " + str(exc)) from None
    except Exception as exc:
        report.report["status"] = type(exc).__name__
        raise SystemExit("Comparison stopped: " + type(exc).__name__) from None
    finally:
        report.report["metered_total_rub"] = str(report.spent)
        report.save("comparison/report.json", report.report)
        print("Private report saved; status:", report.report["status"])


if __name__ == "__main__":
    main()
