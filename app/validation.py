"""Request validation: Pydantic strict models mapped to the spec's error codes (§8.4)."""
import json
import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

TS_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _timestamp(value: str) -> str:
    if not TS_RE.fullmatch(value):
        raise ValueError("bad timestamp")
    datetime.fromisoformat(value)  # rejects impossible dates and times
    return value


def _date(value: str) -> str:
    if not DATE_RE.fullmatch(value):
        raise ValueError("bad date")
    date.fromisoformat(value)
    return value


Timestamp = Annotated[str, AfterValidator(_timestamp)]
Date = Annotated[str, AfterValidator(_date)]
Id = Annotated[str, Field(min_length=1)]
Positive = Annotated[int, Field(gt=0)]
NonNegative = Annotated[int, Field(ge=0)]
Decision = Literal["APPROVE", "HOLD", "DECLINE"]


class Strict(BaseModel):
    # strict: bool is not int, "5" is not 5, 5.0 is not 5. Unlisted fields are dropped.
    model_config = ConfigDict(strict=True, extra="ignore")


class Customer(Strict):
    id: Id
    segment: Literal["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"]
    age_band: Literal["18-25", "26-35", "36-45", "46-59", "60+"]
    account_age_days: NonNegative
    last_active_days: NonNegative
    avg_monthly_out: NonNegative
    home_geo: str


class Counterparty(Strict):
    account_id: Id
    bank: str
    name: str
    first_seen: Date | None  # the key is required, null is allowed


class Beneficiary(Strict):
    account_id: Id
    bank: str
    name: str


class Merchant(Strict):
    id: Id
    category: str
    country: str


class Account(Strict):
    account_id: Id
    customer_id: Id
    balance: NonNegative


class RuleDefault(Strict):
    decision: Decision
    reason: str


class Rule(Strict):
    id: str
    priority: int
    enabled: bool
    text: str


class Ruleset(Strict):
    version: str
    default: RuleDefault
    rules: list[Rule]


class Config(Strict):
    night_start: Timestamp
    night_end: Timestamp
    hold_capacity_per_hour: NonNegative
    gap_timeout_ms: NonNegative
    accounts: list[Account]
    rules: Ruleset


class Event(Strict):
    session_id: Id
    seq: Positive
    type: str
    ts: Timestamp
    received_at: Timestamp


class CustomerEvent(Event):
    customer: Customer


class MoneyEvent(CustomerEvent):
    account_id: Id
    amount: Positive


class SessionStart(Event):
    config: Config


class RulesUpdate(Event):
    rules: Ruleset


class SessionEnd(Event):
    pass


class AnalystVerdict(Event):
    ref_seq: Positive
    verdict: Literal["FRAUD", "LEGIT"]


class SimSwap(CustomerEvent):
    pass


class BeneficiaryAdd(CustomerEvent):
    beneficiary: Beneficiary


class BillPay(MoneyEvent):
    biller_category: str


class CardTxn(MoneyEvent):
    card_id: Id
    merchant: Merchant
    entry_mode: Literal["ONLINE", "POS"]


class DeviceChange(CustomerEvent):
    old_device_id: Id
    new_device_id: Id


class Login(CustomerEvent):
    device_id: Id
    geo: str
    success: bool


class MfsCashout(MoneyEvent):
    agent_id: Id
    geo: str
    memo: str | None = None


class PasswordReset(CustomerEvent):
    device_id: Id
    method: str


class RemittanceIn(MoneyEvent):
    source_country: str


class SalaryCredit(MoneyEvent):
    source: str


class Transfer(MoneyEvent):
    rail: Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
    device_id: Id
    geo: str
    counterparty: Counterparty
    memo: str | None = None


MODELS: dict[str, type[Event]] = {
    "ANALYST_VERDICT": AnalystVerdict,
    "BENEFICIARY_ADD": BeneficiaryAdd,
    "BILL_PAY": BillPay,
    "CARD_TXN": CardTxn,
    "DEVICE_CHANGE": DeviceChange,
    "LOGIN": Login,
    "MFS_CASHOUT": MfsCashout,
    "PASSWORD_RESET": PasswordReset,
    "REMITTANCE_IN": RemittanceIn,
    "RULES_UPDATE": RulesUpdate,
    "SALARY_CREDIT": SalaryCredit,
    "SESSION_END": SessionEnd,
    "SESSION_START": SessionStart,
    "SIM_SWAP": SimSwap,
    "TRANSFER": Transfer,
}


def _reject_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def parse_event(raw: bytes) -> tuple[dict, str]:
    """Return (event with only the documented fields, payload fingerprint) or raise ApiError."""
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ApiError(400, "MALFORMED_JSON")
    if not isinstance(data, dict):
        raise ApiError(400, "MALFORMED_JSON")

    kind = data.get("type")
    if kind is None:
        raise ApiError(400, "MISSING_FIELD")
    if not isinstance(kind, str):
        raise ApiError(400, "INVALID_FIELD")
    model = MODELS.get(kind)
    if model is None:
        raise ApiError(400, "UNKNOWN_TYPE")

    try:
        event = model.model_validate(data).model_dump()
    except ValidationError as exc:
        missing = any(e["type"] == "missing" or e.get("input") is None for e in exc.errors())
        raise ApiError(400, "MISSING_FIELD" if missing else "INVALID_FIELD")

    # Duplicates are compared on everything except received_at.
    fingerprint = json.dumps({k: v for k, v in data.items() if k != "received_at"}, sort_keys=True)
    return event, fingerprint
