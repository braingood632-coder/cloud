import hashlib
import re
from html import escape

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫،", "01234567890123456789.,")


def norm_digits(text: str) -> str:
    return (text or "").translate(_AR_DIGITS)


def parse_number(text: str) -> float | None:
    """يفهم: 850000 ، 850 ألف ، 1.2 مليون ، مليون ، ٨٥٠ الف ، 850k"""
    t = norm_digits(text).strip().lower().replace(",", "").replace("ريال", "").strip()
    if not t:
        return None
    mult = 1
    if re.search(r"(مليون|ملايين|m\b)", t):
        mult = 1_000_000
    elif re.search(r"(ألف|الف|آلاف|الاف|k\b)", t):
        mult = 1_000
    m = re.search(r"\d+(?:\.\d+)?", t)
    if not m:
        return float(mult) if mult > 1 else None  # "مليون" لحالها
    return float(m.group()) * mult


def parse_range(text: str) -> tuple[float | None, float | None] | None:
    """يفهم: 800 ألف - مليون ، من 400 إلى 500 ، حتى 900 ألف ، 300+ ، 300"""
    t = norm_digits(text).strip()
    t = t.replace("–", "-").replace("—", "-")
    low = t.lower()
    if re.match(r"^(حتى|الى|إلى|اقل من|أقل من|<)", low):
        v = parse_number(re.sub(r"^(حتى|الى|إلى|اقل من|أقل من|<)", "", low))
        return (None, v) if v else None
    if low.endswith("+") or re.search(r"(فأكثر|فاكثر|وأكثر|واكثر|فما فوق)$", low):
        v = parse_number(re.sub(r"(\+|فأكثر|فاكثر|وأكثر|واكثر|فما فوق)$", "", low))
        return (v, None) if v else None
    low = re.sub(r"^من\s*", "", low)
    parts = re.split(r"\s*(?:-|إلى|الى|لين|حتى)\s*", low, maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        a, b = parse_number(parts[0]), parse_number(parts[1])
        if a is None or b is None:
            return None
        # "800 - مليون": إذا الأول بدون وحدة والثاني بالملايين نفترض الأول بالألف
        if a < 10_000 <= b and not re.search(r"(ألف|الف|مليون|k|m)", parts[0]):
            a *= 1000
        return (min(a, b), max(a, b))
    v = parse_number(low)
    return (v, None) if v else None


def fmt_price(v: float | None) -> str:
    if v is None:
        return "-"
    if v >= 1_000_000:
        s = f"{v / 1_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{s} مليون ريال"
    if v >= 1_000:
        s = f"{v / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{s} ألف ريال"
    return f"{int(v)} ريال"


def fmt_num(v: float | None) -> str:
    if v is None:
        return "-"
    return f"{int(v):,}" if float(v).is_integer() else f"{v:,.1f}"


def fmt_range(a, b, money=False, unit="") -> str:
    f = fmt_price if money else (lambda x: f"{fmt_num(x)}{unit}")
    if a and b:
        return f"من {f(a)} إلى {f(b)}"
    if a:
        return f"{f(a)} فأكثر"
    if b:
        return f"حتى {f(b)}"
    return "أي"


def norm_text(s: str | None) -> str:
    s = (s or "").strip()
    s = re.sub(r"^(حي|حى)\s+", "", s)
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"\s+", " ", s).lower()


def fingerprint(deal, city, district, ptype, area, price) -> str:
    raw = f"{deal}|{norm_text(city)}|{norm_text(district)}|{ptype}|{int(area or 0)}|{int(price or 0)}"
    return hashlib.sha1(raw.encode()).hexdigest()


def parse_phone(text: str) -> str | None:
    t = re.sub(r"[\s\-()]", "", norm_digits(text))
    if t.startswith("+"):
        t = t[1:]
    if t.startswith("00"):
        t = t[2:]
    if re.fullmatch(r"9665\d{8}", t):
        return "0" + t[3:]
    if re.fullmatch(r"05\d{8}", t):
        return t
    if re.fullmatch(r"5\d{8}", t):
        return "0" + t
    if re.fullmatch(r"\d{8,15}", t):
        return t
    return None


def parse_location_link(text: str) -> tuple[float, float] | None:
    m = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", norm_digits(text))
    if m:
        return float(m.group(1)), float(m.group(2))
    return None


def contact_html(contact: str | None) -> str:
    """رقم جوال، أو يوزر، أو tg:<id> لما يتخطى المعلن رقم التواصل"""
    c = contact or ""
    if c.startswith("tg:"):
        return f'<a href="tg://user?id={c[3:]}">راسل المعلن في تيليجرام</a>'
    return escape(c)


def h(s) -> str:
    return escape(str(s)) if s is not None else ""
