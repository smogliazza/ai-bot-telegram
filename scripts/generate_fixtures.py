# /// script
# requires-python = ">=3.12"
# dependencies = ["pillow==12.0.0"]
# ///
"""Generate the synthetic invoices in fixtures/invoices (image + expected JSON).

Every company, RUT and amount is made up. Run with: uv run --no-project scripts/generate_fixtures.py
"""

import json
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "fixtures" / "invoices"
FONTS = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/usr/share/fonts/truetype/dejavu")


def rut(base: str) -> str:
    weights = (4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
    check = (11 - sum(int(d) * w for d, w in zip(base, weights, strict=True)) % 11) % 11
    if check == 10:  # no valid check digit exists: try the next number
        return rut(f"{int(base[:8]) + 1:08d}{base[8:]}")
    return f"{base}{check}"


IMPULSO = rut("16099900001")


def invoice(kind, series, number, date, base, name, currency, rows, payment, **extra):
    """rows: (description, quantity, net unit price, VAT rate or None if exempt)."""
    net = {22: 0, 10: 0, None: 0}
    for _, qty, price, rate in rows:
        net[rate] += round(qty * price * 100)
    vat = {r: (net[r] * r + 50) // 100 for r in (22, 10)}
    total = sum(net.values()) + sum(vat.values())

    def money(cents, show=True):
        return f"{cents / 100:.2f}" if show else ""

    return {
        "document_type": kind,
        "series": series,
        "number": number,
        "issue_date": date,
        "issuer_rut": rut(base),
        "issuer_name": name,
        "recipient_rut": extra.get("recipient", ""),
        "currency": currency,
        "subtotal": money(net[22] + net[10], bool(net[22] + net[10])),
        "vat_basic": money(vat[22], bool(net[22])),
        "vat_minimum": money(vat[10], bool(net[10])),
        "exempt": money(net[None], bool(net[None])),
        "total": money(total),
        "payment_method": payment,
        "notes": extra.get("notes", ""),
        "lines": [
            {
                "description": d,
                "quantity": str(q),
                "unit_price": f"{p:.2f}",
                "amount": f"{q * p:.2f}",
            }
            for d, q, p, _ in rows
        ],
    }


SAMPLES = {
    "01-e-factura-ferreteria": invoice(
        "e_factura", "A", "10234", "2026-12-02", "16010100001", "Ferretería El Tornillo Ficticio SRL",
        "UYU", [("Cable UTP cat6 (m)", 100, 32.5, 22), ("Conector RJ45", 50, 12, 22)], "Crédito",
        recipient=IMPULSO),
    "02-e-ticket-supermercado": invoice(
        "e_ticket", "B", "883120", "2026-12-03", "21020200001", "Supermercado Inventado SA",
        "UYU", [("Café molido 500g", 2, 310, 22), ("Yerba 1kg", 3, 180, 10), ("Agua 6L", 2, 95, 22)],
        "Contado"),
    "03-e-factura-hosting-usd": invoice(
        "e_factura", "A", "5521", "2026-12-05", "21030300001", "Nube Imaginaria SAS",
        "USD", [("Servidor virtual mensual", 1, 85, 22), ("Backup 100 GB", 1, 12.5, 22)], "Crédito",
        recipient=IMPULSO),
    "04-papel-imprenta": invoice(
        "paper_invoice", "C", "771", "2026-12-07", "16040400001", "Imprenta Tinta de Mentira",
        "UYU", [("Folletos A5 color", 500, 4.8, 22)], "Contado", recipient=IMPULSO),
    "05-ticket-estacion": invoice(
        "ticket", "", "45120", "2026-12-09", "16050500001", "Estación Ruta Inexistente",
        "UYU", [("Nafta super (exento)", 30, 78.2, None)], "Débito"),
    "06-e-factura-electronica": invoice(
        "e_factura", "A", "90871", "2026-12-10", "21060600001", "Electrónica Ohm Ficticia SA",
        "UYU", [("Router WiFi 6", 2, 3890, 22), ("Switch 8 puertos", 1, 2150, 22)], "Transferencia",
        recipient=IMPULSO),
    "07-e-ticket-libreria": invoice(
        "e_ticket", "A", "31415", "2026-12-12", "16070700001", "Librería Página en Blanco",
        "UYU", [("Libro técnico (exento)", 1, 1450, None), ("Resma A4", 4, 215, 22)], "Contado"),
    "08-e-factura-flete-pdf": invoice(
        "e_factura", "A", "2048", "2026-12-15", "16080800001", "Fletes Camino Supuesto SRL",
        "UYU", [("Flete Salto - Montevideo", 1, 7800, 22)], "Crédito", recipient=IMPULSO),
    "09-papel-almuerzo": invoice(
        "paper_invoice", "B", "1609", "2026-12-18", "16090900001", "Comedor La Olla Imaginaria",
        "UYU", [("Menú del día", 6, 290, 10), ("Refresco 1.5L", 2, 140, 22)], "Contado"),
    "10-e-factura-licencias-usd": invoice(
        "e_factura", "A", "7702", "2026-12-20", "21101000001", "Software de Fantasía SA",
        "USD", [("Licencia anual IDE", 3, 149, 22)], "Crédito", recipient=IMPULSO),
}  # fmt: skip

TITLES = {
    "e_factura": "e-Factura", "e_ticket": "e-Ticket",
    "paper_invoice": "FACTURA", "ticket": "TICKET",
}  # fmt: skip


def uy(value: str) -> str:
    return f"{float(value):,.2f}".translate(str.maketrans(",.", ".,"))


def draw(data: dict) -> Image.Image:
    narrow = data["document_type"] in ("e_ticket", "ticket")
    width, height = (720, 1100) if narrow else (1000, 1150)
    page = Image.new("RGB", (width, height), "#fdfdfb")
    pen = ImageDraw.Draw(page)

    def font(size, bold=False):
        mono = "Mono" if narrow else ""
        return ImageFont.truetype(FONTS / f"DejaVuSans{mono}{'-Bold' if bold else ''}.ttf", size)

    def fit(text, size, limit, bold=False):
        while pen.textlength(text, font(size, bold)) > limit:
            size -= 1
        return font(size, bold)

    ink, left, right = "#1b1b1f", 48, width - 48
    y = 44
    pen.text((left, y), data["issuer_name"], ink, fit(data["issuer_name"], 30, right - left, True))
    y += 48
    pen.text((left, y), "Salto, Uruguay", ink, font(20))
    pen.text((left, y + 28), f"RUT EMISOR: {data['issuer_rut']}", ink, font(20))
    y += 76
    pen.line((left, y, right, y), ink, 2)
    y += 14
    pen.text((left, y), TITLES[data["document_type"]], ink, font(28, True))
    number = f"{data['series']} {data['number']}".strip()
    pen.text((right, y + 4), f"N° {number}", ink, font(24, True), anchor="ra")
    y += 46
    year, month, day = data["issue_date"].split("-")
    pen.text((left, y), f"Fecha: {day}/{month}/{year}", ink, font(20))
    pen.text((left, y + 28), f"Forma de pago: {data['payment_method']}", ink, font(20))
    currency = "UYU ($)" if data["currency"] == "UYU" else "USD (U$S)"
    pen.text((left, y + 56), f"Moneda: {currency}", ink, font(20))
    y += 84
    if data["recipient_rut"]:
        pen.text((left, y), f"RUT COMPRADOR: {data['recipient_rut']}", ink, font(20))
        pen.text((left, y + 28), "Cooperativa de Ejemplo", ink, font(20))
        y += 56
    elif narrow:
        pen.text((left, y), "CONSUMIDOR FINAL", ink, font(20))
        y += 28
    y += 20
    pen.line((left, y, right, y), ink, 1)
    y += 14
    for line in data["lines"]:
        pen.text((left, y), line["description"], ink, font(20))
        detail = f"{line['quantity']} x {uy(line['unit_price'])}"
        pen.text((left + 24, y + 26), detail, "#444", font(18))
        pen.text((right, y + 26), uy(line["amount"]), ink, font(20), anchor="ra")
        y += 62
    pen.line((left, y, right, y), ink, 1)
    y += 20
    for label, key in (
        ("Subtotal gravado", "subtotal"),
        ("IVA tasa básica 22%", "vat_basic"),
        ("IVA tasa mínima 10%", "vat_minimum"),
        ("Exento", "exempt"),
    ):
        if data[key]:
            pen.text((left, y), label, ink, font(20))
            pen.text((right, y), uy(data[key]), ink, font(20), anchor="ra")
            y += 32
    y += 8
    symbol = "$" if data["currency"] == "UYU" else "U$S"
    pen.text((left, y), "TOTAL A PAGAR", ink, font(26, True))
    pen.text((right, y), f"{symbol} {uy(data['total'])}", ink, font(26, True), anchor="ra")
    pen.text((left, height - 60), "DOCUMENTO DE EJEMPLO, SIN VALOR FISCAL", "#888", font(18))
    return page


def photograph(page: Image.Image, rng: random.Random) -> Image.Image:
    """Tilt, uneven light, blur and sensor noise: roughly what a phone produces."""
    table = Image.new(
        "RGB", (page.width + 140, page.height + 140), rng.choice(["#6b5644", "#4a4f55"])
    )
    tilted = page.convert("RGBA").rotate(
        rng.uniform(-3.5, 3.5), Image.Resampling.BICUBIC, expand=True
    )
    table.paste(tilted, (55, 50), tilted)
    light = Image.linear_gradient("L").resize(table.size).rotate(rng.choice([0, 180]))
    shade = Image.new("RGB", table.size, "#20180c")
    table = Image.composite(shade, table, light.point(lambda v: int(v * 0.28)))
    table = table.filter(ImageFilter.GaussianBlur(rng.uniform(0.5, 1.0)))
    noise = Image.effect_noise(table.size, 22).convert("RGB")
    return Image.blend(table, noise, 0.07)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in SAMPLES.items():
        rng = random.Random(name)
        page = draw(data)
        if name.endswith("-pdf"):
            page.save(OUT / f"{name}.pdf", resolution=120)
        else:
            photograph(page, rng).save(OUT / f"{name}.jpg", quality=72)
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        (OUT / f"{name}.json").write_text(text, encoding="utf-8")
        print(name, data["total"], data["currency"])


if __name__ == "__main__":
    main()
