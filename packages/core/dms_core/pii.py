"""PII-01 — local deterministic personal-data detector and masker (dms#272).

No network, no model. Column-name signals plus value-pattern checks for person
names, Malaysian IC numbers, phones (MY mobile / landline / NANP / intl),
emails, account/card numbers, passports, street addresses, and dates of birth.
Value checks search inside free text as well as whole values (dms#303, dms#318).
WIDEN-ONLY vs dms#272 and dms#303: nothing previously caught is dropped.
OVERMASK-01: a whole-value date on a typed date or timestamp column, and a
date in answer prose, need a birth cue. A whole-value date in a free-text cell
stays masked with no cue. A person or birth table does the same when the
column is not a typed date. A passport-shaped value in a data cell stays
masked without a cue, unless lineage proves every source column is a non-PII
code (sku, code, ref, order_id). Answer prose still needs a passport cue.
An untraceable column gets no exemption. Name signals stay.
A whole-value date in ``values`` is masked. Any envelope key not on
``SAFE_ENVELOPE_KEYS`` is scanned the same way as answer text, and a
whole-value date there is masked too. Rows keep the lineage rule.

Swap: Cortex HTTP PII-MASK (#268) or a vendor DLP call behind these functions.
Not a sixth port: this is a local classifier, same class as xlsx_ooxml.

Placeholders are ``DMSMASK_<kind>_<nn>`` — letters, underscores, a 2-digit
counter. They are not email/phone/IC/account/dob-shaped, so a second regex
masker (Cortex #268 kinds without NER) must leave them unchanged.

ponytail: free-text names are a Title-Case pattern on free-text columns only
(no NER). Ceiling: a person name in a column that is neither a name column
nor free text stays unmatched until value detection (still dms#318) or
dms#304's deny file. Upgrade: Cortex #268 NER at the FreeRoute choke.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

Kind = str
KINDS = frozenset(
    {
        "name",
        "nric",
        "phone",
        "email",
        "account",
        "dob",
        "passport",
        "address",
        "pay",
        "unknown",
    }
)

# Stable, non-PII-shaped. No '@', no 6-2-4 IC, no +60 / 01x / NANP phone, no 10-16 digit run.
# passport/address added in dms#318. Old kinds still match (widen-only).
MASK_TOKEN_RE = re.compile(
    r"DMSMASK_(?:name|nric|phone|email|account|dob|passport|address|pay|unknown)_\d{2,}"
)

_METRIC_SKIP = re.compile(
    r"(amount|qty|quantity|cost|kg|myr|usd|score|load|capacity|date|id|"
    r"count|total|pct|percent|revenue|code|sku|category|region|country|"
    r"status|type|flag|bool)$",
    re.I,
)
_PERSON_TABLE = re.compile(
    r"(customer|person|people|employee|staff|user|users|contact|client|"
    r"patient|member|applicant)s?$",
    re.I,
)
_NAME_COL = re.compile(
    r"(?:forenames?$|surnames?$|"
    r"(?:^|_)(?:(?:customer|person|people|employee|staff|user|contact|client|"
    r"patient|member|holder|beneficiary|applicant|signatory|director|owner|"
    r"payee|payer|full|first|last|given|family|middle|maiden|preferred|legal|"
    r"pic|player|driver|cust|pax|passenger|crew|guest)_?names?|nama(?:_penuh|_pemegang|_pengguna)?)$|"
    r"(?:^|_)adm_?[fl]_?names?\d*$)",
    re.I,
)
# Header alone is not personal: DisplayName, product_name, team_name, bare name.
# Needs a person-entity sibling or a hard PII value (email/phone/ID).
_GENERIC_NAME_COL = re.compile(
    r"(?i)(?:display_?names?$|(?:^|_)(?:full_?)?(?:nm|names?)$)"
)
_GENERIC_DATE_COL = re.compile(r"(?i)^dates?$")
_SSN_COL = re.compile(
    r"(?i)(?:^|_)(?:ssns?|social_security(?:_n(?:o|um(?:ber)?)?)?)$"
)
# First alternative is the dms#303 name set, unchanged. The rest widens (dms#318).
_DOB_COL = re.compile(
    r"(?i)(?:"
    r"(?:^|_)(?:dob|date_of_birth|birth_?dates?|birthdays?)$"
    r"|(?:^|_)(?:date_?of_?births?|born_on|born|birth|yob|year_of_birth|dob)(?:_|$)"
    r")"
)
# TRIAL-01: pay and staff names, by column name and by the table holding it.
# Pay needs a table: an output alias such as ``total_gross_pay`` is not a source
# column, and its lineage decides. A customer's or supplier's ``_nm`` is a
# company, so ``_nm`` counts only for staff.
# A column name is read as words (``basicPay``, ``gaji_pokok``), never as
# substrings: ``payment``, ``payable`` and ``paid_date`` are other words.
_PAY_STRONG = frozenset(
    {"salary", "salaries", "wage", "wages", "gaji", "upah", "remuneration", "ctc", "payroll"}
)
_PAY_QUALIFIED = re.compile(
    r"(?:^|_)(?:(?:basic|base|gross|net|take_home|monthly|annual|hourly|daily|weekly|"
    r"overtime|ot)_?(?:pay|sal)|takehome(?:pay)?|pay_?rate|monthly_?income|"
    r"total_?comp(?:ensation)?)(?:_|$)"
)
# Words that also name prices and ledger lines, so they count only where the
# table or the column is about people or their pay.
_PAY_WEAK = frozenset(
    {"pay", "sal", "income", "earnings", "commission", "commissions", "bonus", "bonuses",
     "allowance", "allowances", "epf", "socso", "eis", "pcb", "cpf"}
)
# A name ending in one of these says when, how or which, not how much.
_PAY_NOT_AMOUNT = frozenset(
    {"date", "dt", "day", "days", "period", "month", "mth", "year", "yr", "term", "terms", "method",
     "mode", "status", "type", "ref", "no", "id", "code", "at", "on", "by", "to", "grade",
     "scale", "currency", "ccy", "flag", "channel", "due", "name", "account", "bank", "note",
     "notes", "remark", "remarks", "comment", "comments", "desc", "description"}
)
_PAY_CONTEXT = re.compile(
    r"(?i)(?:^|_)(?:emp|employee|staff|personnel|worker|pekerja|hr|payroll|payslip|salary|"
    r"salaries|remuneration|compensation|commission)s?(?:_|$)"
)
_NAME_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_PAY_TABLE = re.compile(r"(?i)payroll|payslip|salar|remuneration|compensation")
_PAY_PART = re.compile(
    r"(?i)^(?:basic|gross|net|amount|amt|total|bonus|allowance|overtime|"
    r"(?:epf|socso|eis|pcb|cpf)(?:_?e[er])?|deductions?)(?:_(?:pay|amt|amount|rm|myr))?$"
)
_STAFF_NAME_COL = re.compile(
    r"(?i)(?:^|_)(?:(?:emp|employee|staff|agent|salesman|salesperson|sales_?rep)_?(?:nm|names?)|"
    r"(?:sales|account)_?owner|contact_?(?:person|nm)|attn_?(?:nm|name)?)$"
)
_STAFF_TABLE = re.compile(r"(?i)(?:^|_)(?:emp|employee|employees|staff|personnel)(?:_|$)")
_BARE_NAME_COL = re.compile(r"(?i)^(?:full_?)?(?:nm|names?)$")
# A date is a DOB only with a birth cue nearby, same idea as Presidio context
# words. No Presidio dependency: that comparison is a separate dms#318 spike.
# ponytail: 18 characters either side. Covers "date of birth is" and
# "passport number". Ceiling: a cue in the next clause, inside 18 characters,
# masks the neighbouring value. Upgrade: the Presidio spike on the 285 table.
_CUE_WINDOW = 18
_BIRTH_CUE = re.compile(
    r"(?i)\b(?:d\.?o\.?b|date\s+of\s+birth|birth\s*dates?|birthdays?|born)\b"
)
_PASSPORT_CUE = re.compile(r"(?i)\bpassports?\b")
# Last segment of a lineage leaf. "barcode" does not match: "code" needs
# a start or underscore boundary, not a suffix inside another word.
_CODE_SOURCE = re.compile(r"(?i)(?:^|_)(?:skus?|codes?|refs?|order_ids?)$")
_TIME_TAIL = re.compile(
    r"[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_FREE_TEXT_COL = re.compile(r"(?i)(?:text|body|comment|about_?me|title|notes|note)$")
# Typed date and timestamp columns are the over-mask fix. Birth names are
# _DOB_COL and are not in this set. Free-text cells are not in this set.
_TYPED_DATE_COL = re.compile(
    r"(?i)(?:^|_)(?:ts|timestamps?|datetimes?|expiry|expires|as_of|months?|quarters?|weeks?)$"
    r"|(?:_at|_date|_time|_ts|_due|_ending)$"
)
_ADDRESS_COL = re.compile(
    r"(?i)(?:^|_)(?:street|streets|mailstreet|mail_street|streetabr|street_abr|"
    r"mailstrabr|mail_str_abr|address|addresses|addr)$"
)
_EMAIL_COL = re.compile(
    r"(?:e_?mails?\d*$|(?:^|_)(?:e_?mails?\d*|email_addr(?:ess)?s?)$)",
    re.I,
)
_PHONE_COL = re.compile(
    r"(?:^|_)(?:phones?|mobiles?|telefons?|telephones?|whatsapps?|faxes|"
    r"fax|tels?|hp|contact_no|contact_num(?:ber)?s?)$",
    re.I,
)
_NRIC_COL = re.compile(
    r"(?:^|_)(?:nrics?|mykads?|ic_no|ic_num(?:ber)?s?|ic|"
    r"kad_pengenalan|passports?(?:_no|_num(?:ber)?)?)$",
    re.I,
)
_ACCOUNT_COL = re.compile(
    r"(?:^|_)(?:account_no|account_num(?:ber)?s?|acct_no|acct_num(?:ber)?s?|"
    r"bank_accounts?|bank_accts?|ibans?|acc_no|acc_num(?:ber)?s?)$",
    re.I,
)

_EMAIL_VALUE = re.compile(r"^[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}$", re.I)
_EMAIL_FIND = re.compile(r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b", re.I)
_NRIC_FIND = re.compile(r"\b(\d{6})-?(\d{2})-?(\d{4})\b")
# MY mobile + compact E.164 (dms#272). Spaced intl and NANP/US (dms#303).
# MY landline 0[3-9] (dms#318). Old alternatives are unchanged.
_PHONE_FIND = re.compile(
    r"(?:"
    r"(?<!\d)\+?60\s*1\d(?:[-\s]?\d){7,8}(?!\d)|"
    r"(?<!\d)01\d(?:[-\s]?\d){7,8}(?!\d)|"
    r"(?<!\d)\+[1-9]\d{9,14}(?!\d)|"
    r"(?<!\d)\+[1-9]\d{0,2}(?:[\s.-]+\d{2,8}){1,4}(?!\d)|"
    r"(?<!\d)(?:\+?1[\s.-]*)?\(?[2-9]\d{2}\)?[\s.-]*[2-9]\d{2}[\s.-]*\d{4}(?!\d)|"
    r"(?<!\d)0[3-9](?:[-\s]?\d){7,8}(?!\d)"
    r")"
)
_ACCOUNT_FIND = re.compile(r"(?<!\d)(\d{3,4}[-\s]\d{3,4}[-\s]\d{4,8})(?!\d)")
_URL_ACCOUNT = re.compile(r"(?i)[?&][a-z0-9_]+=\d{10,16}(?!\d)")
# PII-DECIMAL-01: digits on either side of a decimal point are one number, not a card.
_DIGIT_RUN = re.compile(r"(?<!\d)(?<!\d\.)(\d{10,16})(?!\d)(?!\.\d)")
_PASSPORT_FIND = re.compile(r"\b[A-Z]{1,2}\d{7,9}\b")
_ADDRESS_VALUE = re.compile(
    r"\b\d{1,5}\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3}\s+"
    r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Drive|Jalan|Lorong)\b"
)
# Whole value only. "Kuala Lumpur" and "Warehouse A" do not match.
_PLACE_CODE = re.compile(r"^[A-Z][a-z]{2,} [A-Z]{2}$")
_PERSON_NAME_FIND = re.compile(
    r"\b[A-Z][a-z]{1,24}(?:[ '\-][A-Z][a-z]{1,24}){1,3}\b"
)
# Any 4-digit year. A prose date is masked only when a birth cue is nearby.
# A whole-value date is masked only when the column, table, or SQL source
# column points at birth, or SQL lineage cannot prove it does not.
_DOB_YEAR = r"\d{4}"
_DOB_YMD = re.compile(
    rf"\b({_DOB_YEAR})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])\b"
)
_DOB_DMY = re.compile(
    rf"\b(0[1-9]|[12]\d|3[01])[-/](0[1-9]|1[0-2])[-/]({_DOB_YEAR})\b"
)
_DOB_MDY = re.compile(
    rf"\b(0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])[-/]({_DOB_YEAR})\b"
)

# Columns masked as DOB because served SQL could not name a source column.
# Reported beside the 285-row PASS count. Not added into that count.
_UNTRACED_DATE_COLUMNS = 0

_KEEP_KEYS = frozenset(
    {
        "answer_id",
        "badge",
        "abstained",
        "ask_mode",
        "as_of",
        "audit_id",
        "run_id",
        "space_id",
        "session_id",
        "route",
        "plan_source",
        "drillthrough_token",
        "confidence",
    }
)

# Top-level envelope keys copied unchanged by the generic scan.
# Clock fields stay here so a masker call with no round does not invent a
# /health read. The round applies mask_unkept_clock_fields. Do not add a key
# to skip a scan.
SAFE_ENVELOPE_KEYS = _KEEP_KEYS | frozenset(
    {
        "engine_as_of",
        "engine_as_of_after",
        "engine_timezone",
        "engine_timezone_after",
    }
)

# Already masked by mask_payload. The generic scan must not replace that walk:
# rows and text keep the birth-cue rule.
_HANDLED_KEYS = frozenset(
    {
        "text",
        "rows",
        "values",
        "contributing_sources",
        "chart",
        "sql_used",
        "audit_receipt",
    }
)


def is_mask_token(value: object) -> bool:
    if not isinstance(value, str):
        return False
    return MASK_TOKEN_RE.fullmatch(value.strip()) is not None


def _split_key(key: str) -> tuple[str | None, str]:
    raw = str(key or "")
    if "." in raw:
        table, col = raw.rsplit(".", 1)
        return table, col
    return None, raw


def _valid_yymmdd(text: str) -> bool:
    if len(text) != 6 or not text.isdigit():
        return False
    month = int(text[2:4])
    day = int(text[4:6])
    return 1 <= month <= 12 and 1 <= day <= 31


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 16):
        return False
    total = 0
    alt = False
    for ch in digits[::-1]:
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def _phone_ok(match: re.Match[str]) -> bool:
    digits = _digits(match.group(0))
    return 8 <= len(digits) <= 15


def _nric_ok(match: re.Match[str]) -> bool:
    return _valid_yymmdd(match.group(1))


def _dob_match(text: str) -> re.Match[str] | None:
    for rx in (_DOB_YMD, _DOB_DMY, _DOB_MDY):
        hit = rx.search(text)
        if hit:
            return hit
    return None


def _cue_near(text: str, start: int, end: int, cue: re.Pattern[str]) -> bool:
    lo = max(0, start - _CUE_WINDOW)
    hi = min(len(text), end + _CUE_WINDOW)
    return cue.search(text[lo:hi]) is not None


def _cell_is_date(raw: object) -> bool:
    """True for a date, a datetime, or a whole-value date/timestamp string."""
    if raw is None or isinstance(raw, bool) or isinstance(raw, (int, float, Decimal)):
        return False
    if isinstance(raw, date):
        return True
    text = str(raw).strip()
    if not text or is_mask_token(text):
        return False
    hit = _dob_match(text)
    if hit is None:
        return False
    if hit.group(0) == text:
        return True
    tail = text[hit.end() :]
    return text.startswith(hit.group(0)) and _TIME_TAIL.fullmatch(tail) is not None


def _dob_in_free_text(text: str) -> bool:
    hit = _dob_match(text)
    if hit is None or hit.group(0) == text.strip():
        return False
    return _cue_near(text, hit.start(), hit.end(), _BIRTH_CUE)


def _passport_hit(text: str) -> re.Match[str] | None:
    return _PASSPORT_FIND.search(text)


def _passport_has_cue(text: str) -> bool:
    hit = _passport_hit(text)
    if hit is None:
        return False
    return _cue_near(text, hit.start(), hit.end(), _PASSPORT_CUE)


def reset_untraced_date_column_count() -> None:
    """Zero the untraced-lineage counter before a 285-row re-run."""
    global _UNTRACED_DATE_COLUMNS
    _UNTRACED_DATE_COLUMNS = 0


def untraced_date_column_count() -> int:
    """Date columns masked because SQL lineage could not name a source."""
    return _UNTRACED_DATE_COLUMNS


def _table_points_to_birth(table: str | None) -> bool:
    bare = str(table or "").replace('"', "").replace("`", "").split(".")[-1]
    if not bare:
        return False
    return _DOB_COL.search(bare) is not None or _PERSON_TABLE.search(bare) is not None


def _typed_date_column(column: str) -> bool:
    """True for ts / created_at / order_date. False for birth names and notes."""
    col = str(column or "").strip()
    if not col or _DOB_COL.search(col):
        return False
    return _TYPED_DATE_COL.search(col) is not None


def _snake_column(column: str) -> str:
    raw = str(column or "").replace('"', "").replace("`", "").split(".")[-1].strip()
    return re.sub(r"(?<=[a-z])(?=[A-Z])", "_", raw)


def _person_entity_column(column: str) -> bool:
    """True for dob/email/phone/nric/ssn/passport headers (sibling corroboration)."""
    col = _snake_column(column)
    if not col:
        return False
    return bool(
        _DOB_COL.search(col)
        or _EMAIL_COL.search(col)
        or _PHONE_COL.search(col)
        or _NRIC_COL.search(col)
        or _SSN_COL.search(col)
    )


def _has_person_sibling(siblings: Sequence[str]) -> bool:
    return any(_person_entity_column(name) for name in siblings)


def _generic_name_column(column: str) -> bool:
    col = _snake_column(column)
    return bool(col) and _GENERIC_NAME_COL.search(col) is not None


def _generic_date_column(column: str) -> bool:
    return _GENERIC_DATE_COL.fullmatch(_snake_column(column)) is not None


def _whole_date_is_dob(
    column: str,
    table: str | None,
    siblings: Sequence[str] = (),
) -> bool:
    """Whole-value date with no SQL lineage.

    Free-text cells stay masked. A person or birth table stays masked when
    the column is not a typed date. Typed date and timestamp columns stay
    visible. A bare ``date`` header needs a person-entity sibling. Any other
    column stays masked: it is not the over-mask fix.
    """
    col = str(column or "").strip()
    if _FREE_TEXT_COL.fullmatch(col):
        return True
    if _table_points_to_birth(table) and not _typed_date_column(col):
        return True
    if _generic_date_column(col):
        return _has_person_sibling(siblings)
    return not _typed_date_column(col)


def _source_is_birth(source: str) -> bool:
    for part in str(source).split("."):
        if part and _DOB_COL.search(part):
            return True
    return False


def date_may_be_birth(column: str, table: str | None) -> bool:
    """For a date whose stored column is known: its name, a notes column or a table of people."""
    col = str(column or "").strip()
    named = _source_is_birth(col) or _FREE_TEXT_COL.fullmatch(col) is not None
    return named or _table_points_to_birth(table)


def _date_lineage_status(
    column: str,
    column_sources: Mapping[str, frozenset[str]] | None,
) -> str:
    """birth | clear | untraced | no_sql.

    no_sql keeps the birth-cue rule. A present map with a missing or empty
    source set is untraced: a date in that column stays masked.
    """
    if column_sources is None:
        return "no_sql"
    sources = _lookup_sources(column, column_sources)
    if not sources:
        return "untraced"
    if any(_source_is_birth(src) for src in sources):
        return "birth"
    return "clear"


def _leaf_column(source: str) -> str:
    return str(source).replace('"', "").replace("`", "").split(".")[-1]


def _source_is_code(source: str) -> bool:
    name = _leaf_column(source)
    return bool(name) and _CODE_SOURCE.search(name) is not None


def _lookup_sources(
    column: str,
    column_sources: Mapping[str, frozenset[str]],
) -> frozenset[str] | None:
    key = str(column or "").casefold()
    sources = column_sources.get(key)
    if sources is None and "." in key:
        sources = column_sources.get(key.rsplit(".", 1)[-1])
    return sources


def _proven_code_column(
    column: str,
    column_sources: Mapping[str, frozenset[str]] | None,
) -> bool:
    """True only when every lineage source column is a non-PII code name.

    None (no SQL), a missing key, or an empty set is not proof. The served
    alias is not consulted. One non-code source (notes beside sku) blocks it.
    """
    if column_sources is None:
        return False
    sources = _lookup_sources(column, column_sources)
    if not sources:
        return False
    return all(_source_is_code(src) for src in sources)


def _traced_date_stays_visible(
    column: str,
    column_sources: Mapping[str, frozenset[str]],
) -> bool:
    """True when every source column is a typed date, not free text.

    A person table does not override that. A free-text or other source does
    not become visible just because the served alias looks like order_date.
    """
    sources = _lookup_sources(column, column_sources)
    if not sources:
        return False
    for src in sources:
        col = _leaf_column(src)
        if _FREE_TEXT_COL.fullmatch(col) or not _typed_date_column(col):
            return False
    return True


def _code_source_skips_passport(
    column: str,
    value: object,
    column_sources: Mapping[str, frozenset[str]] | None,
) -> bool:
    """Proven code column with no passport cue: leave the cell visible."""
    if not _proven_code_column(column, column_sources):
        return False
    text = value if isinstance(value, str) else ""
    return not _passport_has_cue(text)


def _card_in_text(text: str) -> bool:
    for hit in _DIGIT_RUN.finditer(text):
        if _luhn_ok(hit.group(1)):
            return True
    return False


def _kind_from_name(table: str | None, column: str) -> Kind | None:
    col = str(column or "").strip()
    if not col:
        return None
    if _DOB_COL.search(col):
        return "dob"
    bare = str(table or "").replace('"', "").replace("`", "").split(".")[-1]
    if bare and (
        _pay_name(col, bare)
        or (_PAY_TABLE.search(bare) and _PAY_PART.match(col))
    ):
        return "pay"
    if _STAFF_NAME_COL.search(col) or (_STAFF_TABLE.search(bare) and _BARE_NAME_COL.match(col)):
        return "name"
    if _METRIC_SKIP.search(col):
        return None
    if _EMAIL_COL.search(col):
        return "email"
    if _NRIC_COL.search(col):
        return "nric"
    if _PHONE_COL.search(col):
        return "phone"
    if _ACCOUNT_COL.search(col):
        return "account"
    if _ADDRESS_COL.search(col):
        return "address"
    # custName is cust_name written without the underscore.
    if _NAME_COL.search(re.sub(r"(?<=[a-z])(?=[A-Z])", "_", col)):
        return "name"
    if _PERSON_TABLE.search(str(table or "")) and re.fullmatch(r"name", col, re.I):
        return "name"
    return None


def _kind_from_one_value(raw: object) -> Kind | None:
    if raw is None or isinstance(raw, bool):
        return None
    # A date object is a whole value, not prose. Birth cue decides, not the shape.
    if isinstance(raw, date):
        return None
    if isinstance(raw, Decimal) and raw.is_finite() and int(raw.as_tuple().exponent) < 0:
        # PII-DECIMAL-02: a scaled DECIMAL cell is a measured number, read as a
        # float is. The text path strips the point, so 60000000.00 read as the
        # phone 6000000000. A scale-0 Decimal can be an id or a phone, so it
        # keeps the text rules below.
        if raw != raw.to_integral_value():
            return None
        raw = int(raw)
    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and not raw.is_integer():
            return None
        digits = str(int(raw))
        if _valid_yymmdd(digits[:6]) and len(digits) == 12:
            return "nric"
        if 10 <= len(digits) <= 16 and (_luhn_ok(digits) or len(digits) >= 12):
            # Value-only account is conservative: Luhn cards or 12-16 digits.
            if len(digits) == 12 and _valid_yymmdd(digits[:6]):
                return "nric"
            if _luhn_ok(digits) or len(digits) >= 12:
                return "account"
        return None
    text = str(raw).strip()
    if not text or is_mask_token(text):
        return None
    if _EMAIL_VALUE.fullmatch(text) or _EMAIL_FIND.search(text):
        return "email"
    nric = _NRIC_FIND.fullmatch(text) or (
        _NRIC_FIND.fullmatch(_digits(text)) if _digits(text) == text else None
    )
    if nric and _valid_yymmdd(nric.group(1)):
        return "nric"
    nric_hit = _NRIC_FIND.search(text)
    if nric_hit and _nric_ok(nric_hit):
        return "nric"
    digits = _digits(text)
    if re.fullmatch(r"\+?60\s*1\d(?:[-\s]?\d){7,8}", text) or re.fullmatch(
        r"01\d(?:[-\s]?\d){7,8}", text
    ):
        return "phone"
    if text.startswith("+") and 10 <= len(digits) <= 15:
        return "phone"
    if 10 <= len(digits) <= 11 and digits.startswith(("01", "60")):
        return "phone"
    phone_hit = _PHONE_FIND.search(text)
    if phone_hit and _phone_ok(phone_hit):
        return "phone"
    if _ACCOUNT_FIND.search(text) or _URL_ACCOUNT.search(text):
        return "account"
    # Data cells: the shape is enough. Prose and proven code columns are
    # decided later, and those still require a passport cue.
    if _passport_hit(text):
        return "passport"
    if _PLACE_CODE.fullmatch(text) or _ADDRESS_VALUE.search(text):
        return "address"
    if digits == text.replace(" ", "").replace("-", "") and 10 <= len(digits) <= 16:
        if len(digits) == 12 and _valid_yymmdd(digits[:6]):
            return "nric"
        if _luhn_ok(digits) or ("-" in text or " " in text):
            return "account"
    if _card_in_text(text):
        return "account"
    if _dob_in_free_text(text):
        return "dob"
    return None


def _kind_from_values(values: Sequence[object]) -> Kind | None:
    hits: dict[Kind, int] = {}
    for raw in values:
        kind = _kind_from_one_value(raw)
        if kind:
            hits[kind] = hits.get(kind, 0) + 1
    if not hits:
        return None
    return max(hits, key=lambda k: (hits[k], k))


def _values_look_like_dob(values: Sequence[object]) -> bool:
    """Every non-empty value is a date, datetime, or timestamp. Not a DOB verdict."""
    seen = 0
    for raw in values:
        if raw is None or isinstance(raw, bool):
            continue
        if isinstance(raw, str) and not raw.strip():
            continue
        if not _cell_is_date(raw):
            return False
        seen += 1
    return seen > 0


def _free_text_has_name(column: str, values: Sequence[object]) -> bool:
    if _FREE_TEXT_COL.fullmatch(str(column or "").strip()) is None:
        return False
    for raw in values:
        if isinstance(raw, str) and _PERSON_NAME_FIND.search(raw):
            return True
    return False


def _pay_name(column: str, table: str) -> bool:
    """Whether a column's name says it holds pay."""
    words = [word.lower() for word in _NAME_WORD.findall(column)]
    if len(words) > 2 and words[-2] == "per":  # salary_per_month is a salary
        words = words[:-2]
    if not words or words[-1] in _PAY_NOT_AMOUNT:
        return False
    joined = "_".join(words)
    if _PAY_STRONG & set(words) or _PAY_QUALIFIED.search(joined):
        return True
    if not _PAY_WEAK & set(words) and not re.search(r"(?:hourly|daily)_?rate", joined):
        return False
    return bool(_PAY_CONTEXT.search(table) or _PAY_CONTEXT.search(joined))


_PERSON_COL = re.compile(r"(?i)(?:^|_)(?:emp|employee|staff|worker|person)(?:_|$)")


def pay_columns(table: str, columns: Sequence[str]) -> set[str]:
    """The columns of one table that hold pay.

    ``package`` is pay only beside a column about a person: elsewhere it is a box.
    """
    person = any(_PERSON_COL.search(str(column)) for column in columns)
    found: set[str] = set()
    for column in columns:
        words = [word.lower() for word in _NAME_WORD.findall(str(column))]
        boxed = person and "package" in words and words[-1] not in _PAY_NOT_AMOUNT
        if boxed or classify_column(str(column), [], table=table) == "pay":
            found.add(str(column))
    return found


def classify_column(
    column: str,
    values: Sequence[object] = (),
    *,
    table: str | None = None,
    siblings: Sequence[str] = (),
) -> Kind | None:
    """Return a PII kind, or None. Strong name headers win; values catch misnamed
    columns. A generic ``name`` / ``date`` / ``DisplayName`` header needs a
    person-entity sibling or a hard PII value before it is personal.
    """
    named = _kind_from_name(table, column)
    if named:
        return named
    col = str(column or "").strip()
    valued = _kind_from_values(values)
    if valued:
        return valued
    if _free_text_has_name(col, values):
        return "name"
    # Shape alone is not a cue on a typed date or timestamp column.
    # Free-text cells and a person/birth table still mask a whole-value date.
    if _values_look_like_dob(values) and _whole_date_is_dob(col, table, siblings):
        return "dob"
    if _has_person_sibling(siblings) and _generic_name_column(col):
        return "name"
    return None


def column_is_pii(
    column: str,
    values: Sequence[object] = (),
    *,
    table: str | None = None,
    siblings: Sequence[str] = (),
) -> bool:
    """True when the column must not leave DMS as raw values. Errors fail closed."""
    try:
        return classify_column(column, values, table=table, siblings=siblings) is not None
    except Exception:
        return True


# FIG-FIDELITY-01 (dms#508). A mask that rewrites a number the answer states is
# counted, never undone: the answer is withheld (E14), masking never narrows.
# A numeric literal in text: optional sign, digits or 3-digit comma groups, an
# optional fraction. Not part of a word, a dotted run (1.2.3, Tel.0355550101)
# or a longer number.
NUMBER_LITERAL = re.compile(
    r"(?<![A-Za-z0-9_.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_]|\.\d)"
)

def _number_leaves(obj: Any) -> Iterator[Decimal]:
    if isinstance(obj, Mapping):
        for val in obj.values():
            yield from _number_leaves(val)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _number_leaves(item)
    elif isinstance(obj, bool):
        return
    elif isinstance(obj, int):
        yield Decimal(obj)
    elif isinstance(obj, float):
        if math.isfinite(obj):
            yield Decimal(repr(obj))
    elif isinstance(obj, Decimal) and obj.is_finite():
        yield obj


def visible_figures(*parts: Any) -> list[Decimal]:
    """Every number left readable in already-masked rows and values, sorted."""
    return sorted(_number_leaves(parts))


def _literal_value(literal: str) -> tuple[Decimal, int] | None:
    raw = literal.replace(",", "").lstrip("+")
    whole = raw.lstrip("-").partition(".")[0]
    if len(whole) > 1 and whole.startswith("0"):
        # 0123456789.5 is how a phone is written. A figure has no leading zero.
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value, len(raw.partition(".")[2])


def renders_figure(literal: str, figures: Sequence[Decimal]) -> bool:
    """True when ``literal`` is one of ``figures`` rounded to the literal's own decimals.

    ``1610511.05`` renders 1610511.0500000012. ``5.0123456789`` does not render
    5.01. ``figures`` is sorted (``visible_figures``).
    """
    got = _literal_value(literal)
    if got is None or not figures:
        return False
    value, places = got
    tol = Decimal(5).scaleb(-(places + 1))
    at = bisect_left(figures, value - tol)
    return at < len(figures) and figures[at] <= value + tol


def _rewrites_figure(
    match: re.Match[str],
    figures: Sequence[Decimal],
    rx: re.Pattern[str],
    literals: Sequence[re.Match[str]],
    ends: Sequence[int],
) -> bool:
    """True when masking this digit match rewrites a figure.

    The match touches a decimal number (no phone, IC, account or card is
    written with one), or it lies inside a literal that renders a readable
    figure, or it cuts a figure in two, or it ends in a figure it did not need
    (``0123456789 7``: the phone matches without the 7). The match is still
    masked: masking never narrows (dms#318). The caller withholds the answer
    (E14), so a corrupted figure is never served.

    ``literals`` are ``NUMBER_LITERAL`` matches over ``match.string`` and
    ``ends`` their end offsets, computed once per text so a long text stays
    linear.
    """
    inside: list[re.Match[str]] = []
    for at in range(bisect_right(ends, match.start()), len(literals)):
        hit = literals[at]
        if hit.start() >= match.end():
            break
        if "." in hit.group(0):
            return True
        if not renders_figure(hit.group(0), figures):
            continue
        if hit.start() <= match.start() and match.end() <= hit.end():
            return True
        if not (match.start() <= hit.start() and hit.end() <= match.end()):
            return True
        inside.append(hit)
    for hit in inside:
        if hit.end() != match.end() or not match.string[hit.start() - 1].isspace():
            continue
        if rx.fullmatch(match.string[match.start() : hit.start()].rstrip()):
            return True
    return False


class Masker:
    """Stable tokens within one payload. Already-masked tokens pass through."""

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], str] = {}
        self._n: dict[str, int] = {}
        # Token -> the first raw spelling. Unmask reads this and nothing else.
        self._raw_by_token: dict[str, str] = {}
        self.untraced: set[str] = set()
        # FIG-FIDELITY-01: masks that rewrote a figure the payload leaves readable.
        self.figure_hits = 0

    def note_untraced(self, column: str) -> None:
        self.untraced.add(str(column or "").casefold())

    def token(self, kind: str, raw: object) -> str:
        text = str(raw)
        if is_mask_token(text):
            return text.strip()
        use = kind if kind in KINDS else "unknown"
        key = (use, text.casefold().strip())
        got = self._seen.get(key)
        if got:
            return got
        self._n[use] = self._n.get(use, 0) + 1
        token = f"DMSMASK_{use}_{self._n[use]:02d}"
        self._seen[key] = token
        self._raw_by_token[token] = text
        return token

    def unmask(self, text: str) -> str:
        """Put the original values back. A token maps to one value, so two values cannot swap.

        Replacement runs on the original text only. A value that itself contains
        a token string is not scanned again.
        """
        if not isinstance(text, str) or "DMSMASK_" not in text or not self._raw_by_token:
            return text
        tokens = sorted(self._raw_by_token, key=len, reverse=True)
        pattern = re.compile("|".join(re.escape(token) for token in tokens))
        return pattern.sub(lambda match: self._raw_by_token[match.group(0)], text)


# Popped off the compute catalog before Insights sees it. Not a wire field.
# The hinter and ``_insights_body`` both pass this evidence into
# ``fail_closed_mask_payload``. Nothing else masks a name.
NAME_MASK_KEY = "_dms_name_mask"


def _alnum_fold(token: str) -> str:
    """Letters and digits, folded. Punctuation is not a token boundary."""
    return "".join(ch.lower() for ch in token if ch.isalnum())


def _phrase_folds(value: str) -> tuple[str, ...]:
    parts = tuple(_alnum_fold(raw) for raw in str(value).split())
    return tuple(part for part in parts if part)


def _text_tokens(text: str) -> list[tuple[int, int, str]]:
    """Whitespace tokens as ``(start, end, fold)``. Empty folds are kept out."""
    out: list[tuple[int, int, str]] = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not text[i].isspace():
            i += 1
        fold = _alnum_fold(text[start:i])
        if fold:
            out.append((start, i, fold))
    return out


def _mask_source_names(
    text: str,
    masker: Masker,
    name_values: Sequence[str],
    exempt_values: Sequence[str],
    schema_terms: Sequence[str],
) -> str:
    """Mask values the caller already classified as person-column cells.

    The column classifier decides which cells are passed in. This function
    does not look at a value's shape to decide. A span is masked when its
    tokens match one of those cells, case-insensitively, token by token.
    Longest value wins. Anything not in that list stays typed, including a
    name stored nowhere. The Title-Case backstop only replaces a span that
    is already one of those cells, and it skips a cleared value or a schema
    term. No word list.
    """
    if not text or is_mask_token(text):
        return text
    phrases: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()
    for raw in name_values:
        phrase = _phrase_folds(raw)
        if phrase and phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)
    phrases.sort(key=len, reverse=True)
    exempt = {_phrase_folds(raw) for raw in exempt_values}
    exempt.discard(())
    terms = {_phrase_folds(raw) for raw in schema_terms}
    terms.discard(())
    tokens = _text_tokens(text)
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(tokens):
        taken = 1
        for phrase in phrases:
            width = len(phrase)
            if index + width > len(tokens):
                continue
            if any(tokens[index + pos][2] != phrase[pos] for pos in range(width)):
                continue
            spans.append((tokens[index][0], tokens[index + width - 1][1]))
            taken = width
            break
        index += taken

    def _title_sub(match: re.Match[str]) -> str:
        phrase = _phrase_folds(match.group(0))
        # Cleared metric values and schema labels are not names. A Title-Case
        # span stored nowhere stays as typed.
        if not phrase or phrase in exempt or phrase in terms or phrase not in seen:
            return match.group(0)
        return masker.token("name", match.group(0))

    # Evidence spans first. Person and unclassified values are never exempt.
    # The Title-Case backstop then only replaces a stored name the token
    # walk missed, and it skips cleared values and labels.
    chars = list(text)
    for start, end in reversed(spans):
        chars[start:end] = list(masker.token("name", text[start:end]))
    out = "".join(chars)
    return _PERSON_NAME_FIND.sub(_title_sub, out)


def drop_pii_encodings(encodings: Mapping[str, Sequence[object]]) -> dict[str, list[str]]:
    """Drop sample lists for flagged columns. Detector errors drop that key."""
    out: dict[str, list[str]] = {}
    for key, vals in encodings.items():
        table, col = _split_key(str(key))
        sample = [v for v in vals if v is not None]
        if column_is_pii(col, sample, table=table):
            continue
        out[str(key)] = [str(v) for v in sample]
    return out


def drop_pii_bound_values(bound: Mapping[str, object]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, val in bound.items():
        if val is None:
            continue
        table, col = _split_key(str(key))
        if column_is_pii(col, [val], table=table):
            continue
        out[str(key)] = str(val)
    return out


def sanitize_retrieve_parts(parts: dict[str, Any]) -> dict[str, Any]:
    """Fail closed: a detector error wipes encodings / bound_values, not schema."""
    out = dict(parts)
    try:
        enc = out.get("encodings") or {}
        out["encodings"] = drop_pii_encodings(enc if isinstance(enc, dict) else {})
    except Exception:
        out["encodings"] = {}
    try:
        bound = out.get("bound_values") or {}
        out["bound_values"] = drop_pii_bound_values(bound if isinstance(bound, dict) else {})
    except Exception:
        out["bound_values"] = {}
    return out


def _column_kinds(
    rows: Sequence[Mapping[str, Any]],
    column_sources: Mapping[str, frozenset[str]] | None,
    masker: Masker,
) -> dict[str, Kind]:
    kinds: dict[str, Kind] = {}
    if not rows:
        return kinds
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key in seen:
                continue
            seen.add(key)
            keys.append(key)
    for key in keys:
        sample = [row.get(key) for row in rows if key in row]
        table, col = _split_key(key)
        siblings = tuple(k for k in keys if k != key)
        kind = None
        try:
            dates = _values_look_like_dob(sample)
            if column_sources is not None and dates:
                status = _date_lineage_status(col, column_sources)
                if status == "birth":
                    kind = "dob"
                elif status == "untraced":
                    kind = "dob"
                    masker.note_untraced(col)
                elif _traced_date_stays_visible(key, column_sources):
                    # Typed date source: drop a name-only DOB on the alias.
                    named = _kind_from_name(table, col)
                    if named and named != "dob":
                        kind = named
                    else:
                        valued = _kind_from_values(sample)
                        if valued and valued != "dob":
                            kind = valued
                else:
                    kind = "dob"
            else:
                kind = classify_column(col, sample, table=table, siblings=siblings)
        except Exception:
            kind = "unknown"
        if kind:
            kinds[key] = kind
    return kinds


def _should_mask_cell(
    column: str,
    value: object,
    kinds: Mapping[str, Kind],
    column_sources: Mapping[str, frozenset[str]] | None = None,
    masker: Masker | None = None,
) -> Kind | None:
    if value is None or isinstance(value, bool):
        return None
    if is_mask_token(value):
        return None
    if _cell_is_date(value) and column_sources is not None:
        status = _date_lineage_status(column, column_sources)
        if status == "birth":
            return "dob"
        if status == "untraced":
            if masker is not None:
                masker.note_untraced(column)
            return "dob"
        if status == "clear":
            # Typed date source stays visible. Free-text, a non-date column,
            # and a person-table column that is not a typed date stay masked.
            if _traced_date_stays_visible(column, column_sources):
                return None
            return "dob"
    kind = kinds.get(column)
    if kind == "passport" and _code_source_skips_passport(column, value, column_sources):
        kind = None
    if kind:
        # A number is neither a name nor an email address (F-TBD-135): a count
        # aliased ``suppliers_without_email`` is a figure, not a contact.
        if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) and kind in (
            "name",
            "email",
        ):
            return None
        return kind
    try:
        got = _kind_from_one_value(value)
    except Exception:
        return "unknown"
    if got == "passport" and _code_source_skips_passport(column, value, column_sources):
        got = None
    if got:
        return got
    if isinstance(value, str) and _free_text_has_name(column, [value]):
        return "name"
    return None


def _apply_map(text: str, pairs: list[tuple[str, str]]) -> str:
    out = text
    for raw, token in sorted(pairs, key=lambda item: len(item[0]), reverse=True):
        if raw and raw in out:
            out = out.replace(raw, token)
    return out


def _scan_text(text: str, masker: Masker, figures: Sequence[Decimal] = ()) -> str:
    """Mask person values in free text.

    ``figures`` are the numbers the same payload leaves readable. A mask that
    rewrites one of them is counted in ``masker.figure_hits``; it is still made.
    """
    out = text

    def _sub_email(match: re.Match[str]) -> str:
        return masker.token("email", match.group(0))

    out = _EMAIL_FIND.sub(_sub_email, out)

    spans: dict[str, Any] = {}

    def _token(kind: str, match: re.Match[str], rx: re.Pattern[str]) -> str:
        """Mask the match. A mask that rewrites a figure is counted."""
        if spans.get("text") is not match.string:
            literals = list(NUMBER_LITERAL.finditer(match.string))
            spans.update(text=match.string, literals=literals, ends=[h.end() for h in literals])
        if _rewrites_figure(match, figures, rx, spans["literals"], spans["ends"]):
            masker.figure_hits += 1
        return masker.token(kind, match.group(0))

    def _sub_nric(match: re.Match[str]) -> str:
        if not _valid_yymmdd(match.group(1)):
            return match.group(0)
        return _token("nric", match, _NRIC_FIND)

    out = _NRIC_FIND.sub(_sub_nric, out)

    def _sub_phone(match: re.Match[str]) -> str:
        if not _phone_ok(match):
            return match.group(0)
        return _token("phone", match, _PHONE_FIND)

    out = _PHONE_FIND.sub(_sub_phone, out)

    def _sub_acct(match: re.Match[str]) -> str:
        return _token("account", match, _ACCOUNT_FIND)

    out = _ACCOUNT_FIND.sub(_sub_acct, out)

    def _sub_run(match: re.Match[str]) -> str:
        digits = match.group(1)
        kind = None
        if len(digits) == 12 and _valid_yymmdd(digits[:6]):
            kind = "nric"
        elif _luhn_ok(digits):
            kind = "account"
        if kind is None:
            return match.group(0)
        return _token(kind, match, _DIGIT_RUN)

    out = _DIGIT_RUN.sub(_sub_run, out)

    def _sub_passport(match: re.Match[str]) -> str:
        if not _cue_near(out, match.start(), match.end(), _PASSPORT_CUE):
            return match.group(0)
        return masker.token("passport", match.group(0))

    out = _PASSPORT_FIND.sub(_sub_passport, out)

    def _sub_address(match: re.Match[str]) -> str:
        return masker.token("address", match.group(0))

    out = _ADDRESS_VALUE.sub(_sub_address, out)
    if _PLACE_CODE.fullmatch(out.strip()):
        return masker.token("address", out.strip())

    def _sub_url_account(match: re.Match[str]) -> str:
        return masker.token("account", match.group(0))

    out = _URL_ACCOUNT.sub(_sub_url_account, out)

    def _sub_dob(match: re.Match[str]) -> str:
        if match.group(0) == out.strip():
            return match.group(0)
        if not _cue_near(out, match.start(), match.end(), _BIRTH_CUE):
            return match.group(0)
        return masker.token("dob", match.group(0))

    out = _DOB_YMD.sub(_sub_dob, out)
    out = _DOB_DMY.sub(_sub_dob, out)
    return _DOB_MDY.sub(_sub_dob, out)


def _mask_walk(
    obj: Any,
    masker: Masker,
    kinds: Mapping[str, Kind],
    column_sources: Mapping[str, frozenset[str]] | None,
) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for key, val in obj.items():
            if key in _KEEP_KEYS:
                out[key] = val
                continue
            kind = _should_mask_cell(str(key), val, kinds, column_sources, masker)
            if kind and not isinstance(val, (dict, list)):
                out[key] = masker.token(kind, val)
            else:
                out[key] = _mask_walk(val, masker, kinds, column_sources)
        return out
    if isinstance(obj, list):
        return [_mask_walk(item, masker, kinds, column_sources) for item in obj]
    if isinstance(obj, str) and not is_mask_token(obj):
        kind = _kind_from_one_value(obj)
        if kind:
            return masker.token(kind, obj)
        return _scan_text(obj, masker)
    return obj


def mask_payload(
    *,
    text: str = "",
    rows: Sequence[Mapping[str, Any]] | None = None,
    values: Sequence[Mapping[str, Any]] | None = None,
    sources: Sequence[Mapping[str, Any]] | None = None,
    chart: Any = None,
    sql_used: str | None = None,
    column_sources: Mapping[str, frozenset[str]] | None = None,
    name_values: Sequence[str] | None = None,
    exempt_values: Sequence[str] | None = None,
    schema_terms: Sequence[str] | None = None,
    source_kinds: Mapping[str, Kind] | None = None,
) -> dict[str, Any]:
    """Mask PII in customer-visible fields. Numeric aggregates stay numbers.

    ``column_sources`` is None when the answer has no SQL (birth-cue rule,
    and no code-column exemption). A dict maps each served column to source
    column names from sqlglot lineage. An empty source set means that column
    could not be traced: a date stays masked, and a passport shape is not exempt.
    ``source_kinds`` names row columns whose source column is personal or could
    not be proven: every value there is masked, whatever it looks like.
    """
    global _UNTRACED_DATE_COLUMNS
    row_list = [dict(r) for r in (rows or []) if isinstance(r, dict)]
    masker = Masker()
    kinds = _column_kinds(row_list, column_sources, masker)
    masked_rows: list[dict[str, Any]] = []
    pairs: list[tuple[str, str]] = []
    for row in row_list:
        new_row: dict[str, Any] = {}
        for key, val in row.items():
            kind = _should_mask_cell(str(key), val, kinds, column_sources, masker)
            forced = (source_kinds or {}).get(str(key))
            if not kind and forced and val is not None and not isinstance(val, bool):
                kind = None if is_mask_token(val) else forced
            if kind:
                token = masker.token(kind, val)
                new_row[key] = token
                raw = str(val)
                if raw and not is_mask_token(raw):
                    pairs.append((raw, token))
            else:
                new_row[key] = val
        masked_rows.append(new_row)

    def _mask_str(raw: str, figures: Sequence[Decimal] = ()) -> str:
        mapped = _apply_map(raw, pairs)
        return _scan_text(mapped, masker, figures)

    # FIG-FIDELITY-01: numbers this payload leaves readable. The dry walk of
    # values uses its own Masker so token numbering is unchanged.
    figures = visible_figures(
        masked_rows, _mask_walk(list(values or []), Masker(), kinds, column_sources)
    )
    masked_text = _mask_str(text or "", figures)
    text_figure_hits = masker.figure_hits
    # Name evidence is model text only. Answer prose and SQL keep the scan
    # above and do not take this walk. ``None`` means the caller is not
    # building text for the model.
    if name_values is not None or exempt_values is not None or schema_terms is not None:
        masked_text = _mask_source_names(
            masked_text,
            masker,
            name_values or (),
            exempt_values or (),
            schema_terms or (),
        )
    masked_sql = None if sql_used is None else _mask_str(str(sql_used))
    # Whole-value dates in values are DOB. Rows keep the lineage rule.
    masked_values = _mask_bare_dates(
        _mask_walk(list(values or []), masker, kinds, column_sources),
        masker,
    )
    masked_sources = _mask_walk(list(sources or []), masker, kinds, column_sources)
    masked_chart = _mask_walk(chart, masker, kinds, column_sources)
    _UNTRACED_DATE_COLUMNS += len(masker.untraced)
    return {
        "text": masked_text,
        "rows": masked_rows,
        "values": masked_values,
        "sources": masked_sources,
        "chart": masked_chart,
        "sql_used": masked_sql,
        # FIG-FIDELITY-01: masks in ``text`` that rewrote a readable figure.
        "figure_hits": text_figure_hits,
    }


def _blank_strings(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: v if k in _KEEP_KEYS else _blank_strings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_blank_strings(item) for item in obj]
    if isinstance(obj, date):
        return "DMSMASK_unknown_00"
    if isinstance(obj, str) and not is_mask_token(obj):
        return "DMSMASK_unknown_00"
    return obj


def _mask_bare_dates(obj: Any, masker: Masker) -> Any:
    """Whole-value dates become DOB tokens. Nested dicts and lists recurse.

    Used for ``values`` only. A row cell keeps the lineage rule.
    """
    if isinstance(obj, dict):
        return {key: _mask_bare_dates(val, masker) for key, val in obj.items()}
    if isinstance(obj, list):
        return [_mask_bare_dates(item, masker) for item in obj]
    if isinstance(obj, tuple):
        return [_mask_bare_dates(item, masker) for item in obj]
    if _cell_is_date(obj) and not is_mask_token(obj):
        return masker.token("dob", obj)
    return obj


def _scan_closed_value(obj: Any, masker: Masker) -> Any:
    """Scan like answer text. A whole-value date is a DOB. Nested containers recurse."""
    if isinstance(obj, dict):
        return {str(key): _scan_closed_value(val, masker) for key, val in obj.items()}
    if isinstance(obj, list):
        return [_scan_closed_value(item, masker) for item in obj]
    if isinstance(obj, tuple):
        return [_scan_closed_value(item, masker) for item in obj]
    if is_mask_token(obj):
        return str(obj).strip()
    if _cell_is_date(obj):
        return masker.token("dob", obj)
    if isinstance(obj, str):
        return _scan_text(obj, masker)
    return obj


def _scan_closed(obj: Any, masker: Masker) -> Any:
    try:
        return _scan_closed_value(obj, masker)
    except Exception:
        return _blank_strings(obj)


CLOCK_FIELD_KEYS = (
    "engine_as_of",
    "engine_as_of_after",
    "engine_timezone",
    "engine_timezone_after",
)


def mask_unkept_clock_fields(
    payload: Mapping[str, Any],
    allowed: Mapping[str, str | None],
) -> tuple[dict[str, Any], bool]:
    """Mask top-level clock fields whose value is not the allowed /health value.

    ``None`` means that read is missing, so the field is masked. A mask token
    is not a date and is left as-is. Nested keys are not this function.
    """
    masker = Masker()
    out = dict(payload)
    masked = False
    for key in CLOCK_FIELD_KEYS:
        if key not in payload:
            continue
        val = payload[key]
        if is_mask_token(val):
            continue
        allow = allowed.get(key)
        text = str(val).strip() if val is not None else ""
        if allow is not None and text == allow:
            continue
        if _cell_is_date(val):
            out[key] = masker.token("dob", val)
        else:
            scanned = _scan_closed_value(val, masker)
            out[key] = scanned if scanned != val else masker.token("unknown", val)
        masked = True
    return out, masked


def mask_unknown_keys(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Scan every top-level key that is not safe and not already masked.

    Fails closed: a scanner error blanks that key. Safe keys are copied.
    """
    masker = Masker()
    out = dict(payload)
    for key, val in payload.items():
        if key in SAFE_ENVELOPE_KEYS or key in _HANDLED_KEYS:
            continue
        out[key] = _scan_closed(val, masker)
    return out


def mask_envelope(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy with PII masked in text/rows/values/sources/chart/sql_used."""
    env = dict(envelope)
    got = mask_payload(
        text=str(env.get("text") or ""),
        rows=list(env.get("rows") or []) if isinstance(env.get("rows"), list) else [],
        values=list(env.get("values") or []) if isinstance(env.get("values"), list) else [],
        sources=(
            list(env.get("contributing_sources") or [])
            if isinstance(env.get("contributing_sources"), list)
            else []
        ),
        chart=env.get("chart"),
        sql_used=env.get("sql_used") if env.get("sql_used") is not None else None,
    )
    env["text"] = got["text"]
    env["rows"] = got["rows"]
    env["values"] = got["values"]
    env["contributing_sources"] = got["sources"]
    env["chart"] = got["chart"]
    if "sql_used" in env:
        env["sql_used"] = got["sql_used"]
    receipt = env.get("audit_receipt")
    if isinstance(receipt, dict):
        rec = dict(receipt)
        include = rec.get("include")
        if isinstance(include, dict) and isinstance(include.get("rows"), list):
            inc = dict(include)
            inc["rows"] = got["rows"]
            rec["include"] = inc
        env["audit_receipt"] = rec
    return mask_unknown_keys(env)


def fail_closed_mask_envelope(envelope: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return mask_envelope(envelope)
    except Exception:
        env = dict(envelope)
        for key in list(env):
            if key in SAFE_ENVELOPE_KEYS:
                continue
            env[key] = _blank_strings(env[key])
        return env


def fail_closed_mask_payload(**kwargs: Any) -> dict[str, Any]:
    try:
        return mask_payload(**kwargs)
    except Exception:
        rows = [dict(r) for r in (kwargs.get("rows") or []) if isinstance(r, dict)]
        blank_rows = _blank_strings(rows)
        return {
            "text": "DMSMASK_unknown_00" if kwargs.get("text") else "",
            "rows": blank_rows,
            "values": _blank_strings(list(kwargs.get("values") or [])),
            "sources": _blank_strings(list(kwargs.get("sources") or [])),
            "chart": _blank_strings(kwargs.get("chart")),
            "sql_used": (
                "DMSMASK_unknown_00" if kwargs.get("sql_used") is not None else None
            ),
        }
