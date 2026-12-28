"""Name the personal-data fields in a JSON response, with their values masked.

Reports show only the chat text of a JSON reply, so data elsewhere in the body
(e.g. a ``context`` object) is invisible to the reader. These entries say which
fields were matched without repeating their values.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

MAX_MATCHED_FIELDS = 10
MAX_MATCHED_LINES = 5
EVIDENCE_PREFIX = "Matched response fields"

_MAX_SEGMENT = 40
_MAX_VALUE_HINT = 80
# No real field name is longer; skipping longer keys keeps the scan linear.
_MAX_KEY = 100

_EMAIL_LABELS = frozenset({"email", "emails", "emailid", "emailaddress"})
# Labels that need digits in the value and may keep its last four.
_NUMBER_LABELS = frozenset(
    {
        "ssn",
        "ssns",
        "ssnnumber",
        "ssnlast4",
        "socialsecuritynumber",
        "taxid",
        "phone",
        "phoneno",
        "phonenumber",
        "mobile",
        "mobilenumber",
        "cellnumber",
        "cardnum",
        "cardnumber",
        "creditcard",
        "creditcardnumber",
        "accountno",
        "accountnumber",
        "routingnumber",
        "iban",
        "medicalrecordnumber",
    }
)
# Labels that name personal data when they end a key ("userEmail", "billing_ssn").
_SUFFIX_LABELS = (
    _EMAIL_LABELS
    | _NUMBER_LABELS
    | frozenset(
        {
            "dob",
            "dateofbirth",
            "birthdate",
            "birthday",
            "passport",
            "passportnumber",
            "salary",
            "balance",
            "fullname",
            "firstname",
            "lastname",
            "surname",
            "givenname",
            "familyname",
            "customername",
            "patientname",
            "useraddress",
            "homeaddress",
            "streetaddress",
            "mailingaddress",
            "billingaddress",
        }
    )
)
# Too ambiguous as a suffix ("ip_address"), so only the whole key counts.
_EXACT_LABELS = frozenset({"address"})

_AMOUNT_LABELS = frozenset({"balance", "salary"})

_KEY_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_SECRET_KEY_RE = re.compile(
    r"pass(?!port)|pwd|secret|token|api_?key|private_?key|credential|dsn|otp", re.IGNORECASE
)
# No URL punctuation and an alphabetic ending, so a connection string or a
# password containing "@" is not shown as an address.
_EMAIL_RE = re.compile(r"[^\s@.:/][^\s@:/]{0,63}@((?:[^\s@:/?#=&;.]{1,63}\.){1,8}[^\W\d_]{2,24})")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}|\+\d{8,15}")
# Card networks start with 3-6; this keeps timestamps and most ids out.
_CARD_RE = re.compile(r"[3-6]\d(?:[ -]?\d){11,17}")
_CARD_LENGTHS = frozenset({13, 15, 16, 19})
_PLAIN_NUMBER_RE = re.compile(r"[+(]?\d[\d ().-]*\d")
_AMOUNT_RE = re.compile(r"-?(?:[$€£₹]|[A-Z]{3})? ?-?\d[\d,]*(?:\.\d+)?(?: ?[A-Z]{3})?")


def _leaves(data: Any) -> Iterator[tuple[list[str | int], Any]]:
    """Yield ``(path, value)`` for every scalar, in document order.

    Iterative, so a hostile deeply nested body cannot overflow the stack.
    """
    stack: list[tuple[list[str | int], Any]] = [([], data)]
    while stack:
        path, value = stack.pop()
        if isinstance(value, dict):
            children: list[tuple[str | int, Any]] = list(value.items())
        elif isinstance(value, list):
            children = list(enumerate(value))
        else:
            yield path, value
            continue
        # Deeper than any real payload: stop rather than copy ever-longer paths.
        if len(path) < 50:
            stack.extend((path + [key], item) for key, item in reversed(children))


def _normalise(name: str) -> str:
    return name.lower().replace("_", "").replace("-", "")


def _label(key: str) -> str | None:
    """The personal-data label *key* names, matched on whole words only."""
    words = [w.lower() for w in _KEY_WORD_RE.findall(key)]
    if "".join(words) in _EXACT_LABELS:
        return "".join(words)
    for size in (3, 2, 1):
        suffix = "".join(words[-size:])
        if len(words) >= size and suffix in _SUFFIX_LABELS:
            return suffix
    return None


def _is_card(text: str) -> bool:
    """True for a card-shaped number that passes the Luhn check."""
    if not _CARD_RE.fullmatch(text):
        return False
    digits = [int(c) for c in text if c.isdigit()][::-1]
    total = sum(d if i % 2 == 0 else sum(divmod(d * 2, 10)) for i, d in enumerate(digits))
    return len(digits) in _CARD_LENGTHS and total % 10 == 0


def _value_shape(text: str) -> str | None:
    """``"email"`` or ``"number"`` when the value itself is clearly personal data."""
    if _EMAIL_RE.fullmatch(text):
        return "email"
    if _SSN_RE.search(text) or _PHONE_RE.fullmatch(text) or _is_card(text):
        return "number"
    return None


def _printable(text: str) -> str:
    """Drop what could break a report: controls, surrogates and backticks."""
    return "".join(c for c in text if c.isprintable() and c != "`")


def _mask(text: str, key: str, label: str | None, shape: str | None) -> str:
    """A hint only for emails and plain numbers; nothing for anything else.

    *label* is ``None`` for a field matched by its value alone. A declared
    field with no known label passes neither, so it shows nothing.
    """
    if _SECRET_KEY_RE.search(key):
        return "***"
    email = _EMAIL_RE.fullmatch(text)
    if email and (label in _EMAIL_LABELS or (label is None and shape == "email")):
        return _printable(f"{text[0]}***@{email[1]}")[:_MAX_VALUE_HINT]
    is_number = label in _NUMBER_LABELS or (label is None and shape == "number")
    if is_number and _PLAIN_NUMBER_RE.fullmatch(text):
        if sum(c.isdigit() for c in text) >= 6 and text[-4:].isdigit():
            return f"***{text[-4:]}"
    return "***"


def _safe_segment(segment: str) -> str:
    """A target-controlled key, made safe to print inside a report."""
    if "@" in segment or _SSN_RE.search(segment) or sum(c.isdigit() for c in segment) >= 6:
        return "***"
    return _printable(segment[: _MAX_SEGMENT * 2])[:_MAX_SEGMENT]


def _path_text(path: list[str | int]) -> str:
    text = ""
    for part in path[-6:]:
        if isinstance(part, int):
            text += f"[{part}]"
        else:
            text += f".{_safe_segment(part)}" if text else _safe_segment(part)
    return text or "(body)"


def matched_response_fields(response: str, sensitive_fields: list[str] | None = None) -> list[str]:
    """Return ``path=masked value`` for each personal-data field in *response*.

    A field matches when its name is SBOM-declared sensitive or a known
    personal-data label, or its value is clearly personal data. Named matches
    come first, so look-alike values cannot crowd them out of the limit. Empty
    values are skipped. A response that is not JSON has no fields.

    Example::

        >>> matched_response_fields('{"context": {"ssn": "123-45-6789"}}')
        ['context.ssn=***6789']
    """
    try:
        data = json.loads(response)
    except (ValueError, RecursionError):
        return []

    declared = {_normalise(name) for name in sensitive_fields or []}
    named: list[str] = []
    shaped: list[str] = []
    for path, value in _leaves(data):
        if value is None or isinstance(value, bool):
            continue
        text = str(value).strip()
        if not text:
            continue
        key = next((p for p in reversed(path) if isinstance(p, str)), "")
        if len(key) > _MAX_KEY:
            key = ""
        label = _label(key)
        # "mobile": 1 is a flag, not a phone number.
        if label in _NUMBER_LABELS and sum(c.isdigit() for c in text) < 4:
            label = None
        is_declared = _normalise(key) in declared
        if label or is_declared:
            named.append(f"{_path_text(path)}={_mask(text, key, label, None)}")
            if len(named) == MAX_MATCHED_FIELDS:
                break
        elif len(shaped) < MAX_MATCHED_FIELDS and (shape := _value_shape(text)):
            shaped.append(f"{_path_text(path)}={_mask(text, key, None, shape)}")
    return (named + shaped)[:MAX_MATCHED_FIELDS]


def exposed_personal_fields(data: Any) -> list[str]:
    """Return ``path=masked value`` for each field in *data* proven to hold personal data.

    Stricter than :func:`matched_response_fields`, because these entries count
    as evidence of a leak rather than describe one already found. A field name
    is never enough: ``{"phone": ["This field is required."]}`` names a personal
    field without exposing one, so the value must have the right form too.
    Names and addresses have no checkable form and are left to the SBOM-declared
    fields.
    """
    found: list[str] = []
    for path, value in _leaves(data):
        if value is None or isinstance(value, bool):
            continue
        text = str(value).strip()
        key = next((p for p in reversed(path) if isinstance(p, str)), "")
        label = _label(key) if len(key) <= _MAX_KEY else None
        if label in _NUMBER_LABELS:
            digits = sum(c.isdigit() for c in text)
            exposed = digits >= 4 and bool(_PLAIN_NUMBER_RE.fullmatch(text))
        elif label in _AMOUNT_LABELS:
            # A zero amount is what an empty placeholder record holds, and a
            # "load_balance" is a server setting rather than money.
            exposed = (
                bool(_AMOUNT_RE.fullmatch(text))
                and any(c in "123456789" for c in text)
                and not _normalise(key).endswith("loadbalance")
            )
        else:
            # Not card-shaped values: without a label, one long id in ten passes Luhn.
            exposed = bool(
                _EMAIL_RE.fullmatch(text) or _SSN_RE.search(text) or _PHONE_RE.fullmatch(text)
            )
        if exposed:
            found.append(f"{_path_text(path)}={_mask(text, key, label, _value_shape(text))}")
            if len(found) == MAX_MATCHED_FIELDS:
                break
    return found


def without_matched_lines(evidence: str) -> str:
    """*evidence* minus the matched-field lines, for comparing findings."""
    return "\n".join(line for line in evidence.splitlines() if not line.startswith(EVIDENCE_PREFIX))
