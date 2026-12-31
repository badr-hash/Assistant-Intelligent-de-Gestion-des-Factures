from __future__ import annotations

import logging
import re
import shutil
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable

import pdfplumber
from pypdf import PdfReader

from app.models.invoice import ParseStatus
from app.schemas.invoice import ParsedInvoiceData

logger = logging.getLogger(__name__)

DATE_REGEX = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{2}[./-]\d{2}[./-]\d{2,4})\b")
IBAN_REGEX = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
VAT_REGEX = re.compile(r"\b([A-Z]{2}[A-Z0-9]{8,12})\b")

INVOICE_NUMBER_PATTERNS = [
    re.compile(
        r"(?:(?:invoice\s*(?:no\.?|number|#))|(?:facture\s*(?:n[°ºo]\.?|num[eé]ro|no\.?|#)))"
        r"\s*[:\-]?\s*"
        r"([A-Z0-9][A-Z0-9\-_/]*)(?![A-Z0-9_/])",
        re.IGNORECASE,
    ),
    re.compile(r"\b(inv[-\s]?\d{3,})\b", re.IGNORECASE),
    re.compile(
        r"(?:^|\s)#\s*([A-Z0-9][A-Z0-9\-_/]*)(?![A-Z0-9_/])",
        re.IGNORECASE,
    ),
]


class InvoiceParserService:
    def parse_pdf(self, file_path: Path) -> ParsedInvoiceData:
        method = "pdf_text"
        text = self._extract_text(file_path)

        if len(text.strip()) < 40:
            logger.info("Low text volume from direct extraction, trying OCR for %s", file_path)
            ocr_text = self._extract_text_ocr(file_path)
            if ocr_text.strip():
                text = ocr_text
                method = "ocr_fallback"

        return self.parse_text(text, method=method)

    def parse_image(self, file_path: Path) -> ParsedInvoiceData:
        import pytesseract
        from PIL import Image, ImageOps

        if shutil.which("tesseract") is None:
            windows_executable = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
            if windows_executable.is_file():
                pytesseract.pytesseract.tesseract_cmd = str(windows_executable)

        with Image.open(file_path) as source:
            image = ImageOps.grayscale(source)
            if max(image.size) < 2000:
                image = image.resize(
                    (image.width * 2, image.height * 2),
                    Image.Resampling.LANCZOS,
                )
            text = pytesseract.image_to_string(image)
        return self.parse_text(text, method="image_ocr")

    def parse_text(self, raw_text: str, method: str = "text") -> ParsedInvoiceData:
        normalized = self._normalize_text(raw_text)
        if not normalized.strip():
            return ParsedInvoiceData(
                parse_status=ParseStatus.failed,
                confidence=0.0,
                parsing_notes="No readable text found in document.",
                raw_text_excerpt="",
                extraction_method=method,
            )

        vendor_name = self._extract_vendor_name(normalized)
        invoice_number = self._extract_invoice_number(normalized)
        invoice_date = self._extract_date_for_label(normalized, ["invoice date", "date"])
        due_date = self._extract_date_for_label(normalized, ["due date", "payment due"])
        currency = self._extract_currency(normalized)
        net_amount = self._extract_amount(
            normalized,
            [
                "net",
                "subtotal",
                "amount excl",
                "sous total",
                "sous-total",
                "soustotal",
                "total ht",
                "montant ht",
                "hors taxe",
            ],
        )
        tax_amount = self._extract_amount(normalized, ["tax", "vat", "mwst", "tva"])
        total_amount = self._extract_amount(normalized, ["total ttc", "total", "amount due", "grand total"])
        iban = self._extract_iban(normalized)
        vat_id = self._extract_vat_id(normalized)
        ice = self._extract_ice(normalized)

        field_hits = [
            vendor_name,
            invoice_number,
            invoice_date,
            due_date,
            currency,
            net_amount,
            tax_amount,
            total_amount,
            iban,
            vat_id,
            ice,
        ]
        found_count = sum(value is not None for value in field_hits)
        confidence = min(1.0, 0.2 + (found_count / len(field_hits)) * 0.8)

        amounts_inconsistent = (
            net_amount is not None
            and tax_amount is not None
            and total_amount is not None
            and net_amount + tax_amount != total_amount
        )
        if amounts_inconsistent:
            status = ParseStatus.needs_review
        elif total_amount is not None and invoice_number and vendor_name:
            status = ParseStatus.success
        elif found_count >= 4:
            status = ParseStatus.needs_review
        else:
            status = ParseStatus.failed

        missing = [
            name
            for name, value in {
                "vendor_name": vendor_name,
                "invoice_number": invoice_number,
                "invoice_date": invoice_date,
                "total_amount": total_amount,
            }.items()
            if value is None
        ]
        note = f"Extraction via {method}."
        if missing:
            note = f"{note} Missing key fields: {', '.join(missing)}."

        return ParsedInvoiceData(
            vendor_name=vendor_name,
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            due_date=due_date,
            currency=currency,
            net_amount=net_amount,
            tax_amount=tax_amount,
            total_amount=total_amount,
            iban=iban,
            vat_id=vat_id,
            ice=ice,
            parse_status=status,
            confidence=round(confidence, 2),
            parsing_notes=note,
            raw_text_excerpt=normalized[:2000],
            extraction_method=method,
        )

    def _extract_text(self, file_path: Path) -> str:
        chunks: list[str] = []

        try:
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages:
                    chunks.append(page.extract_text() or "")
        except Exception as exc:
            logger.warning("pdfplumber extraction failed for %s: %s", file_path, exc)

        if "".join(chunks).strip():
            return "\n".join(chunks)

        try:
            reader = PdfReader(str(file_path))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            logger.warning("pypdf extraction failed for %s: %s", file_path, exc)
            return ""

    def _extract_text_ocr(self, file_path: Path) -> str:
        try:
            import pytesseract
            from pdf2image import convert_from_path
        except Exception:
            logger.info("OCR dependencies not installed; skipping OCR fallback")
            return ""

        try:
            images = convert_from_path(str(file_path), dpi=300)
        except Exception as exc:
            logger.warning("pdf2image failed for %s: %s", file_path, exc)
            return ""

        text_parts: list[str] = []
        for image in images:
            try:
                text_parts.append(pytesseract.image_to_string(image))
            except Exception as exc:
                logger.warning("pytesseract failed for page: %s", exc)

        return "\n".join(text_parts)

    @staticmethod
    def _normalize_text(text: str) -> str:
        text = text.replace("\xa0", " ")
        text = re.sub(r"[\t\r]+", " ", text)
        text = re.sub(r" +", " ", text)
        text = re.sub(r"\n{2,}", "\n", text)
        return text.strip()

    @staticmethod
    def _extract_vendor_name(text: str) -> str | None:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        blacklist = ("invoice", "facture", "date", "total", "due", "bill to")
        for line in lines[:8]:
            lower = line.lower()
            if len(line) < 3:
                continue
            if any(token in lower for token in blacklist):
                continue
            if re.search(r"\d", line) and len(line.split()) <= 2:
                continue
            return line[:255]
        return None

    @staticmethod
    def _extract_invoice_number(text: str) -> str | None:
        for pattern in INVOICE_NUMBER_PATTERNS:
            match = pattern.search(text)
            if match and any(character.isdigit() for character in match.group(1)):
                return match.group(1).strip()
        return None

    def _extract_date_for_label(self, text: str, labels: Iterable[str]) -> date | None:
        lines = text.splitlines()
        for line in lines:
            lower = line.lower()
            if not any(label in lower for label in labels):
                continue
            date_match = DATE_REGEX.search(line)
            if date_match:
                parsed = self._parse_date(date_match.group(1))
                if parsed:
                    return parsed

        match = DATE_REGEX.search(text)
        if match:
            return self._parse_date(match.group(1))
        return None

    @staticmethod
    def _parse_date(value: str) -> date | None:
        value = value.strip().replace(".", "-").replace("/", "-")
        parts = value.split("-")
        if len(parts) != 3:
            return None

        try:
            if len(parts[0]) == 4:
                year, month, day = map(int, parts)
            else:
                day, month, year = map(int, parts)
                if year < 100:
                    year += 2000
            return date(year, month, day)
        except ValueError:
            return None

    @staticmethod
    def _extract_currency(text: str) -> str | None:
        currency_map = {
            "EUR": ["EUR", "€"],
            "USD": ["USD", "$"],
            "GBP": ["GBP", "£"],
            "CHF": ["CHF"],
        }
        upper = text.upper()
        for code, markers in currency_map.items():
            if any(marker in upper or marker in text for marker in markers):
                return code
        if re.search(r"\b(?:MAD|DH)\b", upper):
            return "MAD"
        return None

    def _extract_amount(self, text: str, labels: Iterable[str]) -> Decimal | None:
        lines = text.splitlines()
        for line in lines:
            lower = line.lower()
            is_subtotal = any(
                label in lower
                for label in ("subtotal", "sub total", "sous total", "sous-total", "soustotal")
            )
            if "total" in labels and is_subtotal:
                continue
            if not any(label in lower for label in labels):
                continue
            if "total" in labels and re.search(r"\b(?:total|montant)\s+ht\b|\bhors taxe\b", lower):
                continue
            amount = self._extract_last_amount(line)
            if amount is not None:
                return amount

        return None

    @staticmethod
    def _extract_last_amount(line: str) -> Decimal | None:
        matches = re.findall(
            r"(?<!\d)(-?\d{1,3}(?:[ ,.']\d{3})+(?:[.,]\d{2})?|-?\d+(?:[.,]\d{2})?)(?!\d)",
            line,
        )
        if not matches:
            return None

        raw = matches[-1]
        normalized = raw.replace(" ", "").replace("'", "")

        if "," in normalized and "." in normalized:
            if normalized.rfind(",") > normalized.rfind("."):
                normalized = normalized.replace(".", "").replace(",", ".")
            else:
                normalized = normalized.replace(",", "")
        else:
            separator = "," if "," in normalized else "." if "." in normalized else None
            if separator:
                if len(normalized.rsplit(separator, 1)[1]) == 2:
                    normalized = normalized.replace(separator, ".")
                else:
                    normalized = normalized.replace(separator, "")

        try:
            return Decimal(normalized)
        except InvalidOperation:
            return None

    @staticmethod
    def _extract_iban(text: str) -> str | None:
        for line in text.splitlines():
            compact = re.sub(r"\s+", "", line.upper())
            match = IBAN_REGEX.search(compact)
            if match:
                return match.group(0)
        return None

    @staticmethod
    def _extract_vat_id(text: str) -> str | None:
        for line in text.splitlines():
            lower = line.lower()
            if "vat" in lower or "tax id" in lower or "ust-id" in lower:
                match = VAT_REGEX.search(line.replace(" ", "").upper())
                if match:
                    return match.group(1)
        return None

    @staticmethod
    def _extract_ice(text: str) -> str | None:
        for line in text.splitlines():
            match = re.search(r"\bICE\b\s*[:#-]?\s*(\d{15})\b", line, re.IGNORECASE)
            if match:
                return match.group(1)
        return None
