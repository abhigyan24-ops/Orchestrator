title: Monthly report from a bank export
level: medium
language: python

Write `monthly_report(text)` in `bank/report.py`. `text` is a CSV export with the header `date,description,amount`, for example:

    date,description,amount
    2026-01-03,"Cafe, Main Street",-4.50
    2026-01-31,Salary,"1,200.00"

- It returns a list with one dictionary per month that occurs, oldest first: `{"month": "2026-01", "income": Decimal, "spent": Decimal, "largest": str}`.
- `income` is the sum of the positive amounts. `spent` is the sum of the negative ones, given as a positive number. Use `decimal.Decimal`, never float.
- `largest` is the description of the largest single expense of that month. When two are equal, the one that comes first in the file. Without an expense it is `""`.
- Amounts may contain commas between thousands, and descriptions may contain commas and quotation marks. Empty lines are skipped. The lines are in no particular order.
- A line with a wrong date or amount raises `ValueError` whose message contains the number of that line in the file. The header is line 1. No field contains a line break.
=== start: bank/__init__.py
=== start: bank/report.py
"""Reports from bank exports."""
=== solution: bank/report.py
"""Reports from bank exports."""
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation


def monthly_report(text):
    months = {}
    reader = csv.reader(text.splitlines())
    next(reader, None)
    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        try:
            date, description, amount = row
            month = datetime.strptime(date.strip(), "%Y-%m-%d").strftime("%Y-%m")
            value = Decimal(amount.strip().replace(",", ""))
            if not value.is_finite():
                raise ValueError(amount)
        except (ValueError, InvalidOperation):
            raise ValueError(f"Line {reader.line_num} is wrong: {row}") from None
        entry = months.setdefault(month, {"month": month, "income": Decimal(0), "spent": Decimal(0), "largest": "", "_most": Decimal(0)})
        if value > 0:
            entry["income"] += value
        elif value < 0:
            entry["spent"] -= value
            if -value > entry["_most"]:
                entry["_most"], entry["largest"] = -value, description
    for entry in months.values():
        del entry["_most"]
    return [months[month] for month in sorted(months)]
=== hidden: test_report.py
from decimal import Decimal

import pytest

from bank.report import monthly_report

TEXT = '''date,description,amount
2026-02-10,Rent,-700.00
2026-01-03,"Cafe, Main Street",-4.50

2026-01-31,Salary,"1,200.00"
2026-01-05,"The ""Blue"" Shop",-4.50
2026-01-06,Gift,0.10
2026-01-07,Gift,0.20
'''


def test_months_in_order():
    assert [r["month"] for r in monthly_report(TEXT)] == ["2026-01", "2026-02"]


def test_sums_are_exact():
    january, february = monthly_report(TEXT)
    assert january["income"] == Decimal("1200.30") and isinstance(january["income"], Decimal)
    assert january["spent"] == Decimal("9.00") and isinstance(january["spent"], Decimal)
    assert february["income"] == 0 and february["spent"] == Decimal("700")


def test_first_of_equal_expenses():
    assert [r["largest"] for r in monthly_report(TEXT)] == ["Cafe, Main Street", "Rent"]


def test_only_the_named_keys():
    assert set(monthly_report(TEXT)[0]) == {"month", "income", "spent", "largest"}


def test_quotes_and_no_expense():
    assert monthly_report('date,description,amount\n2026-01-05,"The ""Blue"" Shop",-1\n')[0]["largest"] == 'The "Blue" Shop'
    assert monthly_report("date,description,amount\n2026-01-05,Pay,5\n")[0]["largest"] == ""


def test_empty():
    assert monthly_report("date,description,amount\n") == []


@pytest.mark.parametrize("line", ["2026-13-01,x,5", "2026-01-01,x,abc", "2026-02-30,x,5"])
def test_wrong_line_is_named(line):
    with pytest.raises(ValueError, match="4"):
        monthly_report(f"date,description,amount\n2026-01-01,a,1\n\n{line}\n")
