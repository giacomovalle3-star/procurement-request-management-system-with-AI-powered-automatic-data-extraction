"""
businesslogic.py — DocumentExtractionService

Two-level extraction pipeline for German vendor PDF offers (Angebote):
  Level 1 — Deterministic regex rules: VAT ID, totals, vendor name, order-line table
  Level 2 — LLM (Claude) called when Level 1 leaves critical fields empty

Output schema (keys aligned with frontend.py autofill expectations):
  vendor_name                str
  vat_id                     str
  department                 str
  order_lines                list[dict]  each: description, unit_price,
                                          quantity, unit, total_price (all floats)
  total_cost                 float | None
  currency                   str  ("EUR")
  suggested_commodity_group  str
  source_filename            str
  doc_ref                    str   (= source_filename; consumed by frontend)
  confidence                 str  ("high" | "medium" | "low")
  warnings                   list[str]

LLM fallback requires env var OPENAI_API_KEY and the 'openai' package.
"""

import io
import json
import logging
import os
import re

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────────

_CUSTOMER_FRAGMENT = "Lio Technologies"   # never treat as vendor

_UNIT_MAP: dict[str, str] = {
    "stk":      "Stk",  "stk.":    "Stk",  "stück":   "Stk",
    "stücke":   "Stk",  "st.":     "Stk",  "pcs":     "Stk",
    "pcs.":     "Stk",  "ea":      "Stk",  "std.":    "h",
    "std":      "h",    "stunden": "h",    "qm":      "qm",
    "m²":       "qm",   "lfm":     "Lfm",  "lm":      "Lfm",
    "m":        "m",    "kg":      "kg",   "g":       "g",
    "pauschal": "pauschal", "pausch.": "pauschal", "service": "service",
}

# Commodity groups — exact names from README taxonomy (50 groups, IDs 001-050).
# Order matters: first match wins — put most specific first.
_COMMODITY_MAP: dict[str, list[str]] = {
    # ── Information Technology (029-031) — most specific first ────────────────
    "Hardware":                        ["macbook", "laptop", "notebook", "computer", "server",
                                        "monitor", "tablet", "iphone", "ipad", "airpods",
                                        "apple watch", "mac mini", "imac", "mac pro",
                                        "drucker", "scanner", "festplatte", "speicher"],
    "IT Services":                     ["it service", "support", "helpdesk", "managed service",
                                        "cloud", "hosting", "netzwerk", "switch", "router",
                                        "internet", "telekommunikation", "mobilfunk", "sim"],
    "Software":                        ["software", "lizenz", "licence", "subscription", "saas",
                                        "microsoft", "adobe", "autodesk", "app", "programm"],
    # ── Facility Management (011-019) ────────────────────────────────────────
    "Facility Management Services":    ["facility", "gebäudemanagement", "hausmeister",
                                        "objektbetreuung"],
    "Maintenance":                     ["wartung", "instandhaltung", "reparatur",
                                        "inspektion"],
    "Cleaning":                        ["reinigung", "reinigungsservice", "gebäudereinigung",
                                        "unterhaltsreinigung"],
    "Office Equipment":                ["büroausstattung", "büromöbel", "stuhl", "tisch",
                                        "schreibtisch", "schrank", "regal", "möbel",
                                        "moos", "pflanz", "grün", "begrünung", "moosbild",
                                        "modul", "kantenbegrünung", "gärtner", "gregg",
                                        "dream in green", "stylgreen", "stylegreen", "flowart",
                                        "ballenmoos", "waldmoos", "kugelmoos", "acrylglas",
                                        "logointegration"],
    "Electrical Engineering":          ["elektro", "strom", "beleuchtung", "kabel", "installation"],
    "Renovations":                     ["umbau", "renovierung", "sanierung", "bauarbeiten"],
    "Security":                        ["sicherheit", "bewachung", "alarm", "zutritt"],
    "Energy Management":               ["energie", "strom", "gas", "heizung", "solar"],
    "Cafeteria and Kitchenettes":      ["catering", "kantine", "küche", "verpflegung",
                                        "getränke", "kaffee"],
    # ── Marketing & Advertising (036-043) ────────────────────────────────────
    "Events":                          ["event", "veranstaltung", "konferenz", "messe",
                                        "feier", "seminar"],
    "Advertising":                     ["werbung", "anzeige", "banner", "plakat", "kampagne"],
    "Outdoor Advertising":             ["aussenwerbung", "outdoor", "citylight", "plakatwand"],
    "Marketing Agencies":              ["marketing", "agentur", "marketingagentur"],
    "Online Marketing":                ["online marketing", "seo", "sea", "social media",
                                        "newsletter", "e-mail marketing"],
    "Promotional Materials":           ["werbemittel", "flyer", "broschüre", "give-away",
                                        "merchandising"],
    "Direct Mail":                     ["direktmail", "mailing", "postwurfsendung"],
    "Customer Communication":          ["kundenkommunikation", "kundenservice"],
    # ── Publishing Production (020-028) ──────────────────────────────────────
    "Printing Costs":                  ["druck", "druckkosten", "offsetdruck", "digitaldruck"],
    "Audio and Visual Production":     ["video", "audio", "film", "produktion", "fotografie",
                                        "foto", "kamera"],
    "Digital Product Development":     ["app entwicklung", "webentwicklung", "digital"],
    "Software Development for Publishing": ["software entwicklung", "programmierung"],
    "Books/Videos/CDs":               ["buch", "bücher", "cd", "dvd", "medien"],
    "Material Costs":                  ["material", "rohmaterial", "verbrauchsmaterial"],
    "Shipping for Production":         ["versand", "lieferung", "fracht", "porto",
                                        "transport", "kurier", "spedition"],
    "Pre-production":                  ["vorproduktion", "konzept", "planung"],
    "Post-production Costs":           ["nachbearbeitung", "postproduktion", "schnitt"],
    # ── Logistics (032-035) ──────────────────────────────────────────────────
    "Courier, Express, and Postal Services": ["kurier", "express", "post", "paket", "dpd",
                                              "dhl", "ups", "fedex"],
    "Warehousing and Material Handling":     ["lager", "lagerung", "lagerhaltung"],
    "Transportation Logistics":              ["logistik", "transportlogistik", "fuhrpark"],
    "Delivery Services":                     ["lieferdienst", "zustellung", "heimlieferung"],
    # ── General Services (001-010) ───────────────────────────────────────────
    "Consulting":                      ["beratung", "consulting", "rechtsanwalt", "notar",
                                        "steuerberater", "wirtschaftsprüfer", "anwalt"],
    "Financial Services":              ["bank", "versicherung", "leasing", "finanz",
                                        "buchhaltung", "steuer"],
    "Recruitment Services":            ["recruiting", "headhunter", "zeitarbeit", "personalvermittlung"],
    "Professional Development":        ["schulung", "training", "weiterbildung", "kurs",
                                        "coaching", "fortbildung"],
    "Accommodation Rentals":           ["miete", "unterkunft", "hotel", "übernachtung",
                                        "reise", "flug", "bahn", "mietwagen"],
    "Workplace Safety":                ["arbeitssicherheit", "sicherheitsschuhe", "schutzausrüstung",
                                        "erstehilfe", "brandschutz"],
    "Fleet Management":                ["fuhrparkmanagement", "fahrzeug", "auto", "pkw", "lkw"],
    "Membership Fees":                 ["mitgliedschaft", "mitgliedsbeitrag", "verein", "verband"],
    "Insurance":                       ["versicherung", "haftpflicht", "unfallversicherung"],
    # ── Production (044-050) ─────────────────────────────────────────────────
    "Warehouse and Operational Equipment": ["betriebsausstattung", "lagerausstattung", "regal"],
    "Production Machinery":            ["maschine", "anlage", "produktionsmaschine"],
    "Spare Parts":                     ["ersatzteile", "ersatzteil", "zubehör"],
    "Internal Transportation":         ["innerbetrieblich", "gabelstapler", "hubwagen"],
    "Production Materials":            ["produktionsmaterial", "rohstoff"],
    "Consumables":                     ["verbrauchsmaterial", "bürobedarf", "papier", "toner",
                                        "druckerpatronen", "stift", "ordner"],
    "Maintenance and Repairs":         ["wartung reparatur", "instandsetzung", "überholung"],
    # ── Catch-all ─────────────────────────────────────────────────────────────
    "Miscellaneous Services":          [],
}


# ══════════════════════════════════════════════════════════════════════════════
# Number / unit helpers
# ══════════════════════════════════════════════════════════════════════════════

def _de_float(s: str) -> float | None:
    """Parse a German-formatted number string to float.

    Examples:
      "1.234,56 EUR" -> 1234.56
      "1234,56"      -> 1234.56
      "1234.56"      -> 1234.56   (already decimal)
      "1.234"        -> 1234.0    (thousands separator, no decimals)
    Returns None on parse failure.
    """
    if not s:
        return None
    cleaned = (
        s.strip()
        .replace("\xa0", "").replace(" ", "")
        .replace("EUR", "").replace("€", "").replace("$", "")
        .replace("+", "")
    )
    if not cleaned or cleaned in ("-", "–"):
        return None

    if "," in cleaned and "." in cleaned:
        # European: 1.234,56
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    # else: already "1234.56"

    try:
        return round(float(cleaned), 4)
    except ValueError:
        return None


def _normalize_unit(raw: str) -> str:
    if not raw:
        return "Stk"
    return _UNIT_MAP.get(raw.strip().lower().rstrip("."), raw.strip())


# ══════════════════════════════════════════════════════════════════════════════
# PDF text extraction
# ══════════════════════════════════════════════════════════════════════════════

def _parse_pdf_text(pdf_bytes: bytes) -> str:
    """Extract all text from a native PDF. Tries pdfplumber, then PyMuPDF."""
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            text = "\n".join(p.extract_text() or "" for p in pdf.pages)
            if text.strip():
                return text
    except Exception as exc:
        logger.debug("pdfplumber failed: %s", exc)

    try:
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        text = "\n".join(p.get_text() for p in doc)
        if text.strip():
            return text
    except Exception as exc:
        logger.debug("PyMuPDF failed: %s", exc)

    return ""


# ══════════════════════════════════════════════════════════════════════════════
# Level 1 — Rule-based extractor
# ══════════════════════════════════════════════════════════════════════════════

class _RuleExtractor:

    _VAT_PATTERNS = [
        r"USt\.?-?Id(?:Nr\.?|entifikationsnummer)?\s*:?\s*(DE\s*\d{9})",
        r"Umsatzsteuer-?Id(?:entifikationsnummer)?\s*:?\s*(DE\s*\d{9})",
        r"UID\s*:\s*(DE\s*\d{9})",
        r"\b(DE\s*\d{9})\b",
    ]

    _TOTAL_PATTERNS = [
        r"(?:Endsumme|Gesamtsumme|Gesamtbetrag|Bruttobetrag|Brutto\s+Gesamt)"
        r"(?:\s*\([^)]*\))?\s*[:\s€]*([0-9.,]+)",
        r"(?:Rechnungsbetrag|Gesamtpreis|Angebotsgesamtpreis)\s*[:\s€]*([0-9.,]+)",
        r"Gesamt\s*(?:inkl\.?\s*(?:MwSt\.?|USt\.?))?[ \t:€]+([0-9.,]+)",
        r"(?:Total)\s*[:\s€]*([0-9.,]+)",
    ]

    _LEGAL_SUFFIX = (
        r"(?:GmbH(?:\s*&\s*Co\.?\s*KG)?|\bAG\b|\bKG\b|\bUG\b|e\.K\.|oHG|GbR"
        r"|Inc\.|Ltd\.|S\.r\.l\.|S\.A\.|Corp\.)"
    )

    _TABLE_HEADER = re.compile(
        r"(?:Pos\.?|Nr\.?|Position)\s+"
        r"(?:Bezeichnung|Beschreibung|Produkt|Artikel|Leistung)",
        re.IGNORECASE,
    )

    # Matches explicit alt markers AND Gärtner-Gregg style "1.1a", "1.1b" sub-positions
    _ALT_MARKER = re.compile(
        r"\(Alt\.?\)|Alternative\b|Alternativ\b"
        r"|^\d+\.\d+[a-z]\b",   # e.g. "1.1a", "1.1b"
        re.IGNORECASE | re.MULTILINE,
    )

    _SHIP_PAT = re.compile(
        r"(?:Versand(?:kosten)?|Transport(?:kosten)?|Fracht(?:kosten)?|Lieferkosten)"
        r"(?:\s+netto|\s+brutto|\s+inkl\.?)?"
        r"\s*[:\s€]*([0-9.,]+)",
        re.IGNORECASE,
    )

    # Standard row: Pos  Description  Qty  Unit  UnitPrice  [Discount%]  Total
    # Covers Dream in Green, styleGREEN, Gärtner Gregg
    # Position group captures "1", "1.1", "1.1a", "1.1b" etc.
    # Optional discount/surcharge column (e.g. "-20,00%") between unit_price and total.
    _ROW_FULL = re.compile(
        r"^(\d{1,3}(?:\.\d+[a-z]?)?)\s+(.{3,80}?)\s+"
        r"([\d.,]+)\s+"
        r"(Stk\.?|Stück|stücke|St\.|pcs?|EA|qm|m\xb2|Lfm|Lm|m|kg|g|h|Std\.?|pauschal|Pausch\.?|service)"
        r"\s+([\d.,]+)"
        r"(\s+[-+]?\d[\d.,]*%)?"
        r"\s+([\d.,]+)",
        re.IGNORECASE | re.MULTILINE,
    )

    # Alt markers for context-window check (text-only, no sub-position pattern)
    _ALT_MARKER_TEXT = re.compile(
        r"\(Alt\.?\)|Alternative\b|Alternativ\b",
        re.IGNORECASE | re.MULTILINE,
    )

    # Gärtner Gregg style: Pos Qty ArtikelNr Desc Einzelpreis€ Gesamtpreis€
    # e.g. '1.1 1,00 00009 Moosbild "70:30" mit Schriftzug 1.438,00 € 1.438,00 €24'
    # Alt items (1.1a, 1.1b) have only ONE price ("E.P.") so they won't match two-price pattern.
    _ROW_GAERTNER = re.compile(
        r"^(\d{1,3}(?:\.\d+[a-z]?)?)\s+([\d.,]+)\s+(\S+)\s+(.{3,80}?)\s+([\d.,]+)\s*€\s+([\d.,]+)\s*€",
        re.IGNORECASE | re.MULTILINE,
    )

    # Apple-style row: Description Qty €Price €Total  (single-space separated, € prefix on prices)
    # e.g. '13" MacBook Air: Apple M2 Chip - Space Grau 1 €1.467,61 €1.467,61'
    _ROW_APPLE = re.compile(
        r"^(.{5,100})\s+(\d{1,3})\s+€([\d.,]+)\s+€([\d.,]+)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )

    def __init__(self, text: str) -> None:
        self.text = text

    def extract_vat(self) -> str:
        for pat in self._VAT_PATTERNS:
            m = re.search(pat, self.text, re.IGNORECASE)
            if m:
                return m.group(1).replace(" ", "")
        return ""

    def extract_total(self) -> float | None:
        for pat in self._TOTAL_PATTERNS:
            matches = list(re.finditer(pat, self.text, re.IGNORECASE))
            if matches:
                val = _de_float(matches[-1].group(1))
                if val and val > 0:
                    return val
        return None

    def extract_vendor(self) -> str:
        # Apple-specific: check FIRST to avoid offer-number false positives
        m_apple = re.search(r"(Apple\s+(?:Business\s+Team|Distribution|Retail)[^\n]*)", self.text)
        if m_apple:
            return m_apple.group(1).strip()
        if re.search(r"\bApple\b", self.text) and "apple.com" in self.text.lower():
            return "Apple"

        # Sole proprietor / company without legal suffix: "Name, Strasse Nr, PLZ Ort"
        # e.g. "Gärtner Gregg, Berger 7, 59394 Nordkirchen"
        m_addr = re.search(
            r"^([A-ZÄÖÜa-zäöüß][^\n,\d]{2,40}),\s*\S+\s+\d+[a-zA-Z]?,\s*\d{5}",
            self.text,
            re.MULTILINE,
        )
        if m_addr:
            candidate = m_addr.group(1).strip()
            if _CUSTOMER_FRAGMENT.lower() not in candidate.lower():
                return candidate

        pat = re.compile(
            rf"(.{{3,120}}{self._LEGAL_SUFFIX})",
            re.IGNORECASE | re.MULTILINE,
        )
        for m in pat.finditer(self.text):
            candidate = m.group(1).strip()
            if _CUSTOMER_FRAGMENT.lower() not in candidate.lower():
                candidate = re.split(r"[\n\r|]", candidate)[0].strip()
                # Strip sentence preamble: keep last run of capitalized words + suffix.
                # Short connectors (≤2 chars: "in", "de") are allowed inside names.
                words = candidate.split()
                company_start = 0
                for i in range(len(words) - 2, -1, -1):  # skip last word (suffix)
                    if not words[i][0].isupper() and len(words[i]) > 2:
                        company_start = i + 1
                        break
                return " ".join(words[company_start:])

        for label_pat in [
            r"(?:Von|Absender|Lieferant|Anbieter)\s*[:\s]+(.+)",
            r"Angebot\s+von\s*[:\n]+(.+)",
        ]:
            m2 = re.search(label_pat, self.text, re.IGNORECASE)
            if m2:
                candidate = m2.group(1).strip()
                if _CUSTOMER_FRAGMENT.lower() not in candidate.lower():
                    return candidate

        return ""

    def extract_department(self) -> str:
        for pat in [
            r"(?:Abteilung|Department|Angeboten\s+f[üu]r|Offered\s+to)\s*[:\s]+(.+)",
        ]:
            m = re.search(pat, self.text, re.IGNORECASE)
            if m:
                return m.group(1).strip()
        return ""

    def extract_order_lines(self) -> tuple[list[dict], list[str]]:
        lines: list[dict] = []
        warnings: list[str] = []

        hm = self._TABLE_HEADER.search(self.text)
        area = self.text[hm.start():] if hm else self.text

        # Level-1a: standard structured row (Dream in Green, styleGREEN, Gärtner Gregg)
        for m in self._ROW_FULL.finditer(area):
            pos_s, desc, qty_s, unit_s, up_s, discount_s, tp_s = m.groups()
            # Alternative: explicit marker in desc, sub-position letter, or
            # alt text within 200 chars before / 150 chars after the match.
            ctx_before = area[max(0, m.start() - 200):m.start()]
            ctx_after  = area[m.end():m.end() + 150]
            is_alt = (
                bool(self._ALT_MARKER.search(desc))
                or ("." in pos_s and pos_s[-1].isalpha())
                or bool(self._ALT_MARKER_TEXT.search(ctx_before))
                or bool(self._ALT_MARKER_TEXT.search(ctx_after))
            )
            qty = _de_float(qty_s) or 1.0
            tp  = _de_float(tp_s)  or 0.0
            if discount_s and tp > 0:
                # Discount column present: use post-discount total as effective price
                up = round(tp / qty, 4) if qty else tp
            else:
                up = _de_float(up_s) or 0.0
                tp = tp or round(qty * up, 2)
            entry = {
                "description": desc.strip(),
                "unit_price":  up,
                "quantity":    qty,
                "unit":        _normalize_unit(unit_s),
                "total_price": tp,
            }
            if is_alt:
                warnings.append(f"Alternative item excluded: '{desc.strip()}'")
            else:
                lines.append(entry)

        # Level-1b: Gärtner Gregg style (Pos Qty ArtikelNr Desc Einzelpreis€ Gesamtpreis€)
        # Alt items (1.1a/b) only have one price → won't match two-price pattern.
        if not lines:
            for m in self._ROW_GAERTNER.finditer(area):
                pos_s, qty_s, _, desc, up_s, tp_s = m.groups()
                is_alt = "." in pos_s and pos_s[-1].isalpha()
                qty = _de_float(qty_s) or 1.0
                up  = _de_float(up_s)  or 0.0
                tp  = _de_float(tp_s)  or round(qty * up, 2)
                entry = {
                    "description": desc.strip(),
                    "unit_price":  up,
                    "quantity":    qty,
                    "unit":        "Stk",
                    "total_price": tp,
                }
                if is_alt:
                    warnings.append(f"Alternative item excluded: '{desc.strip()}'")
                else:
                    lines.append(entry)

        # Level-1c: Apple-style rows (no Pos. column, no unit column)
        # Only try if standard pattern found nothing
        if not lines:
            for m in self._ROW_APPLE.finditer(area):
                desc, qty_s, up_s, tp_s = m.groups()
                desc = desc.strip()
                # Skip header-like lines and summary lines
                if any(kw in desc.lower() for kw in
                       ("zwischensumme", "mwst", "steuer", "gesamt", "total",
                        "summe", "versand", "urheberrecht", "produkt", "beschreibung")):
                    continue
                qty = _de_float(qty_s) or 1.0
                up  = _de_float(up_s)  or 0.0
                tp  = _de_float(tp_s)  or round(qty * up, 2)
                if up > 0 and len(desc) > 4:
                    lines.append({
                        "description": desc,
                        "unit_price":  up,
                        "quantity":    qty,
                        "unit":        "Stk",
                        "total_price": tp,
                    })

        # Shipping row
        for sm in self._SHIP_PAT.finditer(self.text):
            val = _de_float(sm.group(1))
            if val and val > 0:
                already = any(
                    "versand" in l["description"].lower() or
                    "transport" in l["description"].lower()
                    for l in lines
                )
                if not already:
                    lines.append({
                        "description": "Versandkosten",
                        "unit_price":  val,
                        "quantity":    1.0,
                        "unit":        "service",
                        "total_price": val,
                    })

        # Fallback: description + price ending with EUR sign
        if not lines:
            simple = re.compile(
                r"([A-Za-z\xc4\xd6\xdc\xe4\xf6\xfc\xdf][^\n]{4,60}?)\s+"
                r"([\d]{1,3}(?:[.,]\d{3})*[.,]\d{2})\s*\xe2\x82\xac",
                re.IGNORECASE,
            )
            # use unicode-aware pattern instead
            simple2 = re.compile(
                r"([A-Za-zÄÖÜäöüß][^\n]{4,60}?)\s+"
                r"([\d]{1,3}(?:[.,]\d{3})*[.,]\d{2})\s*€",
                re.IGNORECASE,
            )
            seen: set[float] = set()
            for desc, price_s in simple2.findall(self.text)[:15]:
                val = _de_float(price_s)
                if val and val > 0 and val not in seen:
                    seen.add(val)
                    lines.append({
                        "description": desc.strip(),
                        "unit_price":  val,
                        "quantity":    1.0,
                        "unit":        "Stk",
                        "total_price": val,
                    })

        return lines, warnings


# ══════════════════════════════════════════════════════════════════════════════
# Level 2 — LLM fallback via OpenAI
# ══════════════════════════════════════════════════════════════════════════════

def _llm_extract(raw_text: str) -> dict | None:
    """Call OpenAI and parse structured JSON from the response.
    Returns None if unavailable or on any failure.
    """
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        logger.info("OPENAI_API_KEY not set; LLM fallback disabled.")
        return None
    try:
        import openai
    except ImportError:
        logger.warning("'openai' package not installed; LLM fallback disabled.")
        return None

    snippet = raw_text[:6000]
    prompt = f"""You are a procurement data extraction assistant specialised in German vendor offers (Angebote).

Extract structured data from the PDF text below and return ONLY valid JSON — no markdown, no prose.

RULES:
- The buying company is "{_CUSTOMER_FRAGMENT} GmbH" — NEVER use them as the vendor.
- German numbers: "1.234,56" means 1234.56. Output all numbers as plain JSON floats.
- Include Versandkosten / shipping as an order line with unit "service", quantity 1.
- Skip alternative positions (marked "Alt." or "Alternative") — list them in warnings.
- Use "" for missing strings, null for missing numbers, [] for missing lists.
- VAT ID must be "DE" followed by exactly 9 digits, no spaces.

Also pick the best matching commodity_group from this list (use the exact name):
Hardware, IT Services, Software,
Facility Management Services, Maintenance, Cleaning, Office Equipment, Electrical Engineering,
Renovations, Security, Energy Management, Cafeteria and Kitchenettes,
Events, Advertising, Outdoor Advertising, Marketing Agencies, Online Marketing,
Promotional Materials, Direct Mail, Customer Communication,
Printing Costs, Audio and Visual Production, Digital Product Development,
Software Development for Publishing, Books/Videos/CDs, Material Costs,
Shipping for Production, Pre-production, Post-production Costs,
Courier Express and Postal Services, Warehousing and Material Handling,
Transportation Logistics, Delivery Services,
Consulting, Financial Services, Recruitment Services, Professional Development,
Accommodation Rentals, Workplace Safety, Fleet Management, Membership Fees, Insurance,
Warehouse and Operational Equipment, Production Machinery, Spare Parts,
Internal Transportation, Production Materials, Consumables, Maintenance and Repairs,
Miscellaneous Services

turn exactly this JSON structure:
{{
  "vendor_name":       "",
  "vat_id":            "",
  "department":        "",
  "total_cost":        null,
  "suggested_commodity_group": "",
  "order_lines": [
    {{"description": "", "unit_price": 0.0, "quantity": 1.0, "unit": "Stk", "total_price": 0.0}}
  ],
  "warnings": []
}}

--- PDF TEXT ---
{snippet}
--- END ---"""

    try:
        client = openai.OpenAI(api_key=api_key)
        response = client.chat.completions.create(
            model="gpt-4o",
            max_tokens=2048,
            messages=[{"role": "user", "content": prompt}],
        )
        raw_json = response.choices[0].message.content.strip()
        raw_json = re.sub(r"^```(?:json)?\s*", "", raw_json)
        raw_json = re.sub(r"\s*```$", "", raw_json)
        return json.loads(raw_json)
    except Exception as exc:
        logger.warning("LLM extraction failed: %s", exc)
        return None


# ══════════════════════════════════════════════════════════════════════════════
# DocumentExtractionService — public API
# ══════════════════════════════════════════════════════════════════════════════

class DocumentExtractionService:
    """Orchestrates the full two-level extraction pipeline.

    Usage:
        svc = DocumentExtractionService()
        result = svc.extract(pdf_bytes, "angebot.pdf")
        # result is a dict ready to be returned by POST /extract
    """

    @staticmethod
    def _needs_llm(draft: dict) -> bool:
        return (
            not draft.get("vendor_name")
            or draft.get("total_cost") is None
            or not draft.get("order_lines")
        )

    @staticmethod
    def _merge_llm(draft: dict, llm: dict) -> dict:
        """Fill draft gaps from LLM result; never overwrite existing values."""
        for key in ("vendor_name", "vat_id", "department", "suggested_commodity_group"):
            if not draft.get(key) and llm.get(key):
                draft[key] = str(llm[key])

        if draft.get("total_cost") is None and llm.get("total_cost") is not None:
            try:
                val = float(llm["total_cost"])
                if val > 0:
                    draft["total_cost"] = val
            except (TypeError, ValueError):
                pass

        if not draft.get("order_lines") and llm.get("order_lines"):
            clean: list[dict] = []
            for ol in llm["order_lines"]:
                if not ol.get("description"):
                    continue
                up  = float(ol.get("unit_price")  or 0)
                qty = float(ol.get("quantity")     or 1)
                tp  = float(ol.get("total_price")  or round(up * qty, 2))
                clean.append({
                    "description": str(ol["description"]).strip(),
                    "unit_price":  up,
                    "quantity":    qty,
                    "unit":        _normalize_unit(str(ol.get("unit") or "Stk")),
                    "total_price": tp,
                })
            draft["order_lines"] = clean

        for w in llm.get("warnings", []):
            if w not in draft["warnings"]:
                draft["warnings"].append(str(w))
        return draft

    @staticmethod
    def _suggest_commodity(text: str) -> str:
        tl = text.lower()
        for group, kws in _COMMODITY_MAP.items():
            if any(kw in tl for kw in kws):
                return group
        return ""

    @staticmethod
    def _check_totals(order_lines: list[dict], total_cost: float | None) -> list[str]:
        if not order_lines or total_cost is None:
            return []
        lines_sum = round(sum(l["total_price"] for l in order_lines), 2)
        if abs(lines_sum - total_cost) > 1.0:
            return [
                f"Sum of lines ({lines_sum:.2f} €) differs from declared total "
                f"({total_cost:.2f} €) — may include VAT or unlisted charges."
            ]
        return []

    @staticmethod
    def _confidence(result: dict) -> str:
        score = sum([
            bool(result.get("vendor_name")),
            bool(result.get("vat_id")),
            result.get("total_cost") is not None,
            bool(result.get("order_lines")),
        ])
        return "high" if score == 4 else ("medium" if score >= 2 else "low")

    # ── Main entry point ─────────────────────────────────────────────────────

    def extract(self, pdf_bytes: bytes, filename: str) -> dict:
        """Run the full pipeline and return a normalised dict for the frontend."""
        warnings: list[str] = []

        # ── Step 1: parse PDF to raw text ─────────────────────────────────────
        raw_text = _parse_pdf_text(pdf_bytes)
        if not raw_text.strip():
            return {
                "vendor_name": "", "vat_id": "", "department": "",
                "order_lines": [], "total_cost": None,
                "currency": "EUR", "suggested_commodity_group": "",
                "source_filename": filename, "doc_ref": filename,
                "confidence": "low",
                "warnings": [
                    "Cannot read PDF text. "
                    "Please upload a text-based (non-scanned) PDF, "
                    "or fill the form manually."
                ],
            }

        # ── Step 2: rule-based extraction ────────────────────────────────────
        rx = _RuleExtractor(raw_text)
        order_lines, line_warnings = rx.extract_order_lines()
        warnings.extend(line_warnings)

        draft: dict = {
            "vendor_name":  rx.extract_vendor(),
            "vat_id":       rx.extract_vat(),
            "department":   rx.extract_department(),
            "total_cost":   rx.extract_total(),
            "order_lines":  order_lines,
            "warnings":     warnings,
        }

        # ── Step 3: LLM fallback for critical gaps ────────────────────────────
        if self._needs_llm(draft):
            llm_result = _llm_extract(raw_text)
            if llm_result:
                draft = self._merge_llm(draft, llm_result)

        # ── Step 4: sanity and consistency warnings ───────────────────────────
        if not draft["vendor_name"]:
            draft["warnings"].append("Vendor name not found — please fill manually.")
        if not draft["vat_id"]:
            draft["warnings"].append("VAT ID not found — please fill manually.")
        if draft["total_cost"] is None:
            draft["warnings"].append("Total cost not found — please fill manually.")
        if not draft["order_lines"]:
            draft["warnings"].append(
                "No order lines extracted — please add them manually."
            )
        draft["warnings"].extend(
            self._check_totals(draft["order_lines"], draft["total_cost"])
        )

        # ── Step 5: build final output ────────────────────────────────────────
        return {
            "vendor_name":               draft["vendor_name"],
            "vat_id":                    draft["vat_id"],
            "department":                draft["department"],
            "order_lines":               draft["order_lines"],
            "total_cost":                draft["total_cost"],
            "currency":                  "EUR",
            "suggested_commodity_group": self._suggest_commodity(raw_text),
            "source_filename":           filename,
            "doc_ref":                   filename,
            "confidence":                self._confidence(draft),
            "warnings":                  draft["warnings"],
        }
