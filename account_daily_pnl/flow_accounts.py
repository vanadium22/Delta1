"""Recover missing BCT account identifiers when the security reconciles exactly.

Raw archives are read-only. The replay records the inference alongside the original ID.
"""

from collections import defaultdict
from decimal import Decimal
import re

from .baseline import ACCOUNT_IDS
from .ledger import ZERO, money, trade_amounts


SPOT_CODE = re.compile(r"\d{6}\.(?:SH|SZ|BJ)")
EVIDENCE_VERSION = 2


def day_evidence(rows):
    result = {}
    for row in rows:
        code = str(row["instrumentId"]).upper()
        if not SPOT_CODE.fullmatch(code):
            continue
        item = result.setdefault(code, {"accounts": [], "dividend": False, "buy": "0", "sell": "0", "bonus": "0",
                                        "unassigned": [], "invalid": False})
        account = str(row["tradeAccount"] or "").strip()
        if account and account not in item["accounts"]:
            item["accounts"].append(account)
        kind = row["type"]
        try:
            if row["currencyCode"] != "CNY":
                raise ValueError
            if kind == "TRADE":
                qty, side, flag, _, _ = trade_amounts(code, row)
                if (side, flag) not in {("BUYER", "OPEN"), ("SELLER", "CLOSE")}:
                    raise ValueError
                if account:
                    key = "buy" if side == "BUYER" else "sell"
                    item[key] = str(Decimal(item[key]) + qty)
                elif side == "BUYER" and flag == "OPEN":
                    item["unassigned"].append([str(row["id"]), kind, str(qty)])
                else:
                    raise ValueError
            elif kind == "BONUS":
                qty = money(row["dealAmount"])
                if (qty <= ZERO or (row["direction"], row["openClose"]) != ("BUYER", "OPEN")
                        or any(row[k] not in (None, 0) for k in ("dealPrice", "dealBalance", "dealBalanceWithFee", "fee"))):
                    raise ValueError
                if account:
                    item["bonus"] = str(Decimal(item["bonus"]) + qty)
                else:
                    item["unassigned"].append([str(row["id"]), kind, str(qty)])
            elif kind == "DIVIDEND" and account and money(row["dealAmount"]) == ZERO and money(row["dealBalance"]) > ZERO:
                item["dividend"] = True
            else:
                raise ValueError
        except ValueError:
            item["invalid"] = True
    return result


def infer_accounts(evidence, baseline):
    """Require one direct account, a dividend and exact later sell-down from a zero baseline."""
    grouped = defaultdict(list)
    opening = {row["code"] for row in baseline["positions"] if money(row["quantity"])}
    pending = {code for items in evidence.values() for code, item in items.items() if item["unassigned"]}
    for day, items in sorted(evidence.items()):
        for code in pending.intersection(items):
            grouped[code].append((day, items[code]))
    result = defaultdict(dict)
    for code, days in grouped.items():
        if code not in opening:
            for day, identifier, account in closed_lot(days):
                result[day][identifier] = account
    return dict(result)


def closed_lot(days):
    accounts, unassigned = set(), []
    buys = bonus = sells = ZERO
    dividend = False
    missing_buys = 0
    for day, item in days:
        accounts.update(item["accounts"])
        if item["invalid"] or len(accounts) > 1 or accounts.difference(ACCOUNT_IDS):
            break
        added, sold = Decimal(item["buy"]), Decimal(item["sell"])
        distributed = Decimal(item["bonus"])
        for identifier, kind, amount in item["unassigned"]:
            unassigned.append((day, identifier))
            if kind == "TRADE":
                missing_buys += 1
                added += Decimal(amount)
            else:
                distributed += Decimal(amount)
        if missing_buys > 1 or (sold or sells) and (added or distributed) or distributed and not buys:
            break
        if buys and item["dividend"] and not sold:
            dividend = True
        buys += added
        bonus += distributed
        if sold:
            if not dividend or not accounts:
                break
            sells += sold
            if sells >= buys + bonus:
                account, = accounts
                return [(stamp, identifier, account) for stamp, identifier in unassigned] if sells == buys + bonus else []
    return []


def resolve_flow_accounts(rows, assignments):
    return [{**row, "tradeAccount": assignments[str(row["id"])], "_inferred_account": True}
            if not str(row["tradeAccount"] or "").strip() and str(row["id"]) in assignments else row for row in rows]
