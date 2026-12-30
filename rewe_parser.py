"""Local, no-API-key parser for digital REWE receipts:
  - In-store eBon PDFs
  - REWE Lieferservice invoices (Rechnung PDFs)
  - Plain-text dumps (.txt)

PDF text extraction tries, in order:
  1. `pypdf` (if installed)
  2. `pdfplumber` (if installed)
  3. `fitz` / PyMuPDF (if installed)
  4. `pdftotext` CLI (if installed)
  5. Minimal built-in pure-Python fallback (FlateDecode content streams + Tj/TJ)
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zlib
from pathlib import Path
from typing import Any

# Keyword rules for categorizing German REWE receipt lines.
# Checked in order; first match wins.
CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Discounts & Loyalty",
        (
            "treuerabatt",
            "rabatt",
            "gutschein",
        ),
    ),
    (
        "Deposit & Packaging",
        (
            "pfand",
            "pfandtasche",
            "ew rueckgabe",
            "ew rückgabe",
            "flasche leer",
            "mehrweg",
        ),
    ),
    (
        "Household & Personal Care",
        (
            "wc-blauspüler",
            "wc-blauspueler",
            "wc-stein",
            "blauspüler",
            "toipa",
            "toilettenpapier",
            "servietten",
            "haushaltsschwamm",
            "schwamm",
            "mundwasser",
            "zahncreme",
            "zc ",
            "zahnbuerste",
            "zahnbürste",
            "cremeseife",
            "seife",
            "shampoo",
            "duschgel",
            "deo",
            "muellbeutel",
            "müllbeutel",
            "kuechenrolle",
            "küchenrolle",
            "küchentücher",
            "kuechentuecher",
            "rohrreiniger",
            "glasreiniger",
            "spuelmittel",
            "spülmittel",
            "waschmittel",
            "reiniger",
            "putz",
            "taschent",
            "tempo",
            "souffleform",
            "souffléform",
        ),
    ),
    (
        "Dairy & Eggs",
        (
            "mozzarella",
            "frischk",
            "gratinkaese",
            "gratinkäse",
            "reibekäse",
            "reibekaese",
            "butterkäse",
            "butterkaese",
            "hirtenkäse",
            "hirtenkaese",
            "ofenkaese",
            "ofenkäse",
            "kaese",
            "käse",
            "eier",
            "ei ",
            "speisequark",
            "quark",
            "schmand",
            "yakult",
            "joghurt",
            "jogurt",
            "skyr",
            "sahne",
            "schlagsahne",
            "butter",
            "milch",
            "hp creme",
            "crème leicht",
            "creme leicht",
            "crème fraîche",
            "creme fraiche",
            "kochcrème",
            "kochcreme",
            "pudding",
            "feta",
            "parmesan",
            "gouda",
            "halloumi",
        ),
    ),
    (
        "Plant-Based Protein",
        (
            "tofu",
            "raeuchertofu",
            "räuchertofu",
            "tempeh",
            "seitan",
            "soja geschn",
            "like bratwurst",
            "bratwurst vegan",
            "chunky burger",
            "veggie",
        ),
    ),
    (
        "Meat & Fish",
        (
            "ha-schenkel",
            "haehnchen",
            "hähnchen",
            "huhn",
            "pute",
            "rind",
            "schwein",
            "hack",
            "leber",
            "lachs",
            "wildlachs",
            "rauecherlachs",
            "räucherlachs",
            "thunfisch",
            "garnele",
            "fisch",
            "wurst",
            "schinken",
            "salami",
            "steak",
            "filet",
        ),
    ),
    (
        "Frozen & Ready Meals",
        (
            "dumpling",
            "pomm",
            "crisscross",
            "reibekuchen",
            "pizza",
            "mini-eclairs",
            "eclair",
            "mini cla.",
            "tiefkuehl",
            "tiefkühl",
            "tk ",
            "eis ",
            "lasagne",
            "gyoza",
            "kartoffelpüree",
            "kartoffelpueree",
        ),
    ),
    (
        "Beverages & Tea",
        (
            "eistee",
            "tee",
            "kaffee",
            "espresso",
            "mineralwasser",
            "wasser",
            "saft",
            "cola",
            "limo",
            "chocomel",
            "kakao",
            "bier",
            "rotwein",
            "gluehwein",
            "glühwein",
            "wein",
            "haferdrink",
            "mandeldrink",
            "sojadrink",
        ),
    ),
    (
        "Snacks & Sweets",
        (
            "studentenfutter",
            "nusskern",
            "milka",
            "oreo",
            "corny",
            "schokol",
            "chips",
            "keks",
            "riegel",
            "gummib",
            "haribo",
            "nuss",
            "nuesse",
            "nüsse",
            "popcorn",
        ),
    ),
    (
        "Pantry",
        (
            "mehl",
            "weizenmehl",
            "spaghetti",
            "fusilli",
            "nudeln",
            "pasta",
            "reis",
            "ramen",
            "tomatenmark",
            "tomatensauce",
            "tomaten in stücken",
            "tomaten passiert",
            "passierte tomaten",
            "passata",
            "kirschtomaten",
            "gurkentopf",
            "hummus",
            "olivenöl",
            "olivenoel",
            "oregano",
            "paprika edelsüß",
            "garam masala",
            "kardamom",
            "ovomaltine",
            "sojacreme",
            "oel",
            "öl",
            "essig",
            "salz",
            "pfeffer",
            "zucker",
            "haferflocken",
            "muesli",
            "müsli",
            "honig",
            "marmelade",
            "sauce",
            "soße",
            "pesto",
            "bohne",
            "linse",
            "kichererbse",
            "mais",
            "bruehe",
            "brühe",
            "backpulver",
            "hefe",
        ),
    ),
    (
        "Produce",
        (
            "banane",
            "traube",
            "apfel",
            "birne",
            "orange",
            "zitrone",
            "beere",
            "avocado",
            "gurke",
            "salatgurke",
            "zucchini",
            "pilz",
            "champignon",
            "tomate",
            "rispentomate",
            "cherryromatomate",
            "paprika",
            "zwiebel",
            "speisezwiebel",
            "lauchzwiebel",
            "knoblauch",
            "kartoffel",
            "süßkartoffel",
            "suesskartoffel",
            "kürbis",
            "kuerbis",
            "butternut",
            "karotte",
            "moehre",
            "möhre",
            "brokkoli",
            "spinat",
            "eisbergsalat",
            "salat",
            "radieschen",
            "erbsen",
            "rote bete",
            "suppengemuese",
            "suppengemüse",
            "obst/gemuese",
            "basilikum",
            "petersilie",
            "schnittlauch",
            "dill",
            "ingwer",
            "kohl",
            "lauch",
        ),
    ),
    (
        "Bakery",
        (
            "fruehstuecksbr",
            "frühstücksbr",
            "baguettebrötchen",
            "fladenbrot",
            "broetchen",
            "brötchen",
            "brot",
            "toast",
            "baguette",
            "croissant",
            "brezel",
        ),
    ),
    (
        "Delivery & Fees",
        (
            "liefergebühr",
            "liefergebuehr",
            "servicegebühr",
        ),
    ),
]

KNOWN_NAMES: dict[str, str] = {
    "HA-SCHENKEL": "Hähnchenschenkel (Chicken legs)",
    "MOZZARELLA LEICH": "Mozzarella leicht (Light mozzarella)",
    "FRISCHK. KRAEUTE": "Frischkäse Kräuter (Herb cream cheese)",
    "GRATINKAESE LE.": "Gratinkäse leicht (Light gratin cheese)",
    "FRUEHSTUECKSBR.6": "Frühstücksbrötchen 6er (Breakfast rolls)",
    "RAUECHERLACHS": "Räucherlachs (Smoked salmon)",
    "RAEUCHERTOFU": "Räuchertofu (Smoked tofu)",
    "TOFU NATUR": "Tofu Natur (Plain tofu)",
    "BANANE": "Bananen (Bananas)",
    "BANANE BANDEROLE": "Bananen Banderole (Bananas, banded)",
    "TRAUBE HELL KL": "Trauben hell (White grapes)",
    "AVOCADO VORGER.": "Avocado vorgereift (Ripe avocado)",
    "SALATGURKE": "Salatgurke (Cucumber)",
    "ZUCCHINI GRUEN": "Zucchini grün (Green zucchini)",
    "PILZ CHAMPIGNON": "Champignons (Button mushrooms)",
    "EIER BH M-L": "Eier Bodenhaltung M-L (Barn eggs M-L)",
    "SPEISEQUARK MAG.": "Speisequark Magerstufe (Low-fat quark)",
    "HP CREME ERDB": "High-Protein Creme Erdbeere",
    "HP CREME HIMB": "High-Protein Creme Himbeere",
    "H-SCHLAGSAHNE": "H-Schlagsahne (UHT whipping cream)",
    "WILDLACHS MSC": "Wildlachs MSC (Wild salmon)",
    "DUMPLING KOREAN": "Korean Dumplings",
    "CRISSCROSS POMM.": "Crisscross Pommes (Waffle fries)",
    "WEIZENMEHL T 405": "Weizenmehl Type 405 (Wheat flour)",
    "SPAGHETTI": "Spaghetti",
    "DEM. RAMEN SPICY": "Ramen Spicy",
    "BASILIKUM": "Basilikum (Basil)",
    "TOMATENMARK": "Tomatenmark (Tomato paste)",
    "PFEFFERMINZTEE": "Pfefferminztee (Peppermint tea)",
    "TODAY ZC FRISCHE": "Today Zahncreme Frische (Toothpaste)",
    "MILDE SEIFE": "Milde Seife (Mild soap)",
    "MUELLBEUTEL": "Müllbeutel (Trash bags)",
}


def de_float(value: str) -> float:
    """Convert German decimal string (e.g. '1.234,56' or '1,79') to float."""
    cleaned = value.strip().replace(".", "").replace(",", ".")
    return float(cleaned)


def decode_name(raw_name: str) -> str:
    cleaned = raw_name.strip()
    key = cleaned.upper()
    if key in KNOWN_NAMES:
        return KNOWN_NAMES[key]
    # Preserve mixed-case names (e.g. REWE Lieferservice invoices) as-is.
    if cleaned.isupper():
        return cleaned.title()
    return cleaned


def categorize(raw_name: str, decoded_name: str) -> str:
    haystack = f" {raw_name.lower()} {decoded_name.lower()} "
    for category, keywords in CATEGORY_RULES:
        if any(kw in haystack for kw in keywords):
            return category
    return "Other"


def _unescape_pdf_string(s: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == 92 and i + 1 < n:  # backslash
            nxt = s[i + 1]
            mapping = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if 48 <= nxt <= 55:  # octal escape
                oct_digits = s[i + 1 : i + 4]
                m = re.match(rb"[0-7]{1,3}", oct_digits)
                if m:
                    out.append(int(m.group(0), 8))
                    i += 1 + len(m.group(0))
                    continue
            out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin-1", errors="replace")


def _extract_pdf_text_stdlib(pdf_path: Path) -> str:
    """Best-effort pure-Python text extractor for simple FlateDecode PDFs."""
    data = pdf_path.read_bytes()
    chunks: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.DOTALL):
        raw = match.group(1)
        try:
            content = zlib.decompress(raw)
        except zlib.error:
            content = raw

        if b"BT" not in content or b"ET" not in content:
            continue

        for block in re.findall(rb"BT\b(.*?)\bET", content, flags=re.DOTALL):
            # Extract literal strings from Tj / TJ operators.
            tokens = re.findall(rb"\((?:\\.|[^\\()])*\)\s*Tj|\[(.*?)\]\s*TJ|T\*|TD|Td", block, flags=re.DOTALL)
            if not tokens:
                for lit in re.findall(rb"\(((?:\\.|[^\\()])*)\)\s*Tj", block):
                    chunks.append(_unescape_pdf_string(lit))
                for arr in re.findall(rb"\[(.*?)\]\s*TJ", block, flags=re.DOTALL):
                    parts = [_unescape_pdf_string(x) for x in re.findall(rb"\(((?:\\.|[^\\()])*)\)", arr)]
                    if parts:
                        chunks.append("".join(parts))
                continue

            line_buf: list[str] = []
            for m in re.finditer(
                rb"\(((?:\\.|[^\\()])*)\)\s*Tj|\[(.*?)\]\s*TJ|(T\*|\bTd\b|\bTD\b)",
                block,
                flags=re.DOTALL,
            ):
                if m.group(1) is not None:
                    line_buf.append(_unescape_pdf_string(m.group(1)))
                elif m.group(2) is not None:
                    parts = [_unescape_pdf_string(x) for x in re.findall(rb"\(((?:\\.|[^\\()])*)\)", m.group(2))]
                    line_buf.append("".join(parts))
                elif m.group(3) is not None and line_buf:
                    chunks.append("".join(line_buf))
                    line_buf = []
            if line_buf:
                chunks.append("".join(line_buf))
    return "\n".join(chunks)


def extract_text_from_file(file_path: Path) -> str:
    """Extract plain text from a `.txt` or `.pdf` receipt file locally (no API key)."""
    suffix = file_path.suffix.lower()
    if suffix == ".txt":
        return file_path.read_text(encoding="utf-8", errors="replace")
    if suffix != ".pdf":
        raise ValueError(
            f"Local parser only supports .pdf and .txt files (got '{suffix}'). "
            "Use --backend gemini for image photos."
        )

    # 1. pypdf
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(file_path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except ImportError:
        pass

    # 2. pdfplumber
    try:
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(file_path)) as pdf:
            return "\n".join((page.extract_text() or "") for page in pdf.pages)
    except ImportError:
        pass

    # 3. PyMuPDF (fitz)
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(file_path))
        return "\n".join(page.get_text("text") for page in doc)
    except ImportError:
        pass

    # 4. pdftotext CLI
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        result = subprocess.run(
            [pdftotext, "-layout", str(file_path), "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        return result.stdout

    # 5. Built-in pure-Python fallback
    text = _extract_pdf_text_stdlib(file_path).strip()
    if not text:
        raise RuntimeError(
            f"Could not extract text from {file_path.name} with the built-in PDF fallback.\n"
            "If this PDF is a scanned photo or uses compressed fonts, install `pypdf` "
            "(pip install pypdf) or `pdftotext`, or run with --backend gemini."
        )
    return text


def is_lieferservice_text(text: str) -> bool:
    """Detect whether extracted receipt text is a REWE Lieferservice invoice."""
    markers = ("Belegnummer", "Gesamtsumme", "Gezahlter Betrag", "lieferservice@rewe.de", "Summe Pos.")
    hits = sum(1 for m in markers if m in text)
    return hits >= 2 or (
        ("Produkt" in text or "Bezeichnung" in text) and "Menge" in text and "Einzelpreis" in text
    )


def parse_rewe_lieferservice_text(text: str) -> dict[str, Any]:
    """Parse extracted REWE Lieferservice Rechnung text into the schema.json dict format."""
    # Normalize non-breaking spaces common in invoice PDFs.
    normalized = text.replace("\u00a0", " ")
    lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]

    # Date & receipt number
    date_str = ""
    m_date = re.search(r"Rechnungsdatum\s+(\d{2})\.(\d{2})\.(\d{4})", normalized)
    if not m_date:
        m_date = re.search(r"Liefertermin\s+(\d{2})\.(\d{2})\.(\d{4})", normalized)
    if not m_date:
        m_date = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", normalized)
    if m_date:
        d, mo, y = m_date.groups()
        date_str = f"{y}-{mo}-{d}"

    receipt_number = ""
    m_no = re.search(r"Belegnummer\s+([A-Z0-9-]+)", normalized)
    if m_no:
        receipt_number = m_no.group(1)

def _build_lieferservice_item(
    raw_name: str,
    qty_raw: float,
    qty_unit_raw: str,
    tax_code_raw: str,
    unit_price: float,
    price_unit_raw: str,
    line_total: float,
) -> dict[str, Any]:
    if qty_unit_raw == "g":
        quantity: int | float = round(qty_raw / 1000.0, 4)
        unit = "kg"
    elif qty_unit_raw == "kg" or price_unit_raw == "kg":
        quantity = qty_raw
        unit = "kg"
    elif qty_unit_raw == "ml":
        quantity = round(qty_raw / 1000.0, 4)
        unit = "l"
    elif qty_unit_raw == "l" or price_unit_raw == "l":
        quantity = qty_raw
        unit = "l"
    else:
        quantity = int(qty_raw) if qty_raw.is_integer() else qty_raw
        unit = "pcs"

    tax_code = "B" if tax_code_raw == "A/B" else tax_code_raw
    decoded = decode_name(raw_name)
    return {
        "raw_name": raw_name,
        "name": decoded,
        "category": categorize(raw_name, decoded),
        "quantity": quantity,
        "unit": unit,
        "unit_price": unit_price,
        "line_total": line_total,
        "tax_code": tax_code,
    }


def _flush_split_block(
    names: list[str],
    qtys: list[tuple[float, str]],
    taxes: list[str],
    unit_prices: list[tuple[float, str]],
    totals: list[float],
) -> list[dict[str, Any]]:
    """Zip column-split rows produced when pdftotext -layout hits the 'Kopie' watermark."""
    n = len(names)
    if n == 0 or not (len(qtys) == len(taxes) == len(unit_prices) == len(totals) == n):
        return []

    # Separate weight/volume quantities from piece counts so reordered sub-columns
    # align correctly with per-kg / per-l vs per-piece unit prices.
    wt_qtys = [q for q in qtys if q[1] in ("g", "kg")]
    vol_qtys = [q for q in qtys if q[1] in ("ml", "l")]
    pcs_qtys = [q for q in qtys if q[1] == ""]

    wt_idx = 0
    vol_idx = 0
    pcs_idx = 0
    matched_qtys: list[tuple[float, str]] = []
    for _up, p_unit in unit_prices:
        if p_unit == "kg" and wt_idx < len(wt_qtys):
            matched_qtys.append(wt_qtys[wt_idx])
            wt_idx += 1
        elif p_unit == "l" and vol_idx < len(vol_qtys):
            matched_qtys.append(vol_qtys[vol_idx])
            vol_idx += 1
        elif pcs_idx < len(pcs_qtys):
            matched_qtys.append(pcs_qtys[pcs_idx])
            pcs_idx += 1
        else:
            # Fallback to original order if unit hints didn't partition cleanly.
            matched_qtys = list(qtys)
            break

    # pdftotext -layout sorts "A/B" slightly left of "A"/"B"; pin A/B to Liefergebühr (0.00 €).
    reordered_taxes = list(taxes)
    if "A/B" in reordered_taxes:
        non_ab = [t for t in reordered_taxes if t != "A/B"]
        new_taxes: list[str] = []
        non_ab_idx = 0
        for raw_name, total in zip(names, totals):
            if "liefergebühr" in raw_name.lower() or "liefergebuehr" in raw_name.lower() or total == 0.0:
                new_taxes.append("A/B")
            elif non_ab_idx < len(non_ab):
                new_taxes.append(non_ab[non_ab_idx])
                non_ab_idx += 1
            else:
                new_taxes.append("B")
        reordered_taxes = new_taxes

    out: list[dict[str, Any]] = []
    for name, (q_val, q_unit), tax, (up_val, up_unit), total in zip(
        names, matched_qtys, reordered_taxes, unit_prices, totals
    ):
        out.append(_build_lieferservice_item(name, q_val, q_unit, tax, up_val, up_unit, total))
    return out


def parse_rewe_lieferservice_text(text: str) -> dict[str, Any]:
    """Parse extracted REWE Lieferservice Rechnung text into the schema.json dict format."""
    # Normalize non-breaking spaces common in invoice PDFs.
    normalized = text.replace("\u00a0", " ")
    lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]

    # Date & receipt number
    date_str = ""
    m_date = re.search(r"Rechnungsdatum\s+(\d{2})\.(\d{2})\.(\d{4})", normalized)
    if not m_date:
        m_date = re.search(r"Liefertermin\s+(\d{2})\.(\d{2})\.(\d{4})", normalized)
    if not m_date:
        m_date = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", normalized)
    if m_date:
        d, mo, y = m_date.groups()
        date_str = f"{y}-{mo}-{d}"

    receipt_number = ""
    # Prefer explicit "Belegnummer ..." over "Rechnung ..." (older invoices start with "Rechnung REWE").
    m_no = re.search(r"Belegnummer\s+(PN\d+|[A-Z0-9-]+)", normalized)
    if not m_no:
        m_no = re.search(r"Rechnung\s+(PN\d+)", normalized)
    if m_no:
        receipt_number = m_no.group(1)

    # Full single-line row pattern (allow optional trailing ' *' in older 2026 invoices)
    row_re = re.compile(
        r"^(.+?)\s+"
        r"(-?\d+(?:,\d+)?)(g|kg|ml|l)?\s+"
        r"(A/B|A|B)\s+"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€(?:/(kg|l))?\s+"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€\s*\*?$"
    )
    # Tail-only row pattern (for wrapped multi-line product names in `pdftotext -raw`)
    tail_re = re.compile(
        r"^(-?\d+(?:,\d+)?)(g|kg|ml|l)?\s+"
        r"(A/B|A|B)\s+"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€(?:/(kg|l))?\s+"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€\s*\*?$"
    )
    # Single-column token patterns (for blocks split vertically by the 'Kopie' watermark)
    qty_only_re = re.compile(r"^(?:pie\s+)?(-?\d+(?:,\d+)?)(g|kg|ml|l)?$")
    qty_tax_re = re.compile(r"^(?:pie\s+)?(-?\d+(?:,\d+)?)(g|kg|ml|l)?\s+(A/B|A|B)$")
    tax_only_re = re.compile(r"^(A/B|A|B)$")
    price_only_re = re.compile(r"^(-?\d+(?:\.\d{3})*,\d{2})\s*€(?:/(kg|l))?\s*\*?$")

    skip_line_re = re.compile(
        r"^(?:"
        r"Rechnung|Produkt\s+Menge|Bezeichnung\s+Menge|REWE Markt GmbH|Domstr\.|50668 Köln|"
        r"Registergericht:|HRB |Ust-Id|Geschäftsführer:|C\. Eltze|T\. Schischmanow|"
        r"DZ Bank:|IBAN:|SWIFT/BIC:|Swift/BIC:|Seite \d+ von \d+|\d+\s+von\s+\d+|www\.rewe\.de|"
        r"Kopie|Ko|pie|Lieferadresse|Deutschland|Belegnummer|Kundennummer|"
        r"Bestellnummer|Bestelldatum|Liefertermin|Lieferdatum|Rechnungsdatum|"
        r"Telefon:|E-Mail:|Hast du noch Fragen|Vielen Dank|Für die mit \*|"
        r"So bezahlst du|Mit dem oben genannten|Schau dir bei Nahrungsmitteln|"
        r"\d{5}\s+[A-Za-zÄÖÜäöüß-]+"
        r")",
        flags=re.IGNORECASE,
    )

    items: list[dict[str, Any]] = []

    # State for a vertically-split column block
    blk_names: list[str] = []
    blk_qtys: list[tuple[float, str]] = []
    blk_taxes: list[str] = []
    blk_unit_prices: list[tuple[float, str]] = []
    blk_totals: list[float] = []
    blk_stage = "idle"  # idle -> names -> qtys -> taxes -> prices

    def reset_block() -> None:
        nonlocal blk_stage
        blk_names.clear()
        blk_qtys.clear()
        blk_taxes.clear()
        blk_unit_prices.clear()
        blk_totals.clear()
        blk_stage = "idle"

    def try_flush_block() -> None:
        if blk_names and len(blk_qtys) == len(blk_taxes) == len(blk_unit_prices) == len(blk_totals) == len(blk_names):
            items.extend(_flush_split_block(blk_names, blk_qtys, blk_taxes, blk_unit_prices, blk_totals))
            reset_block()

    for ln in lines:
        cleaned_ln = re.sub(r"\s+(?:Kopie|pie|Ko)\s*$", "", ln).strip()
        cleaned_ln = re.sub(r"^(?:Kopie|pie|Ko)\s+", "", cleaned_ln).strip()
        if not cleaned_ln or cleaned_ln in {"Ko", "pie", "Kopie", "K", "o", "p", "i", "e"}:
            continue

        # Stop when hitting invoice summary AFTER items
        if re.match(r"^(?:Gesamtsumme|Gesamtbetrag|Summe|Steuersatz|Gezahlter Betrag)\b", cleaned_ln, flags=re.IGNORECASE):
            try_flush_block()
            if items:
                break
            continue

        # 0. Tail of a wrapped multi-line product name (from `pdftotext -raw`).
        # Note: wrapped lines can end with a package size like "1000ml", "150g", or "250ml",
        # which temporarily shifts blk_stage to "qtys" — so check `blk_names` regardless of stage.
        m_tail = tail_re.match(cleaned_ln)
        if m_tail and blk_names and blk_stage in ("names", "qtys"):
            if blk_qtys:
                # Move mistakenly-classified package-size lines back into the product name.
                extra_name_parts = [
                    (f"{int(v)}" if v.is_integer() else str(v).replace(".", ",")) + u
                    for v, u in blk_qtys
                ]
                full_name = " ".join(blk_names + extra_name_parts).strip()
            else:
                full_name = " ".join(blk_names).strip()
            reset_block()
            items.append(
                _build_lieferservice_item(
                    raw_name=full_name,
                    qty_raw=de_float(m_tail.group(1)),
                    qty_unit_raw=(m_tail.group(2) or "").lower(),
                    tax_code_raw=m_tail.group(3),
                    unit_price=de_float(m_tail.group(4)),
                    price_unit_raw=(m_tail.group(5) or "").lower(),
                    line_total=de_float(m_tail.group(6)),
                )
            )
            continue

        # 1. Normal full horizontal row
        m = row_re.match(cleaned_ln)
        if m:
            try_flush_block()
            if blk_stage != "idle":
                reset_block()
            items.append(
                _build_lieferservice_item(
                    raw_name=m.group(1).strip(),
                    qty_raw=de_float(m.group(2)),
                    qty_unit_raw=(m.group(3) or "").lower(),
                    tax_code_raw=m.group(4),
                    unit_price=de_float(m.group(5)),
                    price_unit_raw=(m.group(6) or "").lower(),
                    line_total=de_float(m.group(7)),
                )
            )
            continue

        if skip_line_re.match(cleaned_ln):
            continue

        # 2. Check if this line belongs to a vertically-split column block
        m_qty_tax = qty_tax_re.match(cleaned_ln)
        m_qty = qty_only_re.match(cleaned_ln)
        m_tax = tax_only_re.match(cleaned_ln)
        m_price = price_only_re.match(cleaned_ln)

        if m_qty_tax and blk_stage in ("names", "qtys", "taxes"):
            blk_stage = "taxes"
            blk_qtys.append((de_float(m_qty_tax.group(1)), (m_qty_tax.group(2) or "").lower()))
            blk_taxes.append(m_qty_tax.group(3))
        elif m_qty and blk_stage in ("names", "qtys"):
            blk_stage = "qtys"
            blk_qtys.append((de_float(m_qty.group(1)), (m_qty.group(2) or "").lower()))
        elif m_tax and blk_stage in ("qtys", "taxes"):
            blk_stage = "taxes"
            blk_taxes.append(m_tax.group(1))
        elif m_price and blk_stage in ("taxes", "prices"):
            blk_stage = "prices"
            val = de_float(m_price.group(1))
            u = (m_price.group(2) or "").lower()
            n_expected = len(blk_names)
            if len(blk_unit_prices) < n_expected:
                blk_unit_prices.append((val, u))
            else:
                blk_totals.append(val)
                if len(blk_totals) == n_expected:
                    try_flush_block()
        elif not m_qty_tax and not m_qty and not m_tax and not m_price:
            # Start or extend a names list only if we're idle or already collecting names.
            if blk_stage in ("idle", "names") and not re.match(r"^\d{5}\s+", cleaned_ln):
                blk_stage = "names"
                blk_names.append(cleaned_ln)
            elif blk_stage != "idle":
                try_flush_block()
                reset_block()

    # Total & payments: prefer explicit 'Gesamtsumme', then 'Gesamtbetrag', then standalone 'Summe'.
    total = 0.0
    for total_pat in (
        r"Gesamtsumme[^\n\r\d-]*?(-?\d+(?:\.\d{3})*,\d{2})\s*€",
        r"Gesamtbetrag[^\n\r\d-]*?(-?\d+(?:\.\d{3})*,\d{2})\s*€",
        r"(?<![A-Za-z])Summe[^\n\r\d-]*?(-?\d+(?:\.\d{3})*,\d{2})\s*€",
    ):
        m_total = re.search(total_pat, normalized, flags=re.IGNORECASE)
        if m_total:
            total = de_float(m_total.group(1))
            break

    bonus_used = 0.0
    m_bonus_used = re.search(
        r"Eingelöstes Bonus-Guthaben[^\n\r\d-]*?(-?\d+(?:\.\d{3})*,\d{2})\s*€",
        normalized,
        flags=re.IGNORECASE,
    )
    if m_bonus_used:
        bonus_used = abs(de_float(m_bonus_used.group(1)))

    card_paid = 0.0
    cash_paid = 0.0
    m_paid = re.search(
        r"(?:Bezahlt per\s+)?(Kreditkarte|PayPal|Lastschrift|EC|Visa|Mastercard)[^\n\r\d-]*?(-?\d+(?:\.\d{3})*,\d{2})\s*€",
        normalized,
        flags=re.IGNORECASE,
    )
    if m_paid:
        card_paid = de_float(m_paid.group(2))
    else:
        m_gezahlter = re.search(
            r"Gezahlter Betrag[^\n\r\d-]*?(-?\d+(?:\.\d{3})*,\d{2})\s*€",
            normalized,
            flags=re.IGNORECASE,
        )
        if m_gezahlter:
            card_paid = de_float(m_gezahlter.group(1))

    # Tax breakdown (allow optional stray watermark/spaces between columns)
    tax_breakdown: dict[str, dict[str, float]] = {}
    for m_tax in re.finditer(
        r"\b([AB])\s*=\s*(\d+(?:,\d+)?)\s*%[^\n\r\d-]*?"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€[^\n\r\d-]*?"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€[^\n\r\d-]*?"
        r"(-?\d+(?:\.\d{3})*,\d{2})\s*€",
        normalized,
    ):
        code = m_tax.group(1)
        tax_breakdown[code] = {
            "rate": round(de_float(m_tax.group(2)) / 100.0, 4),
            "net": de_float(m_tax.group(3)),
            "tax": de_float(m_tax.group(4)),
            "gross": de_float(m_tax.group(5)),
        }

    # If total line was obscured by watermark, fall back to tax breakdown gross sum.
    if total == 0.0 and tax_breakdown:
        total = round(sum(info["gross"] for info in tax_breakdown.values()), 2)

    # Lieferservice orders are always paid online; ensure card_paid/bonus_used stay consistent.
    if card_paid == 0.0 and cash_paid == 0.0 and total > 0.0:
        card_paid = round(total - bonus_used, 2)
    elif bonus_used == 0.0 and total > 0.0 and 0.0 < card_paid < total:
        # Handle watermark-split "Eingelöstes Bonus-Guthaben" line.
        if "Eingelöstes Bonus-Guthaben" in normalized:
            bonus_used = round(total - card_paid, 2)

    # Loyalty (REWE Bonus)
    loyalty: dict[str, Any] = {}
    m_earned = re.search(
        r"Gesammeltes Bonus-Guthaben:\s*\+?\s*(\d+(?:\.\d{3})*,\d{2})\s*€",
        normalized,
        flags=re.IGNORECASE,
    )
    m_balance = re.search(
        r"Dein aktuelles Guthaben beträgt\s+(\d+(?:\.\d{3})*,\d{2})\s*€",
        normalized,
        flags=re.IGNORECASE,
    )
    coupons: list[dict[str, Any]] = []
    in_coupons = False
    for ln in lines:
        if "Bonus-Coupon" in ln:
            in_coupons = True
            continue
        if in_coupons:
            if re.match(r"^(?:Gesammeltes|Dein aktuelles)", ln, flags=re.IGNORECASE):
                in_coupons = False
                continue
            m_c = re.match(r"^(.+?)\s+\+?\s*(\d+(?:\.\d{3})*,\d{2})\s*€$", ln)
            if m_c:
                coupons.append({"description": m_c.group(1).strip(), "value": de_float(m_c.group(2))})
            else:
                in_coupons = False

    if m_earned or m_balance or coupons:
        loyalty = {
            "program": "REWE Bonus",
            "bonus_earned": de_float(m_earned.group(1)) if m_earned else 0.0,
            "bonus_balance_after": de_float(m_balance.group(1)) if m_balance else 0.0,
            "coupons": coupons,
        }

    result: dict[str, Any] = {
        "store": "REWE Lieferservice",
        "branch": "Lieferservice (Domstr. 20, 50668 Köln)",
        "date": date_str,
        "time": "",
        "receipt_number": receipt_number,
        "currency": "EUR",
        "items": items,
        "tax_breakdown": tax_breakdown,
        "total": total,
        "payments": {
            "bonus_used": round(bonus_used, 2),
            "card_paid": round(card_paid, 2),
            "cash_paid": round(cash_paid, 2),
        },
    }
    if loyalty:
        result["loyalty"] = loyalty
    return result


def parse_rewe_text(text: str) -> dict[str, Any]:
    """Auto-detect REWE receipt type (in-store eBon vs Lieferservice Rechnung) and parse."""
    if is_lieferservice_text(text):
        return parse_rewe_lieferservice_text(text)
    return _parse_rewe_ebon_text(text)


def _parse_rewe_ebon_text(text: str) -> dict[str, Any]:
    """Parse extracted REWE eBon receipt text into the schema.json dict format."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # Branch (first two lines before phone / UID when available)
    branch_lines: list[str] = []
    for ln in lines[:8]:
        if re.match(r"^(?:UID|Tel\.?|EUR|\d+/\d+)", ln, flags=re.IGNORECASE):
            break
        if ln.upper() in {"REWE", "REWE MARKT"}:
            continue
        branch_lines.append(ln)
    branch = ", ".join(branch_lines) if branch_lines else ""

    # Date, time, receipt number
    date_str = ""
    m_date = re.search(r"Datum:\s*(\d{2})\.(\d{2})\.(\d{4})", text)
    if not m_date:
        m_date = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", text)
    if m_date:
        d, mo, y = m_date.groups()
        date_str = f"{y}-{mo}-{d}"

    time_str = ""
    m_time = re.search(r"Uhrzeit:\s*(\d{2}:\d{2}:\d{2})", text)
    if m_time:
        time_str = m_time.group(1)
    else:
        m_time2 = re.search(r"\b(\d{2}:\d{2})\s*Uhr", text)
        if m_time2:
            time_str = f"{m_time2.group(1)}:00"

    receipt_number = ""
    m_no = re.search(r"Beleg-Nr\.?\s*(\d+)", text)
    if not m_no:
        m_no = re.search(r"Bon-Nr\.?:?\s*(\d+)", text)
    if m_no:
        receipt_number = m_no.group(1)

    # Locate item section: after "EUR" header line until dashed line / "SUMME"
    start_idx = 0
    for idx, ln in enumerate(lines):
        if ln.upper() == "EUR":
            start_idx = idx + 1
            break

    # Note: eBons can have a space before the trailing '*' (e.g. "SOUFFLEFORM  34,99 A *").
    item_re = re.compile(r"^(.+?)\s+(-?\d+(?:\.\d{3})*,\d{2})\s+([AB])\s*\*?$")
    pcs_re = re.compile(r"^(\d+)\s+Stk\s+x\s+(-?\d+(?:\.\d{3})*,\d{2})$", flags=re.IGNORECASE)
    weight_re = re.compile(
        r"^(\d+,\d+)\s+kg\s+x\s+(-?\d+(?:\.\d{3})*,\d{2})\s+EUR/kg$",
        flags=re.IGNORECASE,
    )
    vol_re = re.compile(
        r"^(\d+,\d+)\s+l\s+x\s+(-?\d+(?:\.\d{3})*,\d{2})\s+EUR/l$",
        flags=re.IGNORECASE,
    )

    items: list[dict[str, Any]] = []
    voucher_used = 0.0
    voucher_re = re.compile(
        r"^(Coinstar\s+Münzbon|Münzbon|Pfandbon|Gutschein)\s+(-\d+(?:\.\d{3})*,\d{2})$",
        flags=re.IGNORECASE,
    )
    i = start_idx
    while i < len(lines):
        ln = lines[i]
        if re.match(r"^-{5,}$", ln) or re.match(r"^SUMME\b", ln, flags=re.IGNORECASE):
            break
        m_voucher = voucher_re.match(ln)
        if m_voucher:
            voucher_used += abs(de_float(m_voucher.group(2)))
            i += 1
            continue
        m_item = item_re.match(ln)
        if m_item:
            raw_name = m_item.group(1).strip()
            line_total = de_float(m_item.group(2))
            tax_code = m_item.group(3)

            quantity: int | float = 1
            unit = "pcs"
            unit_price = line_total

            if i + 1 < len(lines):
                nxt = lines[i + 1]
                m_pcs = pcs_re.match(nxt)
                m_wt = weight_re.match(nxt)
                m_vol = vol_re.match(nxt)
                if m_pcs:
                    quantity = int(m_pcs.group(1))
                    unit = "pcs"
                    unit_price = de_float(m_pcs.group(2))
                    i += 1
                elif m_wt:
                    quantity = de_float(m_wt.group(1))
                    unit = "kg"
                    unit_price = de_float(m_wt.group(2))
                    i += 1
                elif m_vol:
                    quantity = de_float(m_vol.group(1))
                    unit = "l"
                    unit_price = de_float(m_vol.group(2))
                    i += 1

            decoded = decode_name(raw_name)
            items.append(
                {
                    "raw_name": raw_name,
                    "name": decoded,
                    "category": categorize(raw_name, decoded),
                    "quantity": quantity,
                    "unit": unit,
                    "unit_price": unit_price,
                    "line_total": line_total,
                    "tax_code": tax_code,
                }
            )
        i += 1

    # Total & payments
    total = 0.0
    m_total = re.search(r"SUMME\s+EUR\s+(-?\d+(?:\.\d{3})*,\d{2})", text, flags=re.IGNORECASE)
    if m_total:
        total = de_float(m_total.group(1))

    bonus_used = 0.0
    m_bonus_used = re.search(
        r"Geg\.\s*Bonus-Guthaben\s+EUR\s+(\d+(?:\.\d{3})*,\d{2})",
        text,
        flags=re.IGNORECASE,
    )
    if m_bonus_used:
        bonus_used = de_float(m_bonus_used.group(1))

    card_paid = 0.0
    cash_paid = 0.0
    for m_pay in re.finditer(
        r"Geg\.\s*([A-Za-zÄÖÜäöüß\- ]+?)\s+EUR\s+(\d+(?:\.\d{3})*,\d{2})",
        text,
        flags=re.IGNORECASE,
    ):
        method = m_pay.group(1).strip().lower()
        amount = de_float(m_pay.group(2))
        if "bonus" in method:
            continue
        if "bar" in method or "cash" in method:
            cash_paid += amount
        else:
            card_paid += amount

    # Subtract cash change returned to the customer (e.g. "Rückgeld BAR EUR 6,67").
    for m_change in re.finditer(
        r"(?:Rückgeld|Zurück)\s*(?:BAR)?\s*EUR\s+(\d+(?:\.\d{3})*,\d{2})",
        text,
        flags=re.IGNORECASE,
    ):
        cash_paid = max(0.0, cash_paid - de_float(m_change.group(1)))

    # If a voucher (e.g. Coinstar Münzbon) was applied before SUMME, record it as bonus_used
    # and raise `total` to the pre-voucher gross total so items, taxes, and payments all reconcile.
    if voucher_used > 0.0:
        bonus_used += voucher_used
        total = round(total + voucher_used, 2)

    # Tax breakdown
    tax_breakdown: dict[str, dict[str, float]] = {}
    for m_tax in re.finditer(
        r"\b([AB])=\s*(\d+,\d+)%\s+(\d+(?:\.\d{3})*,\d{2})\s+(\d+(?:\.\d{3})*,\d{2})\s+(\d+(?:\.\d{3})*,\d{2})",
        text,
    ):
        code = m_tax.group(1)
        tax_breakdown[code] = {
            "rate": round(de_float(m_tax.group(2)) / 100.0, 4),
            "net": de_float(m_tax.group(3)),
            "tax": de_float(m_tax.group(4)),
            "gross": de_float(m_tax.group(5)),
        }

    # Loyalty (REWE Bonus)
    loyalty: dict[str, Any] = {}
    m_earned = re.search(
        r"Mit diesem Einkauf hast du\s+(\d+(?:\.\d{3})*,\d{2})\s+EUR",
        text,
        flags=re.IGNORECASE,
    )
    m_balance = re.search(
        r"Aktuelles Bonus-Guthaben:\s*(\d+(?:\.\d{3})*,\d{2})\s+EUR",
        text,
        flags=re.IGNORECASE,
    )
    coupons: list[dict[str, Any]] = []
    in_coupons = False
    for ln in lines:
        if "Bonus-Coupon" in ln:
            in_coupons = True
            continue
        if in_coupons:
            if re.match(r"^(?:Eingesetztes|Aktuelles)\s+Bonus-Guthaben", ln, flags=re.IGNORECASE):
                in_coupons = False
                continue
            m_c = re.match(r"^(.+?)\s+(\d+(?:\.\d{3})*,\d{2})\s+EUR$", ln)
            if m_c:
                coupons.append({"description": m_c.group(1).strip(), "value": de_float(m_c.group(2))})
            else:
                in_coupons = False

    if m_earned or m_balance or coupons:
        loyalty = {
            "program": "REWE Bonus",
            "bonus_earned": de_float(m_earned.group(1)) if m_earned else 0.0,
            "bonus_balance_after": de_float(m_balance.group(1)) if m_balance else 0.0,
            "coupons": coupons,
        }

    result: dict[str, Any] = {
        "store": "REWE",
        "branch": branch,
        "date": date_str,
        "time": time_str,
        "receipt_number": receipt_number,
        "currency": "EUR",
        "items": items,
        "tax_breakdown": tax_breakdown,
        "total": total,
        "payments": {
            "bonus_used": round(bonus_used, 2),
            "card_paid": round(card_paid, 2),
            "cash_paid": round(cash_paid, 2),
        },
    }
    if loyalty:
        result["loyalty"] = loyalty
    return result


def _extract_pdf_text_raw(pdf_path: Path) -> str | None:
    """Extract PDF text in true stream reading order (`pdftotext -raw`) when available.

    Avoids diagonal 'Kopie' watermark scrambling in REWE Lieferservice invoices.
    """
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return None
    result = subprocess.run(
        [pdftotext, "-raw", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return result.stdout


def parse_rewe_file(file_path: Path) -> dict[str, Any]:
    """Read a REWE PDF or text receipt file locally and return structured JSON."""
    text = extract_text_from_file(file_path)
    if file_path.suffix.lower() == ".pdf" and is_lieferservice_text(text):
        raw_text = _extract_pdf_text_raw(file_path)
        if raw_text:
            return parse_rewe_lieferservice_text(raw_text)
    return parse_rewe_text(text)
