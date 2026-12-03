"""Make a realistic finance test set with planted problems, to check that desk agents find real things.

    python tests/make_ledger.py OUT_DIR [--rows 1000000] [--xlsx]

Writes:
  ledger.xlsx (or ledger.csv)  transactions: date, invoice, vendor, category, region, cost_center, amount, tax, total, status
  budget.csv                   monthly budget per category and region
  policy.docx                  a short expense policy with figures (approval limit, vendor caps) and one table

Planted, so a test can check the agents' findings (the answers are in OUT_DIR/planted.json):
  1. 0.4 % exact duplicate rows                       (data quality)
  2. vendor "Nimbus Cloud" bills 3x its normal amount in 2025-08    (spike)
  3. 120 rows where total != amount + tax                (rows that do not tie out)
  4. 2 % of rows have no cost_center                     (missing values)
  5. category "Travel" runs 38 % over budget in Q3 2025  (budget overrun)
  6. 25 invoices above the policy's 50,000 approval limit with status "auto-approved" (policy breach)
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path


def main() -> int:
    import numpy as np
    import polars as pl
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    out = Path(args[0])
    out.mkdir(parents=True, exist_ok=True)
    n = int(args[args.index("--rows") + 1]) if "--rows" in args else 1_000_000
    rng = np.random.default_rng(7)
    vendors = ["Nimbus Cloud", "Apex Logistics", "Blue River Foods", "Kite Travel", "Orbit Office Supply",
               "Sahyadri Consulting", "Lumen Power", "Delta Hardware", "Quill Legal", "Vega Telecom",
               "Monsoon Media", "Cedar Facilities"]
    cat_of = {"Nimbus Cloud": "Cloud", "Apex Logistics": "Logistics", "Blue River Foods": "Meals", "Kite Travel": "Travel",
              "Orbit Office Supply": "Office", "Sahyadri Consulting": "Consulting", "Lumen Power": "Utilities",
              "Delta Hardware": "Equipment", "Quill Legal": "Legal", "Vega Telecom": "Telecom", "Monsoon Media": "Marketing",
              "Cedar Facilities": "Facilities"}
    scale = {"Cloud": 1800, "Logistics": 900, "Meals": 120, "Travel": 650, "Office": 90, "Consulting": 4200,
             "Utilities": 700, "Equipment": 1500, "Legal": 3800, "Telecom": 260, "Marketing": 1100, "Facilities": 980}
    regions = ["North", "South", "East", "West"]
    days = np.datetime64("2024-01-01") + rng.integers(0, 731, n).astype("timedelta64[D]")
    v = rng.choice(vendors, n, p=np.array([9, 8, 10, 9, 12, 4, 6, 5, 3, 8, 7, 7]) / 88)
    cats = np.array([cat_of[x] for x in v])
    base = np.array([scale[c] for c in cats], dtype=float)
    amount = np.round(base * rng.lognormal(0, 0.45, n), 2)
    months = days.astype("datetime64[M]").astype(str)
    spike = (v == "Nimbus Cloud") & (months == "2025-08")
    amount[spike] *= 3.0
    q3 = np.isin(months, ["2025-07", "2025-08", "2025-09"]) & (cats == "Travel")
    amount[q3] *= 1.38
    amount = np.round(amount, 2)
    tax = np.round(amount * 0.18, 2)
    total = np.round(amount + tax, 2)
    bad = rng.choice(n, 120, replace=False)
    total[bad] = np.round(total[bad] + rng.choice([-1, 1], 120) * rng.uniform(50, 900, 120), 2)
    status = rng.choice(["approved", "auto-approved", "pending", "rejected"], n, p=[0.55, 0.38, 0.05, 0.02])
    big = rng.choice(np.where(cats == "Consulting")[0], 25, replace=False)
    amount[big] = np.round(rng.uniform(52000, 90000, 25), 2)
    tax[big] = np.round(amount[big] * 0.18, 2)
    total[big] = np.round(amount[big] + tax[big], 2)
    status[big] = "auto-approved"
    over = (amount > 50000) & (status == "auto-approved")
    cc = rng.choice(["CC-100", "CC-200", "CC-300", "CC-400", "CC-500"], n).astype(object)
    cc[rng.random(n) < 0.02] = None
    df = pl.DataFrame({
        "date": days, "invoice": [f"INV-{i:07d}" for i in range(n)], "vendor": v, "category": cats,
        "region": rng.choice(regions, n), "cost_center": cc, "amount": amount, "tax": tax, "total": total, "status": status})
    dup_idx = rng.choice(n, int(n * 0.004), replace=False)
    df = pl.concat([df, df[dup_idx]]).sample(fraction=1.0, seed=3, shuffle=True)
    if "--xlsx" in args:
        df.write_excel(out / "ledger.xlsx", worksheet="Ledger", autofit=False)
    else:
        df.write_csv(out / "ledger.csv")
    # budget: what each category should cost per month and region (no overrun built in except via the plant)
    rows = []
    for m in np.arange(np.datetime64("2024-01"), np.datetime64("2026-01")).astype(str):
        for c, s in scale.items():
            share = {k: w for k, w in zip(vendors, [9, 8, 10, 9, 12, 4, 6, 5, 3, 8, 7, 7])}
            vend = [k for k, cc_ in cat_of.items() if cc_ == c][0]
            per_month = n / 24 * share[vend] / 88 * s * np.exp(0.45 ** 2 / 2)
            for r in regions:
                rows.append({"month": m, "category": c, "region": r, "budget": round(per_month / 4 * 1.02, 0)})
    pl.DataFrame(rows).write_csv(out / "budget.csv")
    write_docx(out / "policy.docx")
    planted = {"duplicates": len(dup_idx), "spike": {"vendor": "Nimbus Cloud", "month": "2025-08", "factor": 3.0},
               "total_mismatch_rows": 120, "missing_cost_center_share": 0.02,
               "travel_overrun_q3_2025": 0.38, "auto_approved_over_limit": int(over.sum()), "rows": df.height}
    (out / "planted.json").write_text(json.dumps(planted, indent=1))
    print(json.dumps(planted))
    return 0


def write_docx(path: Path) -> None:
    paras = [
        "Expense Policy 2025",
        "1. Approval. Any invoice with an amount above 50,000 must be approved by the CFO. Auto-approval is allowed only up to 50,000.",
        "2. Cloud spend. The monthly cloud bill of a single vendor must not exceed 1.5 times its trailing six-month average without a written exception.",
        "3. Travel. Travel spend is capped at the quarterly budget; an overrun above 10 percent needs a review by the finance committee.",
        "4. Records. Every invoice must carry a cost center. Invoices without one are not reimbursable.",
    ]
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    def p(t):
        return f'<w:p><w:r><w:t xml:space="preserve">{t}</w:t></w:r></w:p>'
    def row(cells):
        return "<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in cells) + "</w:tr>"
    table = "<w:tbl>" + row(["Category", "Quarterly cap"]) + row(["Travel", "Q budget + 10%"]) + row(["Consulting", "200000"]) + "</w:tbl>"
    body = "".join(p(t) for t in paras) + table
    doc = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{body}</w:body></w:document>'
    ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc)


if __name__ == "__main__":
    sys.exit(main())
